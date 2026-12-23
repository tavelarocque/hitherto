"""Jane Street Incremental OCaml code generator for Hitherto (`--backend ocaml`).

Lowers causal (`lag <= 0`) features from a type-checked Hitherto program
through the optimizing SSA DAG IR (`hitherto/ir.py`: constant/algebraic
folding, global CSE, DCE) and emits an idiomatic OCaml module built on
`Incremental.Make ()` (`runtime/hto_rt_incr.ml`).

Each Hitherto `input` stream becomes an `event list Incr.Var.t` fed
tick-by-tick; each shared SSA node becomes a single DAG node in the
`Incremental` graph with empty-batch cutoff pruning.

A panel input is a `panel Incr.Var.t` fed one (symbol, row) at a time. Each
panel operator is one node holding a step per symbol, and every node carries a
watermark alongside its batch so `top` and `across` release each bar live as
soon as its inputs' watermarks reach it, mirroring `runtime/hto_rt_stream.py`.
"""

import os

from . import checker, emit, ir, lexer, parser
from .version import VERSION

_OCAML_KW = frozenset({
    "and", "as", "assert", "asr", "begin", "class", "constraint", "do", "done",
    "downto", "else", "end", "exception", "external", "false", "for", "fun",
    "function", "functor", "if", "in", "include", "inherit", "initializer",
    "land", "lazy", "let", "lor", "lsl", "lsr", "lxor", "match", "method",
    "mod", "module", "mutable", "new", "nonrec", "object", "of", "open", "or",
    "private", "rec", "sig", "struct", "then", "to", "true", "try", "type",
    "val", "virtual", "when", "while", "with",
})


def _ml_ident(name):
    if name in _OCAML_KW or name.endswith("_"):
        return "v_" + name
    return name


def _var(nid):
    return "n_%d" % nid


def _f64(val):
    s = repr(float(val))
    if "e" not in s and "E" not in s and "." not in s:
        s += "."
    if s.startswith("-"):
        return "(%s)" % s
    return s


def _i64(val):
    if val < 0:
        return "(%dL)" % val
    return "%dL" % val


_RT = "Hto_rt_incr."


def _reach(nodes_by_id, nid):
    """The reach of a node as OCaml, read from `max_ts` (Int64.min_value
    while nothing has come); None if it has no rows to reach (docs/53)."""
    bound = ir.reach_of(nodes_by_id, nid)
    if not bound:
        return None
    return ir.render_reach(
        bound, "!max_ts",
        lambda t, by: "(%sreach_moved %s %s)" % (_RT, t, _i64(by)),
        lambda t, w, at_start: "(%sreach_barred %s %s %s)" % (_RT, t, _i64(w), "true" if at_start else "false"),
        lambda ts: "(%sreach_latest [%s])" % (_RT, "; ".join(ts)),
    )


def _unary_step(node, nodes_by_id):
    """The step maker for an operator with one stream or panel operand, as an
    OCaml expression of type `unit -> Hto_rt_incr.unary_step`, and that
    operand. Numbers it needs are already bound in the generated code."""
    op = node.op
    attrs = dict(node.attrs)
    args = node.args
    src = nodes_by_id[args[0]]

    def plain(expr):
        return "(fun () -> %spass_wm (%s))" % (_RT, expr)

    if op == "neg":
        return plain(_RT + "neg_step"), src
    if op == "shift":
        return "(fun () -> %sshift_step %s)" % (_RT, _i64(attrs["by_ns"])), src
    if op == "bar":
        # Only a panel's bars come here; a stream's are `bar_until` below.
        until = _reach(nodes_by_id, args[0])
        end_arg = "~end_ns:(fun () -> %s) " % until if until is not None else ""
        return (
            '(fun () -> %sbar_step %s%s "%s" "%s")'
            % (_RT, end_arg, _i64(attrs["width_ns"]), attrs["how"], attrs["stamp"]),
            src,
        )
    if op == "rolling":
        if attrs["mode"] != "trailing":
            raise emit.Unchecked("OCaml Incremental backend only supports causal trailing rolling windows")
        mc = attrs["min_count"]
        mc_s = "(Some %d)" % mc if mc is not None else "None"
        return plain('%srolling_step %s "%s" %s' % (_RT, _i64(attrs["width_ns"]), attrs["how"], mc_s)), src
    if op == "ewm":
        return plain('%sewm_step %s "%s"' % (_RT, _i64(attrs["halflife_ns"]), attrs["how"])), src
    if op == "zscore":
        if attrs["mode"] != "expanding":
            raise emit.Unchecked("OCaml Incremental backend only supports expanding zscore")
        return plain(_RT + "zscore_expanding_step ()"), src
    if op == "minmax":
        if attrs["mode"] != "expanding":
            raise emit.Unchecked("OCaml Incremental backend only supports expanding minmax")
        return plain(_RT + "minmax_expanding_step ()"), src
    if op == "unary_math":
        return plain('%sunary_math_step "%s"' % (_RT, attrs["op"])), src
    raise emit.Unchecked("unsupported IR op `%s` on a panel in OCaml Incremental backend" % op)


