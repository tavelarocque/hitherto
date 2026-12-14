#!/usr/bin/env python3
"""Verify the live streaming online backend (`--backend stream`).

Checks:
  1. All 6 leak programs (`examples/leak_*.hto`) are refused with identical
     `CompileError` messages before code generation runs.
  2. All accepted example programs compile to valid Python ASTs on
     `backend="stream"` and via CLI `python3 -m hitherto --backend stream`.
  3. Exact row-for-row train/serve parity between batch `backend="pandas"`
     and tick-by-tick `backend="stream"` across:
       - `examples/pipeline.hto`
       - `examples/pipeline_carry.hto`
       - `examples/pipeline_fill.hto`
       - `examples/pipeline_enough.hto`
       - `examples/many_stocks.hto` (panels, universes, `present`, `top`, `across`)
       - `ewm`, `zscore(expanding)`, `minmax(expanding)`, `across` all 6 modes,
         and causal shifted-lead / shifted-at_start pipelines.
  4. Live incremental causality: rows emitted before a cut time T are
     bit-for-bit identical regardless of what happens after T.
  5. Zero-dependency execution: compiling and running `StreamEngine` works
     with pandas, NumPy, and Polars completely blocked from import.
"""

import ast
import glob
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import pandas as pd  # noqa: E402

import hitherto  # noqa: E402


def _same_val(a, b, tol=1e-11):
    if a != a and b != b:
        return True
    if a != a or b != b:
        return False
    if math.isinf(a) or math.isinf(b):
        return a == b
    scale = max(1.0, abs(a), abs(b))
    return abs(a - b) <= tol * scale


def _compare_stream(name, pd_series, st_rows, tol=1e-11):
    pd_ts = pd_series.index.as_unit("ns").asi8.tolist()
    pd_vals = pd_series.to_numpy(dtype="float64").tolist()
    st_ts = [t for t, _ in st_rows]
    st_vals = [v for _, v in st_rows]
    if pd_ts != st_ts:
        raise AssertionError(
            "%s: timestamp mismatch (pandas=%d rows, stream=%d rows; first diff: pd=%r vs st=%r)"
            % (name, len(pd_ts), len(st_ts), pd_ts[:5], st_ts[:5])
        )
    for i, (t, a, b) in enumerate(zip(pd_ts, pd_vals, st_vals)):
        if not _same_val(a, b, tol=tol):
            raise AssertionError(
                "%s: value mismatch at row %d (ts=%d): pandas=%r vs stream=%r (diff=%r)"
                % (name, i, t, a, b, abs(a - b))
            )


def _compare_outputs(label, pd_out, st_out, tol=1e-11):
    pd_feats = pd_out["features"]
    st_feats = st_out["features"]
    if sorted(pd_feats) != sorted(st_feats):
        raise AssertionError("%s: feature keys differ: %r vs %r" % (label, sorted(pd_feats), sorted(st_feats)))
    for fname in pd_feats:
        pf, sf = pd_feats[fname], st_feats[fname]
        if isinstance(pf, dict):
            if sorted(pf) != sorted(sf):
                raise AssertionError(
                    "%s.%s: panel symbols differ: %r vs %r" % (label, fname, sorted(pf), sorted(sf))
                )
            for sym in sorted(pf):
                _compare_stream("%s.%s[%s]" % (label, fname, sym), pf[sym], sf[sym], tol=tol)
        else:
            _compare_stream("%s.%s" % (label, fname), pf, sf, tol=tol)


def check_leaks():
    leak_files = sorted(glob.glob(os.path.join(ROOT, "examples", "leak_*.hto")))
    assert len(leak_files) == 6, "expected 6 leak examples"
    for path in leak_files:
        try:
            hitherto.compile_file(path, backend="pandas")
            raise AssertionError("%s should have been refused by pandas" % path)
        except hitherto.CompileError as e_pd:
            err_pd = str(e_pd)
        try:
            hitherto.compile_file(path, backend="stream")
            raise AssertionError("%s should have been refused by stream" % path)
        except hitherto.CompileError as e_st:
            err_st = str(e_st)
        assert err_pd == err_st, "error mismatch on %s:\n%s\nvs\n%s" % (path, err_pd, err_st)
    return len(leak_files)


