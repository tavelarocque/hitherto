#!/usr/bin/env python3
"""The type checker works out the lags the Lean proof is about.

`program_noninterference` in proofs/HithertoSoundness.lean speaks of `lagOf`,
the checker's rules written again in Lean. A slip there would leave a true
theorem about other rules than the ones that decide what is a feature. This
takes the random programs of scripts/check_random_leaks.py, writes every
output as a `Prog`, the kind of program the theorem is about, has Lean build
it and work out `lagOf`, and compares that with the type the checker gave.

It is a test and not a proof: it covers the programs it draws. Only the shape
of a program is carried over, not what it computes, since a lag depends on
nothing else: every aggregation and every function of values is one and the
same dummy in Lean. Two things have no operator of their own in `Prog`.
`latest_revision` and the look-ahead forms (`full_sample`, `asof` forward) are
`full`, which has the lag `future`, and `where` and `clip` are one two-sided
operator after another.

    python3 scripts/check_lean_lags.py [--require] [programs] [seed]

Exits 0 with a note if this machine has no lean, or 1 with --require.
"""

import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import check_random_leaks  # noqa: E402
import hitherto  # noqa: E402
from hitherto import checker  # noqa: E402

LEAN = """
open Hitherto

abbrev P := (k : Kind) × Prog Int k

def agg1 {A : Type} : Rows A -> Option Int := fun _ => none

def op1 : List String -> Option (Op1 Int × List String)
  | "map" :: r => some (.map id, r)
  | "shift" :: d :: r => some (.shift d.toInt!, r)
  | "lead" :: d :: r => some (.lead d.toInt!, r)
  | "trailing" :: w :: r => some (.trailing w.toInt! agg1, r)
  | "centred" :: "event" :: w :: r => some (.centred w.toNat! agg1, r)
  | "centred" :: g :: w :: r =>
    if h : 0 < g.toInt! then some (.centredBar g.toInt! h w.toNat! agg1, r) else none
  | "bar" :: w :: r => some (.bar w.toInt! 0 (fun _ => 0), r)
  | "barStart" :: w :: r => some (.barStart w.toInt! 0 (fun _ => 0), r)
  | "scan" :: r => some (.scan Unit (fun s _ => s) (fun _ _ => 0) (), r)
  | "full" :: r => some (.full id, r)
  | _ => none

def op2 : List String -> Option (Op2 Int × List String)
  | "binop" :: r => some (.binop (fun a _ => a), r)
  | "asof" :: r => some (.asof, r)
  | "paired" :: w :: r => some (.paired w.toInt! agg1, r)
  | "pairedCentred" :: "event" :: w :: r => some (.pairedCentred w.toNat! agg1, r)
  | "pairedCentred" :: g :: w :: r =>
    if h : 0 < g.toInt! then some (.pairedCentredBar g.toInt! h w.toNat! agg1, r) else none
  | _ => none

/-- Reads a program in prefix form. An operator on a stream and a panel is the one that
    uses the stream for every symbol. `none` for a program with the wrong kinds. -/
partial def read : List String -> Option (P × List String)
  | "input" :: k :: n :: r =>
    match k with
    | "stream" => some (⟨.stream, .input .stream n.toNat!⟩, r)
    | "panel" => some (⟨.panel, .input .panel n.toNat!⟩, r)
    | "universe" => some (⟨.universe, .input .universe n.toNat!⟩, r)
    | _ => none
  | "as_of" :: r => match read r with
    | some (⟨.stream, e⟩, r) => some (⟨.stream, .asOf 0 e⟩, r)
    | some (⟨.panel, e⟩, r) => some (⟨.panel, .asOfEach 0 e⟩, r)
    | _ => none
  | "across" :: to :: r => match read r with
    | some (⟨.panel, p⟩, r) => match read r with
      | some (⟨.universe, u⟩, r) =>
        if to == "stream" then some (⟨.stream, .across (fun _ => 0) p u⟩, r)
        else some (⟨.panel, .acrossP (fun _ _ => 0) p u⟩, r)
      | _ => none
    | _ => none
  | "present" :: r => match read r with
    | some (⟨.panel, p⟩, r) => some (⟨.universe, .present p⟩, r)
    | _ => none
  | "top" :: r => match read r with
    | some (⟨.panel, p⟩, r) => some (⟨.universe, .choose (fun _ _ => true) p⟩, r)
    | _ => none
  | "ever" :: r => match read r with
    | some (⟨.panel, p⟩, r) => some (⟨.universe, .ever (fun _ _ _ => false) p⟩, r)
    | _ => none
  | "move" :: d :: r => match read r with
    | some (⟨.universe, u⟩, r) => some (⟨.universe, .moveU d.toInt! u⟩, r)
    | _ => none
  | "one" :: r => match op1 r with
    | some (op, r) => match read r with
      | some (⟨.stream, e⟩, r) => some (⟨.stream, .op1 op e⟩, r)
      | some (⟨.panel, e⟩, r) => some (⟨.panel, .each op e⟩, r)
      | _ => none
    | none => none
  | "two" :: r => match op2 r with
    | some (op, r) => match read r with
      | some (⟨.stream, a⟩, r) => match read r with
        | some (⟨.stream, b⟩, r) => some (⟨.stream, .op2 op a b⟩, r)
        | some (⟨.panel, b⟩, r) => some (⟨.panel, .besideL op a b⟩, r)
        | _ => none
      | some (⟨.panel, a⟩, r) => match read r with
        | some (⟨.stream, b⟩, r) => some (⟨.panel, .beside op a b⟩, r)
        | some (⟨.panel, b⟩, r) => some (⟨.panel, .each2 op a b⟩, r)
        | _ => none
      | _ => none
    | none => none
  | _ => none

def lagIn (lags : List String) (_ : Kind) (n : Nat) : Lag :=
  match (lags[n]!).toInt? with
  | some d => .finite d
  | none => .future

def answer (line : String) : String :=
  match line.trimAscii.toString.splitOn "|" with
  | [lags, words] => match read (words.splitOn " ") with
    | some (⟨k, p⟩, []) =>
      let kind := match k with | .stream => "stream" | .panel => "panel" | .universe => "universe"
      match lagOf (lagIn (lags.splitOn " ")) p with
      | .finite d => s!"= {kind} {d}"
      | .future => s!"= {kind} future"
    | _ => "= not a program"
  | _ => "= not a line"

partial def main : IO Unit := do
  let line <- (<- IO.getStdin).getLine
  if line.isEmpty then return
  IO.println (answer line)
  main
"""

