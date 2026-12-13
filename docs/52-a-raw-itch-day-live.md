# 52. A raw ITCH day, live

Until now every real day reached Hitherto through a file in between. `itch-trades` in [itchbook](https://github.com/tavelarocque/itchbook) reads a NASDAQ TotalView-ITCH 5.0 file and writes a tape, one record per execution with the best bid and ask just before it. `scripts/export_itch.py` and `scripts/export_panel.py` then read the tape in numpy and write Parquet files, and the checks start from those. docs/37 linked itchbook's order book into the C++20 engine, but drove it with an invented workload and called a real day "the next step".

`scripts/check_itch_day_live.py` is that step. It compiles `examples/pipeline_fill.hto` to C++20 and links it into one program with itchbook's parser, its `FastBook` order book and its `TapeBuilder`. That program reads a whole day's raw ITCH file, gzip and all. As each execution record comes out of the book it applies the export rules there and then, and pushes the result into a `StreamEngine`, one for every symbol that trades. Nothing is written to disk on the way: no tape and no Parquet.

## The export rules, as records arrive

`export_itch.py` works on a whole day at once: it filters the records, then keeps the last mid and sums the flow at each timestamp. The C++ program does the same one record at a time, for every symbol at once:

- it keeps a record only in the regular session, with no orphan, over-executed or halt flag, in trading state `T`, and of type `E`, `C` or `P`;
- for each symbol it holds the records of the current timestamp. A mid is kept from a record with both sides of the book present and the bid below the ask, and a later one at the same time replaces it. Flow is summed from `E` and `C` records with a known aggressor that are not marked non-printable;
- when a symbol's timestamp moves on, the held time becomes at most one mid row and one flow row, pushed in that order. At the end of the day every symbol's last time is pushed and every engine flushed.

The mid is `(bid + ask) / 20000.0`, from the sum of the two prices in whole ITCH units, as numpy computes it. Writing it as half the sum of two prices already in dollars changes the last bit on many rows. That is one of the planted bugs below.

## What is checked

On each day with a raw file and an export:

1. **The inputs.** For every exported symbol, the mid and flow rows the C++ program pushed are the exported rows: the same timestamps, and values identical to the bit. That covers the single-stock days in `demo/data/` and the 200 stocks of the panel in `demo/data/panels/DAY/`, plus the panel's index fund QQQ (mid only, as exported). A symbol exported twice must be the same both times. The exports read the tape and the C++ program reads the ITCH file, so after the parser and the book the two routes share no code.
2. **The features.** For each of those symbols with both inputs, every `momentum` and `imbalance` row the live engine gave matches the row the compiled pandas program gives on the exported files. The timestamps are the same and the values identical to the bit, with a missing value matching a missing value.
3. **The whole market.** Every symbol of the day runs. The check fails if the ITCH stream is not clean or if any symbol's timestamps go backwards.

## Results

All eight days pass. In all, 1,609 symbol-days were compared (the 200 panel stocks and QQQ each day, plus TRNX on 30 January 2020, which is exported alone and is not in that day's panel; AAPL and CROX, the other two single-stock exports, are in their days' panels, and the two exports of each agree). That is 3,563,545 input rows identical to the exports and 68,431,388 feature rows identical to pandas.

Each day's file is read twice, once without the features and once with them. The times are single runs on an Apple M5 Pro (Apple clang 21, `-O3`), with the gzip file read and decompressed on the measured thread. On 30 December 2019 three runs of the pass with the features took 51.3, 55.1 and 59.5 s, so the run-to-run spread is about 15%.

| Day | ITCH messages | Symbols live | Input rows pushed | Feature rows | Parser, book and tape builder | With rules and every engine | Difference |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2019-01-30 | 368,366,634 | 7,494 | 11,522,003 | 275,188,426 | 43.3 s (117 ns/msg) | 63.2 s (172 ns/msg) | 19.9 s |
| 2019-03-27 | 422,264,305 | 7,472 | 10,588,940 | 277,352,473 | 51.2 s (121 ns/msg) | 70.6 s (167 ns/msg) | 19.3 s |
| 2019-07-30 | 282,229,684 | 7,545 | 11,347,663 | 281,368,547 | 34.8 s (123 ns/msg) | 51.4 s (182 ns/msg) | 16.7 s |
| 2019-08-30 | 310,317,357 | 7,485 | 10,241,144 | 274,156,047 | 37.4 s (121 ns/msg) | 57.6 s (186 ns/msg) | 20.2 s |
| 2019-10-18 | 302,347,067 | 7,458 | 10,399,218 | 270,461,019 | 38.1 s (126 ns/msg) | 58.0 s (192 ns/msg) | 19.9 s |
| 2019-10-30 | 293,989,079 | 7,527 | 10,965,148 | 275,608,742 | 37.8 s (128 ns/msg) | 59.8 s (203 ns/msg) | 22.1 s |
| 2019-12-30 | 268,744,780 | 7,678 | 8,500,897 | 288,359,738 | 35.1 s (131 ns/msg) | 54.9 s (204 ns/msg) | 19.8 s |
| 2020-01-30 | 423,285,709 | 7,654 | 12,492,939 | 282,808,144 | 61.8 s (146 ns/msg) | 82.7 s (195 ns/msg) | 20.9 s |
| All eight | 2,671,544,615 | | 86,057,952 | 2,225,303,136 | 339.5 s (127 ns/msg) | 498.2 s (186 ns/msg) | 158.8 s |

The features add about 20 s a day, and that cost follows the feature rows, not the messages. `pipeline_fill.hto` works on one-second bars, so every symbol that trades gives a row of each feature for every second from its first trade to its last: about 275 million rows a day, against about 10 million input rows. The difference is about 71 ns per feature row, which includes reading each row back to count it. Book and parser alone run at 117 to 146 ns a message. itchbook's README gives 89 to 97 ns for its `FastBook` alone on a MacBook Air M2; here each run also starts a fresh book and builds the tape records.

The raw file for 18 October 2019 has NASDAQ's other file name, `S101819-v50.txt.gz`. The script looks for both names. The message count it reads from that file, 302,347,067, is the count `itch-trades` recorded when it wrote the tape.

## Planted bugs

`scripts/planted_bugs.py` has six new bugs in this script, all caught. With them the full run (`planted_bugs.py --jobs 8`, 83 minutes) has 707 bugs, and all 707 ran and were caught. They are run against it on 30 December 2019 with `--no-timing`. Each run holds about 7 GB, so these runs take turns, as the panel checks do.

| Bug | Caught because |
| --- | --- |
| rows outside the regular session are kept | AAPL has 45,392 mid rows instead of 44,902 |
| non-printable executions count towards flow | AAPL, ABMD and others each gain a flow row |
| the mid keeps the first quote at a timestamp, not the last | mid values differ |
| midnight is taken in Chicago | every timestamp is an hour off |
| the engines are not flushed at the end of the day | the last rows of each feature are missing |
| the mid is half the sum of two prices in dollars | the last bit of many mid values differs |

Three more were written and dropped: a locked or crossed quote giving a mid, records outside trading state `T` kept, and over-executed records kept. I counted the records those rules affect on the exported symbols on all eight days, and there are none. No exported symbol had a locked or crossed NASDAQ quote at an execution in the regular session, a regular-session execution outside state `T`, an over-executed record or a halt flag. A bug in those rules cannot change any row this check compares. The same rules in `export_itch.py` are tested by the invented tape in `scripts/diff_itch.py`, which trips every one of them. Their copies in this script are not tested.

## Limits

- The program is `pipeline_fill.hto` alone. The 200-stock program `many_stocks.hto`, with `top` and `across`, is not run from the raw file; its live engines start from the exported panels (docs/46 and docs/51).
- Only exported symbols are compared, 1,609 symbol-days in all. The other symbols of each day (about 7,300 of the 7,500) are run and counted, but there is nothing to compare them with.
- The comparison of the inputs checks the C++ copy of the export rules against `export_itch.py`. Both read the same `TapeBuilder` records, so a mistake in itchbook's book or tape builder would be in both and would not be seen. itchbook checks those against an independent Python book (its M2 milestone).
- The times are single runs on one machine, and the 30 December repeats spread by about 15%.
- Three of the export rules never come up on these days, as above.
