"""Compiled Rust code generator for Hitherto (`--backend rust`).

Lowers a type-checked Hitherto program through the optimizing SSA DAG IR
(`hitherto/ir.py`: constant/algebraic folding, global CSE, DCE) and emits
standalone zero-crate Rust code targeting `runtime/hto_rt.rs`, covering
streams, panels, universes (`present`, `top`, `ever`, `across`), and
`Bitemporal` point-in-time resolution (`as_of`, `latest_revision`).
"""

import os

from . import checker, emit, ir, lexer, parser
from .version import VERSION


def _rs_ident(name):
    rust_kw = {
        "as", "break", "const", "continue", "crate", "else", "enum", "extern",
        "false", "fn", "for", "if", "impl", "in", "let", "loop", "match", "mod",
        "move", "mut", "pub", "ref", "return", "self", "Self", "static", "struct",
        "super", "trait", "true", "type", "unsafe", "use", "where", "while",
        "async", "await", "dyn",
        # Reserved for the future, and refused as names all the same.
        "abstract", "become", "box", "do", "final", "macro", "override", "priv",
        "typeof", "unsized", "virtual", "yield", "try", "gen",
        # Names of the prelude that `let` would read as a pattern, and the
        # names the generated code itself uses.
        "Some", "None", "Ok", "Err", "end_ts", "end_ns",
    }
    if name in rust_kw or name.endswith("_") or (name.startswith("v_") and name[2:].isdigit()):
        return "r_" + name
    return name


def _rs_type(kind):
    return {
        "num": "f64",
        "stream": "&hto_rt::Stream",
        "panel": "&hto_rt::Panel",
        "universe": "&hto_rt::Universe",
        "bitemporal": "&hto_rt::Bitemporal",
    }[kind]


def _owned_type(kind):
    return {
        "num": "f64",
        "stream": "hto_rt::Stream",
        "panel": "hto_rt::Panel",
        "universe": "hto_rt::Universe",
        "bitemporal": "hto_rt::Bitemporal",
    }[kind]


def _var(nid):
    return "v_%d" % nid



def _reach(nodes_by_id, nid, end):
    """The reach of a node as Rust, from `end`, an Option<i64> for the end
    of the sample; None if it has no rows to reach (docs/53)."""
    bound = ir.reach_of(nodes_by_id, nid)
    if not bound:
        return None
    return ir.render_reach(
        bound, end,
        lambda t, by: "hto_rt::reach_moved(%s, %d_i64)" % (t, by),
        lambda t, w, at_start: "hto_rt::reach_barred(%s, %d_i64, %s)" % (t, w, "true" if at_start else "false"),
        lambda ts: "hto_rt::reach_latest(&[%s])" % ", ".join(ts),
        lambda i: "hto_rt::last_event(&%s)" % _var(i),
    )


def _bars_reach(nodes):
    """Whether any bar needs the end of the sample."""
    by_id = {m.id: m for m in nodes}
    return any(n.op == "bar" and emit.from_sample(ir.reach_of(by_id, n.args[0])) for n in nodes)

def _emit_ternary_any(dst, fn, nodes):
    """`where` or `clip` with a mix of numbers, streams and panels the fast
    paths do not cover, through hto_rt::where_any / clip_any."""
    if any(n.kind == "panel" for n in nodes):
        tag = {"num": "PArg::Num(%s)", "stream": "PArg::Ser(&%s)", "panel": "PArg::Pan(&%s)"}
        args = ", ".join("hto_rt::" + tag[n.kind] % _var(n.id) for n in nodes)
        return "    let %s = hto_rt::ternary_panel([%s], hto_rt::%s);" % (dst, args, fn)
    tag = {"num": "Arg::Num(%s)", "stream": "Arg::Ser(&%s)"}
    args = ", ".join("hto_rt::" + tag[n.kind] % _var(n.id) for n in nodes)
    return "    let %s = hto_rt::%s([%s]);" % (dst, fn, args)


def _emit_pair(dst, l, r, body_expr, reads=False):
    lv, rv = _var(l.id), _var(r.id)
    if l.kind == "panel" and r.kind == "panel":
        return "    let %s = hto_rt::pair_pp(&%s, &%s, |a, b| %s);" % (dst, lv, rv, body_expr)
    if l.kind == "panel" and r.kind == "stream":
        fn = "beside" if reads else "pair_ps"
        return "    let %s = hto_rt::%s(&%s, &%s, |a, b| %s);" % (dst, fn, lv, rv, body_expr)
    if l.kind == "stream" and r.kind == "panel":
        return "    let %s = hto_rt::pair_sp(&%s, &%s, |a, b| %s);" % (dst, lv, rv, body_expr)
    return "    let %s = %s;" % (dst, body_expr.replace("(a, b", "(&%s, &%s" % (lv, rv)))