def _pair(dst, a, b, maker, reads):
    """Two operands at least one of which is a panel, matched symbol by symbol."""
    if a.kind == "panel" and b.kind == "panel":
        return "  let %s = %spanel_pair ~flush %s %s %s in" % (dst, _RT, _var(a.id), _var(b.id), maker)
    if a.kind == "panel" and b.kind == "stream":
        return "  let %s = %spanel_stream_pair ~flush ~reads:%s ~stream_left:false %s %s %s in" % (
            dst, _RT, "true" if reads else "false", _var(a.id), _var(b.id), maker
        )
    if a.kind == "stream" and b.kind == "panel":
        # The stream gives the rows here, so it is cut whatever the operator.
        return "  let %s = %spanel_stream_pair ~flush ~reads:false ~stream_left:true %s %s %s in" % (
            dst, _RT, _var(b.id), _var(a.id), maker
        )
    raise emit.Unchecked("OCaml Incremental backend cannot pair `%s` with `%s`" % (a.kind, b.kind))


def _emit_panel_node(node, nodes_by_id):
    """Panels, universes and `across`, following runtime/hto_rt_stream.py."""
    op = node.op
    attrs = dict(node.attrs)
    args = node.args
    dst = _var(node.id)

    if op == "input_panel":
        return "  let %s = %sinput_panel ~wm (Incr.Var.watch %s_var) in" % (dst, _RT, _ml_ident(attrs["name"]))
    if op == "input_universe":
        return "  let %s = %sinput_universe ~wm (Incr.Var.watch %s_var) in" % (dst, _RT, _ml_ident(attrs["name"]))

    if op == "present":
        return "  let %s = %spresent %s in" % (dst, _RT, _var(args[0]))
    if op == "top":
        return "  let %s = %stop ~flush %s %d in" % (dst, _RT, _var(args[0]), attrs["n"])
    if op == "across":
        how = attrs["how"]
        fn = "across_stream" if how in ("mean", "sum", "count") else "across_panel"
        return '  let %s = %s%s ~flush %s %s "%s" in' % (dst, _RT, fn, _var(args[0]), _var(args[1]), how)
    if op == "ever":
        raise emit.Unchecked("`ever` reads the whole sample and has no online form")
    if node.kind == "universe" and op == "shift":
        return "  let %s = %smove_universe %s %s in" % (dst, _RT, _var(args[0]), _i64(attrs["by_ns"]))

    if op == "binop":
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        bop = attrs["op"]
        if r.kind == "num":
            return "  let %s = %spanel_each ~flush %s (fun () -> %spass_wm (%sbinop_scalar_step %s '%s' false)) in" % (
                dst, _RT, _var(l.id), _RT, _RT, _var(r.id), bop
            )
        if l.kind == "num":
            return "  let %s = %spanel_each ~flush %s (fun () -> %spass_wm (%sbinop_scalar_step %s '%s' true)) in" % (
                dst, _RT, _var(r.id), _RT, _RT, _var(l.id), bop
            )
        return _pair(dst, l, r, "(fun () -> %sbinop_step '%s')" % (_RT, bop), reads=False)

    if op == "asof":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if attrs["direction"] != "backward":
            raise emit.Unchecked("OCaml Incremental backend only supports causal backward asof")
        return _pair(dst, a, b, "(fun () -> %sasof_step ())" % _RT, reads=True)

    if op == "paired":
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        w, mode, how, mc = attrs["width_ns"], attrs["mode"], attrs["how"], attrs["min_count"]
        if mode != "trailing":
            raise emit.Unchecked("OCaml Incremental backend only supports causal trailing paired windows")
        mc_s = "(Some %d)" % mc if mc is not None else "None"
        return _pair(
            dst,
            l,
            r,
            '(fun () -> %spaired_step %s "%s" %s)' % (_RT, _i64(w), how, mc_s),
            reads=False,
        )

    if op == "fill":
        s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if x.kind == "num":
            return "  let %s = %spanel_each ~flush %s (fun () -> %spass_wm (%sfill_scalar_step %s)) in" % (
                dst, _RT, _var(s.id), _RT, _RT, _var(x.id)
            )
        return _pair(dst, s, x, "(fun () -> %sfill_stream_step ())" % _RT, reads=True)

    if op == "clip":
        x, lo, hi = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if x.kind != "panel" or lo.kind != "num" or hi.kind != "num":
            raise emit.Unchecked("OCaml Incremental backend only supports `clip` of a panel with number bounds")
        return "  let %s = %spanel_each ~flush %s (fun () -> %spass_wm (%sclip_scalar_step %s %s)) in" % (
            dst, _RT, _var(x.id), _RT, _RT, _var(lo.id), _var(hi.id)
        )

    if op == "cmp_op":
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        cop = attrs["op"]
        if r.kind == "num":
            panel, c, left = l, r, "false"
        elif l.kind == "num":
            panel, c, left = r, l, "true"
        else:
            raise emit.Unchecked("OCaml Incremental backend only compares a panel with a number")
        return '  let %s = %spanel_each ~flush %s (fun () -> %spass_wm (%scmp_stream_scalar_step %s "%s" %s)) in' % (
            dst, _RT, _var(panel.id), _RT, _RT, _var(c.id), cop, left
        )

    if op == "where":
        c, a, b = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if c.kind != "panel" or a.kind != "num" or b.kind != "num":
            raise emit.Unchecked("OCaml Incremental backend only supports `where` of a panel with number branches")
        return "  let %s = %spanel_each ~flush %s (fun () -> %spass_wm (%swhere_scalar_step %s %s)) in" % (
            dst, _RT, _var(c.id), _RT, _RT, _var(a.id), _var(b.id)
        )

    maker, src = _unary_step(node, nodes_by_id)
    if src.kind != "panel":
        raise emit.Unchecked("unsupported operand `%s` for `%s` on a panel" % (src.kind, op))
    return "  let %s = %spanel_each ~flush %s %s in" % (dst, _RT, _var(src.id), maker)


