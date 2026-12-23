"""Live streaming online code generator for Hitherto (`--backend stream`).

Compiles a type-checked Hitherto program to a zero-dependency, stateful,
tick-by-tick `StreamEngine` backed by `runtime/hto_rt_stream.py`.

Because the type checker guarantees every `feature` has lag <= 0, only
declarations reachable from `feature` outputs are emitted into the live
DAG. A `label`, which may look ahead, is there only if a feature is built
on it, and is never given out.
"""

import os

from . import checker, emit, ir, lexer, parser
from .version import VERSION

GENERATED_WORDS = ("hto_rt_stream", "StreamEngine", "run", "self", "engine", "features")


def py_name(name):
    if name in emit.PYTHON_WORDS or name in GENERATED_WORDS or name.endswith("_"):
        return name + "_"
    return name


def _reachable_from_features(checked):
    """Return the set of declaration names transitively needed by `feature` outputs."""
    deps = {}
    roots = []
    for decl, _ in checked:
        name = decl["name"]
        if decl["word"] == "input":
            deps[name] = set()
        else:
            deps[name] = set(emit.used_vars(decl["body"]))
            if decl["word"] == "feature":
                roots.append(name)
    needed = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur in needed:
            continue
        needed.add(cur)
        for dep in deps.get(cur, ()):
            if dep not in needed:
                stack.append(dep)
    return needed


