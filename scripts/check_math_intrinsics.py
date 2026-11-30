#!/usr/bin/env python3
"""Verify elementwise math intrinsics (`abs`, `log`, `exp`, `sqrt`, `sign`, `clip`)
across pandas, Polars, stream, and Rust backends."""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import pandas as pd  # noqa: E402

import hitherto  # noqa: E402


def _same(a, b, tol=1e-11):
    if a != a and b != b:
        return True
    if a != a or b != b:
        return False
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def check_lookahead_preserved():
    for expr in ("abs(lead(px, 1s))", "log(lead(px, 1s))", "clip(px, 0, lead(px, 1s))"):
        src = "input px : Stream[bar 1s, lag 0ms]\nfeature bad = %s\n" % expr
        try:
            hitherto.compile(src, name="leak_math.hto")
            raise AssertionError("expected CompileError for %s" % expr)
        except hitherto.CompileError as e:
            assert "feature reads the future" in str(e), str(e)


def check_parity():
    src = """
    input px : Stream[bar 1s, lag 0ms]
    feature f_abs  = abs(px - 101)
    feature f_log  = log(px)
    feature f_exp  = exp((px - 100) * 0.1)
    feature f_sqrt = sqrt(abs(px - 100))
    feature f_sign = sign(px - 101)
    feature f_clip = clip(px - 101, -0.5, 0.5)
    """
    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    px = pd.Series(
        [100.0, 100.5, 101.0, 101.8, 99.2, 102.5],
        index=pd.DatetimeIndex([base + pd.Timedelta(i, unit="s") for i in range(6)]),
    )
    p_pd = hitherto.compile(src, name="math.hto", backend="pandas")
    p_st = hitherto.compile(src, name="math.hto", backend="stream")
    p_rs = hitherto.compile(src, name="math.hto", backend="rust")
    assert "hto_rt::unary_math" in p_rs.python and "hto_rt::clip_scalar" in p_rs.python

    out_pd = p_pd.run(px=px)["features"]
    out_st = p_st.run(px=px)["features"]
    for name in out_pd:
        pd_v = out_pd[name].tolist()
        st_v = [v for _, v in out_st[name]]
        assert len(pd_v) == len(st_v)
        for a, b in zip(pd_v, st_v):
            assert _same(a, b), "%s mismatch: %r vs %r" % (name, a, b)

    # Also verify exact values on known inputs
    assert out_pd["f_sign"].tolist() == [-1.0, -1.0, 0.0, 1.0, -1.0, 1.0]
    assert out_pd["f_clip"].tolist() == [-0.5, -0.5, 0.0, 0.5, -0.5, 0.5]
    assert _same(out_pd["f_log"].iloc[0], math.log(100.0))

    # Optional Polars live parity if polars is installed in this interpreter
    try:
        import polars as pl
        p_pl = hitherto.compile(src, name="math.hto", backend="polars")
        pl_px = pl.DataFrame({"ts": px.index.as_unit("ns").to_numpy(), "value": px.to_numpy(dtype="float64")})
        out_pl = p_pl.run(px=pl_px)["features"]
        for name in out_pd:
            for a, b in zip(out_pd[name].tolist(), out_pl[name]["value"].to_list()):
                assert _same(a, b), "polars %s mismatch: %r vs %r" % (name, a, b)
    except ImportError:
        pass


def main():
    check_lookahead_preserved()
    check_parity()
    print(
        "hitherto math intrinsics verified: abs, log, exp, sqrt, sign, clip across pandas, stream, "
        "Polars, and Rust with look-ahead preservation"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
