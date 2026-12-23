"""Compiled C++20 code generator for Hitherto (`--backend cpp`).

Lowers a type-checked Hitherto program through the optimizing SSA DAG IR
(`hitherto/ir.py`: constant/algebraic folding, global CSE, DCE) and emits
standalone zero-dependency C++20 code targeting `runtime/hto_rt.hpp`.

Emits:
  - `struct Output` and `inline Output run(...)` for full batch execution
    (streams, panels, universes, bitemporal `as_of`, labels).
  - `class StreamEngine` for online tick-by-tick execution with pre-allocated
    buffers and zero external dependencies (both stream-only pipelines and
    live watermark-driven panel/universe pipelines with `present`, `top`,
    `across`, `asof`, `fill`, `bar`, `rolling`, `ewm`, expanding
    `zscore`/`minmax`, `shift`, `paired`, and math/conditional intrinsics),
    ready to wire directly to C++ market-data engines such as `itchbook`.
"""

import os

from . import checker, emit, ir, lexer, parser
from .version import VERSION

_CPP_KW = frozenset({
    "alignas", "alignof", "and", "and_eq", "asm", "auto", "bitand", "bitor",
    "bool", "break", "case", "catch", "char", "char8_t", "char16_t", "char32_t",
    "class", "compl", "concept", "const", "consteval", "constexpr", "constinit",
    "const_cast", "continue", "co_await", "co_return", "co_yield", "decltype",
    "default", "delete", "do", "double", "dynamic_cast", "else", "enum",
    "explicit", "export", "extern", "false", "float", "for", "friend", "goto",
    "if", "inline", "int", "long", "mutable", "namespace", "new", "noexcept",
    "not", "not_eq", "nullptr", "operator", "or", "or_eq", "private",
    "protected", "public", "register", "reinterpret_cast", "requires", "return",
    "short", "signed", "sizeof", "static", "static_assert", "static_cast",
    "struct", "switch", "template", "this", "thread_local", "throw", "true",
    "try", "typedef", "typeid", "typename", "union", "unsigned", "using",
    "virtual", "void", "volatile", "wchar_t", "while", "xor", "xor_eq",
})


# Names the generated header itself uses.
_CPP_GENERATED = frozenset({"Output", "StreamEngine", "end_ts", "end_ns"})


def _cpp_ident(name):
    if name in _CPP_KW or name in _CPP_GENERATED or name.endswith("_") or (
        name.startswith("v_") and name[2:].isdigit()
    ):
        return "v_" + name
    return name


def _cpp_param_type(kind):
    return {
        "num": "double",
        "stream": "const hto_rt::Stream&",
        "panel": "const hto_rt::Panel&",
        "universe": "const hto_rt::Universe&",
        "bitemporal": "const hto_rt::Bitemporal&",
    }[kind]


def _cpp_owned_type(kind):
    return {
        "num": "double",
        "stream": "hto_rt::Stream",
        "panel": "hto_rt::Panel",
        "universe": "hto_rt::Universe",
        "bitemporal": "hto_rt::Bitemporal",
    }[kind]


def _var(nid):
    return "v_%d" % nid


def _f64(val):
    s = repr(float(val))
    if "e" not in s and "E" not in s and "." not in s:
        s += ".0"
    return s


def _i64(val):
    return "INT64_C(%d)" % val



def _reach(nodes_by_id, nid, end):
    """The reach of a node as C++, from `end`, an optional for the end of
    the sample; None if it has no rows to reach (docs/53)."""
    bound = ir.reach_of(nodes_by_id, nid)
    if not bound:
        return None
    return ir.render_reach(
        bound, end,
        lambda t, by: "hto_rt::reach_moved(%s, %s)" % (t, _i64(by)),
        lambda t, w, at_start: "hto_rt::reach_barred(%s, %s, %s)" % (t, _i64(w), "true" if at_start else "false"),
        lambda ts: "hto_rt::reach_latest({%s})" % ", ".join(ts),
        lambda i: "hto_rt::last_event(%s)" % _var(i),
    )


def _bars_reach(nodes):
    """Whether any bar needs the end of the sample."""
    by_id = {m.id: m for m in nodes}
    return any(n.op == "bar" and emit.from_sample(ir.reach_of(by_id, n.args[0])) for n in nodes)

def _emit_ternary_any(dst, fn, nodes):
    """`where` or `clip` with a mix of numbers, streams and panels the fast
    paths do not cover, through hto_rt::where_any / clip_any."""
    tag = {"num": "hto_rt::num_arg(%s)", "stream": "hto_rt::ser_arg(%s)", "panel": "hto_rt::pan_arg(%s)"}
    args = ", ".join(tag[n.kind] % _var(n.id) for n in nodes)
    if any(n.kind == "panel" for n in nodes):
        return "  auto %s = hto_rt::ternary_panel({%s}, hto_rt::%s);" % (dst, args, fn)
    return "  auto %s = hto_rt::%s({%s});" % (dst, fn, args)


def _emit_pair(dst, l, r, body_expr, reads=False):
    lv, rv = _var(l.id), _var(r.id)
    if l.kind == "panel" and r.kind == "panel":
        return (
            "  auto %s = hto_rt::pair_pp(%s, %s, [](const hto_rt::Stream& a, const hto_rt::Stream& b) { return %s; });"
            % (dst, lv, rv, body_expr)
        )
    if l.kind == "panel" and r.kind == "stream":
        fn = "beside" if reads else "pair_ps"
        return (
            "  auto %s = hto_rt::%s(%s, %s, [](const hto_rt::Stream& a, const hto_rt::Stream& b) { return %s; });"
            % (dst, fn, lv, rv, body_expr)
        )
    if l.kind == "stream" and r.kind == "panel":
        return (
            "  auto %s = hto_rt::pair_sp(%s, %s, [](const hto_rt::Stream& a, const hto_rt::Stream& b) { return %s; });"
            % (dst, lv, rv, body_expr)
        )
    expr = body_expr.replace("(a, b", "(%s, %s" % (lv, rv))
    return "  auto %s = %s;" % (dst, expr)