MAX_WORDS = 4000  # an output that uses others again and again is written out in full each time


class Shapes:
    """Writes checked expressions as the words the Lean program reads."""

    def __init__(self):
        self.lags = []
        self.env = {}  # name -> (kind, grid, words)
        self.known = {}  # name -> duration

    def add_input(self, name, value):
        if value[0] in checker.TIMED:
            self.env[name] = (value[0], value[1], ["input", value[0], str(len(self.lags))])
            self.lags.append(str(value[2]))
        else:
            self.env[name] = (value[0], None, [])

    def ns(self, node):
        return node.value if node.kind == "duration" else self.known[node.text]

    def one(self, op, a):
        return a[0], a[1], ["one"] + [str(w) for w in op] + a[2]

    def two(self, op, a, b):
        return checker.together(a, b), a[1], ["two"] + [str(w) for w in op] + a[2] + b[2]

    def values(self, nodes):
        """Any function of values: what is left when the numbers are taken out."""
        series = [s for s in map(self.shape, nodes) if s[0] != "num"]
        if not series:
            return "num", None, []
        out = series[0]
        for s in series[1:]:
            out = self.two(["binop"], out, s)
        return out if len(series) > 1 else self.one(["map"], out)

    def shape(self, node):
        args = node.children
        if node.kind == "number":
            return "num", None, []
        if node.kind == "var":
            return self.env[node.text]
        if node.kind in ("neg", "binop"):
            return self.values(args)
        f = node.text
        if f in checker.UNARY_MATH + checker.CMP_OPS + ("where", "clip", "fill"):
            return self.values(args)
        word = {i: a.text for i, a in enumerate(args) if a.kind == "var"}
        if f == "latest_revision":
            return "stream", None, ["one", "full", "input", "stream", "0"]
        a = self.shape(args[0])
        grid = "event" if a[1] is None else a[1]
        if f in ("shift", "lead"):
            by = self.ns(args[1])
            if a[0] == "universe":
                return a[0], a[1], ["move", str(by if f == "shift" else -by)] + a[2]
            return self.one([f, by], a)
        if f == "rolling":
            w = self.ns(args[1])
            return self.one(["trailing", w] if word[2] == "trailing" else ["centred", grid, w], a)
        if f == "paired":
            w = self.ns(args[2])
            return self.two(["paired", w] if word[3] == "trailing" else ["pairedCentred", grid, w], a, self.shape(args[1]))
        if f == "bar":
            w = self.ns(args[1])
            return a[0], w, self.one(["barStart" if word.get(3) == "at_start" else "bar", w], a)[2]
        if f == "asof":
            out = self.two(["asof"], a, self.shape(args[1]))
            return self.one(["full"], out) if word.get(2) == "forward" else out
        if f == "as_of":
            return a[0], a[1], ["as_of"] + a[2]
        if f in ("zscore", "minmax"):
            return self.one(["scan" if word[1] == "expanding" else "full"], a)
        if f == "ewm":
            return self.one(["scan"], a)
        if f == "across":
            to = "stream" if word[2] in checker.ONE_NUMBER_PER_BAR else "panel"
            return to, a[1], ["across", to] + a[2] + self.shape(args[1])[2]
        if f in ("present", "top", "ever"):
            return "universe", a[1], [f] + a[2]
        raise ValueError("no Lean shape for `%s`" % f)


