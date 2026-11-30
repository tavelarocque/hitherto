"""Compiled Rust code generator for Hitherto (`--backend rust`).

Lowers a type-checked Hitherto program through the optimizing SSA DAG IR
(`hitherto/ir.py`: constant/algebraic folding, global CSE, DCE) and emits
standalone zero-crate Rust code targeting `runtime/hto_rt.rs`.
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
    }
    if name in rust_kw or name.endswith("_"):
        return "r_" + name
    return name


def _rs_type(kind):
    return {
        "num": "f64",
        "stream": "&hto_rt::Stream",
        "panel": "&hto_rt::Panel",
        "universe": "&hto_rt::Universe",
    }[kind]


def _owned_type(kind):
    return {
        "num": "f64",
        "stream": "hto_rt::Stream",
        "panel": "hto_rt::Panel",
        "universe": "hto_rt::Universe",
    }[kind]


def _var(nid):
    return "v_%d" % nid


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
        return "    let %s = hto_rt::binop(&%s, &%s, '%s');" % (dst, _var(l.id), _var(r.id), bop)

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
        if a.kind == "panel":
            return '    let %s = hto_rt::each(&%s, |s| hto_rt::bar(s, %d_i64, "%s", "%s"));' % (
                dst, _var(a.id), w, how, stamp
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

    if op == "asof":
        a, b = nodes_by_id[args[0]], nodes_by_id[args[1]]
        direction = attrs["direction"]
        return '    let %s = hto_rt::asof(&%s, &%s, "%s");' % (dst, _var(a.id), _var(b.id), direction)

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

    if op == "fill":
        s, x = nodes_by_id[args[0]], nodes_by_id[args[1]]
        if x.kind == "num":
            if s.kind == "panel":
                return "    let %s = hto_rt::each(&%s, |s| hto_rt::fill_scalar(s, %s));" % (
                    dst, _var(s.id), _var(x.id)
                )
            return "    let %s = hto_rt::fill_scalar(&%s, %s);" % (dst, _var(s.id), _var(x.id))
        return "    let %s = hto_rt::fill_stream(&%s, &%s);" % (dst, _var(s.id), _var(x.id))

    if op == "present":
        return "    let %s = hto_rt::present(&%s);" % (dst, _var(args[0]))

    if op == "across":
        how = attrs["how"]
        return '    let %s = hto_rt::across_stream(&%s, &%s, "%s");' % (
            dst, _var(args[0]), _var(args[1]), how
        )

    raise emit.Unchecked("unsupported IR op `%s` in Rust backend" % op)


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
        "mod hto_rt;",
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
    for node in ir_prog.nodes:
        lines.append(_emit_node(node, nodes_by_id))
    lines.append("    Output {")
    for name, nid in ir_prog.features:
        lines.append("        %s: %s.clone()," % (_rs_ident(name), _var(nid)))
    for name, nid in ir_prog.labels:
        lines.append("        %s: %s.clone()," % (_rs_ident(name), _var(nid)))
    lines.append("    }")
    lines.append("}")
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
