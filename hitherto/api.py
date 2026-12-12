"""What a program that uses the compiler calls: `compile`, `check` and
the `Program` that `compile` returns."""

import builtins
import os
import sys

from . import checker as _check
from . import emit as _emit
from . import emit_cpp as _emit_cpp
from . import emit_ocaml as _emit_ocaml
from . import emit_polars as _emit_polars
from . import emit_rust as _emit_rust
from . import emit_stream as _emit_stream
from . import ir as _ir
from . import lexer as _lexer
from . import linter as _lint
from . import parser as _parser
from . import splits as _splits
from . import support as _support

Finding = _lint.Finding
format_html = _lint.format_html
format_json = _lint.format_json
format_sarif = _lint.format_sarif
lint = _lint.lint
lint_file = _lint.lint_file
lint_notebook = _lint.lint_notebook
lint_path = _lint.lint_path
load_config = _lint.load_config
LeakySplit = _splits.LeakySplit
PurgedSplit = _splits.PurgedSplit
frame = _splits.frame
reach = _splits.reach


class CompileError(Exception):
    """A program the compiler refuses. Its text is what the command line
    prints: `name:line:col: error: message`, with the cause and the hint
    on the lines after it when there are any.

    `line` and `col` count from one, as the command line's do."""

    def __init__(self, name, line, col, message):
        super().__init__("%s:%d:%d: error: %s" % (name, line, col, message))
        self.name = name
        self.line = line
        self.col = col
        self.message = message


def _as_bytes_seen(source):
    """The program as the compiler reads it: one character for each byte.
    The OCaml compiler reads a file as bytes, and positions in its
    messages count bytes. Text is taken as UTF-8."""
    if isinstance(source, bytes):
        return source.decode("latin-1")
    if isinstance(source, str):
        return source.encode("utf-8").decode("latin-1")
    raise TypeError("a program is text or bytes, and this is a %s" % type(source).__name__)


def _checked(source, name, base_dir=None, source_path=None):
    try:
        decls = _parser.Parser(_as_bytes_seen(source)).program()
        return _check.checked_program(decls, base_dir=base_dir, source_path=source_path)
    except (_lexer.LexError, _parser.SyntaxProblem, _check.CheckProblem) as problem:
        raise CompileError(name, problem.line, problem.col, problem.message) from None


def check(source, name="<program>", base_dir=None):
    """Type check a program without generating anything. Returns one
    (keyword, name, type) for each declaration, the type as text, such as
    ("feature", "ret", "Stream[bar 1s, lag 0ms]"). Raises CompileError
    for a program that is refused."""
    return [
        (decl["word"], decl["name"], _check.type_text(value))
        for decl, value in _checked(source, name, base_dir=base_dir)
    ]


def compile(source, name="<program>", backend="pandas", base_dir=None):  # noqa: A001
    """Compile a program given as text. Returns a `Program`. Raises
    CompileError for a program that is refused, and then nothing has been
    generated. `name` is what messages and the generated code call the
    program. `backend` is `"pandas"` (default), `"polars"`, `"stream"`, `"rust"`, `"ocaml"`, or `"cpp"`."""
    if backend not in ("pandas", "polars", "stream", "rust", "ocaml", "cpp"):
        raise ValueError("unknown backend %r: use 'pandas', 'polars', 'stream', 'rust', 'ocaml', or 'cpp'" % (backend,))
    checked = _checked(source, name, base_dir=base_dir)
    found = _support.first_unsupported(_as_bytes_seen(source), backend, base_dir=base_dir)
    if found:
        line, col, what = found
        raise CompileError(name, line, col, _support.message(backend, what))
    emitter = {
        "pandas": _emit,
        "polars": _emit_polars,
        "stream": _emit_stream,
        "rust": _emit_rust,
        "ocaml": _emit_ocaml,
        "cpp": _emit_cpp,
    }[backend]
    return Program(name, checked, emitter.program(os.path.basename(name), checked), backend=backend)


