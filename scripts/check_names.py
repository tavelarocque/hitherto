#!/usr/bin/env python3
"""Names the generated code could trip over, in every backend.

Each backend writes the names of a program's inputs and outputs into code
of its own language, beside names of its own. An input called `final`
broke the Rust output (a word Rust reserves), one called `Output` broke
the C++ (the name of the generated struct), one called `self` broke
`Program.run`, and a feature called `super` or an input called `engine`
broke the Python streaming backend. This takes every keyword and reserved
word of Python, Rust, C++ and OCaml, and every name the generators use
themselves, and for each one the language accepts makes it an input of
one program and a feature of another. Both programs must run in the
pandas, Polars and Python streaming backends with the same output as
pandas, must compile with `rustc` and the C++ compiler, and must emit
OCaml.
"""

import keyword
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
from hitherto.emit_cpp import _CPP_KW  # noqa: E402
from hitherto.emit_ocaml import _OCAML_KW  # noqa: E402

RUST_WORDS = (
    "as break const continue crate else enum extern false fn for if impl in let loop match mod move mut pub "
    "ref return self Self static struct super trait true type unsafe use where while async await dyn abstract "
    "become box do final macro override priv typeof unsized virtual yield try gen union"
).split()
# Names the generated code itself uses, in one backend or another.
GENERATED = (
    "run Output StreamEngine hto_rt hto_rt_stream hto_rt_polars hitherto_gen end_ts end_ns std main engine features "
    "labels live flush advance intern clock out result v_0 v_1 v_2 n_0 s_0 b_0 Some None Ok Err String Vec f64 "
    "i64 double int64_t Stream Panel Universe np pd pl math super self cls "
    "set_lateness lateness release feed_x late pushed collect clear_out held"
).split()


def candidate_names():
    names = set(RUST_WORDS) | set(_CPP_KW) | set(_OCAML_KW) | set(keyword.kwlist) | set(GENERATED)
    keep = []
    for name in sorted(names):
        try:
            hitherto.compile(f"input {name} : Stream[event, lag 0ms]\nfeature f = {name} * 2.0\n", name="n.hto")
        except hitherto.CompileError:
            continue  # the language does not take it as a name
        keep.append(name)
    return keep


def programs(names):
    # Every name an input, each read by a window and a bar so that the
    # backends' bar and window code see it; and every name a feature.
    inputs = "".join(f"input {n} : Stream[event, lag 0ms]\n" for n in names)
    inputs += "".join(f"feature f_{i} = rolling({n}, 2s, trailing, sum)\nfeature g_{i} = bar({n}, 2s, last)\n"
                      for i, n in enumerate(names))
    features = "input px : Stream[event, lag 0ms]\nlet b = bar(px, 2s, last)\n"
    features += "".join(f"feature {n} = rolling(b, 4s, trailing, mean) + {i}.0\n" for i, n in enumerate(names))
    # Every name a number input too, which the engines take in their
    # constructors beside a flag of their own.
    numbers = "input px : Stream[event, lag 0ms]\nlet r = rolling(px, 2s, trailing, sum)\n"
    numbers += "".join(f"input {n} : Num\n" for n in names)
    numbers += "".join(f"feature f_{i} = r * {n}\n" for i, n in enumerate(names))
    return {"as_inputs": inputs, "as_features": features, "as_numbers": numbers}


def frame(series):
    import polars as pl
    return pl.DataFrame({"ts": pl.Series("ts", series.index), "value": series.to_numpy(dtype="float64")})


def same(a, b):
    return (a != a and b != b) or abs(a - b) <= 1e-12 * max(1.0, abs(a))


def find_cxx():
    for cand in (os.environ.get("CXX"), "clang++", "g++", "c++"):
        if cand and shutil.which(cand):
            return shutil.which(cand)
    return None


def find_rustc():
    path = shutil.which("rustc") or os.path.expanduser("~/.cargo/bin/rustc")
    return path if os.path.exists(path) else None


