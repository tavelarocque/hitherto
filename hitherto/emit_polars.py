"""Polars code generator for Hitherto.

Compiles a type-checked Hitherto program to Python using Polars
(`pl.DataFrame` with columns `ts` and `value` for a Stream, `dict[str,
pl.DataFrame]` for a Panel, and `dict[str, pl.Series]` for a Universe),
backed by `runtime/hto_rt_polars.py`.

The type checker and lag rules are identical to the pandas backend: any
program that reads the future is refused before code generation runs.
"""

import os

from . import checker, emit, lexer, parser
from .version import VERSION

GENERATED_WORDS = ("pl", "hto_rt_polars", "run")


def py_name(name):
    if name in emit.PYTHON_WORDS or name in GENERATED_WORDS or name.endswith("_"):
        return name + "_"
    return name


def reach_text(reach):
    if reach[0] == "sample":
        return emit.END
    if reach[0] == "moved":
        return "hto_rt_polars.later(%s, %d)" % (reach_text(reach[1]), reach[2])
    return 'hto_rt_polars.bar_end(%s, %d%s)' % (
        reach_text(reach[1]),
        reach[2],
        ', stamp="at_start"' if reach[3] else "",
    )


def bound_text(bound):
    if not bound:
        raise emit.Unchecked("a bar over a panel that has no rows to reach")
    if len(bound) == 1:
        return reach_text(bound[0])
    return "hto_rt_polars.latest(%s)" % ", ".join(reach_text(r) for r in bound)


def over(env, series, body):
    if emit.kind_of(env, series) == emit.PANEL:
        return "hto_rt_polars.each(%s, lambda %s: %s)" % (
            expr_at(env, series),
            emit.ONE,
            body(emit.ONE),
        )
    return body(expr_at(env, series))


def over2(env, a, b, body, reads=False):
    ka, kb = emit.kind_of(env, a), emit.kind_of(env, b)
    if emit.UNIVERSE in (ka, kb):
        raise emit.Unchecked("a universe used as a series")
    ea, eb = expr_at(env, a), expr_at(env, b)
    if ka == emit.PANEL and kb == emit.STREAM and reads:
        return "hto_rt_polars.beside(%s, %s, lambda %s, %s: %s)" % (
            ea, eb, emit.LEFT, emit.RIGHT, body(emit.LEFT, emit.RIGHT)
        )
    if (ka == emit.PANEL and kb in (emit.PANEL, emit.STREAM)) or (ka == emit.STREAM and kb == emit.PANEL):
        return "hto_rt_polars.pair(%s, %s, lambda %s, %s: %s)" % (
            ea, eb, emit.LEFT, emit.RIGHT, body(emit.LEFT, emit.RIGHT)
        )
    if ka == emit.PANEL:
        return "hto_rt_polars.each(%s, lambda %s: %s)" % (ea, emit.ONE, body(emit.ONE, eb))
    if kb == emit.PANEL:
        return "hto_rt_polars.each(%s, lambda %s: %s)" % (eb, emit.ONE, body(ea, emit.ONE))
    return body(ea, eb)


def expr_at(env, node):
    if node.kind == "number":
        return emit.number(node.text)
    if node.kind == "var":
        return py_name(node.text)
    if node.kind == "duration":
        raise emit.Unchecked("a duration used as a value")
    if node.kind == "call":
        return call(env, node)
    if node.kind == "neg":
        inner = node.children[0]
        k = emit.kind_of(env, inner)
        if k == emit.NUM:
            return "-(" + expr_at(env, inner) + ")"
        return over(env, inner, lambda s: "hto_rt_polars.neg(%s)" % s)
    left, right = node.children
    if emit.kind_of(env, left) == emit.NUM and emit.kind_of(env, right) == emit.NUM:
        return "(%s %s %s)" % (expr_at(env, left), node.text, expr_at(env, right))
    return over2(env, left, right, lambda x, y: 'hto_rt_polars.binop(%s, %s, "%s")' % (x, y, node.text))