def compile_file(path, backend="pandas"):
    """Compile the program in a file."""
    abs_path = os.path.abspath(str(path))
    with open(abs_path, "rb") as f:
        raw = f.read()
    if backend not in ("pandas", "polars", "stream", "rust", "ocaml", "cpp"):
        raise ValueError("unknown backend %r: use 'pandas', 'polars', 'stream', 'rust', 'ocaml', or 'cpp'" % (backend,))
    checked = _checked(raw, str(path), base_dir=os.path.dirname(abs_path), source_path=abs_path)
    found = _support.first_unsupported(
        _as_bytes_seen(raw), backend, base_dir=os.path.dirname(abs_path), source_path=abs_path
    )
    if found:
        line, col, what = found
        raise CompileError(str(path), line, col, _support.message(backend, what))
    emitter = {
        "pandas": _emit,
        "polars": _emit_polars,
        "stream": _emit_stream,
        "rust": _emit_rust,
        "ocaml": _emit_ocaml,
        "cpp": _emit_cpp,
    }[backend]
    return Program(str(path), checked, emitter.program(os.path.basename(str(path)), checked), backend=backend)


def _find_the_runtime(backend="pandas"):
    """The generated code imports `hto_rt`, `hto_rt_polars`, or
    `hto_rt_stream`. Installed with pip it is on the path already. Run
    from a copy of the repository it is in the folder `runtime` beside
    this package, and that folder is added."""
    mod_name = {"pandas": "hto_rt", "polars": "hto_rt_polars", "stream": "hto_rt_stream"}[backend]
    try:
        __import__(mod_name)
    except ModuleNotFoundError as missing:
        if missing.name != mod_name:
            raise  # runtime found, and something it needs was not: pandas or polars
        beside = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime")
        if not os.path.exists(os.path.join(beside, mod_name + ".py")):
            raise
        sys.path.insert(0, beside)


class Program:
    """A compiled program.

    python    the generated module, as text
    inputs    the names of its inputs, in the order they were declared
    features  the names of its features, in order
    labels    the names of its labels, in order
    types     the checked type of every name, as text

    `run` runs it on pandas data and needs pandas. Everything else,
    compiling included, does not."""

    def __init__(self, name, checked, python, backend="pandas"):
        self.name = name
        self.python = python
        self.backend = backend
        self.inputs = [decl["name"] for decl, _ in checked if decl["word"] == "input"]
        self.features = [decl["name"] for decl, _ in checked if decl["word"] == "feature"]
        self.labels = [decl["name"] for decl, _ in checked if decl["word"] == "label"]
        self.types = {decl["name"]: _check.type_text(value) for decl, value in checked}
        self._checked = checked
        self._function = None
        self._namespace = None

    def _load(self):
        if self._namespace is None:
            _find_the_runtime(self.backend)
            namespace = {}
            exec(builtins.compile(self.python, "<hitherto: %s>" % self.name, "exec"), namespace)
            self._namespace = namespace
            self._function = namespace["run"]
        return self._namespace

    def stream(self, /, **scalars):
        """Instantiate a live `StreamEngine` for programs compiled with `backend='stream'`."""
        if self.backend != "stream":
            raise TypeError("Program.stream() requires backend='stream', got %r" % (self.backend,))
        return self._load()["StreamEngine"](**scalars)

    def __repr__(self):
        return "<hitherto.Program %s: %d inputs, %d features, %d labels>" % (
            self.name, len(self.inputs), len(self.features), len(self.labels))

    def run(self, /, *positional, **named):
        """Run the program. Inputs are given by position, in the order
        they were declared, or by the names they have in the program. A
        stream is a pandas Series indexed by timestamps, a panel a dict
        from symbol to such a Series, and a universe a dict from symbol
        to a DatetimeIndex. Returns {"features": {...}, "labels": {...}}."""
        if len(positional) > len(self.inputs):
            raise TypeError("%s takes %d inputs (%s) and was given %d"
                            % (self.name, len(self.inputs), ", ".join(self.inputs), len(positional)))
        given = dict(zip(self.inputs, positional))
        for name, value in named.items():
            if name not in self.inputs:
                raise TypeError("%s has no input called `%s`. Its inputs are: %s"
                                % (self.name, name, ", ".join(self.inputs) or "none"))
            if name in given:
                raise TypeError("the input `%s` was given twice" % name)
            given[name] = value
        missing = [name for name in self.inputs if name not in given]
        if missing:
            raise TypeError("%s was not given its input%s %s"
                            % (self.name, "" if len(missing) == 1 else "s", ", ".join("`%s`" % m for m in missing)))
        if self._function is None:
            _find_the_runtime(self.backend)
            namespace = {}
            exec(builtins.compile(self.python, "<hitherto: %s>" % self.name, "exec"), namespace)
            self._function = namespace["run"]
        return self._function(*[given[name] for name in self.inputs])