def _emit_node(node, nodes_by_id):
    op = node.op
    attrs = dict(node.attrs)
    args = node.args
    dst = _var(node.id)

    if op.startswith("input_"):
        pname = _rs_ident(attrs["name"])
        if node.kind == "num":
            return "    let %s: f64 = %s;" % (dst, pname)
        return "    let %s = %s.clone();" % (dst, pname)

    if op == "const_num":
        return "    let %s: f64 = %r_f64;" % (dst, float(attrs["value"]))

    if op == "neg":
        a = nodes_by_id[args[0]]
        if a.kind == "num":
            return "    let %s: f64 = -%s;" % (dst, _var(a.id))
        if a.kind == "panel":
            return "    let %s = hto_rt::each(&%s, |s| hto_rt::neg(s));" % (dst, _var(a.id))
        return "    let %s = hto_rt::neg(&%s);" % (dst, _var(a.id))

    if op == "binop":
        bop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return "    let %s: f64 = %s %s %s;" % (dst, _var(l.id), bop, _var(r.id))
        if r.kind == "num":
            if l.kind == "panel":
                return "    let %s = hto_rt::each(&%s, |s| hto_rt::binop_scalar(s, %s, '%s', false));" % (
                    dst, _var(l.id), _var(r.id), bop
                )
            return "    let %s = hto_rt::binop_scalar(&%s, %s, '%s', false);" % (
                dst, _var(l.id), _var(r.id), bop
            )
        if l.kind == "num":
            if r.kind == "panel":
                return "    let %s = hto_rt::each(&%s, |s| hto_rt::binop_scalar(s, %s, '%s', true));" % (
                    dst, _var(r.id), _var(l.id), bop
                )
            return "    let %s = hto_rt::binop_scalar(&%s, %s, '%s', true);" % (
                dst, _var(r.id), _var(l.id), bop
            )
        return _emit_pair(dst, l, r, "hto_rt::binop(a, b, '%s')" % bop, reads=False)

    if op == "shift":
        a = nodes_by_id[args[0]]
        by = attrs["by_ns"]
        if a.kind == "universe":
            return "    let %s = hto_rt::move_universe(&%s, %d_i64);" % (dst, _var(a.id), by)
        if a.kind == "panel":
            return "    let %s = hto_rt::each(&%s, |s| hto_rt::shift(s, %d_i64));" % (dst, _var(a.id), by)
        return "    let %s = hto_rt::shift(&%s, %d_i64);" % (dst, _var(a.id), by)

    if op == "bar":
        a = nodes_by_id[args[0]]
        w, how, stamp = attrs["width_ns"], attrs["how"], attrs["stamp"]
        until = _reach(nodes_by_id, a.id, "end_ts")
        if a.kind == "panel":
            return '    let %s = hto_rt::bar_panel(&%s, %d_i64, "%s", "%s", %s);' % (
                dst, _var(a.id), w, how, stamp, until or "None"
            )
        if until is not None:
            return '    let %s = hto_rt::bar_until(&%s, %d_i64, "%s", "%s", %s);' % (
                dst, _var(a.id), w, how, stamp, until
            )
        return '    let %s = hto_rt::bar(&%s, %d_i64, "%s", "%s");' % (dst, _var(a.id), w, how, stamp)

    if op == "rolling":
        a = nodes_by_id[args[0]]
        w, mode, how, mc = attrs["width_ns"], attrs["mode"], attrs["how"], attrs["min_count"]
        mc_s = "Some(%d_usize)" % mc if mc is not None else "None"
        if a.kind == "panel":
            return '    let %s = hto_rt::each(&%s, |s| hto_rt::rolling(s, %d_i64, "%s", "%s", %s));' % (
                dst, _var(a.id), w, mode, how, mc_s
            )
        return '    let %s = hto_rt::rolling(&%s, %d_i64, "%s", "%s", %s);' % (
            dst, _var(a.id), w, mode, how, mc_s
        )

    if op == "paired":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        w, mode, how, mc = attrs["width_ns"], attrs["mode"], attrs["how"], attrs["min_count"]
        mc_s = "Some(%d_usize)" % mc if mc is not None else "None"
        return _emit_pair(
            dst,
            a,
            b,
            'hto_rt::paired(a, b, %d_i64, "%s", "%s", %s)' % (w, mode, how, mc_s),
            reads=False,
        )

    if op == "asof":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        direction = attrs["direction"]
        return _emit_pair(dst, a, b, 'hto_rt::asof(a, b, "%s")' % direction, reads=True)

    if op == "as_of":
        c, bt = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if c.kind == "panel":
            return "    let %s = hto_rt::each(&%s, |s| hto_rt::as_of(s, &%s));" % (
                dst, _var(c.id), _var(bt.id)
            )
        return "    let %s = hto_rt::as_of(&%s, &%s);" % (dst, _var(c.id), _var(bt.id))

    if op == "latest_revision":
        return "    let %s = hto_rt::latest_revision(&%s);" % (dst, _var(args[0]))

    if op in ("zscore", "minmax"):
        a = nodes_by_id[args[0]]
        mode = attrs["mode"]
        if a.kind == "panel":
            return '    let %s = hto_rt::each(&%s, |s| hto_rt::%s(s, "%s"));' % (dst, _var(a.id), op, mode)
        return '    let %s = hto_rt::%s(&%s, "%s");' % (dst, op, _var(a.id), mode)

    if op == "ewm":
        a = nodes_by_id[args[0]]
        h, how = attrs["halflife_ns"], attrs["how"]
        if a.kind == "panel":
            return '    let %s = hto_rt::each(&%s, |s| hto_rt::ewm(s, %d_i64, "%s"));' % (dst, _var(a.id), h, how)
        return '    let %s = hto_rt::ewm(&%s, %d_i64, "%s");' % (dst, _var(a.id), h, how)

    if op == "unary_math":
        a = nodes_by_id[args[0]]
        mop = attrs["op"]
        if a.kind == "num":
            return '    let %s: f64 = hto_rt::unary_math_scalar(%s, "%s");' % (dst, _var(a.id), mop)
        if a.kind == "panel":
            return '    let %s = hto_rt::each(&%s, |s| hto_rt::unary_math(s, "%s"));' % (dst, _var(a.id), mop)
        return '    let %s = hto_rt::unary_math(&%s, "%s");' % (dst, _var(a.id), mop)

    if op == "cmp_op":
        cop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return '    let %s: f64 = hto_rt::cmp_scalar(%s, %s, "%s");' % (dst, _var(l.id), _var(r.id), cop)
        if r.kind == "num":
            if l.kind == "panel":
                return '    let %s = hto_rt::each(&%s, |s| hto_rt::cmp_stream_scalar(s, %s, "%s", false));' % (
                    dst, _var(l.id), _var(r.id), cop
                )
            return '    let %s = hto_rt::cmp_stream_scalar(&%s, %s, "%s", false);' % (
                dst, _var(l.id), _var(r.id), cop
            )
        if l.kind == "num":
            if r.kind == "panel":
                return '    let %s = hto_rt::each(&%s, |s| hto_rt::cmp_stream_scalar(s, %s, "%s", true));' % (
                    dst, _var(r.id), _var(l.id), cop
                )
            return '    let %s = hto_rt::cmp_stream_scalar(&%s, %s, "%s", true);' % (
                dst, _var(r.id), _var(l.id), cop
            )
        return _emit_pair(dst, l, r, 'hto_rt::cmp_op(a, b, "%s")' % cop, reads=False)

    if op == "clip":
        x, lo, hi = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if x.kind == "num" and lo.kind == "num" and hi.kind == "num":
            return "    let %s: f64 = hto_rt::clip_value(%s, %s, %s);" % (dst, _var(x.id), _var(lo.id), _var(hi.id))
        if x.kind == "panel" and lo.kind == "num" and hi.kind == "num":
            return "    let %s = hto_rt::each(&%s, |s| hto_rt::clip_scalar(s, %s, %s));" % (
                dst, _var(x.id), _var(lo.id), _var(hi.id)
            )
        if x.kind == "stream" and lo.kind == "num" and hi.kind == "num":
            return "    let %s = hto_rt::clip_scalar(&%s, %s, %s);" % (
                dst, _var(x.id), _var(lo.id), _var(hi.id)
            )
        return _emit_ternary_any(dst, "clip_any", (x, lo, hi))

    if op == "where":
        c, a, b = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if c.kind == "num" and a.kind == "num" and b.kind == "num":
            return "    let %s: f64 = if %s.is_nan() { f64::NAN } else if %s != 0.0 { %s } else { %s };" % (
                dst, _var(c.id), _var(c.id), _var(a.id), _var(b.id)
            )
        if c.kind == "stream" and a.kind == "num" and b.kind == "num":
            return "    let %s = hto_rt::where_scalar(&%s, %s, %s);" % (
                dst, _var(c.id), _var(a.id), _var(b.id)
            )
        if c.kind == "stream" and a.kind == "stream" and b.kind == "stream":
            return "    let %s = hto_rt::where_stream(&%s, &%s, &%s);" % (
                dst, _var(c.id), _var(a.id), _var(b.id)
            )
        if c.kind == "panel" and a.kind == "num" and b.kind == "num":
            return "    let %s = hto_rt::each(&%s, |s| hto_rt::where_scalar(s, %s, %s));" % (
                dst, _var(c.id), _var(a.id), _var(b.id)
            )
        return _emit_ternary_any(dst, "where_any", (c, a, b))

    if op == "fill":
        s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if x.kind == "num":
            if s.kind == "panel":
                return "    let %s = hto_rt::each(&%s, |s| hto_rt::fill_scalar(s, %s));" % (
                    dst, _var(s.id), _var(x.id)
                )
            return "    let %s = hto_rt::fill_scalar(&%s, %s);" % (dst, _var(s.id), _var(x.id))
        return _emit_pair(dst, s, x, "hto_rt::fill_stream(a, b)", reads=True)

    if op == "present":
        return "    let %s = hto_rt::present(&%s);" % (dst, _var(args[0]))

    if op == "ever":
        return "    let %s = hto_rt::ever(&%s);" % (dst, _var(args[0]))

    if op == "top":
        return "    let %s = hto_rt::top(&%s, %d_usize);" % (dst, _var(args[0]), attrs["n"])

    if op == "across":
        how = attrs["how"]
        fn = "across_stream" if how in ("mean", "sum", "count") else "across_panel"
        return '    let %s = hto_rt::%s(&%s, &%s, "%s");' % (
            dst, fn, _var(args[0]), _var(args[1]), how
        )

    raise emit.Unchecked("unsupported IR op `%s` in Rust backend" % op)


