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
Same-file helper functions and methods are evaluated at their call sites
with caller arguments (bounded recursion), so lags propagate across
helpers and in-place DataFrame column mutations.
"""

import ast
import dataclasses
import fnmatch
import html as _html
import io
import json
import os
import re
import tokenize
import tomllib

from .version import VERSION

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
BACKFILL_METHODS = frozenset({"bfill", "backfill", "backward_fill", "interpolate"})

# Directories skipped during recursive directory linting.
SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".venv", "venv", "node_modules", "_build",
    ".mypy_cache", ".pytest_cache", "dist", "build", ".tox", ".eggs",
    ".ipynb_checkpoints",
})

MAX_CALL_DEPTH = 4

_IGNORE_COMMENT_RE = re.compile(r"#\s*hitherto\s*:\s*ignore\b", re.IGNORECASE)
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

LABEL_EXACT_NAMES = frozenset({
    "y", "target", "targets", "label", "labels", "outcome", "response",
})
LABEL_TOKENS = frozenset({
    "target", "targets", "label", "labels", "fwd", "forward",
    "future", "next", "horizon", "lead", "outcome",
})


def _ignored_lines(source):
    """Return the set of 1-indexed line numbers containing `# hitherto: ignore`."""
    lines = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT and _IGNORE_COMMENT_RE.search(tok.string):
                lines.add(tok.start[0])
    except tokenize.TokenError:
        pass
    return lines


def _is_label_name(name):
    """True when a column, variable, or function name follows common ML
    training-label conventions (e.g. `y`, `target`, `fwd_ret`, `future_mid`)."""
    if not name:
        return False
    low = name.lower()
    if low in LABEL_EXACT_NAMES:
        return True
    parts = [p for p in _CAMEL_RE.sub("_", name).lower().split("_") if p]
    if not parts:
        return False
    if parts[0] == "y" or parts[-1] == "y":
        return True
    return any(p in LABEL_TOKENS for p in parts)


NON_CHRONO_SPLITTERS = frozenset({
    "KFold",
    "StratifiedKFold",
    "ShuffleSplit",
    "StratifiedShuffleSplit",
    "RepeatedKFold",
    "RepeatedStratifiedKFold",
})

_MODULE_CACHE = {}


def _resolve_local_module(current_path, module_name, level):
    """Resolve a local same-repo Python module path for cross-file helper
    tracing. Returns an absolute `.py` path if found on disk, else None."""
    if not current_path or current_path.startswith("<") or not os.path.isfile(current_path):
        return None
    cur_dir = os.path.dirname(os.path.abspath(current_path))
    parts = [p for p in (module_name or "").split(".") if p]

    def _probe(base_dir):
        if not parts:
            return None
        cand = os.path.join(base_dir, *parts)
        if os.path.isfile(cand + ".py"):
            return os.path.abspath(cand + ".py")
        init_py = os.path.join(cand, "__init__.py")
        if os.path.isfile(init_py):
            return os.path.abspath(init_py)
        return None

    if level > 0:
        base = cur_dir
        for _ in range(level - 1):
            base = os.path.dirname(base)
        return _probe(base)

    base = cur_dir
    for _ in range(4):
        hit = _probe(base)
        if hit is not None:
            return hit
        if os.path.exists(os.path.join(base, ".git")):
            break
        parent = os.path.dirname(base)
        if parent == base:
            break
        base = parent
    return None


def _load_local_module(mod_path):
    """Parse and cache top-level functions and ignored lines for a local module."""
    try:
        st = os.stat(mod_path)
    except OSError:
        return {}, set()
    key = (mod_path, st.st_mtime_ns, st.st_size)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    try:
        with open(mod_path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src, filename=mod_path)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return {}, set()
    funcs = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[stmt.name] = stmt
    ignored = _ignored_lines(src)
    _MODULE_CACHE[key] = (funcs, ignored)
    return funcs, ignored


@dataclasses.dataclass(frozen=True)
class Cause:
    line: int
    col: int
    what: str
    hint: str
    file: str = ""


@dataclasses.dataclass(frozen=True)
class LagVal:
    """Abstract availability value of a Python expression.

    kind is one of:
      "series"     a pandas Series, DataFrame, or derived time-series value
      "window"     a Rolling, Expanding, EWM, or Resampler object
      "reduction"  a whole-series scalar reduction (e.g. s.min(), np.mean(s));
                   harmless as a summary metric, leaky once broadcast onto a
                   Series or assigned to a DataFrame column
      "scalar"     a Python literal (number, string, container)
    """

    lag: object = 0  # int or FUTURE
    causes: tuple = ()
    kind: str = "series"

    @property
    def is_leaky(self):
        return self.kind in ("series", "window") and (self.lag == FUTURE or self.lag > 0)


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


def _as_series(v):
    """Promote a whole-series reduction to a leaky series (used when broadcast
    onto a Series or assigned to a DataFrame column)."""
    if v.kind == "reduction":
        return LagVal(FUTURE, v.causes, "series")
    return v


def _max_lag(a, b):
    """Combine two expressions in an arithmetic/comparison operation.

    Combining a whole-series reduction with a Series broadcasts the scalar
    across every row, turning it into a `future` Series leak. Combining two
    reductions (or a reduction and a scalar) keeps it as a reduction.
    """
    if a.kind == "reduction" and b.kind == "reduction":
        return LagVal(FUTURE, _dedup_causes(a.causes + b.causes), "reduction")
    if a.kind == "reduction" and b.kind == "scalar":
        return a
    if b.kind == "reduction" and a.kind == "scalar":
        return b
    a, b = _as_series(a), _as_series(b)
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
    """Combine values across function arguments or container elements without
    broadcasting a summary reduction onto an unrelated series."""
    vals = list(vals)
    leaky = [v for v in vals if v.is_leaky]
    if leaky:
        acc = leaky[0]
        for v in leaky[1:]:
            acc = _max_lag(acc, v)
        return acc
    if vals and all(v.kind in ("scalar", "reduction") for v in vals):
        reds = [v for v in vals if v.kind == "reduction"]
        if reds:
            causes = ()
            for r in reds:
                causes += r.causes
            return LagVal(FUTURE, _dedup_causes(causes), "reduction")
        return SCALAR
    return CLEAN


def _raise_lag(base, delta, cause, kind="series"):
    """Raise `base`'s lag by `delta` (an int > 0 or FUTURE) and record `cause`."""
    if base.lag == FUTURE:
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
        return LagVal(FUTURE, base.causes, base.kind)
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
    """Return a hashable key for a DataFrame column target (`df['col']`,
    `self.df['col']`, or `df.loc[:, 'col']`), or None."""
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        col = _const_str(node.slice)
        if col is not None:
            return (node.value.id, col)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id in ("self", "cls")
    ):
        col = _const_str(node.slice)
        if col is not None:
            return ("%s.%s" % (node.value.value.id, node.value.attr), col)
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
            if c.file and c.file != self.path:
                lines.append("  cause : %s at %s:%d:%d" % (c.what, os.path.basename(c.file), c.line, c.col))
            else:
                lines.append("  cause : %s at %d:%d" % (c.what, c.line, c.col))
            lines.append("  hint  : %s" % c.hint)
        return "\n".join(lines)


