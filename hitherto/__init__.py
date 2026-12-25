"""Hitherto: a typed language for time-series feature pipelines.

This package is the compiler in Python. It reads a Hitherto program,
refuses any feature that reads the future, and gives back Python with
pandas for the rest. It needs no OCaml.

    import hitherto

    program = hitherto.compile('''
        input mid : Stream[event, lag 0ms]
        let mid_1s = bar(mid, 1s, last)
        feature ret = mid_1s / shift(mid_1s, 1s) - 1
    ''')
    out = program.run(mid=a_pandas_series)
    out["features"]["ret"]

A program that is refused raises `hitherto.CompileError`, whose text is
the message the command line prints: where, what, the cause and a hint.
"""

from .api import (  # noqa: A004
    CompileError,
    Finding,
    LeakySplit,
    PurgedSplit,
    Program,
    check,
    compile,
    compile_file,
    format_html,
    format_json,
    format_sarif,
    frame,
    lint,
    lint_file,
    lint_notebook,
    lint_path,
    load_config,
    reach,
)
from .auditing import FutureReport, ReadsTheFuture, audit  # noqa: E402
from . import robot  # noqa: E402  (hitherto.robot: frame offsets against sensor latency)
from .native import runtime_dir
from .version import VERSION as __version__

__all__ = [
    "CompileError", "Finding", "FutureReport", "LeakySplit", "Program", "PurgedSplit", "ReadsTheFuture", "audit", "check", "compile", "compile_file",
    "format_html", "format_json", "format_sarif", "lint", "lint_file", "lint_notebook",
    "lint_path", "load_config", "frame", "reach", "runtime_dir", "__version__",
]