# Methods of the generated `StreamEngine`; a feature getter with one of
# these names is renamed.
_ENGINE_METHODS = frozenset({
    "new", "set_live", "live", "intern", "symbol_name", "symbols", "max_ts",
    "advance", "flush", "tick", "step_dag", "clear_outputs",
    "set_lateness", "lateness", "release",
})


def _rs_getter(name):
    rs = _rs_ident(name)
    if rs in _ENGINE_METHODS or rs.startswith(("push_", "feed_")):
        return "r_" + rs
    return rs


def can_emit_stream_engine(ir_causal):
    """Whether the causal program has a live `StreamEngine`: the operators
    `hto_rt::live` runs one row at a time, as in the C++20 live engine."""
    if not ir_causal.features:
        return False
    nodes_by_id = ir_causal.node_map()
    for node in ir_causal.nodes:
        if node.kind not in ("num", "stream", "panel", "universe"):
            return False
        attrs = dict(node.attrs)
        if node.op in ("as_of", "latest_revision", "ever", "input_bitemporal"):
            return False
        if node.op in ("rolling", "paired") and attrs["mode"] != "trailing":
            return False
        if node.op == "asof" and attrs["direction"] != "backward":
            return False
        if node.op in ("zscore", "minmax") and attrs["mode"] != "expanding":
            return False
        if node.op in ("clip", "where"):
            if any(nodes_by_id[a].kind != "num" for a in node.args[1:]):
                return False
    return True