def _param_names(fn_node, is_method=False):
    names = [a.arg for a in fn_node.args.posonlyargs + fn_node.args.args]
    if is_method and names and names[0] in ("self", "cls"):
        names = names[1:]
    return names


class _Linter:
    def __init__(self, path, ignored_lines=None, ignore_labels=False):
        self.path = path
        self.ignored_lines = ignored_lines or set()
        self.ignore_labels = ignore_labels
        self.findings = []
        self.functions = {}  # name -> FunctionDef (top-level)
        self.methods = {}  # (class_name, name) -> FunctionDef
        self.imported_functions = {}  # local_name -> (mod_path, fn_node, mod_fns, mod_ignored)
        self.imported_modules = {}  # local_alias -> (mod_path, mod_fns, mod_ignored)
        self._current_file = path
        self._current_class = None
        self._current_func = None
        self._class_attrs = {}
        self._class_cols = {}
        self._call_stack = []
        self._emitting = True

    def _node_ignored(self, node):
        if not self.ignored_lines:
            return False
        start = getattr(node, "lineno", None)
        if start is None:
            return False
        end = getattr(node, "end_lineno", start) or start
        return any(ln in self.ignored_lines for ln in range(start, end + 1))

    def _collect_defs(self, stmts, cls_name=None):
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if cls_name is None:
                    self.functions[stmt.name] = stmt
                else:
                    self.methods[(cls_name, stmt.name)] = stmt
            elif isinstance(stmt, ast.ClassDef):
                self._collect_defs(stmt.body, cls_name=stmt.name)

    def _collect_imports(self, stmts):
        for stmt in stmts:
            if isinstance(stmt, ast.ImportFrom):
                if stmt.module:
                    mod_path = _resolve_local_module(self.path, stmt.module, stmt.level)
                    if mod_path and os.path.abspath(mod_path) != os.path.abspath(self.path):
                        mod_fns, mod_ignored = _load_local_module(mod_path)
                        for alias in stmt.names:
                            if alias.name == "*":
                                for fname, fnode in mod_fns.items():
                                    self.imported_functions[fname] = (mod_path, fnode, mod_fns, mod_ignored)
                            elif alias.name in mod_fns:
                                local = alias.asname or alias.name
                                self.imported_functions[local] = (mod_path, mod_fns[alias.name], mod_fns, mod_ignored)
                else:
                    for alias in stmt.names:
                        mod_path = _resolve_local_module(self.path, alias.name, stmt.level)
                        if mod_path and os.path.abspath(mod_path) != os.path.abspath(self.path):
                            mod_fns, mod_ignored = _load_local_module(mod_path)
                            local = alias.asname or alias.name
                            self.imported_modules[local] = (mod_path, mod_fns, mod_ignored)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    mod_path = _resolve_local_module(self.path, alias.name, 0)
                    if mod_path and os.path.abspath(mod_path) != os.path.abspath(self.path):
                        mod_fns, mod_ignored = _load_local_module(mod_path)
                        local = alias.asname or alias.name.split(".")[0]
                        self.imported_modules[local] = (mod_path, mod_fns, mod_ignored)

    def _record(self, node, target, val, emit=True, label_name=None):
        if not (emit and val.is_leaky):
            return
        if self._node_ignored(node):
            return
        if self.ignore_labels and label_name is not None and _is_label_name(label_name):
            return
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
        self._collect_defs(tree.body)
        self._collect_imports(tree.body)
        self._lint_block(tree.body, env={}, top_level=True, emit=True, returns=None)
        return self.findings

    def _lint_block(self, stmts, env, top_level=False, emit=True, returns=None):
        prev_emitting = self._emitting
        self._emitting = emit
        try:
            self._lint_stmts(stmts, env, top_level=top_level, emit=emit, returns=returns)
        finally:
            self._emitting = prev_emitting

    def _lint_stmts(self, stmts, env, top_level=False, emit=True, returns=None):
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not emit:
                    continue
                fn_env = dict(env)
                for arg in stmt.args.args + stmt.args.posonlyargs + stmt.args.kwonlyargs:
                    fn_env[arg.arg] = CLEAN
                prev_fn = self._current_func
                self._current_func = stmt.name
                self._lint_block(stmt.body, fn_env, top_level=False, emit=True, returns=None)
                self._current_func = prev_fn
            elif isinstance(stmt, ast.ClassDef):
                if not emit:
                    continue
                prev_cls = self._current_class
                self._current_class = stmt.name
                self._lint_block(stmt.body, dict(env), top_level=False, emit=True, returns=None)
                self._current_class = prev_cls
            elif isinstance(stmt, ast.Assign):
                val = self._eval(stmt.value, env)
                for target in stmt.targets:
                    self._bind_target(stmt, target, val, env, top_level, emit)
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                val = self._eval(stmt.value, env)
                self._bind_target(stmt, stmt.target, val, env, top_level, emit)
            elif isinstance(stmt, ast.AugAssign):
                lhs = self._eval(stmt.target, env)
                rhs = self._eval(stmt.value, env)
                val = _max_lag(lhs, rhs)
                self._bind_target(stmt, stmt.target, val, env, top_level, emit)
            elif isinstance(stmt, ast.Return) and stmt.value is not None:
                val = self._eval(stmt.value, env)
                if returns is not None:
                    returns.append(val)
                self._record(stmt, "return value", val, emit=emit, label_name=self._current_func)
            elif isinstance(stmt, ast.Expr):
                # Evaluate expression statements (e.g. in-place helper calls like `add_cols(df)`).
                self._eval(stmt.value, env)
            elif isinstance(stmt, ast.If):
                env_then = dict(env)
                env_else = dict(env)
                self._lint_block(stmt.body, env_then, top_level=top_level, emit=emit, returns=returns)
                self._lint_block(stmt.orelse, env_else, top_level=top_level, emit=emit, returns=returns)
                for k in set(env_then) | set(env_else):
                    if isinstance(k, tuple) and k[0] == "__fitted__":
                        env[k] = env_then[k] if k in env_then else env_else[k]
                        continue
                    a = env_then.get(k, env.get(k, CLEAN))
                    b = env_else.get(k, env.get(k, CLEAN))
                    env[k] = _max_lag(a, b) if a.kind == b.kind else (a if a.is_leaky else b)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                self._lint_block(stmt.body, env, top_level=top_level, emit=emit, returns=returns)
                if hasattr(stmt, "orelse") and stmt.orelse:
                    self._lint_block(stmt.orelse, env, top_level=top_level, emit=emit, returns=returns)
            elif isinstance(stmt, ast.Try):
                self._lint_block(stmt.body, env, top_level=top_level, emit=emit, returns=returns)
                for handler in stmt.handlers:
                    self._lint_block(handler.body, dict(env), top_level=top_level, emit=emit, returns=returns)
                self._lint_block(stmt.orelse, env, top_level=top_level, emit=emit, returns=returns)
                self._lint_block(stmt.finalbody, env, top_level=top_level, emit=emit, returns=returns)

    def _bind_target(self, stmt, target, val, env, top_level, emit):
        col_key = _col_key(target)
        if col_key is not None:
            val = _as_series(val)
            env[col_key] = val
            if self._current_class is not None and col_key[0].startswith(("self.", "cls.")):
                self._class_cols[(self._current_class, col_key[0], col_key[1])] = val
            self._record(stmt, "%s[%r]" % col_key, val, emit=emit, label_name=col_key[1])
            return
        if (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id in ("self", "cls")
        ):
            env[("__attr__", target.value.id, target.attr)] = val
            if self._current_class is not None:
                self._class_attrs[(self._current_class, target.attr)] = val
            if val.is_leaky:
                self._record(stmt, "%s.%s" % (target.value.id, target.attr), val, emit=emit, label_name=target.attr)
            return
        if isinstance(target, ast.Name):
            env[target.id] = val
            if top_level and val.is_leaky:
                self._record(stmt, "variable `%s`" % target.id, val, emit=emit, label_name=target.id)
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._bind_target(stmt, elt, val, env, top_level, emit)

    def _eval_helper(
        self,
        fn_key,
        fn_node,
        is_method,
        call,
        arg_vals,
        kw_vals,
        env,
        helper_file=None,
        helper_fns=None,
        helper_ignored=None,
    ):
        """Evaluate a same-file or locally-imported helper function with the
        caller's actual arguments, propagating both its return lag and any
        in-place DataFrame column updates back to the caller."""
        if fn_key in self._call_stack or len(self._call_stack) >= MAX_CALL_DEPTH:
            return _combine(arg_vals + kw_vals)
        params = _param_names(fn_node, is_method=is_method)
        sub_env = {}
        param_to_caller_var = {}
        for idx, pname in enumerate(params):
            if idx < len(arg_vals):
                sub_env[pname] = arg_vals[idx]
                if isinstance(call.args[idx], ast.Name):
                    caller_var = call.args[idx].id
                    param_to_caller_var[pname] = caller_var
                    for k, v in env.items():
                        if isinstance(k, tuple) and k[0] == caller_var:
                            sub_env[(pname, k[1])] = v
            else:
                sub_env[pname] = CLEAN
        for kw, kval in zip(call.keywords, kw_vals):
            if kw.arg is not None:
                sub_env[kw.arg] = kval
                if isinstance(kw.value, ast.Name):
                    caller_var = kw.value.id
                    param_to_caller_var[kw.arg] = caller_var
                    for k, v in env.items():
                        if isinstance(k, tuple) and k[0] == caller_var:
                            sub_env[(kw.arg, k[1])] = v
        returns = []
        prev_file = self._current_file
        prev_fns = self.functions
        prev_ignored = self.ignored_lines
        if helper_file is not None:
            self._current_file = helper_file
            self.functions = helper_fns if helper_fns is not None else {}
            self.ignored_lines = helper_ignored if helper_ignored is not None else set()
        self._call_stack.append(fn_key)
        try:
            self._lint_block(fn_node.body, sub_env, top_level=False, emit=False, returns=returns)
        finally:
            self._call_stack.pop()
            self._current_file = prev_file
            self.functions = prev_fns
            self.ignored_lines = prev_ignored
        # Propagate any DataFrame columns assigned inside the helper back to caller_var.
        for k, v in sub_env.items():
            if isinstance(k, tuple) and k[0] in param_to_caller_var:
                env[(param_to_caller_var[k[0]], k[1])] = v
        if not returns:
            return CLEAN
        return _combine(returns)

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
            acc = self._eval(node.left, env)
            for c in node.comparators:
                acc = _max_lag(acc, self._eval(c, env))
            return acc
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
            if (
                col_key is not None
                and self._current_class is not None
                and (self._current_class, col_key[0], col_key[1]) in self._class_cols
            ):
                return self._class_cols[(self._current_class, col_key[0], col_key[1])]
            base = self._eval(node.value, env)
            if isinstance(node.slice, ast.Slice):
                return base
            return _max_lag(base, self._eval(node.slice, env))
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                akey = ("__attr__", node.value.id, node.attr)
                if akey in env:
                    return env[akey]
                if self._current_class is not None and (self._current_class, node.attr) in self._class_attrs:
                    return self._class_attrs[(self._current_class, node.attr)]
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

    def _raise_if_active(self, call, base, delta, cause, kind="series"):
        if call.lineno in self.ignored_lines:
            return LagVal(0, (), kind)
        if self._current_file and self._current_file != self.path and not cause.file:
            cause = dataclasses.replace(cause, file=self._current_file)
        return _raise_lag(base, delta, cause, kind)

    def _check_ml_split(self, call, name, env):
        """Check scikit-learn time-series split leakage: train_test_split
        without shuffle=False, fit(X) called before train_test_split(X, ...),
        and non-chronological splitters like KFold / ShuffleSplit."""
        if name == "train_test_split":
            shuffle_node = _kw(call, "shuffle")
            is_chrono = shuffle_node is not None and _const_bool(shuffle_node) is False
            if not is_chrono:
                cause = Cause(
                    call.lineno,
                    call.col_offset + 1,
                    "train_test_split(...) without shuffle=False",
                    "pass shuffle=False for chronological time-series splits, or use TimeSeriesSplit",
                )
                self._record(call, "train_test_split(...)", LagVal(FUTURE, (cause,), "series"), emit=self._emitting)
            for arg in call.args:
                if isinstance(arg, ast.Name) and ("__fitted__", arg.id) in env:
                    fit_line, fit_col, obj_name = env[("__fitted__", arg.id)]
                    cause = Cause(
                        fit_line,
                        fit_col,
                        "%s.fit(%s) before train_test_split" % (obj_name, arg.id),
                        "fit scalers and models only on the training split after train_test_split",
                    )
                    self._record(
                        call,
                        "train_test_split(%s, ...)" % arg.id,
                        LagVal(FUTURE, (cause,), "series"),
                        emit=self._emitting,
                    )
            return CLEAN
        if name in NON_CHRONO_SPLITTERS:
            cause = Cause(
                call.lineno,
                call.col_offset + 1,
                "%s(...)" % name,
                "use hitherto.PurgedSplit (or TimeSeriesSplit with a gap of at least the label horizon) instead of %s on time series" % name,
            )
            self._record(call, "%s(...)" % name, LagVal(FUTURE, (cause,), "series"), emit=self._emitting)
            return CLEAN
        return CLEAN

    def _eval_call(self, call, env):
        func = call.func
        arg_vals = [self._eval(a, env) for a in call.args]
        kw_vals = [self._eval(kw.value, env) for kw in call.keywords]

        # Method call: receiver.method(...)
        if isinstance(func, ast.Attribute):
            method = func.attr
            recv = self._eval(func.value, env)

            # Same-class helper method: self.helper(...) or cls.helper(...)
            if (
                self._current_class is not None
                and isinstance(func.value, ast.Name)
                and func.value.id in ("self", "cls")
                and (self._current_class, method) in self.methods
            ):
                m_key = (self._current_class, method)
                return self._eval_helper(m_key, self.methods[m_key], True, call, arg_vals, kw_vals, env)

            # Cross-file imported module helper: mod.helper(...)
            if isinstance(func.value, ast.Name) and func.value.id in self.imported_modules:
                mod_path, mod_fns, mod_ignored = self.imported_modules[func.value.id]
                if method in mod_fns:
                    return self._eval_helper(
                        ("ext", mod_path, method),
                        mod_fns[method],
                        False,
                        call,
                        arg_vals,
                        kw_vals,
                        env,
                        helper_file=mod_path,
                        helper_fns=mod_fns,
                        helper_ignored=mod_ignored,
                    )

            # ML splitters called as module.train_test_split(...) / module.KFold(...)
            if method == "train_test_split" or method in NON_CHRONO_SPLITTERS:
                return self._check_ml_split(call, method, env)

            # Polars pl.col("name") / pl.lit(x)
            if isinstance(func.value, ast.Name) and func.value.id in ("pl", "polars"):
                if method == "col" and call.args:
                    cname = _const_str(call.args[0])
                    if cname is not None and ("__pl_col__", cname) in env:
                        return env[("__pl_col__", cname)]
                    return CLEAN
                if method == "lit":
                    return _combine(arg_vals + kw_vals) if (arg_vals or kw_vals) else SCALAR

            # Polars df.with_columns(...)
            if method == "with_columns":
                df_name = func.value.id if isinstance(func.value, ast.Name) else "df"
                call_ignored = self._node_ignored(call)
                entries = []
                for arg in call.args:
                    if isinstance(arg, (ast.List, ast.Tuple)):
                        for elt in arg.elts:
                            entries.append((None, elt))
                    else:
                        entries.append((None, arg))
                for kw in call.keywords:
                    if kw.arg is not None:
                        entries.append((kw.arg, kw.value))
                for explicit_name, expr_node in entries:
                    col_name = explicit_name
                    if (
                        col_name is None
                        and isinstance(expr_node, ast.Call)
                        and isinstance(expr_node.func, ast.Attribute)
                        and expr_node.func.attr == "alias"
                        and expr_node.args
                    ):
                        col_name = _const_str(expr_node.args[0])
                    val = _as_series(self._eval(expr_node, env))
                    if col_name is not None:
                        env[("__pl_col__", col_name)] = val
                        env[(df_name, col_name)] = val
                    target_desc = "%s[%r]" % (df_name, col_name) if col_name is not None else "%s.with_columns(...)" % df_name
                    self._record(expr_node, target_desc, val, emit=(self._emitting and not call_ignored), label_name=col_name)
                return recv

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
                    return self._raise_if_active(call, base, FUTURE, cause)
                return base

            # Polars df.join_asof(..., strategy="forward" | "nearest")
            if method == "join_asof":
                base = _combine([recv] + arg_vals + kw_vals)
                strategy = _kw(call, "strategy")
                strat_str = _const_str(strategy) if strategy is not None else None
                if strat_str in ("forward", "nearest"):
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'join_asof(..., strategy="%s")' % strat_str,
                        'use strategy="backward" so each row only sees observations at or before its timestamp',
                    )
                    return self._raise_if_active(call, base, FUTURE, cause)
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
                    return self._raise_if_active(call, target, FUTURE, cause, kind="reduction")
                return SCALAR

            # pd.Series(data, ...) / pd.DataFrame(data, ...)
            if isinstance(func.value, ast.Name) and func.value.id in ("pd", "pandas") and method in ("Series", "DataFrame"):
                return _combine(arg_vals + kw_vals)

            # s.shift(k) (pandas `periods=` or Polars `n=`)
            if method == "shift":
                k_node = call.args[0] if call.args else (_kw(call, "periods") or _kw(call, "n"))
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
                    return self._raise_if_active(call, recv, -k, cause)
                if k > 0:
                    return _lower_lag(recv, k)
                return recv

            # s.diff(k) / s.pct_change(k) (pandas `periods=` or Polars `n=`)
            if method in ("diff", "pct_change"):
                k_node = call.args[0] if call.args else (_kw(call, "periods") or _kw(call, "n"))
                k = _const_int(k_node) if k_node is not None else 1
                if k is not None and k < 0:
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        "%s(%d)" % (method, k),
                        "use positive periods; negative periods compare against future rows",
                    )
                    return self._raise_if_active(call, recv, -k, cause)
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
                        return self._raise_if_active(call, recv, ahead, cause, kind="window")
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
                    return self._raise_if_active(call, recv, 1, cause, kind="window")
                return LagVal(recv.lag, recv.causes, "window")

            # s.groupby(...)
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
                return self._raise_if_active(call, recv, FUTURE, cause)

            # s.fillna(method="bfill" | "backfill")
            if method == "fillna":
                m_node = _kw(call, "method")
                m_str = _const_str(m_node) if m_node is not None else None
                if m_str in ("bfill", "backfill"):
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'fillna(method="%s")' % m_str,
                        "use .ffill() or fillna(0) instead of backward fill",
                    )
                    return self._raise_if_active(call, recv, FUTURE, cause)
                return _combine([recv] + arg_vals + kw_vals)

            # Polars expr.fill_null(strategy="backward")
            if method == "fill_null":
                s_node = _kw(call, "strategy")
                s_str = _const_str(s_node) if s_node is not None else None
                if s_str == "backward":
                    cause = Cause(
                        call.lineno,
                        call.col_offset + 1,
                        'fill_null(strategy="backward")',
                        'use strategy="forward" or a constant fill instead of backward fill',
                    )
                    return self._raise_if_active(call, recv, FUTURE, cause)
                return _combine([recv] + arg_vals + kw_vals)

            # scaler.fit(X): record fitted variable so a later train_test_split(X, ...) is caught
            if method == "fit" and call.args and isinstance(call.args[0], ast.Name):
                obj_name = func.value.id if isinstance(func.value, ast.Name) else "estimator"
                env[("__fitted__", call.args[0].id)] = (call.lineno, call.col_offset + 1, obj_name)
                return _combine([recv] + arg_vals + kw_vals)

            # scaler.fit_transform(X)
            if method == "fit_transform":
                cause = Cause(
                    call.lineno,
                    call.col_offset + 1,
                    ".fit_transform(...)",
                    "fit on training data only and call .transform() out of sample, or use an expanding/rolling scaler",
                )
                return self._raise_if_active(call, _combine([recv] + arg_vals + kw_vals), FUTURE, cause)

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
                return self._raise_if_active(call, recv, FUTURE, cause, kind="reduction")

            # Any other method on a window returns a Series
            if recv.kind == "window":
                combined = _combine([recv] + arg_vals + kw_vals)
                return LagVal(combined.lag, combined.causes, "series")

            # Scalar math on pure scalar arguments (e.g. np.sqrt(252), math.log(2))
            if (
                isinstance(func.value, ast.Name)
                and func.value.id in ("np", "numpy", "math")
                and (arg_vals or kw_vals)
                and all(v.kind == "scalar" for v in arg_vals + kw_vals)
            ):
                return SCALAR

            # General method call: propagate any lag from receiver or arguments
            return _combine([recv] + arg_vals + kw_vals)

        # Bare function call: same-file helper, cross-file helper, ML split, merge_asof, or general function
        if isinstance(func, ast.Name):
            if func.id in self.functions:
                return self._eval_helper(func.id, self.functions[func.id], False, call, arg_vals, kw_vals, env)
            if func.id in self.imported_functions:
                mod_path, fn_node, mod_fns, mod_ignored = self.imported_functions[func.id]
                return self._eval_helper(
                    ("ext", mod_path, fn_node.name),
                    fn_node,
                    False,
                    call,
                    arg_vals,
                    kw_vals,
                    env,
                    helper_file=mod_path,
                    helper_fns=mod_fns,
                    helper_ignored=mod_ignored,
                )
            if func.id == "train_test_split" or func.id in NON_CHRONO_SPLITTERS:
                return self._check_ml_split(call, func.id, env)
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
                    return self._raise_if_active(call, base, FUTURE, cause)
                return base
            if func.id in ("min", "max", "sum", "len", "abs", "round", "int", "float", "str", "bool"):
                combined = _combine(arg_vals + kw_vals)
                return combined if (combined.is_leaky or combined.kind == "reduction") else SCALAR
            return _combine(arg_vals + kw_vals)

        return _combine(arg_vals + kw_vals)


