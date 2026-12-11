#!/usr/bin/env python3
"""Live `top` and `across` in the Python streaming backend.

Rows are pushed one at a time in time order with the engine in live mode, so
each row later than the last is a watermark: every row up to the last one has
arrived. The check replays `examples/many_stocks.hto` on invented panels in
which symbols start late, stop early and trade rarely, and requires:

  1. the same output as pandas, symbol by symbol and row by row, once flushed;
  2. no row stamped after the clock: a feature row at t is emitted only when
     a row at t or later has been pushed, and a row of `relative`, `strength`
     or `vs_market` (which need every symbol) only once the watermark has
     reached t;
  3. that most cross-sectional rows come out before the end, with how late.

Watermarks cannot change what is computed, only when, so (1) is the guard
against releasing a bar early and (3) shows it is released at all.
"""

import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
from check_ocaml_panels import MANY, MANY_FEATURES, check_against, invented_panel, ordered_many, snapped_panel  # noqa: E402

CROSS = ("relative", "strength", "vs_market")
SEEDS = (7, 8, 9, 10)
# Seed 11 with its times snapped to 100 ms, so many rows share a timestamp: a
# row at the clock's own time must not move the watermark. It is checked like
# the others and left out of the release figures.
SNAPPED_SEED = 11
SEC = 1_000_000_000


def replay_live(mid, flow, index):
    eng = hitherto.compile_file(MANY, backend="stream").stream()
    eng.live = True
    emitted = {name: {} for name in MANY_FEATURES}  # name -> sym -> [(t, v)]
    when = {name: {} for name in MANY_FEATURES}  # name -> sym -> [(clock, watermark) or None]
    clock = None  # timestamp of the last row pushed
    wm = None  # watermark: every row up to here has arrived
    for t, _, code, sym, v in ordered_many(mid, flow, index):
        if clock is not None and t > clock:
            wm = clock
        clock = t
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        elif code == 1:
            eng.push_panel("flow", sym, t, v)
        else:
            eng.push("index", t, v)
        for name, rows in eng.drain().items():
            for s, rr in rows.items():
                emitted[name].setdefault(s, []).extend(rr)
                when[name].setdefault(s, []).extend([(t, wm)] * len(rr))
    eng.flush()
    for name, rows in eng.drain().items():
        for s, rr in rows.items():
            emitted[name].setdefault(s, []).extend(rr)
            when[name].setdefault(s, []).extend([None] * len(rr))
    return emitted, when


def main():
    totals = {name: [0, 0] for name in CROSS}  # live rows, all rows
    lags = {name: [] for name in CROSS}
    for seed in SEEDS + (SNAPPED_SEED,):
        mid, flow, index = snapped_panel(seed) if seed == SNAPPED_SEED else invented_panel(seed)
        expected = hitherto.compile_file(MANY, backend="pandas").run(mid=mid, flow=flow, index=index)["features"]
        emitted, when = replay_live(mid, flow, index)

        problems, n_rows = check_against("pandas", emitted, expected, MANY_FEATURES)
        assert not problems, "seed %d: %s" % (seed, problems[:5])

        for name in MANY_FEATURES:
            for sym, rows in emitted[name].items():
                for (t, _), w in zip(rows, when[name][sym]):
                    if w is None:
                        continue
                    clock, wm = w
                    assert t <= clock, "seed %d: %s[%s] row at %d emitted at clock %d" % (seed, name, sym, t, clock)
                    if name in CROSS:
                        assert wm is not None and t <= wm, (
                            "seed %d: %s[%s] row at %d released before the watermark reached it (%r)"
                            % (seed, name, sym, t, wm)
                        )
                        if seed in SEEDS:
                            lags[name].append((clock - t) / SEC)
                if name in CROSS and seed in SEEDS:
                    totals[name][0] += sum(1 for w in when[name][sym] if w is not None)
                    totals[name][1] += len(rows)
        print("  seed %d: %s feature rows match pandas; no row released early" % (seed, format(n_rows, ",")))

    for name in CROSS:
        live, total = totals[name]
        frac = live / total
        med = float(np.median(lags[name])) if lags[name] else float("nan")
        p95 = float(np.percentile(lags[name], 95)) if lags[name] else float("nan")
        print("  %-9s %5.1f%% of %s rows released before the end; lag median %.2fs, 95th %.2fs"
              % (name, 100 * frac, format(total, ","), med, p95))
        assert frac > 0.9, "%s: only %.1f%% released live" % (name, 100 * frac)
    print("live top/across verified: pandas parity on %d seeds (one with shared timestamps), nothing released early, "
          "most rows released live" % (len(SEEDS) + 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