def _mc(mc):
    return "Some(%d_usize)" % mc if mc is not None else "None"


def _emit_stream_engine(ir_causal):
    nodes_by_id = ir_causal.node_map()
    fed_inputs = [
        (_rs_ident(name), nid, nodes_by_id[nid].kind)
        for name, nid in ir_causal.inputs
        if nodes_by_id[nid].kind in ("stream", "panel", "universe")
    ]
    num_inputs = [_rs_ident(name) for name, nid in ir_causal.inputs if nodes_by_id[nid].kind == "num"]
    features = [(_rs_getter(name), nid, nodes_by_id[nid].kind) for name, nid in ir_causal.features]
    needs_end_ts = _bars_reach(ir_causal.nodes)

    L = "hto_rt::live::"
    sig_type = {"stream": L + "StreamSignal", "panel": L + "PanelSignal", "universe": L + "UniverseSignal"}
    in_type = {"stream": L + "Batch", "panel": L + "PanelBatch", "universe": L + "UniverseBatch"}
    out_type = {"stream": L + "Batch", "panel": L + "PanelBatch"}

    fields = []  # (name, type, init)
    ctor = []    # lines computing numbers before the struct is built
    steps = []

    def field(name, ty, init):
        fields.append((name, ty, init))

    def wm_field(nid):
        field("wm_%d" % nid, "Option<i64>", "None")

    def map_step(src, nid, call):
        # A map runs only when its input carries rows or a watermark.
        steps.append(
            "        if self.b_%d.is_empty() { self.b_%d.clear(); } else { %s; }" % (src, nid, call)
        )

    def pair_op(nid, l, r, stream_cls, proto, reads, is_asof=False):
        if l.kind == "panel" and r.kind == "panel":
            field("op_%d" % nid, L + "PanelPair<%s%s>" % (L, stream_cls), L + "PanelPair::new(%s)" % proto)
            steps.append(
                "        self.op_%d.step(&self.b_%d, &self.b_%d, flush_flag, &self.syms, &mut self.b_%d);"
                % (nid, l.id, r.id, nid)
            )
        elif "panel" in (l.kind, r.kind):
            panel, stream = (l, r) if l.kind == "panel" else (r, l)
            if is_asof and l.kind == "panel":
                field("op_%d" % nid, L + "PanelStreamAsof", L + "PanelStreamAsof::new()")
            else:
                field(
                    "op_%d" % nid,
                    L + "PanelStreamPair<%s%s>" % (L, stream_cls),
                    L + "PanelStreamPair::new(%s, %s, %s)"
                    % (proto, "true" if reads and l.kind == "panel" else "false", "true" if l.kind == "stream" else "false"),
                )
            steps.append(
                "        self.op_%d.step(&self.b_%d, &self.b_%d, flush_flag, &self.syms, &mut self.b_%d);"
                % (nid, panel.id, stream.id, nid)
            )
        else:
            field("op_%d" % nid, L + stream_cls, proto)
            steps.append(
                "        self.op_%d.step(&self.b_%d, &self.b_%d, flush_flag, &mut self.b_%d);"
                % (nid, l.id, r.id, nid)
            )

    for node in ir_causal.nodes:
        nid, op, args = node.id, node.op, node.args
        attrs = dict(node.attrs)

        if node.kind == "num":
            ctor.append(_emit_node(node, nodes_by_id).replace("    let ", "        let ", 1))
            field("s_%d" % nid, "f64", _var(nid))
            continue

        field("b_%d" % nid, sig_type[node.kind], sig_type[node.kind] + "::new()")

        if op in ("input_stream", "input_panel", "input_universe"):
            cls = {"input_stream": "InputStream", "input_panel": "InputPanel", "input_universe": "InputUniverse"}[op]
            field("in_%d" % nid, in_type[node.kind], "Vec::new()")
            field("op_%d" % nid, L + cls, L + cls + "::new()")
            steps.append("        self.op_%d.step(&self.in_%d, wm_in, &mut self.b_%d);" % (nid, nid, nid))
            continue

        if op == "present":
            wm_field(nid)
            map_step(args[0], nid, "%smap_present(&self.b_%d, &mut self.b_%d, &mut self.wm_%d)" % (L, args[0], nid, nid))
            continue

        if op == "top":
            field("op_%d" % nid, L + "LiveTop", L + "LiveTop::new(%d_usize)" % attrs["n"])
            steps.append(
                "        self.op_%d.step(&self.b_%d, flush_flag, &self.syms, &mut self.b_%d);" % (nid, args[0], nid)
            )
            continue

        if op == "across":
            how = attrs["how"]
            cls = "LiveAcrossStream" if how in ("mean", "sum", "count") else "LiveAcrossPanel"
            field("op_%d" % nid, L + cls, '%s%s::new("%s")' % (L, cls, how))
            steps.append(
                "        self.op_%d.step(&self.b_%d, &self.b_%d, flush_flag, &self.syms, &mut self.b_%d);"
                % (nid, args[0], args[1], nid)
            )
            continue

        if node.kind == "universe" and op == "shift":
            wm_field(nid)
            map_step(args[0], nid, "%smap_move_universe(&self.b_%d, %d_i64, &mut self.b_%d, &mut self.wm_%d)"
                     % (L, args[0], attrs["by_ns"], nid, nid))
            continue

        prefix = L + ("map_panel_" if node.kind == "panel" else "map_stream_")

        if op == "neg":
            wm_field(nid)
            map_step(args[0], nid, "%sneg(&self.b_%d, &mut self.b_%d, &mut self.wm_%d)" % (prefix, args[0], nid, nid))
        elif op == "shift":
            wm_field(nid)
            map_step(args[0], nid, "%sshift(&self.b_%d, %d_i64, &mut self.b_%d, &mut self.wm_%d)"
                     % (prefix, args[0], attrs["by_ns"], nid, nid))
        elif op == "unary_math":
            wm_field(nid)
            map_step(args[0], nid, '%sunary_math(&self.b_%d, "%s", &mut self.b_%d, &mut self.wm_%d)'
                     % (prefix, args[0], attrs["op"], nid, nid))
        elif op == "clip":
            wm_field(nid)
            map_step(args[0], nid, "%sclip_scalar(&self.b_%d, self.s_%d, self.s_%d, &mut self.b_%d, &mut self.wm_%d)"
                     % (prefix, args[0], args[1], args[2], nid, nid))
        elif op == "where":
            wm_field(nid)
            map_step(args[0], nid, "%swhere_scalar(&self.b_%d, self.s_%d, self.s_%d, &mut self.b_%d, &mut self.wm_%d)"
                     % (prefix, args[0], args[1], args[2], nid, nid))
        elif op == "bar":
            src = nodes_by_id[args[0]]
            w, how, stamp = attrs["width_ns"], attrs["how"], attrs["stamp"]
            if node.kind == "panel":
                field("op_%d" % nid, L + "PanelBar", '%sPanelBar::new(%d_i64, "%s", "%s")' % (L, w, how, stamp))
                steps.append(
                    "        self.op_%d.step(&self.b_%d, flush_flag, %s, &self.syms, &mut self.b_%d);"
                    % (nid, args[0], _reach(nodes_by_id, args[0], "end_ns") or "None", nid)
                )
            else:
                # Every stream's bars run on through quiet time to its reach (docs/53).
                until = _reach(nodes_by_id, args[0], "end_ns")
                field("op_%d" % nid, L + "LiveBar", '%sLiveBar::new(%d_i64, "%s", "%s", %s)'
                      % (L, w, how, stamp, "true" if until is not None else "false"))
                steps.append(
                    "        self.op_%d.step(&self.b_%d, flush_flag, %s, &mut self.b_%d);"
                    % (nid, args[0], until or "None", nid)
                )
        elif op in ("rolling", "ewm", "zscore", "minmax"):
            if op == "rolling":
                proto = '%sOnlineRolling::new(%d_i64, "%s", %s)' % (L, attrs["width_ns"], attrs["how"], _mc(attrs["min_count"]))
                cls = "OnlineRolling"
            elif op == "ewm":
                proto = '%sOnlineEwm::new(%d_i64, "%s")' % (L, attrs["halflife_ns"], attrs["how"])
                cls = "OnlineEwm"
            elif op == "zscore":
                proto, cls = L + "OnlineZscore::new()", "OnlineZscore"
            else:
                proto, cls = L + "OnlineMinmax::new()", "OnlineMinmax"
            wrap = "PanelUnary" if node.kind == "panel" else "LiveUnary"
            field("op_%d" % nid, "%s%s<%s%s>" % (L, wrap, L, cls), "%s%s::new(%s)" % (L, wrap, proto))
            steps.append("        self.op_%d.step(&self.b_%d, &mut self.b_%d);" % (nid, args[0], nid))
        elif op in ("binop", "cmp_op"):
            l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
            o = attrs["op"]
            lit = "'%s'" % o if op == "binop" else '"%s"' % o
            name = "binop_scalar" if op == "binop" else "cmp_scalar"
            if r.kind == "num" or l.kind == "num":
                x, c, left = (l, r, "false") if r.kind == "num" else (r, l, "true")
                wm_field(nid)
                map_step(x.id, nid, "%s%s(&self.b_%d, self.s_%d, %s, %s, &mut self.b_%d, &mut self.wm_%d)"
                         % (prefix, name, x.id, c.id, lit, left, nid, nid))
            else:
                cls = "LiveBinop" if op == "binop" else "LiveCmp"
                pair_op(nid, l, r, cls, "%s%s::new(%s)" % (L, cls, lit), reads=False)
        elif op == "fill":
            s_, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
            if x.kind == "num":
                wm_field(nid)
                map_step(s_.id, nid, "%sfill_scalar(&self.b_%d, self.s_%d, &mut self.b_%d, &mut self.wm_%d)"
                         % (prefix, s_.id, x.id, nid, nid))
            else:
                pair_op(nid, s_, x, "LiveFillStream", L + "LiveFillStream::new()", reads=True)
        elif op == "asof":
            a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
            pair_op(nid, a, b, "LiveAsof", L + "LiveAsof::new()", reads=True, is_asof=True)
        elif op == "paired":
            a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
            proto = '%sLivePaired::new(%d_i64, "%s", %s)' % (L, attrs["width_ns"], attrs["how"], _mc(attrs["min_count"]))
            pair_op(nid, a, b, "LivePaired", proto, reads=False)
        else:
            raise emit.Unchecked("unsupported IR op `%s` in the Rust live engine" % op)

    for fname, _, fkind in features:
        field("out_%s" % fname, out_type[fkind], "Vec::new()")
    fields = [
        ("syms", L + "SymTable", L + "SymTable::new()"),
        ("live", "bool", "is_live_"),
        ("clock", "Option<i64>", "None"),
        ("max_seen", "Option<i64>", "None"),
        ("flushed", "bool", "false"),
        ("pushed", "bool", "false"),
        ("late", L + "LateRows", L + "LateRows::new()"),
    ] + fields

    out = [
        "",
        "/// Runs the causal features one row at a time. In live mode rows must",
        "/// come in time order across all inputs, and each push first moves the",
        "/// watermark to the previous row's time, releasing what that settles.",
        "pub struct StreamEngine {",
    ]
    out += ["    %s: %s," % (n, t) for n, t, _ in fields]
    out += ["}", "", "impl StreamEngine {"]
    # A number input may be called `live`; no user name ends in an underscore.
    params = ", ".join(["%s: f64" % n for n in num_inputs] + ["is_live_: bool"])
    out.append("    pub fn new(%s) -> Self {" % params)
    out += ctor
    out.append("        StreamEngine {")
    out += ["            %s: %s," % (n, i) for n, _, i in fields]
    out += ["        }", "    }", ""]
    out += [
        "    pub fn set_live(&mut self, v: bool) { self.live = v; }",
        "    pub fn live(&self) -> bool { self.live }",
        "    pub fn intern(&mut self, sym: &str) -> %sSymId { self.syms.intern(sym) }" % L,
        "    pub fn symbol_name(&self, id: %sSymId) -> &str { self.syms.name(id) }" % L,
        "    pub fn symbols(&self) -> &%sSymTable { &self.syms }" % L,
        "    pub fn max_ts(&self) -> Option<i64> { self.max_seen }",
        "",
    ]
    out += [
        "    pub fn set_lateness(&mut self, ns: i64) -> Result<(), String> {",
        '        if self.pushed { return Err("set the lateness before the first push".to_string()); }',
        "        self.late.set_lateness(ns)",
        "    }",
        "    pub fn lateness(&self) -> i64 { self.late.lateness() }",
        "",
    ]
    # Each push either goes straight in or, in live mode with a lateness,
    # waits in `late` until the latest row is the lateness past it; then
    # `release` feeds it in through the private `feed_<input>`.
    feeds = []
    release = ["    fn release(&mut self, upto: i64) -> Result<(), String> {",
               "        while let Some(r) = self.late.pop_upto(upto) {",
               "            match r.input {"]
    for k, (name, nid, kind) in enumerate(fed_inputs):
        if kind == "stream":
            sig, row, note = "ts: i64, value: f64", "%sEvent { ts: ts, value: value }" % L, True
            args, held, call = "ts, value", "0, value", "r.ts, r.value"
        elif kind == "panel":
            sig, row, note = "sym: %sSymId, ts: i64, value: f64" % L, "%sPanelEvent { sym: sym, ts: ts, value: value }" % L, True
            args, held, call = "sym, ts, value", "sym, value", "r.sym, r.ts, r.value"
        else:
            sig, row, note = "sym: %sSymId, ts: i64" % L, "%sUniverseEvent { sym: sym, ts: ts }" % L, False
            args, held, call = "sym, ts", "sym, 0.0", "r.sym, r.ts"
        out.append("    pub fn push_%s(&mut self, %s) -> Result<(), String> {" % (name, sig))
        out.append('        if self.flushed { return Err("cannot push into a flushed StreamEngine".to_string()); }')
        out.append("        self.clear_outputs();")
        out.append("        self.pushed = true;")
        out.append("        if self.live && self.late.lateness() > 0 {")
        out.append("            self.late.hold(ts, %d, %s, self.clock)?;" % (k, held))
        out.append("            let upto = self.late.frontier();")
        out.append("            return self.release(upto);")
        out.append("        }")
        out.append("        self.feed_%s(%s)" % (name, args))
        out.append("    }")
        feeds.append("    fn feed_%s(&mut self, %s) -> Result<(), String> {" % (name, sig))
        feeds.append("        self.tick(ts)?;")
        if note:
            feeds.append("        if self.max_seen.map_or(true, |m| ts > m) { self.max_seen = Some(ts); }")
        feeds.append("        self.in_%d.push(%s);" % (nid, row))
        feeds.append("        self.step_dag(None, false);")
        feeds.append("        self.in_%d.clear();" % nid)
        feeds.append("        Ok(())")
        feeds.append("    }")
        release.append("                %d => self.feed_%s(%s)?," % (k, name, call))
        if kind != "stream":
            rest = "ts: i64, value: f64" if kind == "panel" else "ts: i64"
            callp = "ts, value" if kind == "panel" else "ts"
            out.append("    pub fn push_%s_by_name(&mut self, sym: &str, %s) -> Result<(), String> {" % (name, rest))
            out.append("        let id = self.syms.intern(sym);")
            out.append("        self.push_%s(id, %s)" % (name, callp))
            out.append("    }")
        out.append("")
    release += ["                _ => {}", "            }", "        }", "        Ok(())", "    }", ""]
    out += [
        "    pub fn advance(&mut self, wm: i64) -> Result<(), String> {",
        '        if self.flushed { return Err("cannot advance a flushed StreamEngine".to_string()); }',
        "        self.clear_outputs();",
        "        self.release(wm)?;",
        "        self.step_dag(Some(wm), false);",
        "        Ok(())",
        "    }",
        "",
        "    pub fn flush(&mut self) {",
        "        self.clear_outputs();",
        "        if self.flushed { return; }",
        "        let _ = self.release(i64::MAX);",
        "        self.flushed = true;",
        "        self.step_dag(None, true);",
        "    }",
        "",
    ]
    for fname, _, fkind in features:
        out.append("    pub fn %s(&self) -> &%s { &self.out_%s }" % (fname, out_type[fkind], fname))
    out.append("")
    out += feeds
    out.append("")
    out += release
    out += ["    fn clear_outputs(&mut self) {"]
    out += ["        self.out_%s.clear();" % fname for fname, _, _ in features]
    out += [
        "    }",
        "",
        "    fn tick(&mut self, ts: i64) -> Result<(), String> {",
        "        if !self.live { return Ok(()); }",
        "        if let Some(clock) = self.clock {",
        "            if ts < clock {",
        '                return Err(format!("live mode needs rows in time order: got {} after {}", ts, clock));',
        "            }",
        "            if ts > clock { self.step_dag(Some(clock), false); }",
        "        }",
        "        self.clock = Some(ts);",
        "        Ok(())",
        "    }",
        "",
        "    fn step_dag(&mut self, wm_in: Option<i64>, flush_flag: bool) {",
    ]
    if needs_end_ts:
        out.append("        let end_ns: Option<i64> = if flush_flag { self.max_seen } else { None };")
    out += steps
    for fname, fnid, _ in features:
        out.append("        self.out_%s.extend_from_slice(&self.b_%d.rows);" % (fname, fnid))
    out += ["    }", "}"]
    return out