def lint(source, path="<python>", ignore_labels=False):
    """Analyze Python source text for pandas look-ahead leaks.
    Returns a list of `Finding` objects (empty when clean).

    Lines annotated with `# hitherto: ignore` are suppressed. When
    `ignore_labels=True`, assignments to label-named columns/variables
    (such as `fwd_ret`, `target`, `label`, `y`) are skipped, though
    downstream feature use of those columns is still flagged."""
    if isinstance(source, bytes):
        source = source.decode("utf-8")
    tree = ast.parse(source, filename=path)
    ignored = _ignored_lines(source)
    return _Linter(path, ignored_lines=ignored, ignore_labels=ignore_labels).lint_module(tree)


_PYTHON_CELL_MAGICS = frozenset({"%%time", "%%timeit", "%%capture", "%%prun", "%%debug"})


def _extract_notebook_source(raw_text):
    """Extract Python code cells from a Jupyter `.ipynb` JSON document,
    sanitizing IPython magics (`%...`, `!cmd`) while preserving per-cell
    line numbers. Returns `(stitched_source, line_map)` where `line_map`
    maps 1-based stitched line numbers to `(cell_index, cell_line_1based)`."""
    nb = json.loads(raw_text)
    stitched = []
    line_map = {}
    for cell_idx, cell in enumerate(nb.get("cells", [])):
        if cell.get("cell_type") != "code":
            continue
        src = cell.get("source", "")
        if isinstance(src, list):
            src = "".join(src)
        lines = src.splitlines()
        if not lines:
            continue
        first_stripped = lines[0].lstrip()
        if first_stripped.startswith("%%"):
            magic_head = first_stripped.split()[0]
            if magic_head not in _PYTHON_CELL_MAGICS:
                continue
            lines = ["# " + lines[0]] + lines[1:]
        for cell_line_no, line in enumerate(lines, start=1):
            stripped = line.lstrip()
            if stripped.startswith(("%", "!")):
                indent = line[: len(line) - len(stripped)]
                line = indent + "# " + stripped
            stitched.append(line)
            line_map[len(stitched)] = (cell_idx, cell_line_no)
    return "\n".join(stitched) + ("\n" if stitched else ""), line_map