def check_cli_and_ast():
    accepted = [
        "pipeline.hto",
        "pipeline_carry.hto",
        "pipeline_fill.hto",
        "pipeline_enough.hto",
        "many_stocks.hto",
    ]
    for name in accepted:
        path = os.path.join(ROOT, "examples", name)
        prog = hitherto.compile_file(path, backend="stream")
        ast.parse(prog.python)
    p = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "stream", os.path.join(ROOT, "examples", "pipeline_fill.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
    )
    assert p.returncode == 0, "CLI failed: %s" % p.stderr
    assert "class StreamEngine" in p.stdout
    ast.parse(p.stdout)
    return len(accepted)


def _make_single_stock_data():
    # Irregular event timestamps with quiet gaps, duplicates, and a NaN
    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    mid_offsets_ms = [
        100, 400, 900, 1200, 1800, 2100, 2900, 4500, 5100, 6200, 7400, 8100,
        9300, 10000, 11200, 12500, 14100, 15800, 18200, 20500, 25000, 31000,
        42000, 55000, 61000, 65000, 72000, 85000, 95000, 125000,
    ]
    mid_vals = [
        100.0, 100.1, 100.1, 100.25, 100.2, 100.3, 100.3, 100.5, 100.45, 100.6,
        100.7, 100.65, 100.8, 100.9, 100.85, 101.0, 101.1, 101.05, 101.2, 101.15,
        101.3, 101.4, 101.25, 101.5, 101.6, 101.55, 101.7, 101.8, 101.75, 102.0,
    ]
    flow_offsets_ms = [
        150, 500, 1300, 2200, 4600, 6300, 8200, 10100, 12600, 15900,
        20600, 31100, 42100, 61100, 72100, 95100, 125100,
    ]
    flow_vals = [
        10.0, -5.0, 20.0, -15.0, 8.0, 12.0, -4.0, 30.0, -10.0, 5.0,
        -25.0, 15.0, 7.0, -8.0, 18.0, -12.0, 22.0,
    ]
    mid = pd.Series(mid_vals, index=pd.DatetimeIndex([base + pd.Timedelta(ms, unit="ms") for ms in mid_offsets_ms]))
    flow = pd.Series(flow_vals, index=pd.DatetimeIndex([base + pd.Timedelta(ms, unit="ms") for ms in flow_offsets_ms]))
    return mid, flow


def check_single_stock_parity():
    mid, flow = _make_single_stock_data()
    for name in ("pipeline.hto", "pipeline_carry.hto", "pipeline_fill.hto", "pipeline_enough.hto"):
        path = os.path.join(ROOT, "examples", name)
        p_pd = hitherto.compile_file(path, backend="pandas")
        p_st = hitherto.compile_file(path, backend="stream")
        out_pd = p_pd.run(mid=mid, flow=flow)
        out_st = p_st.run(mid=mid, flow=flow)
        _compare_outputs(name, out_pd, out_st)


