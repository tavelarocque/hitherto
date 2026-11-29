"""Static look-ahead linter for Python/pandas time-series code.

Hitherto's compiler checks programs written in `.hto`. This module applies
the same availability-lag model directly to Python source files using the
standard-library `ast` module (no extra dependencies).

Every tracked expression has a row-availability lag:
  * an integer `n`: `<= 0` means available at or before the current row,
    `n > 0` means it reads `n` rows into the future;
  * `FUTURE`: depends on the whole series or table, which no finite
    `.shift(k)` can repair.

Each positive or `FUTURE` lag carries the causes (exact `line:col`,
operation, and hint) that raised it, matching Hitherto's error format.
"""

import ast
import dataclasses

FUTURE = "future"

# Reductions that read the entire series when called directly on a Series
# or DataFrame along axis 0 (the time axis), rather than on a rolling,
# expanding, or ewm window.
WHOLE_SERIES_METHODS = frozenset({
    "min", "max", "mean", "std", "var", "median", "sum", "quantile",
    "skew", "kurt", "kurtosis", "rank", "idxmin", "idxmax", "nunique",
    "describe",
})

# NumPy whole-array reductions along axis 0 (or over the whole array).
NUMPY_WHOLE_FUNCS = frozenset({
    "min", "max", "mean", "std", "var", "median", "sum", "quantile",
    "percentile", "nanmin", "nanmax", "nanmean", "nanstd", "nanvar",
    "nanmedian", "nansum", "nanquantile", "nanpercentile", "argmin", "argmax",
})

# Window builders whose subsequent aggregations are causal (unless
# `center=True` or `label="left"` is passed).
CAUSAL_WINDOW_METHODS = frozenset({"rolling", "expanding", "ewm"})

# Methods that copy future observations backward into earlier gaps.
BACKFILL_METHODS = frozenset({"bfill", "backfill"})


@dataclasses.dataclass(frozen=True)
class Cause:
    line: int
    col: int
    what: str
    hint: str


@dataclasses.dataclass(frozen=True)
class LagVal:
    """Abstract availability value of a Python expression.

    kind is one of:
      "series"  a pandas Series, DataFrame, or derived value
      "window"  a Rolling, Expanding, EWM, or Resampler object
      "scalar"  a Python literal (number, string, container)
    """

    lag: object = 0  # int or FUTURE
    causes: tuple = ()
    kind: str = "series"

    @property
    def is_leaky(self):
        return self.lag == FUTURE or self.lag > 0


CLEAN = LagVal(0, (), "series")
SCALAR = LagVal(0, (), "scalar")


def lag_text(lag):
    if lag == FUTURE:
        return "future"
    if lag > 0:
        return "+%d row%s" % (lag, "" if lag == 1 else "s")
    return "%d rows" % lag


def _dedup_causes(causes):
    seen = set()
    out = []
    for c in causes:
        key = (c.line, c.col, c.what)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return tuple(out)


def _max_lag(a, b):
    """Combine two expressions: take the later lag and keep the causes of
    the later side (or both when equally late)."""
    if a.lag == FUTURE and b.lag == FUTURE:
        return LagVal(FUTURE, _dedup_causes(a.causes + b.causes), "series")
    if a.lag == FUTURE:
        return LagVal(FUTURE, a.causes, "series")
    if b.lag == FUTURE:
        return LagVal(FUTURE, b.causes, "series")
    if a.lag > b.lag:
        return LagVal(a.lag, a.causes, "series")
    if b.lag > a.lag:
        return LagVal(b.lag, b.causes, "series")
    return LagVal(a.lag, _dedup_causes(a.causes + b.causes), "series")


def _combine(vals):
    acc = CLEAN
    for v in vals:
        acc = _max_lag(acc, v)
    return acc


def _raise_lag(base, delta, cause, kind="series"):
    """Raise `base`'s lag by `delta` (an int > 0 or FUTURE) and record `cause`."""
    if base.lag == FUTURE:
        # Already unbounded: keep existing future causes plus another future cause.
        if delta == FUTURE:
            return LagVal(FUTURE, _dedup_causes(base.causes + (cause,)), kind)
        return LagVal(FUTURE, base.causes, kind)
    if delta == FUTURE:
        return LagVal(FUTURE, (cause,), kind)
    new_lag = base.lag + delta
    causes = _dedup_causes(base.causes + (cause,)) if new_lag > 0 else ()
    return LagVal(new_lag, causes, kind)


def _lower_lag(base, by):
    """Lower a finite lag by `by` (> 0). Cannot repair `FUTURE`."""
    if base.lag == FUTURE:
        return LagVal(FUTURE, base.causes, "series")
    new_lag = base.lag - by
    causes = base.causes if new_lag > 0 else ()
    return LagVal(new_lag, causes, "series")