def _emit_batch_node(node, nodes_by_id):
    op = node.op
    attrs = dict(node.attrs)
    args = node.args
    dst = _var(node.id)

    if op.startswith("input_"):
        pname = _cpp_ident(attrs["name"])
        if node.kind == "num":
            return "  const double %s = %s;" % (dst, pname)
        return "  const auto& %s = %s;" % (dst, pname)

    if op == "const_num":
        return "  const double %s = %s;" % (dst, _f64(attrs["value"]))

    if op == "neg":
        a = nodes_by_id[args[0]]
        if a.kind == "num":
            return "  const double %s = -%s;" % (dst, _var(a.id))
        if a.kind == "panel":
            return "  auto %s = hto_rt::each(%s, [](const hto_rt::Stream& s) { return hto_rt::neg(s); });" % (
                dst, _var(a.id)
            )
        return "  auto %s = hto_rt::neg(%s);" % (dst, _var(a.id))

    if op == "binop":
        bop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return "  const double %s = %s %s %s;" % (dst, _var(l.id), bop, _var(r.id))
        if r.kind == "num":
            if l.kind == "panel":
                return (
                    "  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::binop_scalar(s, %s, '%s', false); });"
                    % (dst, _var(l.id), _var(r.id), bop)
                )
            return "  auto %s = hto_rt::binop_scalar(%s, %s, '%s', false);" % (
                dst, _var(l.id), _var(r.id), bop
            )
        if l.kind == "num":
            if r.kind == "panel":
                return (
                    "  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::binop_scalar(s, %s, '%s', true); });"
                    % (dst, _var(r.id), _var(l.id), bop)
                )
            return "  auto %s = hto_rt::binop_scalar(%s, %s, '%s', true);" % (
                dst, _var(r.id), _var(l.id), bop
            )
        return _emit_pair(dst, l, r, "hto_rt::binop(a, b, '%s')" % bop, reads=False)

    if op == "shift":
        a = nodes_by_id[args[0]]
        by = _i64(attrs["by_ns"])
        if a.kind == "universe":
            return "  auto %s = hto_rt::move_universe(%s, %s);" % (dst, _var(a.id), by)
        if a.kind == "panel":
            return "  auto %s = hto_rt::each(%s, [](const hto_rt::Stream& s) { return hto_rt::shift(s, %s); });" % (
                dst, _var(a.id), by
            )
        return "  auto %s = hto_rt::shift(%s, %s);" % (dst, _var(a.id), by)

    if op == "bar":
        a = nodes_by_id[args[0]]
        w, how, stamp = _i64(attrs["width_ns"]), attrs["how"], attrs["stamp"]
        until = _reach(nodes_by_id, a.id, "end_ts")
        if a.kind == "panel":
            return '  auto %s = hto_rt::bar_panel(%s, %s, "%s", "%s", %s);' % (
                dst, _var(a.id), w, how, stamp, until or "std::nullopt"
            )
        if until is not None:
            return '  auto %s = hto_rt::bar_until(%s, %s, "%s", "%s", %s);' % (
                dst, _var(a.id), w, how, stamp, until
            )
        return '  auto %s = hto_rt::bar(%s, %s, "%s", "%s");' % (dst, _var(a.id), w, how, stamp)

    if op == "rolling":
        a = nodes_by_id[args[0]]
        w, mode, how, mc = _i64(attrs["width_ns"]), attrs["mode"], attrs["how"], attrs["min_count"]
        mc_s = "std::optional<std::size_t>{%d}" % mc if mc is not None else "std::nullopt"
        if a.kind == "panel":
            return (
                '  auto %s = hto_rt::each(%s, [](const hto_rt::Stream& s) { return hto_rt::rolling(s, %s, "%s", "%s", %s); });'
                % (dst, _var(a.id), w, mode, how, mc_s)
            )
        return '  auto %s = hto_rt::rolling(%s, %s, "%s", "%s", %s);' % (
            dst, _var(a.id), w, mode, how, mc_s
        )

    if op == "paired":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        w, mode, how, mc = _i64(attrs["width_ns"]), attrs["mode"], attrs["how"], attrs["min_count"]
        mc_s = "std::optional<std::size_t>{%d}" % mc if mc is not None else "std::nullopt"
        return _emit_pair(
            dst,
            a,
            b,
            'hto_rt::paired(a, b, %s, "%s", "%s", %s)' % (w, mode, how, mc_s),
            reads=False,
        )

    if op == "asof":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        direction = attrs["direction"]
        return _emit_pair(dst, a, b, 'hto_rt::asof(a, b, "%s")' % direction, reads=True)

    if op == "as_of":
        c, bt = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if c.kind == "panel":
            return "  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::as_of(s, %s); });" % (
                dst, _var(c.id), _var(bt.id)
            )
        return "  auto %s = hto_rt::as_of(%s, %s);" % (dst, _var(c.id), _var(bt.id))

    if op == "latest_revision":
        return "  auto %s = hto_rt::latest_revision(%s);" % (dst, _var(args[0]))

    if op in ("zscore", "minmax"):
        a = nodes_by_id[args[0]]
        mode = attrs["mode"]
        if a.kind == "panel":
            return '  auto %s = hto_rt::each(%s, [](const hto_rt::Stream& s) { return hto_rt::%s(s, "%s"); });' % (
                dst, _var(a.id), op, mode
            )
        return '  auto %s = hto_rt::%s(%s, "%s");' % (dst, op, _var(a.id), mode)

    if op == "ewm":
        a = nodes_by_id[args[0]]
        h, how = _i64(attrs["halflife_ns"]), attrs["how"]
        if a.kind == "panel":
            return '  auto %s = hto_rt::each(%s, [](const hto_rt::Stream& s) { return hto_rt::ewm(s, %s, "%s"); });' % (
                dst, _var(a.id), h, how
            )
        return '  auto %s = hto_rt::ewm(%s, %s, "%s");' % (dst, _var(a.id), h, how)

    if op == "unary_math":
        a = nodes_by_id[args[0]]
        mop = attrs["op"]
        if a.kind == "num":
            return '  const double %s = hto_rt::unary_math_scalar(%s, "%s");' % (dst, _var(a.id), mop)
        if a.kind == "panel":
            return '  auto %s = hto_rt::each(%s, [](const hto_rt::Stream& s) { return hto_rt::unary_math(s, "%s"); });' % (
                dst, _var(a.id), mop
            )
        return '  auto %s = hto_rt::unary_math(%s, "%s");' % (dst, _var(a.id), mop)

    if op == "cmp_op":
        cop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return '  const double %s = hto_rt::cmp_scalar(%s, %s, "%s");' % (dst, _var(l.id), _var(r.id), cop)
        if r.kind == "num":
            if l.kind == "panel":
                return (
                    '  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::cmp_stream_scalar(s, %s, "%s", false); });'
                    % (dst, _var(l.id), _var(r.id), cop)
                )
            return '  auto %s = hto_rt::cmp_stream_scalar(%s, %s, "%s", false);' % (
                dst, _var(l.id), _var(r.id), cop
            )
        if l.kind == "num":
            if r.kind == "panel":
                return (
                    '  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::cmp_stream_scalar(s, %s, "%s", true); });'
                    % (dst, _var(r.id), _var(l.id), cop)
                )
            return '  auto %s = hto_rt::cmp_stream_scalar(%s, %s, "%s", true);' % (
                dst, _var(r.id), _var(l.id), cop
            )
        return _emit_pair(dst, l, r, 'hto_rt::cmp_op(a, b, "%s")' % cop, reads=False)

    if op == "clip":
        x, lo, hi = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if x.kind == "num" and lo.kind == "num" and hi.kind == "num":
            return "  const double %s = hto_rt::clip_value(%s, %s, %s);" % (
                dst, _var(x.id), _var(lo.id), _var(hi.id)
            )
        if x.kind == "panel" and lo.kind == "num" and hi.kind == "num":
            return (
                "  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::clip_scalar(s, %s, %s); });"
                % (dst, _var(x.id), _var(lo.id), _var(hi.id))
            )
        if x.kind == "stream" and lo.kind == "num" and hi.kind == "num":
            return "  auto %s = hto_rt::clip_scalar(%s, %s, %s);" % (dst, _var(x.id), _var(lo.id), _var(hi.id))
        return _emit_ternary_any(dst, "clip_any", (x, lo, hi))

    if op == "where":
        c, a, b = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if c.kind == "num" and a.kind == "num" and b.kind == "num":
            return "  const double %s = hto_rt::is_nan(%s) ? hto_rt::kNaN : (%s != 0.0 ? %s : %s);" % (
                dst, _var(c.id), _var(c.id), _var(a.id), _var(b.id)
            )
        if c.kind == "stream" and a.kind == "stream" and b.kind == "stream":
            return "  auto %s = hto_rt::where_stream(%s, %s, %s);" % (dst, _var(c.id), _var(a.id), _var(b.id))
        if c.kind == "panel" and a.kind == "num" and b.kind == "num":
            return (
                "  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::where_scalar(s, %s, %s); });"
                % (dst, _var(c.id), _var(a.id), _var(b.id))
            )
        if c.kind == "stream" and a.kind == "num" and b.kind == "num":
            return "  auto %s = hto_rt::where_scalar(%s, %s, %s);" % (dst, _var(c.id), _var(a.id), _var(b.id))
        return _emit_ternary_any(dst, "where_any", (c, a, b))

    if op == "fill":
        s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if x.kind == "num":
            if s.kind == "panel":
                return (
                    "  auto %s = hto_rt::each(%s, [&](const hto_rt::Stream& s) { return hto_rt::fill_scalar(s, %s); });"
                    % (dst, _var(s.id), _var(x.id))
                )
            return "  auto %s = hto_rt::fill_scalar(%s, %s);" % (dst, _var(s.id), _var(x.id))
        return _emit_pair(dst, s, x, "hto_rt::fill_stream(a, b)", reads=True)

    if op == "present":
        return "  auto %s = hto_rt::present(%s);" % (dst, _var(args[0]))

    if op == "ever":
        return "  auto %s = hto_rt::ever(%s);" % (dst, _var(args[0]))

    if op == "top":
        return "  auto %s = hto_rt::top(%s, %dU);" % (dst, _var(args[0]), attrs["n"])

    if op == "across":
        how = attrs["how"]
        fn = "across_stream" if how in ("mean", "sum", "count") else "across_panel"
        return '  auto %s = hto_rt::%s(%s, %s, "%s");' % (dst, fn, _var(args[0]), _var(args[1]), how)

    raise emit.Unchecked("unsupported IR op `%s` in C++20 backend" % op)


