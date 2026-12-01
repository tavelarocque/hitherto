"""Jane Street Incremental OCaml code generator for Hitherto (`--backend ocaml`).

Lowers causal (`lag <= 0`) features from a type-checked Hitherto program
through the optimizing SSA DAG IR (`hitherto/ir.py`: constant/algebraic
folding, global CSE, DCE) and emits an idiomatic OCaml module built on
`Incremental.Make ()` (`runtime/hto_rt_incr.ml`).

Each Hitherto `input` stream becomes an `event list Incr.Var.t` fed
tick-by-tick; each shared SSA node becomes a single DAG node in the
`Incremental` graph with empty-batch cutoff pruning.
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


def _emit_node(node, nodes_by_id):
    op = node.op
    attrs = dict(node.attrs)
    args = node.args
    dst = _var(node.id)

    if op == "input_stream":
        pname = _ml_ident(attrs["name"])
        return "  let %s = Incr.Var.watch %s_var in" % (dst, pname)

    if op == "input_num":
        pname = _ml_ident(attrs["name"])
        return "  let %s = %s in" % (dst, pname)

    if op.startswith("input_"):
        raise emit.Unchecked(
            "OCaml Incremental backend currently targets Stream/Num inputs; got `%s`" % op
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

    if op == "asof":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if attrs["direction"] != "backward":
            raise emit.Unchecked("OCaml Incremental backend only supports causal backward asof")
        return "  let %s = Hto_rt_incr.asof %s %s in" % (dst, _var(a.id), _var(b.id))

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
        return "  let %s = Hto_rt_incr.clip_scalar %s %s %s in" % (
            dst, _var(x.id), _var(lo.id), _var(hi.id)
        )

    if op == "cmp_op":
        cop = attrs["op"]
        l, r = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if l.kind == "num" and r.kind == "num":
            return '  let %s = Hto_rt_incr.cmp_scalar %s %s "%s" in' % (dst, _var(l.id), _var(r.id), cop)
        if r.kind == "num":
            return '  let %s = Hto_rt_incr.cmp_stream_scalar %s %s "%s" false in' % (
                dst, _var(l.id), _var(r.id), cop
            )
        return '  let %s = Hto_rt_incr.cmp_stream_scalar %s %s "%s" true in' % (
            dst, _var(r.id), _var(l.id), cop
        )

    if op == "where":
        c, a, b = nodes_by_id[args[0]], nodes_by_id[args[1]], nodes_by_id[args[2]]
        return "  let %s = Hto_rt_incr.where_scalar %s %s %s in" % (
            dst, _var(c.id), _var(a.id), _var(b.id)
        )

    raise emit.Unchecked("unsupported IR op `%s` in OCaml Incremental backend" % op)


def program(source, checked):
    ir_prog = ir.optimize(ir.lower(source, checked), keep_labels=False)
    nodes_by_id = ir_prog.node_map()

    stream_inputs = [
        _ml_ident(name) for name, nid in ir_prog.inputs if nodes_by_id[nid].kind == "stream"
    ]
    num_inputs = [
        _ml_ident(name) for name, nid in ir_prog.inputs if nodes_by_id[nid].kind == "num"
    ]
    features = [(_ml_ident(name), nid) for name, nid in ir_prog.features]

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
    ]
    for s in stream_inputs:
        lines.append("  ; %s_var : Hto_rt_incr.event list Incr.Var.t" % s)
    for fname, _ in features:
        lines.append("  ; %s_obs : Hto_rt_incr.event list Incr.Observer.t" % fname)
    lines.append("  }")
    lines.append("")

    create_args = " ".join("~%s" % n for n in num_inputs)
    if create_args:
        lines.append("let create %s () =" % create_args)
    else:
        lines.append("let create () =")
    lines.append("  let flush_var = Incr.Var.create false in")
    lines.append("  let flush = Incr.Var.watch flush_var in")
    for s in stream_inputs:
        lines.append("  let %s_var = Incr.Var.create [] in" % s)
    for node in ir_prog.nodes:
        lines.append(_emit_node(node, nodes_by_id))
    for fname, nid in features:
        lines.append("  let %s_obs = Incr.observe %s in" % (fname, _var(nid)))
    lines.append("  Incr.stabilize ();")
    lines.append("  { flush_var")
    for s in stream_inputs:
        lines.append("  ; %s_var" % s)
    for fname, _ in features:
        lines.append("  ; %s_obs" % fname)
    lines.append("  }")
    lines.append(";;")
    lines.append("")

    for s in stream_inputs:
        lines.append("let push_%s t ~ts value =" % s)
        lines.append("  Incr.Var.set t.%s_var [ { Hto_rt_incr.ts; value } ];" % s)
        for other in stream_inputs:
            if other != s:
                lines.append(
                    "  if not (List.is_empty (Incr.Var.value t.%s_var)) then Incr.Var.set t.%s_var [];"
                    % (other, other)
                )
        lines.append("  Incr.stabilize ()")
        lines.append(";;")
        lines.append("")

    lines.append("let flush t =")
    for s in stream_inputs:
        lines.append(
            "  if not (List.is_empty (Incr.Var.value t.%s_var)) then Incr.Var.set t.%s_var [];"
            % (s, s)
        )
    lines.append("  Incr.Var.set t.flush_var true;")
    lines.append("  Incr.stabilize ();")
    lines.append("  Incr.Var.set t.flush_var false")
    lines.append(";;")
    lines.append("")

    for fname, _ in features:
        lines.append(
            "let %s t : Hto_rt_incr.event list = Incr.Observer.value_exn t.%s_obs"
            % (fname, fname)
        )
        lines.append(";;")
    lines.append("")
    lines.append("let dispose t =")
    if features:
        for fname, _ in features:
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
