# 47. The C++, Rust and OCaml runtimes in the package

Code from `--backend cpp`, `--backend rust` and `--backend ocaml` is not standalone. A C++ header starts with `#include "hto_rt.hpp"`, a Rust file with `pub mod hto_rt;`, and OCaml code calls `Hto_rt_incr`. Until now those three files lived only in this repository's `runtime/` folder and `pip install hitherto` left them out, so anyone using an install had to fetch them from GitHub and keep them at the same version as the compiler by hand.

## What changed

- A build copies `runtime/hto_rt.hpp`, `runtime/hto_rt.rs` and `runtime/hto_rt_incr.ml` into the package as `hitherto/runtime/`. This is done by a short `setup.py` hook, since setuptools package data cannot reach outside the package folder, and `MANIFEST.in` puts the three files in the sdist. The runtimes stay in `runtime/` in the repository, where every script and check already looks for them.
- `hitherto --runtime-dir` prints that folder, and `hitherto.runtime_dir()` returns it. In a checkout of the repository both give `runtime/`.
- The wheel is still `py3-none-any`. Nothing is compiled at install time.

Using them:

```sh
hitherto --backend cpp features.hto -o features.hpp
clang++ -std=c++20 -O2 -I "$(hitherto --runtime-dir)" main.cpp -o main

hitherto --backend rust features.hto -o src/features.rs
cp "$(hitherto --runtime-dir)/hto_rt.rs" src/

hitherto --backend ocaml features.hto -o features.ml
cp "$(hitherto --runtime-dir)/hto_rt_incr.ml" .
```

The OCaml code also needs Jane Street's `core` and `incremental` (`opam install core incremental`) and a dune file beside it that names them, as the repository's own OCaml checks write:

```
(executable
 (name main)
 (libraries core incremental))
```

The runtime and the generated code come from the same install, so they are always the same version.

## How it is checked

`scripts/check_package.py` already copied what a release holds into an empty folder, installed it with pip and used it from a Python that cannot see the repository. It now goes the way a release does: setuptools builds an sdist from that copy, and pip installs the sdist. On top of the old checks:

1. `hitherto --runtime-dir` from the install must name `hitherto/runtime` inside the install folder.
2. The three installed files must be byte for byte the ones in `runtime/`.
3. The installed command compiles `examples/pipeline.hto` to C++, and a small `main.cpp` built with `-I "$(hitherto --runtime-dir)"` must compile and run. On this machine it builds with Apple Clang 21.0.0 and gives 32 momentum rows from 120 invented rows.
4. The installed command compiles the same program to Rust, and `rustc --crate-type lib` must build it with `hto_rt.rs` copied from the install.

Steps 3 and 4 are skipped, and the check says so, on a machine without a C++ compiler or `rustc`. The OCaml runtime is checked only by steps 1 and 2, because building it needs `Core` and `Incremental`, and this check runs with no OCaml on the path on purpose.

## Planted bugs

Six bugs were added to `scripts/planted_bugs.py` and routed to `scripts/check_package.py`. Each was caught:

1. The build leaves the OCaml runtime out of the package.
2. The build puts the runtimes in `hitherto/` instead of `hitherto/runtime/`.
3. `MANIFEST.in` leaves `hto_rt.hpp` out of the sdist. Installing straight from the folder, as the check did before, would not have caught this one, because pip then makes no sdist.
4. An install looks for its runtimes only where a checkout keeps them.
5. `hitherto --runtime-dir` prints the folder above the runtimes.
6. The build copies the Rust runtime under the C++ runtime's name.

`runtime_dir` lives in its own module, `hitherto/native.py`, so that bugs in it go to the package check without moving the bugs in `hitherto/support.py` elsewhere.

## Limits

- `hitherto --runtime-dir` is a flag of the Python command only. `htoc` has no backends other than pandas and does not have it.
- The C++ and Rust builds in the check use one small program. The runtimes themselves are tested by `scripts/check_cpp_backend.py`, `scripts/check_cpp_live.py` and `scripts/check_ir_and_rust.py` against the repository copy, which step 2 shows is the same file.

## Version 0.10.0

Version 0.10.0 covers this, live `top` and `across` in the OCaml Incremental backend (docs/45) and in the C++20 backend (docs/46), CI runs for the Python live check, the C++20 checks and a build of the installed C++ runtime with g++, and every operator checked in Rust and C++20 with the nine fixes that came out of it (docs/48).