def check_panel_and_universe_parity():
    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    # 4 stocks: AAPL (full), MSFT (starts late), NVDA (stops early), TSLA (sparse + ties)
    mid = {
        "AAPL": pd.Series(
            [150.0, 150.2, 150.1, 150.4, 150.6, 150.5, 150.9, 151.0, 151.2, 151.1],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (1, 2, 4, 10, 25, 45, 62, 75, 90, 125)]),
        ),
        "MSFT": pd.Series(
            [300.0, 300.5, 300.5, 301.0, 300.8, 301.5, 302.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (15, 25, 45, 62, 75, 95, 125)]),
        ),
        "NVDA": pd.Series(
            [500.0, 502.0, 501.0, 505.0, 504.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (1, 10, 25, 45, 62)]),
        ),
        "TSLA": pd.Series(
            [200.0, 201.0, 200.0, 203.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (2, 45, 75, 125)]),
        ),
    }
    flow = {
        "AAPL": pd.Series(
            [100.0, -50.0, 200.0, 50.0, -100.0, 150.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (1, 4, 25, 62, 90, 125)]),
        ),
        "MSFT": pd.Series(
            [80.0, -20.0, 60.0, 120.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (15, 45, 75, 125)]),
        ),
        "NVDA": pd.Series(
            [200.0, 100.0, -50.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (1, 25, 62)]),
        ),
        "TSLA": pd.Series(
            [10.0, -10.0],
            index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (2, 75)]),
        ),
    }
    index = pd.Series(
        [4000.0, 4002.0, 4001.0, 4005.0, 4008.0, 4010.0],
        index=pd.DatetimeIndex([base + pd.Timedelta(s, unit="s") for s in (1, 10, 30, 62, 90, 125)]),
    )
    path = os.path.join(ROOT, "examples", "many_stocks.hto")
    p_pd = hitherto.compile_file(path, backend="pandas")
    p_st = hitherto.compile_file(path, backend="stream")
    out_pd = p_pd.run(mid=mid, flow=flow, index=index)
    out_st = p_st.run(mid=mid, flow=flow, index=index)
    _compare_outputs("many_stocks.hto", out_pd, out_st)


def check_extra_operators():
    src = """
    input px    : Stream[event, lag 0ms]
    input scale : Num
    let b       = bar(px, 1s, last)
    let b_start = shift(bar(px, 1s, mean, at_start), 1s)
    feature e_mean = ewm(b, 5s, mean) * scale
    feature e_std  = ewm(b, 5s, std)
    feature z_exp  = zscore(b, expanding)
    feature m_exp  = minmax(b, expanding)
    feature b_ok   = b_start
    feature c_ok   = shift(lead(b, 1s), 1s)
    label   fut    = lead(b, 2s)
    """
    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    px = pd.Series(
        [10.0, 10.5, 11.0, 10.8, 11.2, 11.2, 11.2, 12.0, 11.5, 13.0],
        index=pd.DatetimeIndex([base + pd.Timedelta(ms, unit="ms") for ms in (200, 800, 1500, 2100, 3200, 4200, 5200, 7500, 8100, 9900)]),
    )
    p_pd = hitherto.compile(src, name="extra.hto", backend="pandas")
    p_st = hitherto.compile(src, name="extra.hto", backend="stream")
    out_pd = p_pd.run(px=px, scale=2.5)
    out_st = p_st.run(px=px, scale=2.5)
    _compare_outputs("extra.hto", out_pd, out_st)


PAIRED_STREAMS = """
input mid  : Stream[event, lag 0ms]
input flow : Stream[event, lag 0ms]
let mid_1s  = bar(mid, 1s, last)
let flow_1s = bar(flow, 1s, sum)
feature cov_ev  = paired(mid, asof(mid, flow), 10s, trailing, cov)
feature corr_ev = paired(mid, asof(mid, flow), 30s, trailing, corr, 3)
feature beta_1s = paired(flow_1s, mid_1s, 20s, trailing, beta)
feature self_1s = paired(mid_1s, shift(mid_1s, 1s), 10s, trailing, corr)
label   centred = paired(mid_1s, flow_1s, 10s, centred, cov)
"""

PAIRED_PANEL = """
input mid   : Panel[event, lag 0ms]
input index : Stream[event, lag 0ms]
let ret   = bar(mid, 5s, last)
let mkt   = bar(index, 5s, last)
feature beta  = paired(ret, mkt, 60s, trailing, beta)
feature corr  = paired(mkt, ret, 60s, trailing, corr, 3)
feature resid = ret - paired(ret, mkt, 60s, trailing, beta) * mkt
"""