def _can_emit_stream_engine(ir_causal):
    if not ir_causal.features:
        return False
    nodes_by_id = ir_causal.node_map()
    for node in ir_causal.nodes:
        if node.kind not in ("stream", "num"):
            return False
        attrs = dict(node.attrs)
        if node.op in ("as_of", "latest_revision", "present", "ever", "top", "across"):
            return False
        if node.op == "rolling" and attrs["mode"] != "trailing":
            return False
        if node.op == "paired" and attrs["mode"] != "trailing":
            return False
        if node.op == "asof" and attrs["direction"] != "backward":
            return False
        if node.op in ("zscore", "minmax") and attrs["mode"] != "expanding":
            return False
        if node.op == "cmp_op":
            l, r = nodes_by_id[node.args[0]], nodes_by_id[node.args[1]]
            if l.kind == "stream" and r.kind == "stream":
                return False
        if node.op == "where":
            _, a, b = nodes_by_id[node.args[0]], nodes_by_id[node.args[1]], nodes_by_id[node.args[2]]
            if a.kind != "num" or b.kind != "num":
                return False
    return True


def _emit_stream_engine(ir_causal):
    nodes_by_id = ir_causal.node_map()
    stream_inputs = [
        (_cpp_ident(name), nid) for name, nid in ir_causal.inputs if nodes_by_id[nid].kind == "stream"
    ]
    num_inputs = [
        (_cpp_ident(name), nid) for name, nid in ir_causal.inputs if nodes_by_id[nid].kind == "num"
    ]
    features = [(_cpp_ident(name), nid) for name, nid in ir_causal.features]

    members = []
    ctor_inits = []
    step_lines = []

    for node in ir_causal.nodes:
        nid = node.id
        op = node.op
        attrs = dict(node.attrs)
        args = node.args

        if node.kind == "num":
            members.append("  double s_%d_ = 0.0;" % nid)
            if op == "input_num":
                ctor_inits.append("s_%d_(%s)" % (nid, _cpp_ident(attrs["name"])))
            elif op == "const_num":
                ctor_inits.append("s_%d_(%s)" % (nid, _f64(attrs["value"])))
            elif op == "neg":
                step_lines.append("    s_%d_ = -s_%d_;" % (nid, args[0]))
            elif op == "binop":
                step_lines.append("    s_%d_ = hto_rt::apply_binop(s_%d_, s_%d_, '%s');" % (
                    nid, args[0], args[1], attrs["op"]
                ))
            elif op == "unary_math":
                step_lines.append('    s_%d_ = hto_rt::unary_math_scalar(s_%d_, "%s");' % (
                    nid, args[0], attrs["op"]
                ))
            elif op == "cmp_op":
                step_lines.append('    s_%d_ = hto_rt::cmp_scalar(s_%d_, s_%d_, "%s");' % (
                    nid, args[0], args[1], attrs["op"]
                ))
            elif op == "clip":
                step_lines.append("    s_%d_ = hto_rt::clip_value(s_%d_, s_%d_, s_%d_);" % (
                    nid, args[0], args[1], args[2]
                ))
            elif op == "where":
                step_lines.append("    s_%d_ = hto_rt::is_nan(s_%d_) ? hto_rt::kNaN : (s_%d_ != 0.0 ? s_%d_ : s_%d_);" % (
                    nid, args[0], args[0], args[1], args[2]
                ))
            continue

        # Stream node
        members.append("  hto_rt::stream::Batch b_%d_;" % nid)
        if op == "input_stream":
            continue
        elif op == "neg":
            step_lines.append("    hto_rt::stream::map_neg(b_%d_, b_%d_);" % (args[0], nid))
        elif op == "binop":
            l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
            bop = attrs["op"]
            if r.kind == "num":
                step_lines.append("    hto_rt::stream::map_binop_scalar(b_%d_, s_%d_, '%s', false, b_%d_);" % (
                    l.id, r.id, bop, nid
                ))
            elif l.kind == "num":
                step_lines.append("    hto_rt::stream::map_binop_scalar(b_%d_, s_%d_, '%s', true, b_%d_);" % (
                    r.id, l.id, bop, nid
                ))
            else:
                members.append("  hto_rt::stream::OnlineBinop op_%d_{'%s'};" % (nid, bop))
                step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (
                    nid, l.id, r.id, nid
                ))
        elif op == "shift":
            step_lines.append("    hto_rt::stream::map_shift(b_%d_, %s, b_%d_);" % (
                args[0], _i64(attrs["by_ns"]), nid
            ))
        elif op == "bar":
            members.append('  hto_rt::stream::OnlineBar op_%d_{%s, "%s", "%s"};' % (
                nid, _i64(attrs["width_ns"]), attrs["how"], attrs["stamp"]
            ))
            # At the flush the bars run on to their reach, worked out from
            # the latest row pushed, and not to the stream's last row (docs/53).
            until = _reach(nodes_by_id, args[0], "end_ns") or "std::nullopt"
            step_lines.append("    op_%d_.step(b_%d_, flush_flag, %s, b_%d_);" % (nid, args[0], until, nid))
        elif op == "rolling":
            mc = attrs["min_count"]
            mc_s = "std::optional<std::size_t>{%d}" % mc if mc is not None else "std::nullopt"
            members.append('  hto_rt::stream::OnlineRolling op_%d_{%s, "%s", %s};' % (
                nid, _i64(attrs["width_ns"]), attrs["how"], mc_s
            ))
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "paired":
            mc = attrs["min_count"]
            mc_s = "std::optional<std::size_t>{%d}" % mc if mc is not None else "std::nullopt"
            members.append('  hto_rt::stream::OnlinePaired op_%d_{%s, "%s", %s};' % (
                nid, _i64(attrs["width_ns"]), attrs["how"], mc_s
            ))
            step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (
                nid, args[0], args[1], nid
            ))
        elif op == "asof":
            members.append("  hto_rt::stream::OnlineAsof op_%d_;" % nid)
            step_lines.append("    op_%d_.step(b_%d_, b_%d_, b_%d_);" % (nid, args[0], args[1], nid))
        elif op == "ewm":
            members.append('  hto_rt::stream::OnlineEwm op_%d_{%s, "%s"};' % (
                nid, _i64(attrs["halflife_ns"]), attrs["how"]
            ))
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "zscore":
            members.append("  hto_rt::stream::OnlineZscore op_%d_;" % nid)
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "minmax":
            members.append("  hto_rt::stream::OnlineMinmax op_%d_;" % nid)
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "fill":
            s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
            if x.kind == "num":
                step_lines.append("    hto_rt::stream::map_fill_scalar(b_%d_, s_%d_, b_%d_);" % (
                    s.id, x.id, nid
                ))
            else:
                members.append("  hto_rt::stream::OnlineFillStream op_%d_;" % nid)
                step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (
                    nid, s.id, x.id, nid
                ))
        elif op == "unary_math":
            step_lines.append('    hto_rt::stream::map_unary_math(b_%d_, "%s", b_%d_);' % (
                args[0], attrs["op"], nid
            ))
        elif op == "clip":
            step_lines.append("    hto_rt::stream::map_clip_scalar(b_%d_, s_%d_, s_%d_, b_%d_);" % (
                args[0], args[1], args[2], nid
            ))
        elif op == "cmp_op":
            l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
            if r.kind == "num":
                step_lines.append('    hto_rt::stream::map_cmp_scalar(b_%d_, s_%d_, "%s", false, b_%d_);' % (
                    l.id, r.id, attrs["op"], nid
                ))
            else:
                step_lines.append('    hto_rt::stream::map_cmp_scalar(b_%d_, s_%d_, "%s", true, b_%d_);' % (
                    r.id, l.id, attrs["op"], nid
                ))
        elif op == "where":
            step_lines.append("    hto_rt::stream::map_where_scalar(b_%d_, s_%d_, s_%d_, b_%d_);" % (
                args[0], args[1], args[2], nid
            ))

    lines = [
        "",
        "class StreamEngine {",
        " public:",
    ]
    ctor_params = ", ".join("double %s" % n for n, _ in num_inputs)
    if ctor_inits:
        lines.append("  explicit StreamEngine(%s) : %s {}" % (ctor_params, ", ".join(ctor_inits)))
    else:
        lines.append("  StreamEngine() = default;")
    lines.append("")

    for sname, snid in stream_inputs:
        lines.append("  void push_%s(std::int64_t ts, double value) {" % sname)
        for _, onid in stream_inputs:
            lines.append("    b_%d_.clear();" % onid)
        lines.append("    if (!end_ns_ || ts > *end_ns_) end_ns_ = ts;")
        lines.append("    b_%d_.push_back({ts, value});" % snid)
        lines.append("    step(false);")
        lines.append("  }")
        lines.append("")

    lines.append("  void flush() {")
    for _, snid in stream_inputs:
        lines.append("    b_%d_.clear();" % snid)
    lines.append("    step(true);")
    lines.append("  }")
    lines.append("")

    for fname, fnid in features:
        lines.append("  [[nodiscard]] const hto_rt::stream::Batch& %s() const noexcept { return b_%d_; }" % (
            fname, fnid
        ))
    lines.append("")
    lines.append(" private:")
    lines.append("  void step(bool flush_flag) {")
    lines.append("    (void)flush_flag;")
    lines.append("    const std::optional<std::int64_t> end_ns = flush_flag ? end_ns_ : std::nullopt;")
    lines.append("    (void)end_ns;")
    lines.extend(step_lines)
    lines.append("  }")
    lines.append("")
    lines.append("  std::optional<std::int64_t> end_ns_;  // the latest row pushed: the end of the sample so far")
    lines.extend(members)
    lines.append("};")
    return lines


