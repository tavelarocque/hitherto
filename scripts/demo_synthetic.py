#!/usr/bin/env python3
"""Compile the target program and run it on made-up data.

This is the smallest end-to-end run there is: `examples/pipeline.hto` is
compiled to Python by `htoc`, the Python is loaded, and its `run`
function is called on ten minutes of invented mid-prices and trades.
The data means nothing. The point is that the whole chain works, from
source text to features.

Needs pandas. Usage, from the repo root after `dune build`:
    python3 scripts/demo_synthetic.py
"""

import os
import random
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import pandas as pd
except ImportError:
    print("pandas is not installed: python3 -m pip install pandas")
    sys.exit(2)


def invented_data(seed=0, seconds=600):
    """Ten minutes of mid-price updates and signed trade sizes, at uneven
    times. `seconds` asks for a longer or shorter stretch."""
    rng = random.Random(seed)
    start = pd.Timestamp("2026-01-05 14:30:00", tz="UTC").value  # nanoseconds
    mid_rows, flow_rows = [], []
    price, t = 100.0, start
    while t < start + seconds * 10**9:
        t += rng.randrange(20, 900) * 10**6  # 20 to 900 milliseconds later
        price += rng.choice([-0.01, 0.0, 0.0, 0.01])
        mid_rows.append((t, round(price, 2)))
        if rng.random() < 0.4:
            flow_rows.append((t + 10**6, rng.choice([-300, -100, 100, 100, 200])))

    def series(rows):
        index = pd.to_datetime([t for t, _ in rows], unit="ns", utc=True)
        return pd.Series([float(v) for _, v in rows], index=index)

    return series(mid_rows), series(flow_rows)


def main():
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2
    source = os.path.join(ROOT, "examples", "pipeline.hto")
    compiled = subprocess.run([HTOC, source], capture_output=True, text=True)
    if compiled.returncode != 0:
        print(compiled.stderr)
        return 1

    namespace = {}
    exec(compile(compiled.stdout, "pipeline.py", "exec"), namespace)
    mid, flow = invented_data()
    result = namespace["run"](mid, flow)

    print("inputs: %d mid-price updates and %d trades over ten minutes" % (len(mid), len(flow)))
    for group in ("features", "labels"):
        for name, values in result[group].items():
            present = values.dropna()
            print(
                "%-8s %-10s %4d rows, %4d with a value, from %s to %s"
                % (group[:-1], name, len(values), len(present),
                   values.index[0].strftime("%H:%M:%S"), values.index[-1].strftime("%H:%M:%S"))
            )
    table = pd.DataFrame({**result["features"], **result["labels"]})
    print()
    print("rows 120 to 124, two minutes in:")
    print(table.iloc[120:125].to_string(float_format=lambda v: "%.6f" % v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
