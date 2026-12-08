#!/usr/bin/env python3
"""Does the purge change the answer? One real day, three ways to cross-validate.

`examples/many_stocks.hto` on NASDAQ stocks of 30 January 2020 (export them
first with scripts/export_panel.py). The label is the 5-second forward
return, so the labels of neighbouring seconds share most of their future.
A gradient-boosted model is fitted to the six features and scored out of
sample three ways:

  shuffled k-fold     what KFold(shuffle=True) and train_test_split do by
                      default: test rows scattered through the day, each
                      with its neighbours in the training set
  time blocks         blocks by time, trained on the blocks before: what
                      TimeSeriesSplit gives, with no gap at the boundary
  purged              hitherto.PurgedSplit(program): the same blocks, with
                      every training row that reads what the test labels
                      read taken out

Each split is also put to PurgedSplit.check. Prints one table and writes
demo/data/purged_cv.json (git ignores demo/data).

    python3 scripts/demo_purged_cv.py [--stocks 200] [--date 2020-01-30]
"""

import argparse
import json
import os
import sys
import time

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

FOLDS = 5
LABEL = "fwd_ret"


def load(data_dir, how_many):
    def panel(path):
        df = pd.read_parquet(path)
        out = {}
        for sym, g in df.groupby("symbol", sort=True):
            g = g.sort_values("ts", kind="stable")
            out[str(sym)] = pd.Series(g["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(g["ts"]))
        return out

    mid = panel(os.path.join(data_dir, "mid.parquet"))
    flow = panel(os.path.join(data_dir, "flow.parquet"))
    idx = pd.read_parquet(os.path.join(data_dir, "index.parquet")).sort_values("ts", kind="stable")
    index = pd.Series(idx["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(idx["ts"]))
    symbols = sorted(mid)
    if how_many < len(symbols):
        symbols = [symbols[i] for i in np.linspace(0, len(symbols) - 1, how_many).round().astype(int)]
    return {s: mid[s] for s in symbols}, {s: flow[s] for s in symbols if s in flow}, index


def shuffled(n_rows, seed=0):
    rng = np.random.default_rng(seed)
    order = rng.permutation(n_rows)
    for part in np.array_split(order, FOLDS):
        test = np.sort(part)
        yield np.setdiff1d(np.arange(n_rows), test), test


def time_blocks(times):
    unique = np.unique(times)
    blocks = np.array_split(unique, FOLDS + 1)
    for k in range(1, FOLDS + 1):
        test = np.flatnonzero((times >= blocks[k][0]) & (times <= blocks[k][-1]))
        yield np.flatnonzero(times < blocks[k][0]), test


def score(model_factory, X, y, train, test):
    model = model_factory()
    model.fit(X[train], y[train])
    p = model.predict(X[test])
    t = y[test]
    r2 = 1.0 - float(np.sum((t - p) ** 2)) / float(np.sum((t - t.mean()) ** 2))
    ic = float(np.corrcoef(p, t)[0, 1]) if np.std(p) > 0 else 0.0
    return r2, ic


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stocks", type=int, default=200)
    ap.add_argument("--date", default="2020-01-30")
    args = ap.parse_args()
    from sklearn.ensemble import HistGradientBoostingRegressor

    data_dir = os.path.join(ROOT, "demo", "data", "panels", args.date)
    t0 = time.time()
    mid, flow, index = load(data_dir, args.stocks)
    prog = hitherto.compile_file(os.path.join(ROOT, "examples", "many_stocks.hto"))
    out = prog.run(mid=mid, flow=flow, index=index)
    table = hitherto.frame(out, dropna=False)
    del out
    # Regular hours, 09:30 to 16:00 New York time, and a label to score.
    times_all = table.index.get_level_values("time")
    eastern = times_all.tz_convert("America/New_York") if times_all.tz is not None else \
        times_all.tz_localize("UTC").tz_convert("America/New_York")
    minutes = eastern.hour * 60 + eastern.minute
    keep = (minutes >= 9 * 60 + 30) & (minutes < 16 * 60) & table[LABEL].notna().to_numpy()
    table = table[keep]
    features = list(prog.features)
    table = table[table[features].notna().any(axis=1)]
    X = table[features].to_numpy(dtype="float64")
    y = table[LABEL].to_numpy(dtype="float64")
    times = hitherto.splits._times(table)
    print("%d stocks, %d rows (time, stock) with a label, built in %.0f s"
          % (len(mid), len(table), time.time() - t0))

    cv = hitherto.PurgedSplit(prog, FOLDS)
    print("PurgedSplit: labels read %s ahead; lookback %s (%s)"
          % (hitherto.splits._text(cv.ahead), hitherto.splits._text(cv.back), cv.why_back))

    def model():
        return HistGradientBoostingRegressor(max_iter=200, learning_rate=0.1, max_leaf_nodes=63,
                                             min_samples_leaf=50, early_stopping=False, random_state=0)

    schemes = [
        ("shuffled k-fold", list(shuffled(len(table)))),
        ("time blocks", list(time_blocks(times))),
        ("purged", list(cv.split(table))),
    ]
    results = {}
    for name, folds in schemes:
        t1 = time.time()
        r2s, ics, refused, train_rows = [], [], 0, 0
        for train, test in folds:
            try:
                cv.check(table, train, test)
            except hitherto.LeakySplit:
                refused += 1
            r2, ic = score(model, X, y, train, test)
            r2s.append(r2)
            ics.append(ic)
            train_rows += len(train)
        results[name] = {
            "r2_by_fold": r2s, "ic_by_fold": ics, "r2_mean": float(np.mean(r2s)),
            "ic_mean": float(np.mean(ics)), "folds_refused_by_check": refused,
            "training_rows": train_rows, "seconds": time.time() - t1,
        }
        print("  %-16s R2 %+.4f  IC %+.4f  (folds: %s)  check refused %d of %d  [%.0f s]"
              % (name, np.mean(r2s), np.mean(ics), " ".join("%+.3f" % v for v in ics),
                 refused, len(folds), time.time() - t1))
    # What the purge took out, against the same blocks with no gap.
    blocks_train = results["time blocks"]["training_rows"]
    purged_train = results["purged"]["training_rows"]
    print("  the purge dropped %d of %d training rows (%.2f%%)"
          % (blocks_train - purged_train, blocks_train, 100.0 * (blocks_train - purged_train) / blocks_train))
    record = {
        "date": args.date, "stocks": len(mid), "rows": int(len(table)), "folds": FOLDS,
        "label": LABEL, "features": features, "ahead": hitherto.splits._text(cv.ahead),
        "model": "HistGradientBoostingRegressor(max_iter=200, learning_rate=0.1, max_leaf_nodes=63, "
                 "min_samples_leaf=50, early_stopping=False, random_state=0)",
        "results": results,
    }
    path = os.path.join(ROOT, "demo", "data", "purged_cv.json")
    with open(path, "w") as f:
        json.dump(record, f, indent=1)
    print("wrote " + os.path.relpath(path, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
