#!/usr/bin/env python3
"""Verify bitemporal / point-in-time types (`Bitemporal[GRID]`, `as_of`, `latest_revision`)."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import pandas as pd  # noqa: E402

import hitherto  # noqa: E402


def check_restatement_refusals():
    # 1. Direct use of Bitemporal in a feature is refused
    src_direct = """
    input gdp : Bitemporal[event]
    feature bad = gdp
    """
    try:
        hitherto.compile(src_direct, name="direct_bt.hto")
        raise AssertionError("direct Bitemporal feature should be refused")
    except hitherto.CompileError as e:
        assert "restatement bias" in str(e) and "as_of(clock, ...)" in str(e), str(e)

    # 2. Direct use of Bitemporal in arithmetic is refused
    src_arith = """
    input gdp : Bitemporal[event]
    feature bad = gdp * 2
    """
    try:
        hitherto.compile(src_arith, name="arith_bt.hto")
        raise AssertionError("arithmetic on Bitemporal should be refused")
    except hitherto.CompileError as e:
        assert "restatement bias" in str(e), str(e)

    # 3. latest_revision(gdp) in a feature is refused (lag `future`)
    src_rev = """
    input gdp : Bitemporal[event]
    feature bad = latest_revision(gdp)
    """
    try:
        hitherto.compile(src_rev, name="rev_bt.hto")
        raise AssertionError("latest_revision in feature should be refused")
    except hitherto.CompileError as e:
        msg = str(e)
        assert "feature reads the future" in msg and "latest_revision(...)" in msg, msg


def check_point_in_time_and_changed_future():
    src = """
    input px  : Stream[bar 1min, lag 0ms]
    input gdp : Bitemporal[event]
    feature gdp_pit   = as_of(px, gdp)
    label   gdp_final = latest_revision(gdp)
    """
    prog = hitherto.compile(src, name="macro.hto")
    assert prog.types["gdp"] == "Bitemporal[event]"
    assert prog.types["gdp_pit"] == "Stream[bar 1min, lag 0s]"
    assert prog.types["gdp_final"] == "Stream[event, lag future]"

    # Clock ticks: t=10m (before initial release), t=20m (after initial release 2.0),
    # t=30m (after 1st revision 2.5), t=40m (after 2nd revision 3.1)
    base = pd.Timestamp("2026-01-05 14:00:00", tz="UTC")
    clock_times = [base + pd.Timedelta(m, unit="min") for m in (10, 20, 30, 40)]
    px = pd.Series([100.0, 101.0, 102.0, 103.0], index=pd.DatetimeIndex(clock_times))

    # Macro Q1 observation stamped event_ts=05m, published at 15m (2.0), revised at 25m (2.5)
    gdp_v1 = pd.DataFrame({
        "event_ts": [base + pd.Timedelta(5, unit="min"), base + pd.Timedelta(5, unit="min")],
        "known_ts": [base + pd.Timedelta(15, unit="min"), base + pd.Timedelta(25, unit="min")],
        "value": [2.0, 2.5],
    })
    # Changed future after cut T = 30m: a late revision arrives at 35m revising event_ts=05m to 3.1!
    gdp_v2 = pd.DataFrame({
        "event_ts": [
            base + pd.Timedelta(5, unit="min"),
            base + pd.Timedelta(5, unit="min"),
            base + pd.Timedelta(5, unit="min"),
        ],
        "known_ts": [
            base + pd.Timedelta(15, unit="min"),
            base + pd.Timedelta(25, unit="min"),
            base + pd.Timedelta(35, unit="min"),
        ],
        "value": [2.0, 2.5, 3.1],
    })

    out1 = prog.run(px=px, gdp=gdp_v1)
    out2 = prog.run(px=px, gdp=gdp_v2)

    pit1 = out1["features"]["gdp_pit"].tolist()
    pit2 = out2["features"]["gdp_pit"].tolist()
    # At t=10m: NaN (not yet published). At t=20m: 2.0. At t=30m: 2.5. At t=40m: 2.5 (v1) vs 3.1 (v2).
    assert pit1[0] != pit1[0] and pit2[0] != pit2[0], (pit1, pit2)
    assert pit1[1] == 2.0 and pit2[1] == 2.0, (pit1, pit2)
    assert pit1[2] == 2.5 and pit2[2] == 2.5, (pit1, pit2)
    assert pit1[3] == 2.5 and pit2[3] == 3.1, (pit1, pit2)

    # Label (latest_revision) DOES change at event_ts=05m when the 35m revision arrives:
    assert out1["labels"]["gdp_final"].iloc[0] == 2.5
    assert out2["labels"]["gdp_final"].iloc[0] == 3.1

    # Also verify Panel clock with as_of(panel, bitemp)
    src_panel = """
    input pan : Panel[bar 1min, lag 0ms]
    input gdp : Bitemporal[event]
    feature macro_pan = as_of(pan, gdp)
    """
    pp = hitherto.compile(src_panel, name="macro_pan.hto")
    out_p = pp.run(pan={"AAPL": px, "MSFT": px.iloc[1:]}, gdp=gdp_v2)
    assert out_p["features"]["macro_pan"]["AAPL"].tolist()[1:] == [2.0, 2.5, 3.1]
    assert out_p["features"]["macro_pan"]["MSFT"].tolist() == [2.0, 2.5, 3.1]


def main():
    check_restatement_refusals()
    check_point_in_time_and_changed_future()
    print(
        "hitherto Bitemporal verified: direct use & arithmetic refused (restatement bias), "
        "latest_revision refused in feature and allowed in label, as_of(clock, bitemp) point-in-time "
        "values exact on Stream and Panel clocks with changed-future restatement invariance"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
