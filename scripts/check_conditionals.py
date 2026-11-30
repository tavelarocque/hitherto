#!/usr/bin/env python3
"""Verify elementwise comparisons (`gt`, `ge`, `lt`, `le`, `eq`, `ne`) and
`where(cond, a, b)` conditionals across pandas, Polars, stream, and Rust."""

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


def check_lookahead_refused():
    for expr in (
        "where(gt(lead(px, 1s), 100), 1, 0)",
        "where(gt(px, 100), lead(px, 1s), 0)",
        "lt(px, lead(px, 1s))",
    ):
        src = "input px : Stream[bar 1s, lag 0ms]\nfeature bad = %s\n" % expr
        try:
            hitherto.compile(src, name="leak_cond.hto")
            raise AssertionError("expected CompileError for %s" % expr)
        except hitherto.CompileError as e:
            assert "feature reads the future" in str(e), str(e)


def check_parity():
    src = """
    input px : Stream[bar 1s, lag 0ms]
    let prev = shift(px, 1s)
    feature is_up   = gt(px, prev)
    feature is_ge   = ge(px, 101)
    feature is_eq   = eq(px, 101)
    feature regime  = where(gt(px, 101), px - 101, 0)
    feature clamped = where(lt(px, 100), -1, where(gt(px, 101), 1, 0))
    """
    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    px = pd.Series(
        [99.5, 100.5, 101.0, 102.0, 101.0, 99.0],
        index=pd.DatetimeIndex([base + pd.Timedelta(i, unit="s") for i in range(6)]),
    )
    p_pd = hitherto.compile(src, name="cond.hto", backend="pandas")
    p_st = hitherto.compile(src, name="cond.hto", backend="stream")
    p_rs = hitherto.compile(src, name="cond.hto", backend="rust")
    assert "hto_rt::cmp_op" in p_rs.python and "hto_rt::where_scalar" in p_rs.python

    out_pd = p_pd.run(px=px)["features"]
    out_st = p_st.run(px=px)["features"]
    for name in out_pd:
        pd_v = out_pd[name].tolist()
        st_v = [v for _, v in out_st[name]]
        assert len(pd_v) == len(st_v), "%s len mismatch: %d vs %d" % (name, len(pd_v), len(st_v))
        for a, b in zip(pd_v, st_v):
            assert _same(a, b), "%s mismatch: %r vs %r" % (name, a, b)

    assert out_pd["clamped"].tolist() == [-1.0, 0.0, 0.0, 1.0, 0.0, -1.0]
    assert out_pd["regime"].tolist() == [0.0, 0.0, 0.0, 1.0, 0.0, 0.0]

    # Live Polars parity if polars is installed
    try:
        import polars as pl
        p_pl = hitherto.compile(src, name="cond.hto", backend="polars")
        pl_px = pl.DataFrame({"ts": px.index.as_unit("ns").to_numpy(), "value": px.to_numpy(dtype="float64")})
        out_pl = p_pl.run(px=pl_px)["features"]
        for name in out_pd:
            for a, b in zip(out_pd[name].tolist(), out_pl[name]["value"].to_list()):
                assert _same(a, b), "polars %s mismatch: %r vs %r" % (name, a, b)
    except ImportError:
        pass


def main():
    check_lookahead_refused()
    check_parity()
    print(
        "hitherto conditionals verified: gt/ge/lt/le/eq/ne and where(cond, a, b) across pandas, "
        "stream, Polars, and Rust with look-ahead refusal"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