def lint_notebook(path, ignore_labels=False):
    """Analyze a Jupyter notebook (`.ipynb`) across its code cells in order,
    reporting findings with exact `path#cell[N]:line:col` locations."""
    path_str = str(path)
    with open(path_str, encoding="utf-8") as f:
        raw = f.read()
    try:
        stitched, line_map = _extract_notebook_source(raw)
    except (json.JSONDecodeError, TypeError, AttributeError) as err:
        raise SyntaxError("invalid notebook JSON: %s" % err) from None
    if not stitched.strip():
        return []
    raw_findings = lint(stitched, path=path_str, ignore_labels=ignore_labels)
    base = os.path.basename(path_str)
    mapped = []
    for f in raw_findings:
        cell_idx, cell_line = line_map.get(f.line, (0, f.line))
        new_causes = []
        for c in f.causes:
            if not c.file or c.file == path_str:
                c_cell, c_line = line_map.get(c.line, (cell_idx, c.line))
                c_file = ("%s#cell[%d]" % (base, c_cell)) if c_cell != cell_idx else ""
                new_causes.append(dataclasses.replace(c, line=c_line, file=c_file))
            else:
                new_causes.append(c)
        mapped.append(
            Finding(
                path="%s#cell[%d]" % (path_str, cell_idx),
                line=cell_line,
                col=f.col,
                target=f.target,
                lag=f.lag,
                causes=tuple(new_causes),
            )
        )
    return mapped