def _emit_node(node, nodes_by_id):
    op = node.op
    attrs = dict(node.attrs)
    args = node.args
    dst = _var(node.id)

    if node.kind in ("panel", "universe") or op == "across":
        return _emit_panel_node(node, nodes_by_id)

    if op == "input_stream":
        pname = _ml_ident(attrs["name"])
        return "  let %s = %sinput_stream ~wm (Incr.Var.watch %s_var) in" % (dst, _RT, pname)

    if op == "input_num":
        pname = _ml_ident(attrs["name"])
        return "  let %s = %s in" % (dst, pname)

    if op.startswith("input_"):
        raise emit.Unchecked(
            "OCaml Incremental backend targets Stream, Panel, Universe and Num inputs; got `%s`" % op
        )

    if op == "const_num":
        return "  let %s = %s in" % (dst, _f64(attrs["value"]))

    if op == "neg":
        a = nodes_by_id[args[0]]
        if a.kind == "num":
            return "  let %s = Float.neg %s in" % (dst, _var(a.id))
        return "  let %s = Hto_rt_incr.neg %s in" % (dst, _var(a.id))

    if op == "binop":
        bop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return "  let %s = Hto_rt_incr.apply_binop %s %s '%s' in" % (
                dst, _var(l.id), _var(r.id), bop
            )
        if r.kind == "num":
            return "  let %s = Hto_rt_incr.binop_scalar %s %s '%s' false in" % (
                dst, _var(l.id), _var(r.id), bop
            )
        if l.kind == "num":
            return "  let %s = Hto_rt_incr.binop_scalar %s %s '%s' true in" % (
                dst, _var(r.id), _var(l.id), bop
            )
        return "  let %s = Hto_rt_incr.binop ~flush %s %s '%s' in" % (
            dst, _var(l.id), _var(r.id), bop
        )

    if op == "shift":
        a = nodes_by_id[args[0]]
        by = attrs["by_ns"]
        return "  let %s = Hto_rt_incr.shift %s %s in" % (dst, _var(a.id), _i64(by))

    if op == "bar":
        a = nodes_by_id[args[0]]
        w, how, stamp = attrs["width_ns"], attrs["how"], attrs["stamp"]
        # A stream's bars run on to their reach, as a panel's do (docs/53).
        until = _reach(nodes_by_id, a.id)
        if until is not None:
            return '  let %s = Hto_rt_incr.bar_until ~flush ~end_ns:(fun () -> %s) %s %s "%s" "%s" in' % (
                dst, until, _var(a.id), _i64(w), how, stamp
            )
        return '  let %s = Hto_rt_incr.bar ~flush %s %s "%s" "%s" in' % (
            dst, _var(a.id), _i64(w), how, stamp
        )

    if op == "rolling":
        a = nodes_by_id[args[0]]
        w, mode, how, mc = attrs["width_ns"], attrs["mode"], attrs["how"], attrs["min_count"]
        if mode != "trailing":
            raise emit.Unchecked("OCaml Incremental backend only supports causal trailing rolling windows")
        mc_s = "(Some %d)" % mc if mc is not None else "None"
        return '  let %s = Hto_rt_incr.rolling %s %s "%s" %s in' % (
            dst, _var(a.id), _i64(w), how, mc_s
        )

    if op == "paired":
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        w, mode, how, mc = attrs["width_ns"], attrs["mode"], attrs["how"], attrs["min_count"]
        if mode != "trailing":
            raise emit.Unchecked("OCaml Incremental backend only supports causal trailing paired windows")
        mc_s = "(Some %d)" % mc if mc is not None else "None"
        return '  let %s = Hto_rt_incr.paired ~flush %s %s %s "%s" %s in' % (
            dst, _var(l.id), _var(r.id), _i64(w), how, mc_s
        )

    if op == "asof":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if attrs["direction"] != "backward":
            raise emit.Unchecked("OCaml Incremental backend only supports causal backward asof")
        return "  let %s = Hto_rt_incr.asof ~flush %s %s in" % (dst, _var(a.id), _var(b.id))

    if op == "ewm":
        a = nodes_by_id[args[0]]
        return '  let %s = Hto_rt_incr.ewm %s %s "%s" in' % (
            dst, _var(a.id), _i64(attrs["halflife_ns"]), attrs["how"]
        )

    if op == "zscore":
        a = nodes_by_id[args[0]]
        if attrs["mode"] != "expanding":
            raise emit.Unchecked("OCaml Incremental backend only supports expanding zscore")
        return "  let %s = Hto_rt_incr.zscore_expanding %s in" % (dst, _var(a.id))

    if op == "minmax":
        a = nodes_by_id[args[0]]
        if attrs["mode"] != "expanding":
            raise emit.Unchecked("OCaml Incremental backend only supports expanding minmax")
        return "  let %s = Hto_rt_incr.minmax_expanding %s in" % (dst, _var(a.id))

    if op == "fill":
        s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if x.kind == "num":
            return "  let %s = Hto_rt_incr.fill_scalar %s %s in" % (dst, _var(s.id), _var(x.id))
        return "  let %s = Hto_rt_incr.fill_stream ~flush %s %s in" % (dst, _var(s.id), _var(x.id))

    if op == "unary_math":
        a = nodes_by_id[args[0]]
        mop = attrs["op"]
        if a.kind == "num":
            return '  let %s = Hto_rt_incr.unary_math_scalar %s "%s" in' % (dst, _var(a.id), mop)
        return '  let %s = Hto_rt_incr.unary_math %s "%s" in' % (dst, _var(a.id), mop)

    if op == "clip":
        x, lo, hi = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if x.kind == "num" and lo.kind == "num" and hi.kind == "num":
            return "  let %s = Hto_rt_incr.clip_value %s %s %s in" % (
                dst, _var(x.id), _var(lo.id), _var(hi.id)
            )
        if x.kind != "stream" or lo.kind != "num" or hi.kind != "num":
            raise emit.Unchecked("OCaml Incremental backend only supports `clip` of a stream with number bounds")
        return "  let %s = Hto_rt_incr.clip_scalar %s %s %s in" % (
            dst, _var(x.id), _var(lo.id), _var(hi.id)
        )

    if op == "cmp_op":
        cop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return '  let %s = Hto_rt_incr.cmp_scalar %s %s "%s" in' % (dst, _var(l.id), _var(r.id), cop)
        if l.kind != "num" and r.kind != "num":
            raise emit.Unchecked("OCaml Incremental backend only compares a stream with a number")
        if r.kind == "num":
            return '  let %s = Hto_rt_incr.cmp_stream_scalar %s %s "%s" false in' % (
                dst, _var(l.id), _var(r.id), cop
            )
        return '  let %s = Hto_rt_incr.cmp_stream_scalar %s %s "%s" true in' % (
            dst, _var(r.id), _var(l.id), cop
        )

    if op == "where":
        c, a, b = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        if c.kind == "num" and a.kind == "num" and b.kind == "num":
            return "  let %s = if Float.is_nan %s then Float.nan else if Float.( <> ) %s 0.0 then %s else %s in" % (
                dst, _var(c.id), _var(c.id), _var(a.id), _var(b.id)
            )
        if c.kind != "stream" or a.kind != "num" or b.kind != "num":
            raise emit.Unchecked("OCaml Incremental backend only supports `where` of a stream with number branches")
        return "  let %s = Hto_rt_incr.where_scalar %s %s %s in" % (
            dst, _var(c.id), _var(a.id), _var(b.id)
        )

    raise emit.Unchecked("unsupported IR op `%s` in OCaml Incremental backend" % op)


