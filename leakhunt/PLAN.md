# Leak hunt: what counts, written before looking

Written 2026-11-28, before any candidate below was tested and before any search for prior reports.

## What counts as a find
A find is a function in public, installable code that meets all four:
1. Changed future. Run it twice on series that agree up to a cut and differ after it. Some output at or before the cut differs between the two runs. This is the test, and nothing short of it counts.
2. It is used as a feature or signal, not a target. A function whose job is to look ahead (a label, a forward return) is not a find.
3. It happens on default arguments, in the documented way of calling it.
4. It is not already known. Before saying anything, search the project's issues and pull requests (open and closed), its README and docs, and the web. If any of those describe it, it is a known leak, reported as known.

## How big it is
For each find: which rows are affected (all of them, or only a warm-up at the start), and how far a value moves when the future changes. A leak confined to the first few rows of a series is reported as that, not as a broken indicator.

## Where to look, fixed now
Technical-indicator libraries in pandas that strategies import: `ta`, `pandas-ta`, `finta`, `stockstats`, and freqtrade's `technical`. The first lead, from the milestone 26 reading: `ta`'s KST fills its warm-up rows with the mean of the whole series.

Search each library's source for the patterns that read the future: backward fill (`bfill`, `method="bfill"`, `backfill`), a fill value computed from the whole series (`fill_value=` with `.mean()` and the like), statistics of the whole column (`.min()`, `.max()`, `.mean()`, `.std()` not inside a window), centred windows (`center=True`), and negative shifts (`shift(-`). Every hit is then run through the changed-future test. A pattern match is not a find.

## What gets reported
All candidates tested, with the result of each, including the ones that turn out clean or known. Nothing is reported to a maintainer without Tave's say-so.