def call(env, node):
    f, args = node.text, node.children
    known = env.known
    if f in ("shift", "lead") and len(args) == 2:
        ns = emit.duration_value(known, args[1])
        by = ns if f == "shift" else -ns
        if emit.kind_of(env, args[0]) == emit.UNIVERSE:
            return "hto_rt_polars.move(%s, %d)" % (expr_at(env, args[0]), by)
        return over(env, args[0], lambda s: "hto_rt_polars.shift(%s, %d)" % (s, by))
    if f == "rolling" and len(args) >= 4:
        w_ns = emit.duration_value(known, args[1])
        mode = emit.word(args[2])
        how = emit.word(args[3])
        least = emit.number(args[4].text) if len(args) == 5 and args[4].kind == "number" else "None"
        return over(
            env,
            args[0],
            lambda s: 'hto_rt_polars.rolling(%s, %d, "%s", "%s", %s)' % (s, w_ns, mode, how, least),
        )
    if f == "paired" and len(args) >= 5:
        w_ns = emit.duration_value(known, args[2])
        mode = emit.word(args[3])
        how = emit.word(args[4])
        least = emit.number(args[5].text) if len(args) == 6 and args[5].kind == "number" else "None"
        return over2(
            env,
            args[0],
            args[1],
            lambda a, b: 'hto_rt_polars.paired(%s, %s, %d, "%s", "%s", %s)' % (a, b, w_ns, mode, how, least),
        )
    if f == "bar" and len(args) >= 3:
        stamp = ', stamp="at_start"' if len(args) == 4 and emit.word(args[3]) == "at_start" else ""
        w_ns = emit.duration_value(known, args[1])
        how = emit.word(args[2])
        if emit.kind_of(env, args[0]) == emit.PANEL:
            env.uses_end = True
            return 'hto_rt_polars.bar_panel(%s, %d, "%s", until=%s%s)' % (
                expr_at(env, args[0]), w_ns, how, bound_text(emit.bound_of(env, args[0])), stamp
            )
        until = ""
        if emit.from_panel(env, args[0]):
            env.uses_end = True
            until = ", until=" + bound_text(emit.bound_of(env, args[0]))
        return 'hto_rt_polars.bar(%s, %d, "%s"%s%s)' % (expr_at(env, args[0]), w_ns, how, until, stamp)
    if f == "asof" and len(args) >= 2:
        direction = ', direction="forward"' if len(args) == 3 and emit.word(args[2]) == "forward" else ""
        return over2(
            env, args[0], args[1],
            lambda a, b: "hto_rt_polars.asof(%s, %s%s)" % (a, b, direction),
            reads=True,
        )
    if f in ("zscore", "minmax") and len(args) == 2:
        return over(env, args[0], lambda s: 'hto_rt_polars.%s(%s, "%s")' % (f, s, emit.word(args[1])))
    if f == "ewm" and len(args) == 3:
        h_ns = emit.duration_value(known, args[1])
        return over(env, args[0], lambda s: 'hto_rt_polars.ewm(%s, %d, "%s")' % (s, h_ns, emit.word(args[2])))
    if f in ("abs", "log", "exp", "sqrt", "sign") and len(args) == 1:
        return over(env, args[0], lambda s: 'hto_rt_polars.unary_math(%s, "%s")' % (s, f))
    if f in ("gt", "ge", "lt", "le", "eq", "ne") and len(args) == 2:
        return over2(env, args[0], args[1], lambda x, y: 'hto_rt_polars.cmp_op(%s, %s, "%s")' % (x, y, f))
    if f == "clip" and len(args) == 3:
        return "hto_rt_polars.clip(%s, %s, %s)" % (
            expr_at(env, args[0]), expr_at(env, args[1]), expr_at(env, args[2])
        )
    if f == "where" and len(args) == 3:
        return "hto_rt_polars.where(%s, %s, %s)" % (
            expr_at(env, args[0]), expr_at(env, args[1]), expr_at(env, args[2])
        )
    if f == "fill" and len(args) == 2:
        return over2(env, args[0], args[1], lambda s, x: "hto_rt_polars.fill(%s, %s)" % (s, x), reads=True)
    if f == "across" and len(args) == 3:
        return 'hto_rt_polars.across(%s, %s, "%s")' % (
            expr_at(env, args[0]), expr_at(env, args[1]), emit.word(args[2])
        )
    if f in ("present", "ever") and len(args) == 1:
        return "hto_rt_polars.%s(%s)" % (f, expr_at(env, args[0]))
    if f == "top" and len(args) == 2 and args[1].kind == "number":
        return "hto_rt_polars.top(%s, %s)" % (expr_at(env, args[0]), emit.number(args[1].text))
    raise emit.Unchecked("a call to `%s` in this form" % f)


