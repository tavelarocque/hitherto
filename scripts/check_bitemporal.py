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


def check_bars_over_the_latest_revision():
    """The rows of latest_revision are event times, and the last may lie after
    the last row of any stream. Bars over them run that far, for a stream made
    from them and for a panel."""
    base = pd.Timestamp("2026-01-05 14:00:00", tz="UTC")

    def at(*seconds):
        return pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in seconds])

    a = pd.Series([1.0, 1.0], index=at(1, 3))
    gdp = pd.DataFrame({"event_ts": at(1, 2, 9), "known_ts": at(1, 5, 20), "value": [1.0, 2.0, 3.0]})
    prog = hitherto.compile(
        "input a : Stream[event, lag 0ms]\ninput p : Panel[event, lag 0ms]\ninput gdp : Bitemporal[event]\n"
        "let last = latest_revision(gdp)\n"
        "label alone = bar(last, 2s, count)\nlabel both = bar(shift(last, 1s) + a, 2s, count)\n"
        "label panel = bar(asof(last, p), 2s, count)\nlabel own = bar(a, 2s, count)\n",
        name="revised_bars.hto",
    )
    out = prog.run(a=a, p={"A": a}, gdp=gdp)["labels"]
    assert out["alone"].tolist() == [2, 0, 0, 0, 1] and out["alone"].index[-1] == at(10)[0], out["alone"]
    assert out["both"].tolist() == [0, 1, 0, 0, 0] and out["both"].index[-1] == at(10)[0], out["both"]
    assert out["panel"]["A"].tolist() == [2, 0, 0, 0, 1], out["panel"]["A"]
    assert out["own"].tolist() == [1, 1], out["own"]


def check_a_clock_moved_later():
    """A clock shifted later is known early, but a revision is not. as_of on it
    has a lag of zero, so a lead after it reads the future and is refused."""
    base = pd.Timestamp("2026-01-05 14:00:00", tz="UTC")

    def at(*seconds):
        return pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in seconds])

    head = "input c : %s[bar 1s, lag 0ms]\ninput gdp : Bitemporal[event]\n"
    for kind in ("Stream", "Panel"):
        leaky = head % kind + "feature f = lead(as_of(shift(c, 5s), gdp), 5s)\n"
        try:
            hitherto.compile(leaky, name="late_clock.hto")
            raise AssertionError("a lead after as_of on a shifted clock should be refused")
        except hitherto.CompileError as e:
            assert "has lag +5s" in str(e) and "lead(..., 5s)" in str(e), str(e)
        # The same as a label shows what was refused, and without the lead it is a feature.
        prog = hitherto.compile(
            head % kind + "let g = as_of(shift(c, 5s), gdp)\nfeature ok = g\nlabel f = lead(g, 5s)\n",
            name="late_clock.hto",
        )
        assert prog.types["g"] == "%s[bar 1s, lag 0s]" % kind, prog.types["g"]
        assert prog.types["f"] == "%s[bar 1s, lag 5s]" % kind, prog.types["f"]
        clock = pd.Series(1.0, index=at(*range(20)))
        early = pd.DataFrame({"event_ts": at(0), "known_ts": at(1), "value": [100.0]})
        late = pd.DataFrame({"event_ts": at(0, 0), "known_ts": at(1, 12), "value": [100.0, 999.0]})
        runs = []
        for gdp in (early, late):
            out = prog.run(c={"A": clock} if kind == "Panel" else clock, gdp=gdp)
            runs.append([out[g][n]["A"] if kind == "Panel" else out[g][n] for g, n in (("features", "ok"), ("labels", "f"))])
        cut = at(11)[0]
        (ok1, f1), (ok2, f2) = runs
        assert ok1[:cut].equals(ok2[:cut]), "the feature changed before the revision was published"
        assert not f1[:cut].equals(f2[:cut]), "the label was meant to show the leak"


def main():
    check_restatement_refusals()
    check_point_in_time_and_changed_future()
    check_a_clock_moved_later()
    check_bars_over_the_latest_revision()
    print(
        "hitherto Bitemporal verified: direct use & arithmetic refused (restatement bias), "
        "latest_revision refused in feature and allowed in label, as_of(clock, bitemp) point-in-time "
        "values exact on Stream and Panel clocks with changed-future restatement invariance, "
        "and as_of on a clock moved later has a lag of zero, so a lead after it is refused"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