def _const_int(node):
    """Return an integer literal (including unary `-n` or `+n`), or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _const_int(node.operand)
        return -inner if inner is not None else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd):
        return _const_int(node.operand)
    return None


def _const_str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _const_bool(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def _kw(call, name):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _is_cross_sectional_axis(call):
    """True when `axis=1` or `axis='columns'` is explicitly passed."""
    ax = _kw(call, "axis")
    if ax is None:
        return False
    return _const_int(ax) == 1 or _const_str(ax) == "columns"


def _col_key(node):
    """Return a hashable key for a DataFrame column target (`df['col']` or
    `df.loc[:, 'col']`), or None."""
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        col = _const_str(node.slice)
        if col is not None:
            return (node.value.id, col)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "loc"
        and isinstance(node.value.value, ast.Name)
        and isinstance(node.slice, ast.Tuple)
        and len(node.slice.elts) == 2
    ):
        col = _const_str(node.slice.elts[1])
        if col is not None:
            return (node.value.value.id, col)
    return None


@dataclasses.dataclass(frozen=True)
class Finding:
    path: str
    line: int
    col: int
    target: str
    lag: object  # int or FUTURE
    causes: tuple

    def format(self):
        lines = [
            "%s:%d:%d: error: %s reads the future (lag %s)"
            % (self.path, self.line, self.col, self.target, lag_text(self.lag))
        ]
        for c in self.causes:
            lines.append("  cause : %s at %d:%d" % (c.what, c.line, c.col))
            lines.append("  hint  : %s" % c.hint)
        return "\n".join(lines)


class _Linter:
    def __init__(self, path):
        self.path = path
        self.findings = []

    def _record(self, node, target, val):
        if val.is_leaky:
            self.findings.append(
                Finding(
                    path=self.path,
                    line=node.lineno,
                    col=node.col_offset + 1,
                    target=target,
                    lag=val.lag,
                    causes=val.causes,
                )
            )

    def lint_module(self, tree):
        self._lint_block(tree.body, env={}, top_level=True)
        return self.findings

    def _lint_block(self, stmts, env, top_level=False):
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_env = dict(env)
                for arg in stmt.args.args + stmt.args.posonlyargs + stmt.args.kwonlyargs:
                    fn_env[arg.arg] = CLEAN
                self._lint_block(stmt.body, fn_env, top_level=False)
            elif isinstance(stmt, ast.ClassDef):
                self._lint_block(stmt.body, dict(env), top_level=False)
            elif isinstance(stmt, ast.Assign):
                val = self._eval(stmt.value, env)
                for target in stmt.targets:
                    self._bind_target(stmt, target, val, env, top_level)
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                val = self._eval(stmt.value, env)
                self._bind_target(stmt, stmt.target, val, env, top_level)
            elif isinstance(stmt, ast.AugAssign):
                lhs = self._eval(stmt.target, env)
                rhs = self._eval(stmt.value, env)
                val = _max_lag(lhs, rhs)
                self._bind_target(stmt, stmt.target, val, env, top_level)
            elif isinstance(stmt, ast.Return) and stmt.value is not None:
                val = self._eval(stmt.value, env)
                self._record(stmt, "return value", val)
            elif isinstance(stmt, ast.If):
                env_then = dict(env)
                env_else = dict(env)
                self._lint_block(stmt.body, env_then, top_level=top_level)
                self._lint_block(stmt.orelse, env_else, top_level=top_level)
                for k in set(env_then) | set(env_else):
                    a = env_then.get(k, env.get(k, CLEAN))
                    b = env_else.get(k, env.get(k, CLEAN))
                    env[k] = _max_lag(a, b) if a.kind == b.kind else (a if a.is_leaky else b)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                self._lint_block(stmt.body, env, top_level=top_level)
                if hasattr(stmt, "orelse") and stmt.orelse:
                    self._lint_block(stmt.orelse, env, top_level=top_level)
            elif isinstance(stmt, ast.Try):
                self._lint_block(stmt.body, env, top_level=top_level)
                for handler in stmt.handlers:
                    self._lint_block(handler.body, dict(env), top_level=top_level)
                self._lint_block(stmt.orelse, env, top_level=top_level)
                self._lint_block(stmt.finalbody, env, top_level=top_level)

    def _bind_target(self, stmt, target, val, env, top_level):
        col_key = _col_key(target)
        if col_key is not None:
            env[col_key] = val
            self._record(stmt, "%s[%r]" % col_key, val)
            return
        if isinstance(target, ast.Name):
            env[target.id] = val
            if top_level and val.is_leaky:
                self._record(stmt, "variable `%s`" % target.id, val)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind_target(stmt, elt, val, env, top_level)

    def _eval(self, node, env):
        if isinstance(node, ast.Constant):
            return SCALAR
        if isinstance(node, ast.Name):
            return env.get(node.id, CLEAN)
        if isinstance(node, ast.UnaryOp):
            return self._eval(node.operand, env)
        if isinstance(node, ast.BinOp):
            return _max_lag(self._eval(node.left, env), self._eval(node.right, env))
        if isinstance(node, ast.BoolOp):
            return _combine(self._eval(v, env) for v in node.values)
        if isinstance(node, ast.Compare):
            vals = [self._eval(node.left, env)] + [self._eval(c, env) for c in node.comparators]
            return _combine(vals)
        if isinstance(node, ast.IfExp):
            return _combine([
                self._eval(node.test, env),
                self._eval(node.body, env),
                self._eval(node.orelse, env),
            ])
        if isinstance(node, ast.Subscript):
            col_key = _col_key(node)
            if col_key is not None and col_key in env:
                return env[col_key]
            base = self._eval(node.value, env)
            if isinstance(node.slice, ast.Slice):
                return base
            return _max_lag(base, self._eval(node.slice, env))
        if isinstance(node, ast.Attribute):
            return self._eval(node.value, env)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            if not node.elts:
                return SCALAR
            vals = [self._eval(e, env) for e in node.elts]
            if all(v.kind == "scalar" for v in vals):
                return SCALAR
            return _combine(vals)
        if isinstance(node, ast.Dict):
            vals = [self._eval(v, env) for v in node.values if v is not None]
            if not vals or all(v.kind == "scalar" for v in vals):
                return SCALAR
            return _combine(vals)
        if isinstance(node, ast.Call):
            return self._eval_call(node, env)
        return CLEAN

    def _eval_call(self, call, env):
        func = call.func
        arg_vals = [self._eval(a, env) for a in call.args]
        kw_vals = [self._eval(kw.value, env) for kw in call.keywords]

        # Method call: receiver.method(...)
        if isinstance(func, ast.Attribute):
            method = func.attr
            recv = self._eval(func.value, env)

            # pd.merge_asof(..., direction="forward" | "nearest")
            if method == "merge_asof":
                base = _combine(arg_vals + kw_vals)
                direction = _kw(call, "direction")
                dir_str = _const_str(direction) if direction is not None else None
                if dir_str in ("forward", "nearest"):
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'merge_asof(..., direction="%s")' % dir_str,
                        'use direction="backward" so each row only sees observations at or before its timestamp',
                    )
                    return _raise_lag(base, FUTURE, cause)
                return base

            # np.min(s), np.mean(s), etc.
            if (
                isinstance(func.value, ast.Name)
                and func.value.id in ("np", "numpy")
                and method in NUMPY_WHOLE_FUNCS
                and call.args
                and not _is_cross_sectional_axis(call)
            ):
                target = arg_vals[0]
                if target.kind != "scalar":
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        "whole-series %s.%s()" % (func.value.id, method),
                        "use a rolling or expanding %s instead of reducing over the whole series" % method,
                    )
                    return _raise_lag(target, FUTURE, cause)
                return SCALAR

            # pd.Series(data, ...) / pd.DataFrame(data, ...)
            if isinstance(func.value, ast.Name) and func.value.id in ("pd", "pandas") and method in ("Series", "DataFrame"):
                return _combine(arg_vals + kw_vals)

            # s.shift(k)
            if method == "shift":
                k_node = call.args[0] if call.args else _kw(call, "periods")
                k = _const_int(k_node) if k_node is not None else 1
                if k is None:
                    return recv
                if k < 0:
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        "shift(%d)" % k,
                        "use a positive shift, or compute this only as a training label",
                    )
                    return _raise_lag(recv, -k, cause)
                if k > 0:
                    return _lower_lag(recv, k)
                return recv

            # s.diff(k) / s.pct_change(k)
            if method in ("diff", "pct_change"):
                k_node = call.args[0] if call.args else _kw(call, "periods")
                k = _const_int(k_node) if k_node is not None else 1
                if k is not None and k < 0:
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        "%s(%d)" % (method, k),
                        "use positive periods; negative periods compare against future rows",
                    )
                    return _raise_lag(recv, -k, cause)
                return recv

            # s.rolling(w, ..., center=True) / expanding / ewm
            if method in CAUSAL_WINDOW_METHODS:
                if method == "rolling":
                    center = _kw(call, "center")
                    if center is not None and _const_bool(center) is True:
                        w_node = call.args[0] if call.args else _kw(call, "window")
                        w = _const_int(w_node) if w_node is not None else None
                        ahead = max(1, w // 2) if (w is not None and w > 0) else 1
                        cause = Cause(
                            call.lineno,
                            call.col_offset + 1,
                            "rolling(..., center=True)",
                            "remove center=True for a trailing window, or shift the result forward",
                        )
                        return _raise_lag(recv, ahead, cause, kind="window")
                return LagVal(recv.lag, recv.causes, "window")

            # s.resample(..., label="left")
            if method == "resample":
                label = _kw(call, "label")
                label_str = _const_str(label) if label is not None else None
                if label_str == "left":
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'resample(..., label="left")',
                        'use label="right" so each bar is stamped at its close, or shift forward by one bar',
                    )
                    return _raise_lag(recv, 1, cause, kind="window")
                return LagVal(recv.lag, recv.causes, "window")

            # s.groupby(...) -> treat as window so groupwise reductions aren't misflagged unless cross-time
            if method == "groupby":
                return LagVal(recv.lag, recv.causes, "window")

            # s.bfill() / s.backfill()
            if method in BACKFILL_METHODS:
                cause = Cause(
                    call.lineno,
                    call.col_offset + 1,
                    ".%s()" % method,
                    "use .ffill() instead of backward fill, which copies future values into past gaps",
                )
                return _raise_lag(recv, FUTURE, cause)

            # s.fillna(method="bfill" | "backfill")
            if method == "fillna":
                m_node = _kw(call, "method")
                m_str = _const_str(m_node) if m_node is not None else None
                if m_str in ("bfill", "backfill"):
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'fillna(method="%s")' % m_str,
                        'use .ffill() or fillna(0) instead of backward fill',
                    )
                    return _raise_lag(recv, FUTURE, cause)
                return _combine([recv] + arg_vals + kw_vals)

            # scaler.fit_transform(X)
            if method == "fit_transform":
                cause = Cause(
                    call.lineno,
                    call.col_offset + 1,
                    ".fit_transform(...)",
                    "fit on training data only and call .transform() out of sample, or use an expanding/rolling scaler",
                )
                return _raise_lag(_combine([recv] + arg_vals + kw_vals), FUTURE, cause)

            # Whole-series reductions on a Series/DataFrame (not on a Window, not axis=1)
            if method in WHOLE_SERIES_METHODS:
                if recv.kind == "window":
                    return LagVal(recv.lag, recv.causes, "series")
                if recv.kind == "scalar" or _is_cross_sectional_axis(call):
                    return recv
                cause = Cause(
                    call.lineno,
                    call.col_offset + 1,
                    "whole-series .%s()" % method,
                    "use .rolling(w).%s() or .expanding().%s() instead of .%s() over the whole series"
                    % (method, method, method),
                )
                return _raise_lag(recv, FUTURE, cause)

            # Any other method on a window (e.g. .apply, .agg, .count, .first, .last) returns a Series
            if recv.kind == "window":
                return LagVal(_combine([recv] + arg_vals + kw_vals).lag, _combine([recv] + arg_vals + kw_vals).causes, "series")

            # General method call: propagate any lag from receiver or arguments
            return _combine([recv] + arg_vals + kw_vals)

        # Bare function call: e.g. merge_asof(...) or helper(x)
        if isinstance(func, ast.Name):
            if func.id == "merge_asof":
                base = _combine(arg_vals + kw_vals)
                direction = _kw(call, "direction")
                dir_str = _const_str(direction) if direction is not None else None
                if dir_str in ("forward", "nearest"):
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'merge_asof(..., direction="%s")' % dir_str,
                        'use direction="backward" so each row only sees observations at or before its timestamp',
                    )
                    return _raise_lag(base, FUTURE, cause)
                return base
            if func.id in ("min", "max", "sum", "len", "abs", "round", "int", "float", "str", "bool"):
                # Built-in scalar functions: propagate lag only if an argument is leaky
                combined = _combine(arg_vals + kw_vals)
                return combined if combined.is_leaky else SCALAR
            return _combine(arg_vals + kw_vals)

        return _combine(arg_vals + kw_vals)


def lint(source, path="<python>"):
    """Analyze Python source text for pandas look-ahead leaks.
    Returns a list of `Finding` objects (empty when clean)."""
    if isinstance(source, bytes):
        source = source.decode("utf-8")
    tree = ast.parse(source, filename=path)
    return _Linter(path).lint_module(tree)


def lint_file(path):
    """Analyze a Python file for pandas look-ahead leaks."""
    with open(path, encoding="utf-8") as f:
        return lint(f.read(), path=str(path))


def run(path):
    """CLI entry point matching lexer/parser/checker/emit: returns
    (stdout_text, stderr_text, exit_code)."""
    try:
        findings = lint_file(path)
    except SyntaxError as err:
        return "", "%s:%d:%d: error: Python syntax error: %s\n" % (path, err.lineno or 1, err.offset or 1, err.msg), 1
    if not findings:
        return "%s: no look-ahead leaks found\n" % path, "", 0
    return "", "\n".join(f.format() for f in findings) + "\n", 1