def lint_file(path, ignore_labels=False):
    """Analyze a single Python file (`.py`) or Jupyter notebook (`.ipynb`)
    for look-ahead leaks."""
    path_str = str(path)
    if path_str.endswith(".ipynb"):
        return lint_notebook(path_str, ignore_labels=ignore_labels)
    with open(path_str, encoding="utf-8") as f:
        return lint(f.read(), path=path_str, ignore_labels=ignore_labels)


def load_config(start_path=None):
    """Load `[tool.hitherto]` configuration from the nearest `pyproject.toml`
    walking upward from `start_path`. Returns a dict with optional keys:
    `ignore_labels` (bool), `exclude` (list[str]), and `format` (str)."""
    cur = os.path.abspath(str(start_path)) if start_path else os.getcwd()
    if os.path.isfile(cur):
        cur = os.path.dirname(cur)
    while True:
        cand = os.path.join(cur, "pyproject.toml")
        if os.path.isfile(cand):
            try:
                with open(cand, "rb") as f:
                    data = tomllib.load(f)
                section = data.get("tool", {}).get("hitherto", {})
                if isinstance(section, dict) and section:
                    cfg = {}
                    if "ignore_labels" in section:
                        cfg["ignore_labels"] = bool(section["ignore_labels"])
                    elif "ignore-labels" in section:
                        cfg["ignore_labels"] = bool(section["ignore-labels"])
                    if "exclude" in section and isinstance(section["exclude"], list):
                        cfg["exclude"] = [str(x) for x in section["exclude"]]
                    if "format" in section and section["format"] in ("text", "json", "sarif", "html"):
                        cfg["format"] = str(section["format"])
                    return cfg
            except (OSError, tomllib.TOMLDecodeError):
                return {}
        if os.path.exists(os.path.join(cur, ".git")):
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return {}


