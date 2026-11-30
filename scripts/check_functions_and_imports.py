#!/usr/bin/env python3
"""Verify lag-polymorphic `fn` definitions and `.hto` module `import`s."""

import ast
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import pandas as pd  # noqa: E402

import hitherto  # noqa: E402


def check_polymorphic_fn():
    src = """
    fn ret(s, w) = s / shift(s, w) - 1

    fn vol_scaled(s, w, vol_w, floor) =
        let r = ret(s, w)
        let v = rolling(r, vol_w, trailing, std)
        return r / fill(v, floor)

    input px  : Stream[bar 1s, lag 0ms]
    input pan : Panel[bar 5s, lag -1s]

    feature f_stream = vol_scaled(px, 1s, 10s, 1)
    feature f_panel  = vol_scaled(pan, 5s, 30s, 1)
    """
    types = dict((name, ty) for _, name, ty in hitherto.check(src))
    assert types["f_stream"] == "Stream[bar 1s, lag 0s]", types
    assert types["f_panel"] == "Panel[bar 5s, lag -1s]", types

    for backend in ("pandas", "polars", "stream"):
        prog = hitherto.compile(src, name="poly.hto", backend=backend)
        ast.parse(prog.python)


def check_leak_through_fn():
    src_bad = """
    fn future_ret(s, w) = lead(s, w) / s - 1
    input px : Stream[bar 1s, lag 0ms]
    feature bad = future_ret(px, 5s)
    """
    try:
        hitherto.compile(src_bad, name="leak_fn.hto")
        raise AssertionError("leaky fn call in feature should have been refused")
    except hitherto.CompileError as e:
        msg = str(e)
        assert "feature reads the future" in msg and "+5s" in msg, msg

    src_ok = """
    fn future_ret(s, w) = lead(s, w) / s - 1
    input px : Stream[bar 1s, lag 0ms]
    feature repaired = shift(future_ret(px, 5s), 5s)
    label   target   = future_ret(px, 5s)
    """
    types = dict((name, ty) for _, name, ty in hitherto.check(src_ok))
    assert types["repaired"] == "Stream[bar 1s, lag 0s]", types
    assert types["target"] == "Stream[bar 1s, lag 5s]", types


def check_module_imports_and_parity():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "lib"))
        with open(os.path.join(tmp, "lib", "common.hto"), "w", encoding="utf-8") as f:
            f.write(
                "let DEFAULT_VOL = 10s\n"
                "fn ret(s, w) = s / shift(s, w) - 1\n"
            )
        with open(os.path.join(tmp, "signals.hto"), "w", encoding="utf-8") as f:
            f.write(
                "import lib/common\n"
                "fn momentum(s, w) =\n"
                "    let r = ret(s, w)\n"
                "    let v = rolling(r, DEFAULT_VOL, trailing, std)\n"
                "    return fill(r / v, 0)\n"
            )
        main_path = os.path.join(tmp, "main.hto")
        with open(main_path, "w", encoding="utf-8") as f:
            f.write(
                "import signals\n"
                "input mid : Stream[event, lag 0ms]\n"
                "let mid_1s = bar(mid, 1s, last)\n"
                "feature mom = momentum(mid_1s, 1s)\n"
            )

        # Compile with all 3 backends and verify pandas vs stream parity
        p_pd = hitherto.compile_file(main_path, backend="pandas")
        p_pl = hitherto.compile_file(main_path, backend="polars")
        p_st = hitherto.compile_file(main_path, backend="stream")
        ast.parse(p_pd.python)
        ast.parse(p_pl.python)
        ast.parse(p_st.python)

        base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
        mid = pd.Series(
            [100.0 + (i * 7 % 5) * 0.25 + i * 0.05 for i in range(20)],
            index=pd.DatetimeIndex([base + pd.Timedelta(i * 1000 + 200, unit="ms") for i in range(20)]),
        )
        out_pd = p_pd.run(mid=mid)["features"]["mom"]
        out_st = p_st.run(mid=mid)["features"]["mom"]
        pd_ts = out_pd.index.as_unit("ns").asi8.tolist()
        pd_vals = out_pd.to_numpy(dtype="float64").tolist()
        assert pd_ts == [t for t, _ in out_st]
        for a, (_, b) in zip(pd_vals, out_st):
            assert (a != a and b != b) or abs(a - b) <= 1e-11 * max(1.0, abs(a), abs(b)), (a, b)

        # CLI checks
        for args in (["--check", main_path], [main_path], ["--backend", "stream", main_path]):
            p = subprocess.run(
                [sys.executable, "-m", "hitherto"] + args,
                capture_output=True,
                text=True,
                env=dict(os.environ, PYTHONPATH=ROOT),
            )
            assert p.returncode == 0, "CLI %r failed: %s" % (args, p.stderr)


def check_errors():
    # Recursive function
    try:
        hitherto.compile("fn f(x) = f(x)\ninput a : Num\nlet b = f(a)\n")
        raise AssertionError("recursive fn should fail")
    except hitherto.CompileError as e:
        assert "recursive function call" in str(e), str(e)

    # Built-in shadowing
    try:
        hitherto.compile("fn shift(x) = x\ninput a : Num\n")
        raise AssertionError("shadowing builtin should fail")
    except hitherto.CompileError as e:
        assert "built-in operator" in str(e), str(e)

    # Wrong arity
    try:
        hitherto.compile("fn add1(x) = x + 1\ninput a : Num\nlet b = add1(a, a)\n")
        raise AssertionError("wrong arity should fail")
    except hitherto.CompileError as e:
        assert "takes 1 argument" in str(e), str(e)

    # Circular imports
    with tempfile.TemporaryDirectory() as tmp:
        a = os.path.join(tmp, "a.hto")
        b = os.path.join(tmp, "b.hto")
        with open(a, "w", encoding="utf-8") as f:
            f.write("import b\ninput x : Num\n")
        with open(b, "w", encoding="utf-8") as f:
            f.write("import a\n")
        try:
            hitherto.compile_file(a)
            raise AssertionError("circular import should fail")
        except hitherto.CompileError as e:
            assert "circular import detected" in str(e), str(e)


def main():
    check_polymorphic_fn()
    check_leak_through_fn()
    check_module_imports_and_parity()
    check_errors()
    print(
        "hitherto fn & import verified: lag/grid-polymorphic single- and multi-step fn, "
        "look-ahead enforcement through fn calls, nested .hto module imports across pandas/polars/stream + CLI, "
        "and recursion/cycle/arity/builtin-shadowing errors"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