class _Builder:
    def __init__(self, env):
        self.env = env
        self.lines = []
        self._counter = 0

    def fresh(self, prefix="_n"):
        name = "%s%d" % (prefix, self._counter)
        self._counter += 1
        return name

    def add(self, line):
        self.lines.append("        " + line)

    def build_unary(self, src_var, src_kind, stream_ctor):
        """Wire a unary stream operator, lifted over a panel if `src_kind == PANEL`."""
        out = self.fresh()
        if src_kind == emit.PANEL:
            self.add("%s = hto_rt_stream.PanelEachNode(%s, lambda: %s)" % (out, src_var, stream_ctor))
            return out, emit.PANEL
        self.add("%s = %s.connect(%s)" % (out, src_var, stream_ctor))
        return out, emit.STREAM

    def build_expr(self, node):
        """Emit DAG wiring for `node`, returning `(var_name_or_expr, kind)`."""
        if node.kind == "number":
            return emit.number(node.text), emit.NUM
        if node.kind == "var":
            name = node.text
            return py_name(name), self.env.kinds[name]
        if node.kind == "duration":
            raise emit.Unchecked("a duration used as a value")
        if node.kind == "neg":
            v, k = self.build_expr(node.children[0])
            if k == emit.NUM:
                return "-(%s)" % v, emit.NUM
            return self.build_unary(v, k, "hto_rt_stream.NegNode()")
        if node.kind == "call":
            return self.build_call(node)
        # Binary arithmetic: +, -, *, /
        op = node.text
        lv, lk = self.build_expr(node.children[0])
        rv, rk = self.build_expr(node.children[1])
        if lk == emit.NUM and rk == emit.NUM:
            return "(%s %s %s)" % (lv, op, rv), emit.NUM
        if rk == emit.NUM:
            return self.build_unary(lv, lk, 'hto_rt_stream.ScalarBinOpNode(%s, "%s", scalar_left=False)' % (rv, op))
        if lk == emit.NUM:
            return self.build_unary(rv, rk, 'hto_rt_stream.ScalarBinOpNode(%s, "%s", scalar_left=True)' % (lv, op))
        out = self.fresh()
        if lk == emit.STREAM and rk == emit.STREAM:
            self.add('%s = hto_rt_stream.BinaryAlignNode(%s, %s, "%s")' % (out, lv, rv, op))
            return out, emit.STREAM
        self.add(
            '%s = hto_rt_stream.PanelPairNode(%s, %s, "%s", "%s", lambda a, b: hto_rt_stream.BinaryAlignNode(a, b, "%s"), reads=False)'
            % (out, lv, rv, lk, rk, op)
        )
        return out, emit.PANEL

    def build_call(self, node):
        f, args = node.text, node.children
        known = self.env.known
        if f in ("shift", "lead") and len(args) == 2:
            ns = emit.duration_value(known, args[1])
            by = ns if f == "shift" else -ns
            v, k = self.build_expr(args[0])
            if k == emit.UNIVERSE:
                out = self.fresh()
                self.add("%s = hto_rt_stream.MoveUniverseNode(%s, %d)" % (out, v, by))
                return out, emit.UNIVERSE
            return self.build_unary(v, k, "hto_rt_stream.ShiftNode(%d)" % by)
        if f == "bar" and len(args) >= 3:
            w_ns = emit.duration_value(known, args[1])
            how = emit.word(args[2])
            stamp = "at_start" if len(args) == 4 and emit.word(args[3]) == "at_start" else "at_end"
            v, k = self.build_expr(args[0])
            # Every stream's bars, like a panel's, run on through quiet time
            # to their reach, once that time has passed (docs/53).
            bound = emit.from_sample(emit.bound_of(self.env, args[0]))
            reach = "None" if not bound else "lambda e: " + ir.render_reach(
                bound, "e",
                lambda t, by: "(%s + %d)" % (t, by),
                lambda t, w, at_start: "hto_rt_stream.reach_barred(%s, %d, %s)" % (t, w, at_start),
                lambda ts: "max(%s)" % ", ".join(ts),
            )
            ctor = 'hto_rt_stream.BarNode(%d, "%s", stamp="%s", extend_to_end=%s, reach=%s)' % (
                w_ns, how, stamp, bool(bound), reach)
            return self.build_unary(v, k, ctor)
        if f == "rolling" and len(args) >= 4:
            w_ns = emit.duration_value(known, args[1])
            mode = emit.word(args[2])
            how = emit.word(args[3])
            least = emit.number(args[4].text) if len(args) == 5 and args[4].kind == "number" else "None"
            v, k = self.build_expr(args[0])
            ctor = 'hto_rt_stream.RollingNode(%d, "%s", "%s", min_count=%s)' % (w_ns, mode, how, least)
            return self.build_unary(v, k, ctor)
        if f == "paired" and len(args) >= 5:
            w_ns = emit.duration_value(known, args[2])
            mode = emit.word(args[3])
            how = emit.word(args[4])
            least = emit.number(args[5].text) if len(args) == 6 and args[5].kind == "number" else "None"
            av, ak = self.build_expr(args[0])
            bv, bk = self.build_expr(args[1])
            make = 'hto_rt_stream.paired_node(%%s, %%s, %d, "%s", "%s", min_count=%s)' % (w_ns, mode, how, least)
            out = self.fresh()
            if ak == emit.STREAM and bk == emit.STREAM:
                self.add("%s = %s" % (out, make % (av, bv)))
                return out, emit.STREAM
            self.add(
                '%s = hto_rt_stream.PanelPairNode(%s, %s, "%s", "%s", lambda a, b: %s, reads=False)'
                % (out, av, bv, ak, bk, make % ("a", "b"))
            )
            return out, emit.PANEL
        if f == "asof" and len(args) >= 2:
            if len(args) == 3 and emit.word(args[2]) == "forward":
                raise emit.Unchecked("forward asof is not causal and cannot run in stream mode")
            av, ak = self.build_expr(args[0])
            bv, bk = self.build_expr(args[1])
            out = self.fresh()
            if ak == emit.STREAM and bk == emit.STREAM:
                self.add("%s = hto_rt_stream.AsofNode(%s, %s)" % (out, av, bv))
                return out, emit.STREAM
            self.add(
                '%s = hto_rt_stream.PanelPairNode(%s, %s, "%s", "%s", lambda a, b: hto_rt_stream.AsofNode(a, b), reads=%s)'
                % (out, av, bv, ak, bk, ak == emit.PANEL)
            )
            return out, emit.PANEL
        if f == "zscore" and len(args) == 2:
            mode = emit.word(args[1])
            if mode != "expanding":
                raise emit.Unchecked("full_sample zscore is not causal and cannot run in stream mode")
            v, k = self.build_expr(args[0])
            return self.build_unary(v, k, "hto_rt_stream.ExpandingZScoreNode()")
        if f == "minmax" and len(args) == 2:
            mode = emit.word(args[1])
            if mode != "expanding":
                raise emit.Unchecked("full_sample minmax is not causal and cannot run in stream mode")
            v, k = self.build_expr(args[0])
            return self.build_unary(v, k, "hto_rt_stream.ExpandingMinMaxNode()")
        if f == "ewm" and len(args) == 3:
            h_ns = emit.duration_value(known, args[1])
            how = emit.word(args[2])
            v, k = self.build_expr(args[0])
            return self.build_unary(v, k, 'hto_rt_stream.EwmNode(%d, "%s")' % (h_ns, how))
        if f in ("abs", "log", "exp", "sqrt", "sign") and len(args) == 1:
            v, k = self.build_expr(args[0])
            if k == emit.NUM:
                return 'hto_rt_stream.unary_math_scalar(%s, "%s")' % (v, f), emit.NUM
            return self.build_unary(v, k, 'hto_rt_stream.UnaryMathNode("%s")' % f)
        if f in ("gt", "ge", "lt", "le", "eq", "ne") and len(args) == 2:
            lv, lk = self.build_expr(args[0])
            rv, rk = self.build_expr(args[1])
            if lk == emit.NUM and rk == emit.NUM:
                return 'hto_rt_stream._binop(%s, %s, "%s")' % (lv, rv, f), emit.NUM
            if rk == emit.NUM:
                return self.build_unary(lv, lk, 'hto_rt_stream.ScalarBinOpNode(%s, "%s", scalar_left=False)' % (rv, f))
            if lk == emit.NUM:
                return self.build_unary(rv, rk, 'hto_rt_stream.ScalarBinOpNode(%s, "%s", scalar_left=True)' % (lv, f))
            out = self.fresh()
            if lk == emit.STREAM and rk == emit.STREAM:
                self.add('%s = hto_rt_stream.BinaryAlignNode(%s, %s, "%s")' % (out, lv, rv, f))
                return out, emit.STREAM
            self.add(
                '%s = hto_rt_stream.PanelPairNode(%s, %s, "%s", "%s", lambda a, b: hto_rt_stream.BinaryAlignNode(a, b, "%s"), reads=False)'
                % (out, lv, rv, lk, rk, f)
            )
            return out, emit.PANEL
        if f == "clip" and len(args) == 3:
            xv, xk = self.build_expr(args[0])
            lv, lk = self.build_expr(args[1])
            hv, hk = self.build_expr(args[2])
            if xk == emit.NUM and lk == emit.NUM and hk == emit.NUM:
                return "min(max(%s, %s), %s)" % (xv, lv, hv), emit.NUM
            if lk == emit.NUM and hk == emit.NUM:
                return self.build_unary(xv, xk, "hto_rt_stream.ClipScalarNode(%s, %s)" % (lv, hv))
            raise emit.Unchecked("stream clip currently requires scalar bounds")
        if f == "where" and len(args) == 3:
            cv, ck = self.build_expr(args[0])
            av, ak = self.build_expr(args[1])
            bv, bk = self.build_expr(args[2])
            if ck == emit.NUM and ak == emit.NUM and bk == emit.NUM:
                return "(%s if %s != 0.0 else %s)" % (av, cv, bv), emit.NUM
            if ak == emit.NUM and bk == emit.NUM:
                return self.build_unary(cv, ck, "hto_rt_stream.WhereScalarNode(%s, %s)" % (av, bv))
            if ck == emit.STREAM and ak in (emit.STREAM, emit.NUM) and bk in (emit.STREAM, emit.NUM):
                out = self.fresh()
                a_src = av if ak == emit.STREAM else "None"
                b_src = bv if bk == emit.STREAM else "None"
                a_sc = "None" if ak == emit.STREAM else av
                b_sc = "None" if bk == emit.STREAM else bv
                self.add(
                    "%s = hto_rt_stream.WhereAlignNode(%s, %s, %s, a_scalar=%s, b_scalar=%s)"
                    % (out, cv, a_src, b_src, a_sc, b_sc)
                )
                return out, emit.STREAM
            raise emit.Unchecked("stream where requires stream condition with stream or scalar branches")
        if f == "fill" and len(args) == 2:
            sv, sk = self.build_expr(args[0])
            xv, xk = self.build_expr(args[1])
            if xk == emit.NUM:
                return self.build_unary(sv, sk, "hto_rt_stream.FillScalarNode(%s)" % xv)
            out = self.fresh()
            if sk == emit.STREAM and xk == emit.STREAM:
                self.add("%s = hto_rt_stream.FillStreamNode(%s, %s)" % (out, sv, xv))
                return out, emit.STREAM
            self.add(
                '%s = hto_rt_stream.PanelPairNode(%s, %s, "%s", "%s", lambda a, b: hto_rt_stream.FillStreamNode(a, b), reads=%s)'
                % (out, sv, xv, sk, xk, sk == emit.PANEL)
            )
            return out, emit.PANEL
        if f == "present" and len(args) == 1:
            pv, _ = self.build_expr(args[0])
            out = self.fresh()
            self.add("%s = hto_rt_stream.PresentNode(%s)" % (out, pv))
            return out, emit.UNIVERSE
        if f == "top" and len(args) == 2 and args[1].kind == "number":
            pv, _ = self.build_expr(args[0])
            out = self.fresh()
            self.add("%s = hto_rt_stream.TopNode(%s, %s)" % (out, pv, emit.number(args[1].text)))
            return out, emit.UNIVERSE
        if f == "across" and len(args) == 3:
            pv, _ = self.build_expr(args[0])
            uv, _ = self.build_expr(args[1])
            how = emit.word(args[2])
            out = self.fresh()
            self.add('%s = hto_rt_stream.AcrossNode(%s, %s, "%s")' % (out, pv, uv, how))
            return out, emit.STREAM if how in ("count", "sum", "mean") else emit.PANEL
        raise emit.Unchecked("call `%s` is not supported in stream mode" % f)