_VAR_TYPE = {
    "stream": "Hto_rt_incr.event list",
    "panel": "Hto_rt_incr.panel",
    "universe": "Hto_rt_incr.universe",
}


def program(source, checked):
    ir_prog = ir.optimize(ir.lower(source, checked), keep_labels=False)
    nodes_by_id = ir_prog.node_map()

    # (name, kind) for every input that is fed one row at a time
    fed = [
        (_ml_ident(name), nodes_by_id[nid].kind)
        for name, nid in ir_prog.inputs
        if nodes_by_id[nid].kind in _VAR_TYPE
    ]
    num_inputs = [
        _ml_ident(name) for name, nid in ir_prog.inputs if nodes_by_id[nid].kind == "num"
    ]
    features = [(_ml_ident(name), nid, nodes_by_id[nid].kind) for name, nid in ir_prog.features]

    lines = [
        "(* Generated by hitherto %s (ocaml Incremental backend) from %s. Do not edit. *)"
        % (VERSION, source),
        "(* SSA IR optimizer: folded=%d, cse=%d, dce=%d (nodes: %d -> %d) *)"
        % (
            ir_prog.stats.get("folded", 0),
            ir_prog.stats.get("cse", 0),
            ir_prog.stats.get("dce", 0),
            ir_prog.stats.get("before", len(ir_prog.nodes)),
            len(ir_prog.nodes),
        ),
        "open Core",
        "module Incr = Hto_rt_incr.Incr",
        "",
        "type t =",
        "  { flush_var : bool Incr.Var.t",
        "  ; wm_var : Int64.t option Incr.Var.t",
        "  ; live : bool ref",
        "  ; clock : Int64.t option ref",
        "  ; max_ts : Int64.t ref",
        "  ; late : Hto_rt_incr.Late_rows.t",
        "  ; pushed : bool ref",
    ]
    for name, kind in fed:
        lines.append("  ; %s_var : %s Incr.Var.t" % (name, _VAR_TYPE[kind]))
    for fname, _, kind in features:
        lines.append("  ; %s_obs : %s Incr.Observer.t" % (fname, _VAR_TYPE[kind]))
        lines.append("  ; %s_adv : %s ref" % (fname, _VAR_TYPE[kind]))
        lines.append("  ; %s_out : %s ref" % (fname, _VAR_TYPE[kind]))
    lines.append("  }")
    lines.append("")

    create_args = " ".join("~%s" % n for n in num_inputs)
    if create_args:
        lines.append("let create ?(live = false) %s () =" % create_args)
    else:
        lines.append("let create ?(live = false) () =")
    lines.append("  let flush_var = Incr.Var.create false in")
    lines.append("  let flush = Incr.Var.watch flush_var in")
    lines.append("  let wm_var = Incr.Var.create None in")
    lines.append("  let wm = Incr.Var.watch wm_var in")
    lines.append("  let max_ts = ref Int64.min_value in")
    lines.append("  ignore (flush, wm, max_ts);")
    for name, _ in fed:
        lines.append("  let %s_var = Incr.Var.create [] in" % name)
    for node in ir_prog.nodes:
        lines.append(_emit_node(node, nodes_by_id))
    for fname, nid, _ in features:
        lines.append(
            "  let %s_obs = Incr.observe (Incr.map %s ~f:Hto_rt_incr.signal_rows) in"
            % (fname, _var(nid))
        )
    lines.append("  Incr.stabilize ();")
    lines.append("  { flush_var")
    lines.append("  ; wm_var")
    lines.append("  ; live = ref live")
    lines.append("  ; clock = ref None")
    lines.append("  ; max_ts")
    lines.append("  ; late = Hto_rt_incr.Late_rows.create ()")
    lines.append("  ; pushed = ref false")
    for name, _ in fed:
        lines.append("  ; %s_var" % name)
    for fname, _, _ in features:
        lines.append("  ; %s_obs" % fname)
        lines.append("  ; %s_adv = ref []" % fname)
        lines.append("  ; %s_out = ref []" % fname)
    lines.append("  }")
    lines.append(";;")
    lines.append("")

    lines.append("let set_live t v = t.live := v;;")
    lines.append("")
    lines.append("let set_lateness t ns =")
    lines.append('  if !(t.pushed) then failwith "set the lateness before the first push";')
    lines.append("  Hto_rt_incr.Late_rows.set_lateness t.late ns")
    lines.append(";;")
    lines.append("")
    lines.append("let lateness t = Hto_rt_incr.Late_rows.lateness t.late;;")
    lines.append("")
    # What a feature getter returns: every row out of the last push, advance
    # or flush. One push can let several held rows in, so each step's rows
    # are added on.
    lines.append("let clear_out t =")
    if features:
        for fname, _, _ in features:
            lines.append("  if not (List.is_empty !(t.%s_out)) then t.%s_out := [];" % (fname, fname))
        lines.append("  ()")
    else:
        lines.append("  ignore t")
    lines.append(";;")
    lines.append("")
    lines.append("let collect t =")
    if features:
        for fname, _, _ in features:
            lines.append("  (let cur =")
            lines.append("     match !(t.%s_adv) with" % fname)
            lines.append("     | [] -> Incr.Observer.value_exn t.%s_obs" % fname)
            lines.append("     | xs -> xs @ Incr.Observer.value_exn t.%s_obs" % fname)
            lines.append("   in")
            lines.append("   if not (List.is_empty cur)")
            lines.append("   then t.%s_out := (match !(t.%s_out) with [] -> cur | o -> o @ cur));" % (fname, fname))
        lines.append("  ()")
    else:
        lines.append("  ignore t")
    lines.append(";;")
    lines.append("")

    lines.append("let clear_inputs t =")
    if fed:
        for name, _ in fed:
            lines.append(
                "  if not (List.is_empty (Incr.Var.value t.%s_var)) then Incr.Var.set t.%s_var [];"
                % (name, name)
            )
        lines.append("  ()")
    else:
        lines.append("  ignore t")
    lines.append(";;")
    lines.append("")

    lines.append("let clear_adv t =")
    if features:
        for fname, _, _ in features:
            lines.append("  if not (List.is_empty !(t.%s_adv)) then t.%s_adv := [];" % (fname, fname))
        lines.append("  ()")
    else:
        lines.append("  ignore t")
    lines.append(";;")
    lines.append("")

    if fed:
        lines.append("let snapshot_adv t =")
        if features:
            for fname, _, _ in features:
                lines.append("  t.%s_adv := Incr.Observer.value_exn t.%s_obs;" % (fname, fname))
            lines.append("  ()")
        else:
            lines.append("  ignore t")
        lines.append(";;")
        lines.append("")

        lines.append("let tick t ts =")
        lines.append("  if !(t.live)")
        lines.append("  then (")
        lines.append("    (match !(t.clock) with")
        lines.append("     | Some prev ->")
        lines.append("       if Int64.(ts < prev)")
        lines.append("       then")
        lines.append("         invalid_arg")
        lines.append('           (Printf.sprintf "live mode needs rows in time order: got %Ld after %Ld" ts prev);')
        lines.append("       if Int64.(ts > prev)")
        lines.append("       then (")
        lines.append("         clear_inputs t;")
        lines.append("         Incr.Var.set t.wm_var (Some prev);")
        lines.append("         Incr.stabilize ();")
        lines.append("         snapshot_adv t)")
        lines.append("       else clear_adv t")
        lines.append("     | None -> clear_adv t);")
        lines.append("    t.clock := Some ts)")
        lines.append("  else clear_adv t")
        lines.append(";;")
        lines.append("")


    def clear_others(me):
        for other, _ in fed:
            if other != me:
                lines.append(
                    "  if not (List.is_empty (Incr.Var.value t.%s_var)) then Incr.Var.set t.%s_var [];"
                    % (other, other)
                )

    # The end of the sample is the latest row pushed into a stream or panel,
    # as in the Python streaming engine; universe rows do not move it.
    # `feed_<input>` puts one row in; `push_<input>` either feeds it or, in
    # live mode with a lateness, holds it until the latest row is the
    # lateness past it, and `release` feeds held rows in time order.
    for name, kind in fed:
        if kind == "stream":
            lines.append("let feed_%s t ~ts value =" % name)
            lines.append("  tick t ts;")
            lines.append("  if Int64.(ts > !(t.max_ts)) then t.max_ts := ts;")
            lines.append("  if Option.is_some (Incr.Var.value t.wm_var) then Incr.Var.set t.wm_var None;")
            lines.append("  Incr.Var.set t.%s_var [ { Hto_rt_incr.ts; value } ];" % name)
        elif kind == "panel":
            lines.append("let feed_%s t ~sym ~ts value =" % name)
            lines.append("  tick t ts;")
            lines.append("  if Int64.(ts > !(t.max_ts)) then t.max_ts := ts;")
            lines.append("  if Option.is_some (Incr.Var.value t.wm_var) then Incr.Var.set t.wm_var None;")
            lines.append("  Incr.Var.set t.%s_var [ sym, { Hto_rt_incr.ts; value } ];" % name)
        else:
            lines.append("let feed_%s t ~sym ~ts =" % name)
            lines.append("  tick t ts;")
            lines.append("  if Option.is_some (Incr.Var.value t.wm_var) then Incr.Var.set t.wm_var None;")
            lines.append("  Incr.Var.set t.%s_var [ sym, ts ];" % name)
        clear_others(name)
        lines.append("  Incr.stabilize ();")
        lines.append("  collect t")
        lines.append(";;")
        lines.append("")

    if fed:
        lines.append("let rec release t upto =")
        lines.append("  match Hto_rt_incr.Late_rows.pop_upto t.late upto with")
        lines.append("  | None -> ()")
        lines.append("  | Some (r : Hto_rt_incr.Late_rows.row) ->")
        lines.append("    (match r.input with")
        for k, (name, kind) in enumerate(fed):
            call = {"stream": "~ts:r.ts r.value", "panel": "~sym:r.sym ~ts:r.ts r.value",
                    "universe": "~sym:r.sym ~ts:r.ts"}[kind]
            lines.append("     | %d -> feed_%s t %s" % (k, name, call))
        lines.append("     | _ -> ());")
        lines.append("    release t upto")
        lines.append(";;")
        lines.append("")

    for k, (name, kind) in enumerate(fed):
        sig, held, args = {
            "stream": ("~ts value", '~sym:"" ~value', "~ts value"),
            "panel": ("~sym ~ts value", "~sym ~value", "~sym ~ts value"),
            "universe": ("~sym ~ts", "~sym ~value:0.0", "~sym ~ts"),
        }[kind]
        lines.append("let push_%s t %s =" % (name, sig))
        lines.append("  clear_out t;")
        lines.append("  t.pushed := true;")
        lines.append("  if !(t.live) && Int64.(Hto_rt_incr.Late_rows.lateness t.late > 0L)")
        lines.append("  then (")
        lines.append("    Hto_rt_incr.Late_rows.hold t.late ~ts ~input:%d %s ~clock:!(t.clock);" % (k, held))
        lines.append("    release t (Hto_rt_incr.Late_rows.frontier t.late))")
        lines.append("  else feed_%s t %s" % (name, args))
        lines.append(";;")
        lines.append("")

    lines.append("let advance t ~wm =")
    lines.append("  clear_out t;")
    if fed:
        lines.append("  release t wm;")
    lines.append("  clear_adv t;")
    lines.append("  clear_inputs t;")
    lines.append("  Incr.Var.set t.wm_var (Some wm);")
    lines.append("  Incr.stabilize ();")
    lines.append("  collect t")
    lines.append(";;")
    lines.append("")

    lines.append("let flush t =")
    lines.append("  clear_out t;")
    if fed:
        lines.append("  release t Int64.max_value;")
    lines.append("  clear_adv t;")
    lines.append("  clear_inputs t;")
    lines.append("  if Option.is_some (Incr.Var.value t.wm_var) then Incr.Var.set t.wm_var None;")
    lines.append("  Incr.Var.set t.flush_var true;")
    lines.append("  Incr.stabilize ();")
    lines.append("  collect t;")
    lines.append("  Incr.Var.set t.flush_var false")
    lines.append(";;")
    lines.append("")

    for fname, _, kind in features:
        lines.append("let %s t : %s = !(t.%s_out);;" % (fname, _VAR_TYPE[kind], fname))
    lines.append("")
    lines.append("let dispose t =")
    if features:
        for fname, _, _ in features:
            lines.append("  Incr.Observer.disallow_future_use t.%s_obs;" % fname)
        lines.append("  ()")
    else:
        lines.append("  ignore t")
    lines.append(";;")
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
                src,
                os.path.basename(path),
                base_dir=os.path.dirname(os.path.abspath(path)),
                source_path=path,
            ),
            "",
            0,
        )
    except (lexer.LexError, parser.SyntaxProblem, checker.CheckProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1