def have_polars():
    try:
        import polars  # noqa: F401
    except ImportError:
        return False
    return True


def main():
    names = candidate_names()
    base = pd.Timestamp("2020-01-30 09:30:00")
    px = pd.Series(np.cumsum(np.linspace(-1, 1, 40)) + 100.0,
                   index=pd.DatetimeIndex([base + pd.Timedelta(i * 700, unit="ms") for i in range(40)]))
    problems = []
    rustc, cxx = find_rustc(), find_cxx()
    backends = ("polars", "stream") if have_polars() else ("stream",)
    with tempfile.TemporaryDirectory(prefix="hto-names-") as tmp:
        shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(tmp, "hto_rt.rs"))
        for label, src in programs(names).items():
            prog_inputs = hitherto.compile(src, name=f"{label}.hto").inputs
            values = {n: (px if label != "as_numbers" or n == "px" else 1.5) for n in prog_inputs}
            ref = hitherto.compile(src, name=f"{label}.hto").run(**values)["features"]
            for backend in backends:
                try:
                    prog = hitherto.compile(src, name=f"{label}.hto", backend=backend)
                    given = ({k: frame(v) if isinstance(v, pd.Series) else v for k, v in values.items()}
                             if backend == "polars" else values)
                    out = prog.run(**given)["features"]
                except Exception as e:  # noqa: BLE001
                    problems.append(f"{backend} {label}: {type(e).__name__}: {str(e)[:200]}")
                    continue
                for name, series in ref.items():
                    if backend == "polars":
                        got = out[name]["value"].to_list()
                    else:
                        got = [v for _, v in out[name]]
                    want = series.to_numpy(dtype="float64").tolist()
                    if len(got) != len(want) or not all(same(a, b) for a, b in zip(want, got)):
                        problems.append(f"{backend} {label}: `{name}` differs from pandas")
            rs = hitherto.compile(src, name=f"{label}.hto", backend="rust").python
            with open(os.path.join(tmp, f"{label}.rs"), "w", encoding="utf-8") as f:
                f.write(rs)
            if rustc:
                r = subprocess.run([rustc, "--crate-type", "lib", "--emit=metadata", "-o",
                                    os.path.join(tmp, f"{label}.rmeta"), os.path.join(tmp, f"{label}.rs")],
                                   cwd=tmp, capture_output=True, text=True)
                if r.returncode:
                    problems.append(f"rust {label}: does not compile: {r.stderr.strip().splitlines()[0]}")
            cpp = hitherto.compile(src, name=f"{label}.hto", backend="cpp").python
            with open(os.path.join(tmp, f"{label}.hpp"), "w", encoding="utf-8") as f:
                f.write(cpp)
            if cxx:
                r = subprocess.run([cxx, "-std=c++20", "-fsyntax-only", "-I", os.path.join(ROOT, "runtime"),
                                    "-x", "c++", os.path.join(tmp, f"{label}.hpp")], capture_output=True, text=True)
                if r.returncode:
                    problems.append(f"cpp {label}: does not compile: {r.stderr.strip().splitlines()[0]}")
            try:
                hitherto.compile(src, name=f"{label}.hto", backend="ocaml")
            except Exception as e:  # noqa: BLE001
                problems.append(f"ocaml {label}: {type(e).__name__}: {str(e)[:200]}")
    if problems:
        for p in problems:
            print("PROBLEM", p)
        return 1
    missing = [what for what, have in (("Polars", have_polars()), ("rustc", rustc), ("a C++ compiler", cxx))
               if not have]
    print(f"{len(names)} keyword and generated names, as inputs and as features: same output as pandas in "
          f"{' and '.join(b if b != 'stream' else 'the Python streaming backend' for b in backends)}, "
          f"{'compiled by rustc, ' if rustc else ''}{'compiled by the C++ compiler, ' if cxx else ''}emitted as OCaml"
          + (f" ({', '.join(missing)} not found here, so not tried)" if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
