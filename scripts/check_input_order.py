#!/usr/bin/env python3
"""Every batch backend refuses inputs whose stamps are out of order.

The operators walk a stream once. Given a clock out of order, backward `asof`
hands a tick a row stamped after it, which is the future, and nothing fails.
So each generated `run` checks its inputs first. This compiles one program to
pandas, Rust and C++20 and hands each the same good and bad inputs.

    python3 scripts/check_input_order.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

SOURCE = """input clock : Stream[event, lag 0ms]
input value : Stream[event, lag 0ms]
input grid : Stream[bar 1us, lag 0ms]
input many : Panel[event, lag 0ms]
input who : Universe[bar 1us, lag 0ms]
input gdp : Bitemporal[bar 1us]
feature held = asof(clock, value)
feature known = as_of(clock, gdp)
feature on_grid = shift(grid, 1us)
feature each = many + 1
feature group = across(shift(bar(many, 1us, last), 1us), who, demean)
"""

ORDER = "must have strictly increasing timestamps"
GOOD = {"clock": [1, 5], "value": [5], "grid": [1000, 2000], "many": [1, 2], "who": [1000, 2000], "gdp": [2000, 1000]}
# Case, input changed, its stamps, and what each refusal has to say.
CASES = [
    ("good inputs", None, None, None),
    ("empty streams", "value", [], None),
    ("negative stamps on the grid", "grid", [-2000, -1000], None),
    ("clock out of order", "clock", [5, 1], "input `clock` " + ORDER),
    ("rows out of order", "value", [5, 1], "input `value` " + ORDER),
    ("last two rows out of order", "value", [1, 5, 4], "input `value` " + ORDER),
    ("a stamp twice", "clock", [1, 1], "input `clock` " + ORDER),
    ("a bar off its grid", "grid", [1000, 2500], "input `grid` "),
    ("a panel symbol out of order", "many", [2, 1], "input `many["),
    ("a universe out of order", "who", [2000, 1000], "input `who["),
    ("a universe off its grid", "who", [1000, 1500], "input `who["),
    ("event times off their grid", "gdp", [1000, 1500], "input `gdp` "),
]


def python_says(run, inputs):
    def stream(ts):
        return pd.Series([float(i) for i in range(len(ts))], index=pd.DatetimeIndex(pd.to_datetime(ts, unit="ns")), dtype="float64")

    try:
        run(
            stream(inputs["clock"]), stream(inputs["value"]), stream(inputs["grid"]),
            {"A": stream([1, 2]), "B": stream(inputs["many"])},
            {"A": stream([1000]).index, "B": stream(inputs["who"]).index},
            pd.DataFrame({"event_ts": stream(inputs["gdp"]).index, "known_ts": stream(inputs["gdp"]).index, "value": 1.0}),
        )
    except ValueError as e:
        return str(e)
    return None


RUST = """mod gen;
use gen::hto_rt::{Bitemporal, Panel, Stream, Universe};
fn ts(a: &str) -> Vec<i64> { a.split(',').filter(|x| !x.is_empty()).map(|x| x.parse().unwrap()).collect() }
fn st(t: Vec<i64>) -> Stream { let n = t.len(); Stream::from_vecs(t, (0..n).map(|i| i as f64).collect()) }
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let many: Panel = [("A".to_string(), st(vec![1, 2])), ("B".to_string(), st(ts(&a[4])))].into_iter().collect();
    let who: Universe = [("A".to_string(), vec![1000]), ("B".to_string(), ts(&a[5]))].into_iter().collect();
    let e = ts(&a[6]);
    let gdp = Bitemporal { known_ts: e.clone(), val: vec![1.0; e.len()], event_ts: e };
    gen::run(&st(ts(&a[1])), &st(ts(&a[2])), &st(ts(&a[3])), &many, &who, &gdp);
}
"""

CPP = """#include "gen.hpp"
#include <cstdio>
#include <sstream>
static std::vector<std::int64_t> ts(const char* a) {
  std::vector<std::int64_t> out; std::stringstream s(a); std::string x;
  while (std::getline(s, x, ',')) out.push_back(std::stoll(x));
  return out;
}
static hto_rt::Stream st(std::vector<std::int64_t> t) {
  std::vector<double> v; for (std::size_t i = 0; i < t.size(); ++i) v.push_back(double(i));
  return hto_rt::Stream::from_vecs(t, v);
}
int main(int, char** a) {
  const hto_rt::Panel many{{"A", st({1, 2})}, {"B", st(ts(a[4]))}};
  const hto_rt::Universe who{{"A", {1000}}, {"B", ts(a[5])}};
  const auto e = ts(a[6]);
  const hto_rt::Bitemporal gdp{e, e, std::vector<double>(e.size(), 1.0)};
  try { hitherto_gen::run(st(ts(a[1])), st(ts(a[2])), st(ts(a[3])), many, who, gdp); }
  catch (const std::invalid_argument& e) { std::fprintf(stderr, "%s\\n", e.what()); return 101; }
  // Unequal lengths would be read past the end, so they are refused too.
  int taken = 0;
  try { hitherto_gen::run({{1, 2}, {0.0}}, st({}), st({}), many, who, gdp); ++taken; }
  catch (const std::invalid_argument&) {}
  try { hitherto_gen::run(st({1}), st({}), st({}), many, who, {{1000, 2000}, {1000, 2000}, {0.0}}); ++taken; }
  catch (const std::invalid_argument&) {}
  if (taken) std::fprintf(stderr, "%d inputs with fewer values than timestamps were taken\\n", taken);
  return taken;
}
"""


def binary_says(exe, inputs):
    args = [",".join(str(t) for t in inputs[k]) for k in ("clock", "value", "grid", "many", "who", "gdp")]
    r = subprocess.run([exe] + args, capture_output=True, text=True)
    if r.returncode == 0:
        return None
    if r.returncode != 101:
        raise AssertionError("exit %d: %s" % (r.returncode, r.stderr))
    return r.stderr


def build(tmp):
    """The compiled programs that this machine can make, by name."""
    out = {}
    rustc = shutil.which("rustc") or os.path.expanduser("~/.cargo/bin/rustc")
    cxx = shutil.which("clang++") or shutil.which("g++")
    if os.path.exists(rustc):
        shutil.copy(os.path.join(ROOT, "runtime", "hto_rt.rs"), tmp)
        os.makedirs(os.path.join(tmp, "gen"))
        shutil.move(os.path.join(tmp, "hto_rt.rs"), os.path.join(tmp, "gen", "hto_rt.rs"))
        with open(os.path.join(tmp, "gen.rs"), "w") as f:
            f.write(hitherto.compile(SOURCE, backend="rust").python)
        with open(os.path.join(tmp, "main.rs"), "w") as f:
            f.write(RUST)
        subprocess.run([rustc, "--edition", "2021", "-O", "-Awarnings", "-o", "rs", "main.rs"], cwd=tmp, check=True)
        out["rust"] = os.path.join(tmp, "rs")
    if cxx:
        shutil.copy(os.path.join(ROOT, "runtime", "hto_rt.hpp"), tmp)
        with open(os.path.join(tmp, "gen.hpp"), "w") as f:
            f.write(hitherto.compile(SOURCE, backend="cpp").python)
        with open(os.path.join(tmp, "main.cpp"), "w") as f:
            f.write(CPP)
        subprocess.run([cxx, "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-o", "cc", "main.cpp"], cwd=tmp, check=True)
        out["c++"] = os.path.join(tmp, "cc")
    return out


def main():
    scope = {}
    exec(hitherto.compile(SOURCE).python, scope)
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        built = build(tmp)
        backends = {"pandas": lambda i: python_says(scope["run"], i)}
        for name, exe in built.items():
            backends[name] = lambda i, exe=exe: binary_says(exe, i)
        for case, key, ts, want in CASES:
            inputs = dict(GOOD)
            if key:
                inputs[key] = ts
            for name, says in backends.items():
                got = says(inputs)
                if (got is None) != (want is None) or (want and want not in got):
                    problems.append("%s, %s: wanted %r, got %r" % (name, case, want, got))
    if problems:
        print("\n".join(problems))
        return 1
    missing = [n for n in ("rust", "c++") if n not in built]
    print(
        "input order verified on %s: %d inputs accepted, %d refused%s"
        % (", ".join(backends), sum(c[3] is None for c in CASES), sum(c[3] is not None for c in CASES),
           "; no compiler for " + ", ".join(missing) if missing else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