HEADER = [
    "# change the .hto file and compile it again.",
    "#",
    "# Live streaming backend: zero external dependencies (stdlib only).",
    "# Every feature below was type checked to have lag <= 0, so it runs",
    "# incrementally tick-by-tick without seeing future events. Labels are",
    "# omitted because they are allowed to look ahead.",
    "import hto_rt_stream",
    "",
    "",
]


def program(source, checked):
    env = emit.Env()
    builder = _Builder(env)
    needed = _reachable_from_features(checked)
    all_params = []
    scalar_params = []
    replay_inputs = []

    for decl, value in checked:
        name = decl["name"]
        if decl["word"] == "input":
            p = py_name(name)
            all_params.append(p)
            env.kinds[name] = value[0]
            env.bounds[name] = [("sample",)] if value[0] in (emit.STREAM, emit.PANEL) else []
            if value[0] == emit.NUM:
                scalar_params.append(p)
            elif value[0] == emit.STREAM:
                bar_arg = "None" if value[1] is None else str(value[1])
                builder.add('%s = hto_rt_stream.StreamInput("%s", bar_ns=%s)' % (p, name, bar_arg))
                builder.add('self._stream_inputs["%s"] = %s' % (name, p))
                replay_inputs.append((name, p))
            elif value[0] == emit.PANEL:
                bar_arg = "None" if value[1] is None else str(value[1])
                builder.add('%s = hto_rt_stream.PanelInput("%s", bar_ns=%s)' % (p, name, bar_arg))
                builder.add('self._panel_inputs["%s"] = %s' % (name, p))
                replay_inputs.append((name, p))
            elif value[0] == emit.UNIVERSE:
                bar_arg = "None" if value[1] is None else str(value[1])
                builder.add('%s = hto_rt_stream.UniverseInput("%s", bar_ns=%s)' % (p, name, bar_arg))
                builder.add('self._universe_inputs["%s"] = %s' % (name, p))
                replay_inputs.append((name, p))
            continue

        node = decl["body"]
        if decl["word"] == "let" and value[0] == "duration":
            if node.kind == "duration":
                env.known[name] = node.value
            elif node.kind == "var" and node.text in env.known:
                env.known[name] = env.known[node.text]
            continue

        # A label no feature is built on is left out. One that is, such as a
        # `lead` shifted back again, is wired in and not given out.
        if name not in needed:
            env.kinds[name] = value[0]
            env.bounds[name] = emit.bound_of(env, node)
            continue

        var, kind = builder.build_expr(node)
        p = py_name(name)
        if var != p:
            builder.add("%s = %s" % (p, var))
        env.kinds[name] = kind
        env.bounds[name] = emit.bound_of(env, node)

        if decl["word"] == "feature":
            sink = builder.fresh("_sink")
            if kind == emit.PANEL:
                builder.add('%s = %s.connect(hto_rt_stream.PanelSink("%s"))' % (sink, p, name))
            else:
                builder.add('%s = %s.connect(hto_rt_stream.StreamSink("%s"))' % (sink, p, name))
            builder.add('self._feature_sinks["%s"] = %s' % (name, sink))

    lines = ["# Generated by hitherto %s (stream backend) from %s. Do not edit this file:" % (VERSION, source)]
    lines += HEADER
    init_sig = ", ".join(["self"] + scalar_params)
    lines.append("class StreamEngine(hto_rt_stream.BaseStreamEngine):")
    lines.append("    def __init__(%s):" % init_sig)
    lines.append("        hto_rt_stream.BaseStreamEngine.__init__(self)")
    lines += builder.lines
    lines.append("")
    lines.append("")
    lines.append("def run(%s):" % ", ".join(all_params))
    lines.append("    engine = StreamEngine(%s)" % ", ".join(scalar_params))
    replay_kwargs = ", ".join('"%s": %s' % (name, p) for name, p in replay_inputs)
    lines.append("    features = engine.replay(**{%s})" % replay_kwargs)
    lines.append('    return {"features": features, "labels": {}}')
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