def _can_emit_panel_stream_engine(ir_causal):
    if not ir_causal.features:
        return False
    nodes_by_id = ir_causal.node_map()
    for node in ir_causal.nodes:
        if node.kind not in ("num", "stream", "panel", "universe"):
            return False
        attrs = dict(node.attrs)
        if node.op in ("as_of", "latest_revision", "ever", "input_bitemporal"):
            return False
        if node.op == "rolling" and attrs["mode"] != "trailing":
            return False
        if node.op == "paired" and attrs["mode"] != "trailing":
            return False
        if node.op == "asof" and attrs["direction"] != "backward":
            return False
        if node.op in ("zscore", "minmax") and attrs["mode"] != "expanding":
            return False
        if node.op == "clip":
            _, lo, hi = nodes_by_id[node.args[0]], nodes_by_id[node.args[1]], nodes_by_id[node.args[2]]
            if lo.kind != "num" or hi.kind != "num":
                return False
        if node.op == "where":
            _, a, b = nodes_by_id[node.args[0]], nodes_by_id[node.args[1]], nodes_by_id[node.args[2]]
            if a.kind != "num" or b.kind != "num":
                return False
    return True


def _emit_panel_stream_engine(ir_causal):
    nodes_by_id = ir_causal.node_map()
    fed_inputs = [
        (_cpp_ident(name), nid, nodes_by_id[nid].kind)
        for name, nid in ir_causal.inputs
        if nodes_by_id[nid].kind in ("stream", "panel", "universe")
    ]
    num_inputs = [
        (_cpp_ident(name), nid) for name, nid in ir_causal.inputs if nodes_by_id[nid].kind == "num"
    ]
    features = [(_cpp_ident(name), nid, nodes_by_id[nid].kind) for name, nid in ir_causal.features]

    needs_end_ts = _bars_reach(ir_causal.nodes)

    members = [
        "  hto_rt::live::SymTable syms_;",
        "  bool live_ = false;",
        "  bool has_clock_ = false;",
        "  std::int64_t clock_ = 0;",
        "  bool has_max_ts_ = false;",
        "  std::int64_t max_ts_ = std::numeric_limits<std::int64_t>::min();",
        "  bool flushed_ = false;",
        "  bool pushed_ = false;",
        "  hto_rt::live::LateRows late_;",
    ]
    ctor_inits = ["live_(is_live_)"]
    ctor_body = []
    step_lines = []

    sig_type = {
        "stream": "hto_rt::live::StreamSignal",
        "panel": "hto_rt::live::PanelSignal",
        "universe": "hto_rt::live::UniverseSignal",
    }
    in_batch_type = {
        "stream": "hto_rt::live::Batch",
        "panel": "hto_rt::live::PanelBatch",
        "universe": "hto_rt::live::UniverseBatch",
    }
    out_batch_type = {
        "stream": "hto_rt::stream::Batch",
        "panel": "hto_rt::live::PanelBatch",
    }

    def emit_pair_op(nid, l, r, stream_cls, pp_cls, ps_cls, make_expr, reads, is_asof=False):
        if l.kind == "panel" and r.kind == "panel":
            members.append("  hto_rt::live::%s op_%d_{%s, syms_};" % (pp_cls, nid, make_expr))
            step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (nid, l.id, r.id, nid))
        elif l.kind == "panel" and r.kind == "stream":
            if is_asof:
                members.append("  hto_rt::live::PanelStreamAsof op_%d_{syms_};" % nid)
            else:
                members.append(
                    "  hto_rt::live::%s op_%d_{%s, %s, false, syms_};"
                    % (ps_cls, nid, make_expr, "true" if reads else "false")
                )
            step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (nid, l.id, r.id, nid))
        elif l.kind == "stream" and r.kind == "panel":
            members.append(
                "  hto_rt::live::%s op_%d_{%s, %s, true, syms_};"
                % (ps_cls, nid, make_expr, "true" if reads else "false")
            )
            step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (nid, r.id, l.id, nid))
        else:
            members.append("  hto_rt::live::%s op_%d_%s;" % (stream_cls, nid, make_expr))
            step_lines.append("    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (nid, l.id, r.id, nid))

    for node in ir_causal.nodes:
        nid = node.id
        op = node.op
        attrs = dict(node.attrs)
        args = node.args

        if node.kind == "num":
            members.append("  double s_%d_ = 0.0;" % nid)
            if op == "input_num":
                ctor_inits.append("s_%d_(%s)" % (nid, _cpp_ident(attrs["name"])))
            elif op == "const_num":
                ctor_inits.append("s_%d_(%s)" % (nid, _f64(attrs["value"])))
            elif op == "neg":
                ctor_body.append("    s_%d_ = -s_%d_;" % (nid, args[0]))
            elif op == "binop":
                ctor_body.append(
                    "    s_%d_ = hto_rt::apply_binop(s_%d_, s_%d_, '%s');"
                    % (nid, args[0], args[1], attrs["op"])
                )
            elif op == "unary_math":
                ctor_body.append(
                    '    s_%d_ = hto_rt::unary_math_scalar(s_%d_, "%s");' % (nid, args[0], attrs["op"])
                )
            elif op == "cmp_op":
                ctor_body.append(
                    '    s_%d_ = hto_rt::cmp_scalar(s_%d_, s_%d_, "%s");'
                    % (nid, args[0], args[1], attrs["op"])
                )
            elif op == "clip":
                ctor_body.append(
                    "    s_%d_ = hto_rt::clip_value(s_%d_, s_%d_, s_%d_);"
                    % (nid, args[0], args[1], args[2])
                )
            elif op == "where":
                ctor_body.append(
                    "    s_%d_ = hto_rt::is_nan(s_%d_) ? hto_rt::kNaN : (s_%d_ != 0.0 ? s_%d_ : s_%d_);"
                    % (nid, args[0], args[0], args[1], args[2])
                )
            continue

        members.append("  %s b_%d_;" % (sig_type[node.kind], nid))

        if op == "input_stream":
            members.append("  %s in_%d_;" % (in_batch_type["stream"], nid))
            members.append("  hto_rt::live::InputStream op_%d_;" % nid)
            step_lines.append("    op_%d_.step(in_%d_, wm_in, b_%d_);" % (nid, nid, nid))
            continue
        if op == "input_panel":
            members.append("  %s in_%d_;" % (in_batch_type["panel"], nid))
            members.append("  hto_rt::live::InputPanel op_%d_;" % nid)
            step_lines.append("    op_%d_.step(in_%d_, wm_in, b_%d_);" % (nid, nid, nid))
            continue
        if op == "input_universe":
            members.append("  %s in_%d_;" % (in_batch_type["universe"], nid))
            members.append("  hto_rt::live::InputUniverse op_%d_;" % nid)
            step_lines.append("    op_%d_.step(in_%d_, wm_in, b_%d_);" % (nid, nid, nid))
            continue

        if op == "present":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::map_present(b_%d_, b_%d_, wm_%d_); }"
                % (args[0], nid, args[0], nid, nid)
            )
            continue

        if op == "top":
            members.append("  hto_rt::live::LiveTop op_%d_{%dU, syms_};" % (nid, attrs["n"]))
            step_lines.append("    op_%d_.step(b_%d_, flush_flag, b_%d_);" % (nid, args[0], nid))
            continue

        if op == "across":
            how = attrs["how"]
            cls = "LiveAcrossStream" if how in ("mean", "sum", "count") else "LiveAcrossPanel"
            members.append('  hto_rt::live::%s op_%d_{"%s", syms_};' % (cls, nid, how))
            step_lines.append(
                "    op_%d_.step(b_%d_, b_%d_, flush_flag, b_%d_);" % (nid, args[0], args[1], nid)
            )
            continue

        if node.kind == "universe" and op == "shift":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::map_move_universe(b_%d_, %s, b_%d_, wm_%d_); }"
                % (args[0], nid, args[0], _i64(attrs["by_ns"]), nid, nid)
            )
            continue

        is_panel = node.kind == "panel"
        prefix = "map_panel_" if is_panel else "map_stream_"

        if op == "neg":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sneg(b_%d_, b_%d_, wm_%d_); }"
                % (args[0], nid, prefix, args[0], nid, nid)
            )
        elif op == "shift":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sshift(b_%d_, %s, b_%d_, wm_%d_); }"
                % (args[0], nid, prefix, args[0], _i64(attrs["by_ns"]), nid, nid)
            )
        elif op == "unary_math":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                '    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sunary_math(b_%d_, "%s", b_%d_, wm_%d_); }'
                % (args[0], nid, prefix, args[0], attrs["op"], nid, nid)
            )
        elif op == "clip":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sclip_scalar(b_%d_, s_%d_, s_%d_, b_%d_, wm_%d_); }"
                % (args[0], nid, prefix, args[0], args[1], args[2], nid, nid)
            )
        elif op == "where":
            members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
            step_lines.append(
                "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%swhere_scalar(b_%d_, s_%d_, s_%d_, b_%d_, wm_%d_); }"
                % (args[0], nid, prefix, args[0], args[1], args[2], nid, nid)
            )
        elif op == "bar":
            src = nodes_by_id[args[0]]
            w, how, stamp = _i64(attrs["width_ns"]), attrs["how"], attrs["stamp"]
            if is_panel:
                members.append(
                    '  hto_rt::live::PanelBar op_%d_{%s, "%s", "%s", syms_};' % (nid, w, how, stamp)
                )
                step_lines.append("    op_%d_.step(b_%d_, flush_flag, %s, b_%d_);"
                                  % (nid, args[0], _reach(nodes_by_id, args[0], "end_ns") or "std::nullopt", nid))
            else:
                # Every stream's bars run on through quiet time to its reach (docs/53).
                until = _reach(nodes_by_id, args[0], "end_ns")
                extend = "true" if until is not None else "false"
                end_arg = until or "std::nullopt"
                members.append(
                    '  hto_rt::live::LiveBar op_%d_{%s, "%s", "%s", %s};' % (nid, w, how, stamp, extend)
                )
                step_lines.append("    op_%d_.step(b_%d_, flush_flag, %s, b_%d_);" % (nid, args[0], end_arg, nid))
        elif op == "rolling":
            mc = attrs["min_count"]
            mc_s = "std::optional<std::size_t>{%d}" % mc if mc is not None else "std::nullopt"
            w, how = _i64(attrs["width_ns"]), attrs["how"]
            if is_panel:
                members.append(
                    '  hto_rt::live::PanelRolling op_%d_{hto_rt::live::MakeRolling{%s, "%s", %s}};'
                    % (nid, w, how, mc_s)
                )
            else:
                members.append(
                    '  hto_rt::live::LiveUnary<hto_rt::stream::OnlineRolling> op_%d_{%s, "%s", %s};'
                    % (nid, w, how, mc_s)
                )
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "ewm":
            h, how = _i64(attrs["halflife_ns"]), attrs["how"]
            if is_panel:
                members.append(
                    '  hto_rt::live::PanelEwm op_%d_{hto_rt::live::MakeEwm{%s, "%s"}};' % (nid, h, how)
                )
            else:
                members.append(
                    '  hto_rt::live::LiveUnary<hto_rt::stream::OnlineEwm> op_%d_{%s, "%s"};' % (nid, h, how)
                )
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "zscore":
            if is_panel:
                members.append("  hto_rt::live::PanelZscore op_%d_{hto_rt::live::MakeZscore{}};" % nid)
            else:
                members.append("  hto_rt::live::LiveUnary<hto_rt::stream::OnlineZscore> op_%d_;" % nid)
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "minmax":
            if is_panel:
                members.append("  hto_rt::live::PanelMinmax op_%d_{hto_rt::live::MakeMinmax{}};" % nid)
            else:
                members.append("  hto_rt::live::LiveUnary<hto_rt::stream::OnlineMinmax> op_%d_;" % nid)
            step_lines.append("    op_%d_.step(b_%d_, b_%d_);" % (nid, args[0], nid))
        elif op == "binop":
            l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
            bop = attrs["op"]
            if r.kind == "num":
                members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
                step_lines.append(
                    "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sbinop_scalar(b_%d_, s_%d_, '%s', false, b_%d_, wm_%d_); }"
                    % (l.id, nid, prefix, l.id, r.id, bop, nid, nid)
                )
            elif l.kind == "num":
                members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
                step_lines.append(
                    "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sbinop_scalar(b_%d_, s_%d_, '%s', true, b_%d_, wm_%d_); }"
                    % (r.id, nid, prefix, r.id, l.id, bop, nid, nid)
                )
            else:
                make = (
                    "hto_rt::live::MakeBinop{'%s'}" % bop
                    if "panel" in (l.kind, r.kind)
                    else "{'%s'}" % bop
                )
                emit_pair_op(nid, l, r, "LiveBinop", "PanelBinopPair", "PanelStreamBinop", make, reads=False)
        elif op == "cmp_op":
            l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
            cop = attrs["op"]
            if r.kind == "num":
                members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
                step_lines.append(
                    '    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%scmp_scalar(b_%d_, s_%d_, "%s", false, b_%d_, wm_%d_); }'
                    % (l.id, nid, prefix, l.id, r.id, cop, nid, nid)
                )
            elif l.kind == "num":
                members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
                step_lines.append(
                    '    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%scmp_scalar(b_%d_, s_%d_, "%s", true, b_%d_, wm_%d_); }'
                    % (r.id, nid, prefix, r.id, l.id, cop, nid, nid)
                )
            else:
                make = (
                    'hto_rt::live::MakeCmp{"%s"}' % cop
                    if "panel" in (l.kind, r.kind)
                    else '{"%s"}' % cop
                )
                emit_pair_op(nid, l, r, "LiveCmp", "PanelCmpPair", "PanelStreamCmp", make, reads=False)
        elif op == "fill":
            s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
            if x.kind == "num":
                members.append("  std::optional<std::int64_t> wm_%d_;" % nid)
                step_lines.append(
                    "    if (b_%d_.empty()) { b_%d_.clear(); } else { hto_rt::live::%sfill_scalar(b_%d_, s_%d_, b_%d_, wm_%d_); }"
                    % (s.id, nid, prefix, s.id, x.id, nid, nid)
                )
            else:
                make = "hto_rt::live::MakeFillStream{}" if "panel" in (s.kind, x.kind) else ""
                emit_pair_op(nid, s, x, "LiveFillStream", "PanelFillPair", "PanelStreamFill", make, reads=True)
        elif op == "asof":
            a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
            make = "hto_rt::live::MakeAsof{}" if "panel" in (a.kind, b.kind) else ""
            emit_pair_op(
                nid, a, b, "LiveAsof", "PanelAsofPair", "PanelStreamAsofGen", make, reads=True, is_asof=True
            )
        elif op == "paired":
            a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
            w, how, mc = _i64(attrs["width_ns"]), attrs["how"], attrs["min_count"]
            mc_s = "std::optional<std::size_t>{%d}" % mc if mc is not None else "std::nullopt"
            make = (
                'hto_rt::live::MakePaired{%s, "%s", %s}' % (w, how, mc_s)
                if "panel" in (a.kind, b.kind)
                else '{%s, "%s", %s}' % (w, how, mc_s)
            )
            emit_pair_op(nid, a, b, "LivePaired", "PanelPairedPair", "PanelStreamPaired", make, reads=False)
        else:
            raise emit.Unchecked("unsupported IR op `%s` in C++20 live engine" % op)

    for fname, _, fkind in features:
        members.append("  %s out_%s_;" % (out_batch_type[fkind], fname))

    lines = [
        "",
        "class StreamEngine {",
        " public:",
    ]
    if num_inputs:
        ctor_params = ", ".join(["double %s" % n for n, _ in num_inputs] + ["bool is_live_ = false"])
    else:
        ctor_params = "bool is_live_ = false"
    if ctor_body:
        lines.append("  explicit StreamEngine(%s) : %s {" % (ctor_params, ", ".join(ctor_inits)))
        lines.extend(ctor_body)
        lines.append("  }")
    else:
        lines.append("  explicit StreamEngine(%s) : %s {}" % (ctor_params, ", ".join(ctor_inits)))
    lines.append("")
    lines.append("  void set_live(bool v) noexcept { live_ = v; }")
    lines.append("  [[nodiscard]] bool live() const noexcept { return live_; }")
    lines.append(
        "  [[nodiscard]] hto_rt::live::SymId intern(std::string_view sym) { return syms_.intern(sym); }"
    )
    lines.append(
        "  [[nodiscard]] const std::string& symbol_name(hto_rt::live::SymId id) const noexcept { return syms_.name(id); }"
    )
    lines.append(
        "  [[nodiscard]] const hto_rt::live::SymTable& symbols() const noexcept { return syms_; }"
    )
    lines.append(
        "  [[nodiscard]] std::optional<std::int64_t> max_ts() const noexcept { return has_max_ts_ ? std::optional<std::int64_t>{max_ts_} : std::nullopt; }"
    )
    lines.append("")

    # Each push either goes straight in or, in live mode with a lateness,
    # waits in `late_` until the latest row is the lateness past it; then
    # `release` feeds it in through the private `feed_<input>`.
    sigs = {
        "stream": ("std::int64_t ts, double value", "ts, value", "0, value"),
        "panel": ("hto_rt::live::SymId sym, std::int64_t ts, double value", "sym, ts, value", "sym, value"),
        "universe": ("hto_rt::live::SymId sym, std::int64_t ts", "sym, ts", "sym, 0.0"),
    }
    lines.append("  void set_lateness(std::int64_t ns) {")
    lines.append('    if (pushed_) throw std::runtime_error("set the lateness before the first push");')
    lines.append("    late_.set_lateness(ns);")
    lines.append("  }")
    lines.append("  [[nodiscard]] std::int64_t lateness() const noexcept { return late_.lateness(); }")
    lines.append("")
    for k, (name, nid, kind) in enumerate(fed_inputs):
        sig, args, held = sigs[kind]
        lines.append("  void push_%s(%s) {" % (name, sig))
        lines.append('    if (flushed_) throw std::runtime_error("cannot push into a flushed StreamEngine");')
        lines.append("    clear_outputs();")
        lines.append("    pushed_ = true;")
        lines.append("    if (live_ && late_.lateness() > 0) {")
        lines.append("      late_.hold(ts, %d, %s, has_clock_ ? std::optional<std::int64_t>{clock_} : std::nullopt);" % (k, held))
        lines.append("      release(late_.frontier());")
        lines.append("      return;")
        lines.append("    }")
        lines.append("    feed_%s(%s);" % (name, args))
        lines.append("  }")
        if kind == "panel":
            lines.append("  void push_%s(std::string_view sym, std::int64_t ts, double value) {" % name)
            lines.append("    push_%s(syms_.intern(sym), ts, value);" % name)
            lines.append("  }")
        elif kind == "universe":
            lines.append("  void push_%s(std::string_view sym, std::int64_t ts) {" % name)
            lines.append("    push_%s(syms_.intern(sym), ts);" % name)
            lines.append("  }")
        lines.append("")

    lines.append("  void advance(std::int64_t wm) {")
    lines.append('    if (flushed_) throw std::runtime_error("cannot advance a flushed StreamEngine");')
    lines.append("    clear_outputs();")
    lines.append("    release(wm);")
    lines.append("    step_dag(wm, false);")
    lines.append("  }")
    lines.append("")
    lines.append("  void flush() {")
    lines.append("    clear_outputs();")
    lines.append("    if (flushed_) return;")
    lines.append("    release(std::numeric_limits<std::int64_t>::max());")
    lines.append("    flushed_ = true;")
    lines.append("    step_dag(std::nullopt, true);")
    lines.append("  }")
    lines.append("")

    for fname, _, fkind in features:
        lines.append(
            "  [[nodiscard]] const %s& %s() const noexcept { return out_%s_; }"
            % (out_batch_type[fkind], fname, fname)
        )
    lines.append("")
    lines.append(" private:")
    for name, nid, kind in fed_inputs:
        sig = sigs[kind][0]
        lines.append("  void feed_%s(%s) {" % (name, sig))
        lines.append("    tick(ts);")
        if kind != "universe":
            lines.append("    if (!has_max_ts_ || ts > max_ts_) { has_max_ts_ = true; max_ts_ = ts; }")
        row = {"stream": "{ts, value}", "panel": "{sym, ts, value}", "universe": "{sym, ts}"}[kind]
        lines.append("    in_%d_.push_back(%s);" % (nid, row))
        lines.append("    step_dag(std::nullopt, false);")
        lines.append("    in_%d_.clear();" % nid)
        lines.append("  }")
    lines.append("")
    lines.append("  void release(std::int64_t upto) {")
    lines.append("    while (late_.ready(upto)) {")
    lines.append("      const hto_rt::live::HeldRow r = late_.pop();")
    lines.append("      switch (r.input) {")
    for k, (name, nid, kind) in enumerate(fed_inputs):
        call = {"stream": "r.ts, r.value", "panel": "r.sym, r.ts, r.value", "universe": "r.sym, r.ts"}[kind]
        lines.append("        case %d: feed_%s(%s); break;" % (k, name, call))
    lines.append("        default: break;")
    lines.append("      }")
    lines.append("    }")
    lines.append("  }")
    lines.append("")
    lines.append("  void clear_outputs() noexcept {")
    for fname, _, _ in features:
        lines.append("    out_%s_.clear();" % fname)
    lines.append("  }")
    lines.append("")
    lines.append("  void tick(std::int64_t ts) {")
    lines.append("    if (!live_) return;")
    lines.append("    if (has_clock_) {")
    lines.append("      if (ts < clock_) {")
    lines.append(
        '        throw std::invalid_argument("live mode needs rows in time order: got " + std::to_string(ts) + " after " + std::to_string(clock_));'
    )
    lines.append("      }")
    lines.append("      if (ts > clock_) {")
    lines.append("        step_dag(clock_, false);")
    lines.append("      }")
    lines.append("    }")
    lines.append("    clock_ = ts;")
    lines.append("    has_clock_ = true;")
    lines.append("  }")
    lines.append("")
    lines.append("  void step_dag(std::optional<std::int64_t> wm_in, bool flush_flag) {")
    lines.append("    (void)wm_in;")
    lines.append("    (void)flush_flag;")
    if needs_end_ts:
        lines.append(
            "    const std::optional<std::int64_t> end_ns = (flush_flag && has_max_ts_) ? std::optional<std::int64_t>{max_ts_} : std::nullopt;"
        )
    lines.extend(step_lines)
    for fname, fnid, _ in features:
        lines.append("    if (!b_%d_.rows.empty()) {" % fnid)
        lines.append(
            "      out_%s_.insert(out_%s_.end(), b_%d_.rows.begin(), b_%d_.rows.end());"
            % (fname, fname, fnid, fnid)
        )
        lines.append("    }")
    lines.append("  }")
    lines.append("")
    lines.extend(members)
    lines.append("};")
    return lines


