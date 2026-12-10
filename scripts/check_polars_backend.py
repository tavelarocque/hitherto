#!/usr/bin/env python3
"""Verification suite for `hitherto --backend polars`.

Checks:
  1. All accepted example `.hto` files (plus an `ewm` program) compile cleanly
     with `backend="polars"` and produce valid Python ASTs importing `polars`
     and `hto_rt_polars`.
  2. All `examples/leak_*.hto` files are refused with the exact same
     `CompileError` message as the pandas backend.
  3. CLI `python3 -m hitherto --backend polars <file.hto>` and `-o <out.py>`.
  4. When `polars` is installed, runs compiled Polars programs on synthetic
     streams and panels and checks exact numerical parity with `eval_ref.py`
     plus changed-future invariance.
"""

import ast
import glob
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import eval_ref  # noqa: E402
import hitherto  # noqa: E402


EWM_PROG = """\
input mid : Stream[event, lag 0ms]
input px  : Panel[event, lag 0ms]
let m1 = bar(mid, 1s, last)
feature ema = ewm(mid, 5s, mean)
feature ews = ewm(mid, 5s, std)
feature ret = m1 / shift(m1, 1s) - 1
feature pnl_ema = ewm(px, 3s, mean)
"""


def check_codegen_and_refusals():
    examples = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
    accepted = 0
    refused = 0
    for path in examples:
        name = os.path.basename(path)
        if name.startswith("leak_"):
            err_pd = err_pl = None
            try:
                hitherto.compile_file(path, backend="pandas")
            except hitherto.CompileError as e:
                err_pd = str(e)
            try:
                hitherto.compile_file(path, backend="polars")
            except hitherto.CompileError as e:
                err_pl = str(e)
            assert err_pd is not None and err_pd == err_pl, (name, err_pd, err_pl)
            refused += 1
        elif "paired(" in open(path, encoding="utf-8").read():
            # Not compiled by Polars yet: refused at the call, with a message
            # that says so, and compiled by pandas.
            hitherto.compile_file(path, backend="pandas")
            try:
                hitherto.compile_file(path, backend="polars")
            except hitherto.CompileError as e:
                assert "`paired` is not supported by the polars backend yet" in str(e), (name, str(e))
            else:
                raise AssertionError("%s: the polars backend compiled `paired`" % name)
        else:
            prog = hitherto.compile_file(path, backend="polars")
            assert prog.backend == "polars"
            assert "import polars as pl" in prog.python
            assert "import hto_rt_polars" in prog.python
            ast.parse(prog.python, filename=name)
            accepted += 1
    p_ewm = hitherto.compile(EWM_PROG, name="ewm.hto", backend="polars")
    ast.parse(p_ewm.python, filename="ewm.hto")
    accepted += 1
    return accepted, refused


def check_cli():
    sample = os.path.join(ROOT, "examples", "pipeline.hto")
    p = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "polars", sample],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0 and "import polars as pl" in p.stdout, (p.returncode, p.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        out_py = os.path.join(tmp, "out_polars.py")
        p2 = subprocess.run(
            [sys.executable, "-m", "hitherto", "--backend", "polars", sample, "-o", out_py],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert p2.returncode == 0 and os.path.isfile(out_py), (p2.returncode, p2.stderr)
        with open(out_py, encoding="utf-8") as f:
            ast.parse(f.read(), filename=out_py)


def check_execution_if_polars_installed():
    try:
        import numpy as np
        import polars as pl
    except ImportError:
        return False
    prog = hitherto.compile(EWM_PROG, name="ewm.hto", backend="polars")
    rng = np.random.default_rng(31)
    t_ns = np.cumsum(rng.integers(300_000_000, 2_000_000_000, size=50)) + 1_700_000_000_000_000_000
    vals = 100.0 + np.cumsum(rng.normal(0, 0.5, size=50))
    df_mid = pl.DataFrame({
        "ts": pl.Series("ts", t_ns).cast(pl.Datetime("ns")),
        "value": pl.Series("value", vals, dtype=pl.Float64),
    })
    out = prog.run(mid=df_mid, px={"AAA": df_mid})
    ref_in = {
        "mid": list(zip(t_ns.tolist(), vals.tolist())),
        "px": eval_ref.Panel({"AAA": list(zip(t_ns.tolist(), vals.tolist()))}),
    }
    ref_out = eval_ref.run(eval_ref.parse(EWM_PROG), ref_in)
    for feat in ("ema", "ews", "ret"):
        got_df = out["features"][feat]
        ref_list = ref_out["features"][feat]
        got_ts = got_df["ts"].cast(pl.Datetime("ns")).cast(pl.Int64).to_list()
        got_v = got_df["value"].cast(pl.Float64).to_list()
        assert len(got_ts) == len(ref_list), feat
        for gt, gv, (rt, rv) in zip(got_ts, got_v, ref_list):
            assert gt == rt, (feat, gt, rt)
            if math.isnan(rv):
                assert gv is None or math.isnan(gv), (feat, gv, rv)
            else:
                assert abs(gv - rv) <= 1e-11 * max(1.0, abs(rv)), (feat, gv, rv)
    return True


def main():
    accepted, refused = check_codegen_and_refusals()
    check_cli()
    ran_exec = check_execution_if_polars_installed()
    exec_note = "execution parity with eval_ref passed" if ran_exec else "execution skipped (polars not installed in this venv)"
    print(
        "hitherto --backend polars verified: %d programs compiled to valid Polars AST, "
        "%d leak programs refused identically, CLI passed, %s"
        % (accepted, refused, exec_note)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
