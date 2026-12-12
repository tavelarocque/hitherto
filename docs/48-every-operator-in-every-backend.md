# 48. Every operator in every backend

Not one of the 619 planted bugs touched the Rust runtime or the Rust code generator. The Rust check ran four programs, so most of `runtime/hto_rt.rs` had never been compiled into a program that was run, and a bug in it would not have been seen. This adds two checks that cover every operator in Rust and C++20, and every mix of arguments the checker accepts for `where` and `clip` in every backend. It also adds a check on names, and 40 planted bugs.

Writing the checks found nine bugs, all in released code. Four gave wrong numbers without any error: the centred windows, the repeated input in the streaming backend, Polars' spread numbers and `clip` with crossed bounds. The rest failed to compile or raised an error.

## What was wrong

| Where | What happened | Since |
| --- | --- | --- |
| Rust and C++20 | `where` and `clip` with streams in the branches or bounds, a number as the first argument, or a panel condition (Rust): 41 of the 52 mixes the checker accepts gave generated code that did not compile | the intrinsics (docs/34) |
| Rust and C++20 | A centred `rolling` window included the row exactly `w/2` before the present. pandas' window is `(t - w/2, t + w/2]`. On bars, where rows always land on the edge, a centred spread came out up to five times too large, and a centred mean was off when rows shared a timestamp | the Rust and C++ backends |
| Python streaming | A node whose two inputs are one series (`x * x`, `fill(s, s)`, `paired(p, p, ...)`, `where(c, s, s)`) was told of each event twice: `s + s` gave every row twice and `p + p` three times, and `where(c, s, s)` came out missing | the streaming backend (docs/33) |
| pandas | `where` and `clip` on two panels whose symbols differ raised `AttributeError` (`'dict' object has no attribute 'iloc'`) instead of treating a missing symbol as an empty stream | the intrinsics |
| Polars | `where` and `clip` spread a number over every time, where pandas spreads it over the times of the first stream among the arguments only | the Polars intrinsics |
| every runtime but pandas | `clip` with bounds that cross, or a missing bound, did not follow pandas' `Series.clip` | the intrinsics |
| Rust | A feature or input named after a reserved word (`final`, `box`, `yield`, `override` and seven more) or `Some` or `None` did not compile | the Rust backend |
| C++20 | An input named `Output` or `v_0`, or a feature named `StreamEngine`, did not compile | the C++ backend |
| Python | An input named `self` raised `TypeError` in `Program.run`, a feature or input named `super` broke the streaming backend, and an input named `engine` broke its `run` | the API and the streaming backend |

The OCaml Incremental backend emitted OCaml that would not build for `where` and `clip` with stream branches or bounds and for a comparison of two streams. It now refuses those with a message, as the Python streaming backend does.

The C++20 live engine and the OCaml Incremental engine had the same-input case right. Both had been checked push for push against the Python streaming backend, but on programs that never used one series twice, so neither check had been comparing them against wrong output.

## The rules now

**`clip(x, lo, hi)`** follows pandas' `Series.clip` in every backend. Both bounds are compared with `x` itself, the upper bound first, and a missing bound does not clip. When the bounds cross, a value above the upper bound gets the upper bound and any other value below the lower bound gets the lower bound. pandas' `clip` on two numbers had used `min(max(x, lo), hi)`, which differs when the bounds cross, and the pandas runtime now uses the same rule there too.

**`where` and `clip` with a mix of arguments**, as the pandas runtime does them:
- a number is spread over the times of the first stream among the three arguments;
- the three are then lined up on every time any of them has, a missing value where one has no row;
- a panel is taken symbol by symbol over the symbols of all its panels, an empty stream standing in for a symbol a panel lacks.

Rust and C++ do this in `where_any`, `clip_any` and `ternary_panel`. The fast paths for a stream or panel with number arguments, and for three streams in `where`, are unchanged.

**A centred window** for a row at `t` is `(t - w/2, t + w/2]`. For an odd width in nanoseconds the extra nanosecond goes on the left, as in `paired`, so `rolling` and `paired` now agree.

