#!/usr/bin/env python3
"""The Lean model of an operator and the Rust operator give the same answers.

proofs/HithertoSoundness.lean proves things about `asofLoop`, a model of the
loop in runtime/hto_rt.rs. Nothing in the proof reads the Rust, so a slip in
copying the loop would leave a true theorem about the wrong program. This runs
both on the same random cases: the definitions out of the proof file itself,
through `lean --run`, and the runtime through rustc.

It is a test and not a proof: it covers the cases it draws. Half of them have
stamps out of order, where the theorems say nothing but the two loops should
still agree. A value is its row's number, so handing over the wrong row shows
even where two rows carry the same stamp.

    python3 scripts/check_lean_model.py [--require] [cases] [seed]

Exits 0 with a note if this machine has no lean or no rustc, or 1 with --require.
"""

import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

LEAN = """
def ints (s : String) : List Int :=
  ((s.splitOn ",").filter (fun x => !x.isEmpty)).map (fun x => x.trimAscii.toString.toInt!)

def numbered : Int -> List Int -> Hitherto.Rows Int
  | _, [] => []
  | n, t :: ts => (t, n) :: numbered (n + 1) ts

def say (r : List (Option Int)) : String :=
  ",".intercalate (r.map (fun | some v => toString v | none => "-"))

partial def main : IO Unit := do
  let line <- (<- IO.getStdin).getLine
  if line.isEmpty then return
  match line.trimAscii.toString.splitOn "|" with
  | [clock, rows] => IO.println (say (Hitherto.asofLoop (ints clock) (numbered 0 (ints rows)) none))
  | _ => throw (IO.userError s!"bad case {line}")
  main
"""

RUST = """#[allow(dead_code)]
mod hto_rt;
use hto_rt::Stream;
use std::io::BufRead;
fn stream(a: &str) -> Stream {
    let ts: Vec<i64> = a.split(',').filter(|x| !x.is_empty()).map(|x| x.parse().unwrap()).collect();
    let val = (0..ts.len()).map(|i| i as f64).collect();
    Stream::from_vecs(ts, val)
}
fn main() {
    for line in std::io::stdin().lock().lines() {
        let line = line.unwrap();
        let (clock, rows) = line.split_once('|').unwrap();
        let out = hto_rt::asof(&stream(clock), &stream(rows), "backward");
        let said: Vec<String> =
            out.val.iter().map(|v| if v.is_nan() { "-".to_string() } else { format!("{}", v) }).collect();
        println!("{}", said.join(","));
    }
}
"""


def find(name, *places):
    path = shutil.which(name)
    for place in places:
        path = path or (os.path.expanduser(place) if os.path.exists(os.path.expanduser(place)) else None)
    return path


def draw(rng, ordered):
    """Stamps close enough together that ties and equal stamps are common."""
    span = rng.choice([3, 10, 40])
    ts = [rng.randint(-span, span) for _ in range(rng.randint(0, 12))]
    return sorted(ts) if ordered else ts


def python_latest(clock, rows):
    """What the theorem says the loop computes, written a third time."""
    return [max((i for i, u in enumerate(rows) if u <= t), default=None) for t in clock]


def main():
    args = [a for a in sys.argv[1:] if a != "--require"]
    cases = int(args[0]) if args else 4000
    rng = random.Random(int(args[1]) if len(args) > 1 else 0)
    lean, rustc = find("lean", "~/.elan/bin/lean"), find("rustc", "~/.cargo/bin/rustc")
    if not (lean and rustc):
        print("skipped: this machine has no " + " and no ".join(n for n, p in (("lean", lean), ("rustc", rustc)) if not p))
        return 1 if "--require" in sys.argv else 0
    drawn = [(draw(rng, i % 2 == 0), draw(rng, i % 2 == 0)) for i in range(cases)]
    given = "".join("%s|%s\n" % (",".join(map(str, a)), ",".join(map(str, b))) for a, b in drawn)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(ROOT, "proofs", "HithertoSoundness.lean"), encoding="utf-8") as f:
            proof = f.read()
        with open(os.path.join(tmp, "Model.lean"), "w", encoding="utf-8") as f:
            f.write(proof + LEAN)
        shutil.copy(os.path.join(ROOT, "runtime", "hto_rt.rs"), tmp)
        with open(os.path.join(tmp, "main.rs"), "w") as f:
            f.write(RUST)
        subprocess.run([rustc, "-O", "-Awarnings", "-o", "rs", "main.rs"], cwd=tmp, check=True)
        said = {}
        for name, cmd in (("lean", [lean, "--run", "Model.lean"]), ("rust", [os.path.join(tmp, "rs")])):
            r = subprocess.run(cmd, cwd=tmp, input=given, capture_output=True, text=True)
            if r.returncode != 0:
                print("%s failed:\n%s" % (name, (r.stdout + r.stderr)[-2000:]))
                return 1
            said[name] = r.stdout.split("\n")[:-1]
    if not len(said["lean"]) == len(said["rust"]) == cases:
        print("wanted %d answers, lean gave %d and rust %d" % (cases, len(said["lean"]), len(said["rust"])))
        return 1
    leaks = 0
    for i, (clock, rows) in enumerate(drawn):
        ml, rs = said["lean"][i], said["rust"][i]
        if ml != rs:
            print("case %d, clock %s, rows %s: lean says %s, rust says %s" % (i, clock, rows, ml, rs))
            return 1
        want = ",".join("-" if v is None else str(v) for v in python_latest(clock, rows))
        if i % 2 == 0 and ml != want:
            print("case %d, clock %s, rows %s: both say %s, and the latest rows are %s" % (i, clock, rows, ml, want))
            return 1
        got = [None if v == "-" else int(v) for v in ml.split(",")] if clock else []
        leaks += any(v is not None and rows[v] > t for t, v in zip(clock, got))
    if not leaks:
        print("no case out of order read the future, so the cases are too tame to test the loops there")
        return 1
    print(
        "the Lean model of backward asof and runtime/hto_rt.rs agree on %d cases, %d of them in order; "
        "out of order, both read the future in %d" % (cases, (cases + 1) // 2, leaks)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
