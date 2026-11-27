#!/usr/bin/env python3
"""Compile a pipeline and run it on one real day of NASDAQ data.

The days are whatever scripts/export_itch.py has put in demo/data/. The
program is compiled to Python by `htoc`, loaded, and run on the day's
mid-quotes and trades.

Needs pandas and pyarrow. Usage, from the repo root after `dune build`:
    python3 scripts/demo_itch.py                              # pipeline_fill.hto on Apple
    python3 scripts/demo_itch.py pipeline.hto                  # the original target program
    python3 scripts/demo_itch.py pipeline_fill.hto TRNX_2020-01-30    # another symbol-day
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import pandas as pd
    import pyarrow  # noqa: F401
except ImportError as missing:
    print("this script needs pandas and pyarrow: %s" % missing)
    sys.exit(2)

import itch_inputs  # noqa: E402


def main():
    file_name = sys.argv[1] if len(sys.argv) > 1 else "pipeline_fill.hto"
    name = sys.argv[2] if len(sys.argv) > 2 else itch_inputs.DEFAULT
    loaded = itch_inputs.load(name)
    if loaded is None:
        have = [d["name"] for d in itch_inputs.datasets()]
        print("%s is not in demo/data/. There: %s" % (name, ", ".join(have)) if have else itch_inputs.HOW_TO_EXPORT)
        return 2
    mid, flow = loaded
    run = itch_inputs.load_run(itch_inputs.compile_pipeline(file_name))

    began = time.perf_counter()
    result = run(mid, flow)
    took = time.perf_counter() - began

    print("%s on %s: %d mid-quote rows and %d trade rows, run in %.0f ms"
          % (file_name, name.replace("_", " "), len(mid), len(flow), 1000 * took))
    for group in ("features", "labels"):
        for name, values in result[group].items():
            print("%-8s %-10s %5d rows, %5d with a value"
                  % (group[:-1], name, len(values), int(values.notna().sum())))
    table = pd.DataFrame({**result["features"], **result["labels"]})
    eastern = table.tz_convert("America/New_York")
    noon = eastern.between_time("12:00:00", "12:00:07")
    print()
    print("eight seconds from noon, New York time:")
    print(noon.to_string(float_format=lambda v: "%.6f" % v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