**Names.**
- Rust escapes its reserved words, `Some`, `None`, `Ok`, `Err`, `end_ts` and names of the form `v_<number>`, as it already did its keywords.
- C++ escapes `Output`, `StreamEngine` and `v_<number>`.
- `Program.run`, `Program.stream` and the streaming `replay` take `self` positionally only.
- The generated streaming class calls its base class by name rather than through `super()`.

## The checks

`scripts/check_native_operators.py` runs five programs through `rustc -O` and the C++ compiler:
- `live_ops` and `extra_ops` from the C++ live check;
- `more_ops`, which calls every remaining operator, every aggregation and both window modes among them;
- `revised`, a bitemporal series with late and same-moment revisions;
- `mixes`, which has every `where` and `clip` mix over a number, two streams and two panels (272 outputs).

Each runs on three invented panels and one with times snapped to 100 ms, so that many rows share a timestamp. In the mixes the two panels have different symbols. Every output must have pandas' timestamps and missing values, and values within 1e-9. All but six must also be identical to the last bit, and in both backends they are:

| | Outputs | Rows | Identical to the last bit |
| --- | ---: | ---: | ---: |
| Rust | 338 | 1,827,777 | 332 |
| C++20 | 338 | 1,827,777 | 332 |

The six that are not identical are the expanding and full-sample z-scores and the centred windows, which are pandas' own (README, Limits). The centred spread is held to 1e-7: pandas slides its sums along the series, and what is left over of rows long gone moves it by a few parts in a billion.

The same mixes go through Polars, where all 272 match pandas. They also go through the Python streaming backend: the 24 it accepts match pandas, and the other 248 must be refused with a message.

`scripts/check_names.py` takes every keyword and reserved word of Python, Rust, C++ and OCaml and every name the generators use themselves: 215 of them that the language accepts as names. It makes each one an input of one program and a feature of another. Both programs must give pandas' output in Polars and in the Python streaming backend, must compile with `rustc` and the C++ compiler, and must emit OCaml. It takes about two seconds.

Same-input operations were also added to the existing checks:
- `scripts/check_stream_backend.py` now runs a program of them against pandas, with a `clip` whose bounds cross;
- `scripts/check_cpp_live.py` gained four same-input features in `extra_ops`, compared with pandas and push for push with Python;
- `scripts/check_ocaml_panels.py` gained same-input features and crossed-bound `clip`s on a stream and a panel.

## Planted bugs

40 new bugs, 659 in all. On the full run (`planted_bugs.py --jobs 8`, 54 minutes) all 635 that could run were caught; the other 24 need a day exported from an ITCH tape, as before.

| Where | Bugs |
| --- | ---: |
| Rust runtime | 20 |
| Rust generator | 4 |
| C++20 runtime and generator | 6 |
| Python streaming runtime and generator | 5 |
| Polars | 3 |
| OCaml Incremental | 1 |
| the API | 1 |

Their routing:
- `runtime/hto_rt.rs` and `hitherto/emit_rust.py` now have routing of their own: `check_native_operators.py --only rust`, `check_ir_and_rust.py` and `check_names.py`.
- C++20 bugs also run `check_native_operators.py --only cpp` and `check_names.py`.
- `hitherto/emit_stream.py` joins the streaming runtime's routing, which adds the mixes and the names check.
- Polars bugs add the mixes.
- Package bugs add the names check.

The first run caught 34 of the 40. The six it missed showed inputs no check had:
- a window with a minimum count over data with missing values;
- `fill` from a stream with no row where the first is missing;
- `ever` over a symbol that is missing throughout;
- ties in `top`;
- an `across` mean over symbols with identical values;
- a crossed-bound `clip` in the Python streaming backend.

`more_ops` and the streaming check now have each, and all 40 are caught.

## Limits

- The two checks run the Rust and C++ batch code. The C++ live engine gets the same-input features but not the mixes, since it refuses `where` and `clip` with stream arguments. The Rust backend has no live engine.
- OCaml Incremental and the Python streaming backend still refuse most `where` and `clip` mixes: 248 of 272 for the streaming backend, with a message.
- The names check compiles C++ with `-fsyntax-only` and Rust with `--emit=metadata`, so it shows that the names compile, not what the programs compute; the operator check does that, with ordinary names.
- `clip` now does the same thing in every backend, pandas' `Series.clip`. For bounds that cross, which is likely a mistake in the program, that answer is pandas' choice and not an obvious one.