def _is_excluded(rel_path, name, excludes):
    for pat in excludes:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_path, pat) or fnmatch.fnmatch(rel_path.replace("\\", "/"), pat):
            return True
    return False


def _iter_python_files(root, exclude=None):
    excludes = list(exclude or [])
    if os.path.isfile(root):
        yield str(root)
        return
    base = os.path.abspath(str(root))
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(os.path.abspath(dirpath), base)
        kept_dirs = []
        for d in sorted(dirnames):
            if d in SKIP_DIRS or d.startswith("."):
                continue
            rel_d = d if rel_dir == "." else os.path.join(rel_dir, d)
            if _is_excluded(rel_d, d, excludes):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            if fname.endswith((".py", ".ipynb")):
                rel_f = fname if rel_dir == "." else os.path.join(rel_dir, fname)
                if _is_excluded(rel_f, fname, excludes):
                    continue
                yield os.path.join(dirpath, fname)


def lint_path(path, ignore_labels=False, exclude=None):
    """Analyze a Python file or recursively analyze all `.py`/`.ipynb` files under a
    directory, skipping `.git`, `__pycache__`, `.venv`, `_build`, and configured
    exclusions. Returns a list of `Finding` objects."""
    findings = []
    for fpath in _iter_python_files(str(path), exclude=exclude):
        findings.extend(lint_file(fpath, ignore_labels=ignore_labels))
    return findings