def program(source, checked):
    ir_prog = ir.optimize(ir.lower(source, checked), keep_labels=True)
    nodes_by_id = ir_prog.node_map()

    lines = [
        "// Generated by hitherto %s (rust backend) from %s. Do not edit this file:" % (VERSION, source),
        "// SSA IR optimizer: folded=%d, cse=%d, dce=%d (nodes: %d -> %d)"
        % (
            ir_prog.stats.get("folded", 0),
            ir_prog.stats.get("cse", 0),
            ir_prog.stats.get("dce", 0),
            ir_prog.stats.get("before", len(ir_prog.nodes)),
            len(ir_prog.nodes),
        ),
        "#![allow(unused_variables, dead_code)]",
        "pub mod hto_rt;",
        "",
        "pub struct Output {",
    ]
    for name, nid in ir_prog.features:
        lines.append("    pub %s: %s," % (_rs_ident(name), _owned_type(nodes_by_id[nid].kind)))
    for name, nid in ir_prog.labels:
        lines.append("    pub %s: %s," % (_rs_ident(name), _owned_type(nodes_by_id[nid].kind)))
    lines.append("}")
    lines.append("")

    params = ", ".join(
        "%s: %s" % (_rs_ident(name), _rs_type(nodes_by_id[nid].kind))
        for name, nid in ir_prog.inputs
    )
    lines.append("pub fn run(%s) -> Output {" % params)
    for name, nid in ir_prog.inputs:
        node = nodes_by_id[nid]
        if node.kind in ("stream", "panel", "universe", "bitemporal"):
            lines.append(
                '    hto_rt::check_%s("%s", %s, %d_i64);' % (node.kind, name, _rs_ident(name), node.grid or 0)
            )
    stream_inputs = [_rs_ident(name) for name, nid in ir_prog.inputs if nodes_by_id[nid].kind == "stream"]
    panel_inputs = [_rs_ident(name) for name, nid in ir_prog.inputs if nodes_by_id[nid].kind == "panel"]
    needs_end_ts = _bars_reach(ir_prog.nodes)
    if needs_end_ts:
        lines.append(
            "    let end_ts = hto_rt::end_of_sample(&[%s], &[%s]);"
            % (", ".join(stream_inputs), ", ".join(panel_inputs))
        )
    for node in ir_prog.nodes:
        lines.append(_emit_node(node, nodes_by_id))
    lines.append("    Output {")
    for name, nid in ir_prog.features:
        lines.append("        %s: %s.clone()," % (_rs_ident(name), _var(nid)))
    for name, nid in ir_prog.labels:
        lines.append("        %s: %s.clone()," % (_rs_ident(name), _var(nid)))
    lines.append("    }")
    lines.append("}")
    ir_causal = ir.optimize(ir.lower(source, checked), keep_labels=False)
    if can_emit_stream_engine(ir_causal):
        lines.extend(_emit_stream_engine(ir_causal))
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