HEADER = [
    "# change the .hto file and compile it again.",
    "#",
    "# Every feature below was type checked to depend only on data that was",
    "# available at or before its own timestamp, given the lags declared for",
    "# the inputs. Labels are allowed to look ahead.",
    "#",
    "# Polars backend: a stream is a pl.DataFrame with columns `ts` (Datetime[ns])",
    "# and `value` (Float64). A panel is a dict from symbol to such a DataFrame.",
    "# A universe is a dict from symbol to a sorted pl.Series of bar timestamps.",
    "import polars as pl",
    "",
    "import hto_rt_polars",
    "",
    "",
]


def program(source, checked):
    env = emit.Env()
    params, series_params, checks, body, freeable, features, labels = [], [], [], [], [], [], []

    def bind(name, value, reach, panel):
        if value[0] == "duration":
            return
        env.kinds[name] = value[0]
        env.bounds[name] = reach
        env.from_panel[name] = panel

    for decl, value in checked:
        name = decl["name"]
        if decl["word"] == "input":
            param = py_name(name)
            params.append(param)
            if value[0] in (emit.STREAM, emit.PANEL, emit.UNIVERSE):
                bar_arg = "None" if value[1] is None else str(value[1])
                checks.append(
                    '    %s = hto_rt_polars.as_%s("%s", %s, bar=%s)'
                    % (param, value[0], name, param, bar_arg)
                )
            if value[0] in (emit.STREAM, emit.PANEL):
                series_params.append(param)
            if value[0] in (emit.PANEL, emit.UNIVERSE):
                freeable.append(name)
            bind(name, value, [("sample",)] if value[0] in (emit.STREAM, emit.PANEL) else [], value[0] == emit.PANEL)
            continue
        node = decl["body"]
        if decl["word"] == "let" and value[0] == "duration":
            if node.kind == "duration":
                env.known[name] = node.value
            elif node.kind == "var" and node.text in env.known:
                env.known[name] = env.known[node.text]
            continue
        body.append(("    %s = %s" % (py_name(name), expr_at(env, node)), emit.used_vars(node)))
        if decl["word"] == "let" and value[0] in (emit.PANEL, emit.UNIVERSE):
            freeable.append(name)
        elif decl["word"] == "feature":
            features.append(name)
        elif decl["word"] == "label":
            labels.append(name)
        bind(name, value, emit.bound_of(env, node), emit.from_panel(env, node))

    def outputs(names):
        return "{" + ", ".join('"%s": %s' % (n, py_name(n)) for n in names) + "}"

    lines = ["# Generated by hitherto %s (polars backend) from %s. Do not edit this file:" % (VERSION, source)]
    lines += HEADER
    lines.append("def run(%s):" % ", ".join(params))
    if env.uses_end:
        lines.append("    %s = hto_rt_polars.end_of_sample(%s)" % (emit.END, ", ".join(series_params)))
    lines += checks + emit.with_frees(freeable, body)
    lines += [
        "    return {",
        '        "features": %s,' % outputs(features),
        '        "labels": %s,' % outputs(labels),
        "    }",
    ]
    return "\n".join(lines) + "\n"


def compile_text(src, source, base_dir=None, source_path=None):
    return program(
        source,
        checker.checked_program(parser.Parser(src).program(), base_dir=base_dir, source_path=source_path),
    )


def run(path):
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        return compile_text(src, os.path.basename(path), base_dir=os.path.dirname(os.path.abspath(path)), source_path=path), "", 0
    except (lexer.LexError, parser.SyntaxProblem, checker.CheckProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1