def format_json(findings, errors=None):
    """Render findings and syntax errors as a JSON string."""
    payload = {
        "tool": "hitherto",
        "version": VERSION,
        "findings": [
            {
                "path": f.path,
                "line": f.line,
                "col": f.col,
                "target": f.target,
                "lag": f.lag,
                "lag_text": lag_text(f.lag),
                "causes": [
                    {"line": c.line, "col": c.col, "what": c.what, "hint": c.hint}
                    for c in f.causes
                ],
            }
            for f in findings
        ],
        "errors": list(errors or []),
    }
    return json.dumps(payload, indent=2) + "\n"


def format_sarif(findings, errors=None):
    """Render findings as a SARIF 2.1.0 JSON string for GitHub Code Scanning
    and editor diagnostics."""
    rules = [
        {
            "id": "HTO001",
            "name": "LookAheadFinite",
            "shortDescription": {"text": "Finite look-ahead bias in time-series expression"},
        },
        {
            "id": "HTO002",
            "name": "LookAheadWholeSeries",
            "shortDescription": {"text": "Whole-series look-ahead bias in time-series expression"},
        },
        {
            "id": "HTO000",
            "name": "PythonSyntaxError",
            "shortDescription": {"text": "Python syntax error while parsing file"},
        },
    ]
    results = []
    for f in findings:
        rule_id = "HTO002" if f.lag == FUTURE else "HTO001"
        parts = ["%s reads the future (lag %s)" % (f.target, lag_text(f.lag))]
        for c in f.causes:
            parts.append("cause: %s at %d:%d (%s)" % (c.what, c.line, c.col, c.hint))
        results.append({
            "ruleId": rule_id,
            "level": "error",
            "message": {"text": "; ".join(parts)},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": f.path.replace("\\", "/")},
                        "region": {"startLine": f.line, "startColumn": f.col},
                    }
                }
            ],
        })
    for err in errors or []:
        results.append({
            "ruleId": "HTO000",
            "level": "error",
            "message": {"text": err},
        })
    sarif = {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "hitherto",
                        "version": VERSION,
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, indent=2) + "\n"