def cases_of(src):
    """(line for Lean, the answer the checker's type stands for, output) for each output."""
    shapes = Shapes()
    out = []
    for decl, value in hitherto.api._checked(src, "random.hto"):
        name = decl["name"]
        if decl["word"] == "input":
            shapes.add_input(name, value)
            continue
        got = shapes.env[name] = shapes.shape(decl["body"])
        if len(got[2]) <= MAX_WORDS:
            out.append(("%s|%s" % (" ".join(shapes.lags), " ".join(got[2])), "= %s %s" % (value[0], value[2]), name))
    return out


def main():
    args = [a for a in sys.argv[1:] if a != "--require"]
    count = int(args[0]) if args else 3000
    seed = int(args[1]) if len(args) > 1 else 0
    lean = shutil.which("lean")
    if not lean:
        print("lean lags not checked: this machine has no lean")
        return 1 if "--require" in sys.argv else 0

    cases = []
    for i in range(count):
        src, _ = check_random_leaks.random_program(random.Random("%d %d" % (seed, i)))
        cases += [(i, src) + case for case in cases_of(src)]
    with open(os.path.join(ROOT, "proofs", "HithertoSoundness.lean"), encoding="utf-8") as f:
        proof = f.read()
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "Lags.lean")
        with open(path, "w", encoding="utf-8") as f:
            f.write(proof + LEAN)
        done = subprocess.run([lean, "--run", path], input="".join(c[2] + "\n" for c in cases),
                              capture_output=True, text=True)
    said = [line for line in done.stdout.splitlines() if line.startswith("= ")]
    if done.returncode != 0 or len(said) != len(cases):
        print("lean gave %d answers for %d outputs:\n%s%s" % (len(said), len(cases), done.stdout[-1500:], done.stderr[-1500:]))
        return 1
    for (i, src, line, want, name), got in zip(cases, said):
        if got != want:
            print("program %d of seed %d:\n%s\nthe checker gives `%s` %s, and the Lean rules %s\nas Lean reads it: %s" % (
                i, seed, src, name, want[2:], got[2:], line))
            return 1
    words = {w for c in cases for w in c[2].split("|")[1].split()}
    every = {"map", "shift", "lead", "trailing", "centred", "bar", "barStart", "scan", "full", "binop", "asof", "paired",
             "pairedCentred", "as_of", "across", "present", "top", "ever", "move", "universe"}
    assert count < 300 or every <= words, "never drawn: %s" % sorted(every - words)
    lags = [c[3].split()[-1] for c in cases]
    print("the checker and the Lean rules give the same kind and lag to %d outputs of %d random programs: "
          "%d finite lags of %d different sizes, and %d of `future`"
          % (len(cases), count, len(lags) - lags.count("future"), len(set(lags) - {"future"}), lags.count("future")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