def check_paired():
    """`paired` in the streaming backend against pandas: events and bars,
    each aggregation, a centred window, and a panel against a stream."""
    mid, flow = _make_single_stock_data()
    p_pd = hitherto.compile(PAIRED_STREAMS, name="paired.hto", backend="pandas")
    p_st = hitherto.compile(PAIRED_STREAMS, name="paired.hto", backend="stream")
    _compare_outputs("paired.hto", p_pd.run(mid=mid, flow=flow), p_st.run(mid=mid, flow=flow))

    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    rng = __import__("random").Random(3)
    panel = {}
    for k, (start, stop) in {"A": (0, 600), "B": (100, 600), "C": (0, 300), "D": (200, 450)}.items():
        seconds = sorted(rng.sample(range(start, stop), (stop - start) // 4))
        level, values = 100.0, []
        for _ in seconds:
            level += rng.gauss(0, 0.3)
            values.append(level)
        panel[k] = pd.Series(values, index=pd.DatetimeIndex([base + pd.Timedelta(x, unit="s") for x in seconds]))
    seconds = sorted(rng.sample(range(0, 600), 200))
    index = pd.Series([4000 + rng.gauss(0, 5) for _ in seconds],
                      index=pd.DatetimeIndex([base + pd.Timedelta(x, unit="s") for x in seconds]))
    q_pd = hitherto.compile(PAIRED_PANEL, name="paired_panel.hto", backend="pandas")
    q_st = hitherto.compile(PAIRED_PANEL, name="paired_panel.hto", backend="stream")
    _compare_outputs("paired_panel.hto", q_pd.run(mid=panel, index=index), q_st.run(mid=panel, index=index))


SAME_SOURCE = """\
input mid   : Panel[event, lag 0ms]
input index : Stream[event, lag 0ms]
let s = bar(index, 1s, last)
let p = bar(mid, 1s, last)
feature ss_add   = s + s
feature ss_fill  = fill(s, s) - asof(s, s)
feature ss_cmp   = ge(s, s) + paired(s, s, 5s, trailing, corr, 2)
feature ss_where = where(gt(s, 4000.0), s, s) + where(s, s, 1.0)
feature pp_add   = p * p - p
feature pp_fill  = fill(p, p) + asof(p, p)
feature pp_pair  = paired(p, p, 5s, trailing, cov, 2) + gt(p, p)
feature pp_mean  = across(p + p, present(p), mean)
feature s_clip   = clip(s, 4001.0, 3999.0)
feature p_clip   = clip(p, 100.2, 99.8)
"""


def check_same_source():
    """Operations whose two sides are one series, as in `x * x`. A node
    connected twice to one source was told of each event twice, which
    gave every row of `s + s` twice and a missing value for `where(c, s, s)`.
    With them, `clip` with bounds that cross, which pandas' Series.clip
    settles by testing the upper bound first."""
    base = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
    rng = __import__("random").Random(5)
    panel = {}
    for k, (start, stop) in {"A": (0, 300), "B": (50, 300), "C": (0, 150)}.items():
        seconds = sorted(rng.sample(range(start * 4, stop * 4), (stop - start)))
        level, values = 100.0, []
        for _ in seconds:
            level += rng.gauss(0, 0.3)
            values.append(level)
        panel[k] = pd.Series(values, index=pd.DatetimeIndex([base + pd.Timedelta(x * 250, unit="ms") for x in seconds]))
    seconds = sorted(rng.sample(range(0, 1200), 400))
    index = pd.Series([4000 + rng.gauss(0, 5) for _ in seconds],
                      index=pd.DatetimeIndex([base + pd.Timedelta(x * 250, unit="ms") for x in seconds]))
    q_pd = hitherto.compile(SAME_SOURCE, name="same_source.hto", backend="pandas")
    q_st = hitherto.compile(SAME_SOURCE, name="same_source.hto", backend="stream")
    _compare_outputs("same_source.hto", q_pd.run(mid=panel, index=index), q_st.run(mid=panel, index=index))


def check_live_causality():
    mid, flow = _make_single_stock_data()
    prog = hitherto.compile_file(os.path.join(ROOT, "examples", "pipeline_fill.hto"), backend="stream")
    cut = pd.Timestamp("2026-01-05 14:30:20", tz="UTC").value

    # Run two engines with identical history <= cut and completely different futures > cut
    eng1 = prog.stream()
    eng2 = prog.stream()
    events = []
    for t, v in zip(mid.index.as_unit("ns").asi8.tolist(), mid.tolist()):
        events.append((t, "mid", v))
    for t, v in zip(flow.index.as_unit("ns").asi8.tolist(), flow.tolist()):
        events.append((t, "flow", v))
    events.sort(key=lambda e: e[0])

    for t, name, v in events:
        if t <= cut:
            eng1.push(name, t, v)
            eng2.push(name, t, v)
        else:
            eng1.push(name, t, v)
            eng2.push(name, t, v * 3.5 + 1000.0)
    eng1.flush()
    eng2.flush()
    d1, d2 = eng1.drain(), eng2.drain()
    for fname in d1:
        r1 = [(t, v) for t, v in d1[fname] if t <= cut]
        r2 = [(t, v) for t, v in d2[fname] if t <= cut]
        assert len(r1) > 0, "expected rows before cut"
        for (t1, v1), (t2, v2) in zip(r1, r2):
            assert t1 == t2 and ((v1 != v1 and v2 != v2) or v1 == v2), (
                "causality breach on %s at %d: %r vs %r" % (fname, t1, v1, v2)
            )


def check_zero_dependency():
    child = r"""
import sys
for mod in ("pandas", "numpy", "polars"):
    sys.modules[mod] = None
sys.path.insert(0, %r)
import hitherto
prog = hitherto.compile_file(%r, backend="stream")
eng = prog.stream()
base = 1767623400_000_000_000
def ten_seconds(advance):
    eng = prog.stream()
    for i in range(10):
        eng.push("mid", base + i * 1_000_000_000 + 250_000_000, 100.0 + i * 0.1)
        eng.push("flow", base + i * 1_000_000_000 + 300_000_000, float(i - 4))
    if advance:
        eng.advance(base + 11_000_000_000)
    latest = eng.latest()
    eng.flush()
    assert "momentum" in latest and "imbalance" in latest
    return eng.drain()
# The last row is at 9.3 s, so the bars run to 10 s, as in pandas: ten of
# flow, and momentum one more from the shifted return.
plain = ten_seconds(False)
assert len(plain["momentum"]) == 11 and len(plain["imbalance"]) == 10
# `advance` says time has passed to 11 s with nothing new, so the bar at
# 11 s is known to be empty and every bar runs on to it (docs/53).
moved = ten_seconds(True)
assert len(moved["momentum"]) == 12 and len(moved["imbalance"]) == 11
print("zero-dep OK:", len(plain["imbalance"]), "bars,", len(moved["imbalance"]), "after advance")
""" % (ROOT, os.path.join(ROOT, "examples", "pipeline_fill.hto"))
    p = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True)
    assert p.returncode == 0, "zero-dep child failed:\n%s\n%s" % (p.stdout, p.stderr)
    assert "zero-dep OK: 10 bars, 11 after advance" in p.stdout


def main():
    n_leaks = check_leaks()
    n_examples = check_cli_and_ast()
    check_single_stock_parity()
    check_panel_and_universe_parity()
    check_extra_operators()
    check_paired()
    check_same_source()
    check_live_causality()
    check_zero_dependency()
    print(
        "hitherto --backend stream verified: %d examples compiled + CLI passed, %d leak programs refused identically, "
        "exact row-for-row pandas parity on single-stock, panel/universe, ewm/zscore/minmax/shifted-lead, paired and same-source pipelines, "
        "live causality and zero-dependency execution passed"
        % (n_examples, n_leaks)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