def format_html(findings, errors=None, scanned_files=None):
    """Render findings and syntax errors as a standalone dark-mode HTML audit report."""
    errors = list(errors or [])
    n_finite = sum(1 for f in findings if f.lag != FUTURE)
    n_future = sum(1 for f in findings if f.lag == FUTURE)
    n_files = len(scanned_files) if scanned_files is not None else len({f.path for f in findings})
    status_badge = (
        '<span class="badge clean">CLEAN</span>'
        if (not findings and not errors)
        else '<span class="badge fail">%d LEAK%s FOUND</span>' % (len(findings), "" if len(findings) == 1 else "S")
    )
    rows = []
    for f in findings:
        rule_id = "HTO002" if f.lag == FUTURE else "HTO001"
        cause_html = "<br>".join(
            "<strong>%s</strong> (%s:%d:%d) &rarr; %s"
            % (
                _html.escape(c.what),
                _html.escape(os.path.basename(c.file) if c.file else os.path.basename(f.path)),
                c.line,
                c.col,
                _html.escape(c.hint),
            )
            for c in f.causes
        )
        rows.append(
            "<tr><td><code>%s</code></td><td><code>%s:%d:%d</code></td><td><code>%s</code></td>"
            "<td><code>%s</code></td><td>%s</td></tr>"
            % (
                rule_id,
                _html.escape(f.path),
                f.line,
                f.col,
                _html.escape(f.target),
                _html.escape(lag_text(f.lag)),
                cause_html,
            )
        )
    for err in errors:
        rows.append(
            "<tr><td><code>HTO000</code></td><td colspan='4'><code>%s</code></td></tr>"
            % _html.escape(err)
        )
    table_body = "\n".join(rows) if rows else "<tr><td colspan='5' style='color:#6ee7b7'>No look-ahead leaks detected.</td></tr>"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Hitherto Look-Ahead Audit Report</title><style>"
        "body{margin:0;background:#0a0a0a;color:#ededed;font-family:ui-sans-serif,system-ui,sans-serif;padding:32px}"
        ".wrap{max-width:1100px;margin:0 auto}"
        "h1{margin:0 0 8px;font-size:24px;font-weight:600}"
        ".sub{color:#8a8a8a;font-size:13px;margin:0 0 24px}"
        ".badge{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;margin-left:10px}"
        ".clean{background:#064e3b;color:#6ee7b7}.fail{background:#7f1d1d;color:#fca5a5}"
        ".kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:24px}"
        ".kpi{background:#121212;border:1px solid #262626;border-radius:12px;padding:16px}"
        ".kpi .v{font-size:26px;font-weight:600;font-family:ui-monospace,monospace}"
        ".kpi .l{font-size:12px;color:#8a8a8a;margin-top:4px}"
        "table{width:100%%;border-collapse:collapse;background:#121212;border:1px solid #262626;border-radius:12px;overflow:hidden;font-size:13px}"
        "th{text-align:left;padding:12px 14px;background:#181818;color:#a1a1a1;font-size:11px;text-transform:uppercase;letter-spacing:.06em}"
        "td{padding:12px 14px;border-top:1px solid #222;vertical-align:top;line-height:1.5}"
        "code{font-family:ui-monospace,monospace;font-size:12px;color:#fcd34d}"
        "</style></head><body><div class='wrap'>"
        "<h1>Hitherto Look-Ahead Audit %s</h1>"
        "<p class='sub'>Generated by hitherto %s</p>"
        "<div class='kpis'>"
        "<div class='kpi'><div class='v'>%d</div><div class='l'>Files Scanned</div></div>"
        "<div class='kpi'><div class='v'>%d</div><div class='l'>Finite Leaks (HTO001)</div></div>"
        "<div class='kpi'><div class='v'>%d</div><div class='l'>Whole-Series Leaks (HTO002)</div></div>"
        "<div class='kpi'><div class='v'>%d</div><div class='l'>Syntax Errors (HTO000)</div></div>"
        "</div>"
        "<table><thead><tr><th>Rule</th><th>Location</th><th>Target</th><th>Lag</th><th>Cause &amp; Fix</th></tr></thead>"
        "<tbody>%s</tbody></table></div></body></html>\n"
        % (status_badge, _html.escape(VERSION), n_files, n_finite, n_future, len(errors), table_body)
    )


def run(paths, ignore_labels=None, fmt=None):
    """CLI entry point matching lexer/parser/checker/emit: returns
    (stdout_text, stderr_text, exit_code). Accepts a single `.py`/`.ipynb` file,
    a directory, or a sequence of files/directories. Reads `[tool.hitherto]`
    defaults from `pyproject.toml` when CLI flags are not explicitly passed."""
    if isinstance(paths, (str, os.PathLike)):
        path_list = [str(paths)]
    else:
        path_list = [str(p) for p in paths]
    cfg = load_config(path_list[0] if path_list else None)
    eff_ignore_labels = cfg.get("ignore_labels", False) if ignore_labels is None else ignore_labels
    eff_fmt = cfg.get("format", "text") if fmt is None else fmt
    excludes = cfg.get("exclude", [])
    files = []
    for p in path_list:
        files.extend(_iter_python_files(p, exclude=excludes))
    findings = []
    errors = []
    for fpath in files:
        try:
            findings.extend(lint_file(fpath, ignore_labels=eff_ignore_labels))
        except SyntaxError as err:
            errors.append(
                "%s:%d:%d: error: Python syntax error: %s"
                % (fpath, err.lineno or 1, err.offset or 1, err.msg)
            )
    code = 0 if (not findings and not errors) else 1
    if eff_fmt == "json":
        return format_json(findings, errors=errors), "", code
    if eff_fmt == "sarif":
        return format_sarif(findings, errors=errors), "", code
    if eff_fmt == "html":
        return format_html(findings, errors=errors, scanned_files=files), "", code
    if code == 0:
        if len(path_list) == 1 and os.path.isfile(path_list[0]):
            return "%s: no look-ahead leaks found\n" % path_list[0], "", 0
        label = path_list[0] if len(path_list) == 1 else "hitherto"
        return "%s: scanned %d Python file%s, no look-ahead leaks found\n" % (
            label, len(files), "" if len(files) == 1 else "s"
        ), "", 0
    lines = errors + [f.format() for f in findings]
    return "", "\n".join(lines) + "\n", 1