def program(source, checked):
    ir_full = ir.optimize(ir.lower(source, checked), keep_labels=True)
    nodes_by_id = ir_full.node_map()

    lines = [
        "#pragma once",
        "// Generated by hitherto %s (cpp20 backend) from %s. Do not edit this file." % (VERSION, source),
        "// SSA IR optimizer: folded=%d, cse=%d, dce=%d (nodes: %d -> %d)"
        % (
            ir_full.stats.get("folded", 0),
            ir_full.stats.get("cse", 0),
            ir_full.stats.get("dce", 0),
            ir_full.stats.get("before", len(ir_full.nodes)),
            len(ir_full.nodes),
        ),
        '#include "hto_rt.hpp"',
        "",
        "namespace hitherto_gen {",
        "",
        "struct Output {",
    ]
    for name, nid in ir_full.features:
        lines.append("  %s %s;" % (_cpp_owned_type(nodes_by_id[nid].kind), _cpp_ident(name)))
    for name, nid in ir_full.labels:
        lines.append("  %s %s;" % (_cpp_owned_type(nodes_by_id[nid].kind), _cpp_ident(name)))
    lines.append("};")
    lines.append("")

    params = ", ".join(
        "%s %s" % (_cpp_param_type(nodes_by_id[nid].kind), _cpp_ident(name))
        for name, nid in ir_full.inputs
    )
    lines.append("inline Output run(%s) {" % params)
    for name, nid in ir_full.inputs:
        node = nodes_by_id[nid]
        if node.kind in ("stream", "panel", "universe", "bitemporal"):
            lines.append('  hto_rt::check_%s("%s", %s, %d);' % (node.kind, name, _cpp_ident(name), node.grid or 0))
    stream_inputs = ["&" + _cpp_ident(name) for name, nid in ir_full.inputs if nodes_by_id[nid].kind == "stream"]
    panel_inputs = ["&" + _cpp_ident(name) for name, nid in ir_full.inputs if nodes_by_id[nid].kind == "panel"]
    needs_end_ts = _bars_reach(ir_full.nodes)
    if needs_end_ts:
        lines.append(
            "  const auto end_ts = hto_rt::end_of_sample({%s}, {%s});"
            % (", ".join(stream_inputs), ", ".join(panel_inputs))
        )
    for node in ir_full.nodes:
        lines.append(_emit_batch_node(node, nodes_by_id))
    lines.append("  return Output{")
    out_items = list(ir_full.features) + list(ir_full.labels)
    for idx, (name, nid) in enumerate(out_items):
        comma = "," if idx + 1 < len(out_items) else ""
        lines.append("      .%s = %s%s" % (_cpp_ident(name), _var(nid), comma))
    lines.append("  };")
    lines.append("}")

    ir_causal = ir.optimize(ir.lower(source, checked), keep_labels=False)
    if _can_emit_stream_engine(ir_causal):
        lines.extend(_emit_stream_engine(ir_causal))
    elif _can_emit_panel_stream_engine(ir_causal):
        lines.extend(_emit_panel_stream_engine(ir_causal))

    lines.append("")
    lines.append("}  // namespace hitherto_gen")
    return "\n".join(lines) + "\n"


def compile_text(src, source, base_dir=None, source_path=None):
    return program(
        source,
        checker.checked_program(
            parser.Parser(src).program(), base_dir=base_dir, source_path=source_path
        ),
    )


def run(path):
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        return (
            compile_text(
                src, os.path.basename(path), base_dir=os.path.dirname(os.path.abspath(path)), source_path=path
            ),
            "",
            0,
        )
    except (lexer.LexError, parser.SyntaxProblem, checker.CheckProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1
