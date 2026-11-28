"""Planted bugs for leakhunt/stochrsi_measure.py.

Each bug is applied to a copy of the script, which is then run. A bug is
caught when the copy exits with an error. The clean script must exit
cleanly first, or nothing below means anything.

Usage, from the repo root, with a Python that has finta:
    python leakhunt/planted.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "stochrsi_measure.py")
ONLY = sys.argv[1:]  # names to run, for retrying one bug

# "The as-of check never runs" was missed the first time: the as-of version
# was right, so skipping its check changed no output. The script now counts
# the bars it checked and fails if the count is short, and the bug is caught.
BUGS = [
    ("the as-of version takes the range of the whole table",
     "    low, high = rsi.cummin(), rsi.cummax()",
     "    low, high = rsi.cummin() * 0 + rsi.min(), rsi.cummax() * 0 + rsi.max()"),
    ("the as-of version averages one value too many",
     "    return ((rsi.rolling(window=PERIOD).mean() - low)",
     "    return ((rsi.rolling(window=PERIOD + 1).mean() - low)"),
    ("the as-of version takes the range up to the bar before",
     "    low, high = rsi.cummin(), rsi.cummax()",
     "    low, high = rsi.cummin().shift(1), rsi.cummax().shift(1)"),
    ("the backtested version uses a different RSI period",
     "    return TA.STOCHRSI(ohlc, rsi_period=PERIOD, stoch_period=PERIOD).to_numpy(dtype=\"float64\")",
     "    return TA.STOCHRSI(ohlc, rsi_period=PERIOD + 1, stoch_period=PERIOD).to_numpy(dtype=\"float64\")"),
    ("the plain loop enters above the threshold",
     "            if value[t] < ENTER:\n                held = t",
     "            if value[t] > ENTER:\n                held = t"),
    ("the plain loop leaves the last position open",
     "    if held is not None:\n        out.append((held, len(value) - 1))\n        gains.append",
     "    if False:\n        out.append((held, len(value) - 1))\n        gains.append"),
    ("the plain loop's return is the wrong way round",
     "            gains.append(float(close[t]) / float(close[held]) - 1.0)",
     "            gains.append(float(close[held]) / float(close[t]) - 1.0)"),
    ("the array route exits at the entry bar's list position",
     "        j = np.searchsorted(exits, entry, side=\"right\")",
     "        j = np.searchsorted(exits, entry - 50, side=\"right\")"),
    ("the array route's returns are the wrong way round",
     "    return out, close[pairs[:, 1]] / close[pairs[:, 0]] - 1",
     "    return out, close[pairs[:, 0]] / close[pairs[:, 1]] - 1"),
    ("the price drifts upward",
     "np.random.RandomState(seed).normal(0.0, STEP, BARS)",
     "np.random.RandomState(seed).normal(0.02, STEP, BARS)"),
    ("the as-of check never runs",
     "        if seed < CHECKED_PATHS:\n            bad = check_as_of(ohlc, b)",
     "        if seed < 0:\n            bad = check_as_of(ohlc, b)"),
    ("the as-of check compares a bar to the bar before",
     "        ours = value[t]\n",
     "        ours = value[t - 1]\n"),
]


def run(path):
    return subprocess.run([sys.executable, "-I", path], capture_output=True, text=True).returncode


def main():
    clean = open(SCRIPT).read()
    work = tempfile.mkdtemp()
    try:
        copy = os.path.join(work, "stochrsi_measure.py")
        open(copy, "w").write(clean)
        if run(copy) != 0:
            print("the clean script fails, so no planted bug can be judged")
            return 1
        missed = []
        for name, old, new in BUGS:
            if ONLY and name not in ONLY:
                continue
            if clean.count(old) != 1:
                print("cannot apply: %s" % name)
                missed.append(name)
                continue
            open(copy, "w").write(clean.replace(old, new))
            caught = run(copy) != 0
            print("%-7s %s" % ("caught" if caught else "MISSED", name))
            if not caught:
                missed.append(name)
        tried = [b for b in BUGS if not ONLY or b[0] in ONLY]
        print("%d of %d planted bugs caught" % (len(tried) - len(missed), len(tried)))
        return 1 if missed else 0
    finally:
        shutil.rmtree(work)


if __name__ == "__main__":
    sys.exit(main())
