#!/usr/bin/env python3
"""The Lean model of an operator and the Rust operator give the same answers.

proofs/HithertoSoundness.lean proves things about `asofLoop`, `trailLoop` and
`centreLoop`, `queueLoop`, `barLoop`, `alignLoop`, `seekLoop`, `replayLoop` and
`scanLoop`, models of the loops of backward asof, of trailing and centred
rolling, of the queue of trailing min and max, of bar, of the join inside
paired, of the walk of across and top, of as_of, and of expanding zscore and
minmax and ewm in runtime/hto_rt.rs. Nothing in the proof reads the Rust, so a
slip in copying the loop would leave a true theorem about the wrong program.
This runs both on the same random cases: the definitions out of the proof file
itself, through `lean --run`, and the runtime through rustc.

It is a test and not a proof: it covers the cases it draws. Half of them have
stamps out of order, where the theorems say nothing but the two loops should
still agree. Bar, min and max are given stamps in order only: the Rust bar
cannot take others, and the queue drops rows by position in Rust and by stamp
in Lean. In an asof a value is its row's number, so handing over the wrong row
shows even where two rows carry the same stamp. In a window the value of row i
is 2^i, so a sum says exactly which rows were in it.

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

def numbered (f : Nat -> Int) : Nat -> List Int -> Hitherto.Rows Int
  | _, [] => []
  | n, t :: ts => (t, f n) :: numbered f (n + 1) ts

def say (r : List (Option Int)) : String :=
  ",".intercalate (r.map (fun | some v => toString v | none => "-"))

def answer (r : List (Option Int)) : String := "= " ++ say r

def total (win : Hitherto.Rows Int) : Option Int := some (win.foldl (fun a r => a + r.2) 0)

partial def main : IO Unit := do
  let line <- (<- IO.getStdin).getLine
  if line.isEmpty then return
  match line.trimAscii.toString.splitOn "|" with
  | ["asof", _, clock, rows] =>
    IO.println (answer (Hitherto.asofLoop (ints clock) (numbered (fun n => n) 0 (ints rows)) none))
  | ["trailing", w, _, rows] =>
    IO.println (answer ((Hitherto.trailLoop w.toInt! (numbered (fun n => 2 ^ n) 0 (ints rows)) []).map total))
  | ["centred", w, _, rows] =>
    let w := w.toInt!
    let b := numbered (fun n => 2 ^ n) 0 (ints rows)
    IO.println (answer ((Hitherto.centreLoop (w / 2 + w % 2) (w / 2) (ints rows) [] b).map total))
  | [kind@"min", w, vals, rows] | [kind@"max", w, vals, rows] =>
    let key := fun (v : Int) => if kind == "min" then v else -v
    let vals := ((vals.splitOn ",").filter (fun x => !x.isEmpty)).map (fun x => x.toInt?)
    IO.println (answer (Hitherto.queueLoop key w.toInt! ((ints rows).zip vals) []))
  | ["bar", w, stop, rows] =>
    let bars := Hitherto.barLoop w.toInt! stop.toInt! (numbered (fun n => 2 ^ n) 0 (ints rows))
    IO.println ("= " ++ ",".intercalate (bars.map (fun b => s!"{b.1}:{(total b.2).get!}")))
  | ["panel", n, rows, members] =>
    -- Every symbol walks the same moments, in its rows and in its membership.
    let rows := (rows.splitOn ";").map ints
    let ats := (rows.flatten.mergeSort (fun a b => a <= b)).eraseDups
    let p := (rows.zipIdx).map (fun q => Hitherto.seekLoop ats (numbered (fun i => 2 ^ (12 * q.2 + i)) 0 q.1))
    let u := (members.splitOn ";").map (fun m => Hitherto.seekLoop ats (numbered (fun i => i) 0 (ints m)))
    let out := (ats.zipIdx).map (fun q =>
      let vals := p.map (fun s => (s[q.2]!))
      let mem := (vals.zip u).filterMap (fun r => if (r.2[q.2]!).isSome then r.1 else none)
      let best := ((vals.filterMap id).mergeSort (fun a b => a >= b)).take n.toNat!
      s!"{q.1}:{mem.length}:{mem.sum}:{best.sum}")
    IO.println ("= " ++ ",".intercalate out)
  | ["as_of", _, clock, revs] =>
    -- The runtime puts the revisions in order of publishing, and so does this.
    let revs := (((revs.splitOn ",").filter (fun x => !x.isEmpty)).map (fun x => x.splitOn ":")).zipIdx.map
      (fun r => ((r.1[0]!).toInt!, ((r.1[1]!).toInt!, (r.2 : Int))))
    let revs := revs.mergeSort (fun a b => a.1 <= b.1)
    IO.println (answer (Hitherto.replayLoop Hitherto.learn Hitherto.latest (ints clock) revs []))
  | ["align", _, left, right] =>
    let side := fun (v : Option Int) => match v with | some v => toString v | none => "-"
    let out := Hitherto.alignLoop (numbered (fun n => n) 0 (ints left)) (numbered (fun n => n) 0 (ints right))
    IO.println ("= " ++ ",".intercalate (out.map (fun r => s!"{r.1}:{side r.2.1}:{side r.2.2}")))
  | [kind, w, vals, rows] =>
    let read := fun (x : String) => match x.toInt? with
      | some v => Float.ofInt v / 8
      | none => 0 / 0
    let b := (ints rows).zip (((vals.splitOn ",").filter (fun x => !x.isEmpty)).map read)
    let rate := 0.6931471805599453 / Float.ofInt w.toInt!
    let out := match kind with
      | "zscore" => Hitherto.scanLoop Hitherto.zStep Hitherto.zEmit Hitherto.zInit b
      | "minmax" => Hitherto.scanLoop Hitherto.mStep Hitherto.mEmit (1 / 0, -1 / 0) b
      | "ewm mean" => Hitherto.scanLoop (Hitherto.eStep rate) Hitherto.eMean Hitherto.eInit b
      | _ => Hitherto.scanLoop (Hitherto.eStep rate) Hitherto.eStd Hitherto.eInit b
    IO.println ("= " ++ ",".intercalate (out.map (fun v => if v.isNaN then "-" else toString v.toBits)))
  | _ => throw (IO.userError s!"bad case {line}")
  main
"""

RUST = """#[allow(dead_code)]
mod hto_rt;
use hto_rt::Stream;
use std::io::BufRead;
fn stream(a: &str, f: fn(usize) -> f64) -> Stream {
    let ts: Vec<i64> = a.split(',').filter(|x| !x.is_empty()).map(|x| x.parse().unwrap()).collect();
    let val = (0..ts.len()).map(f).collect();
    Stream::from_vecs(ts, val)
}
fn main() {
    for line in std::io::stdin().lock().lines() {
        let line = line.unwrap();
        let a: Vec<&str> = line.split('|').collect();
        if a[0] == "bar" {
            // The end of the sample comes in the clock's place. An empty bar has
            // no sum, and a count of 0. Stamped at the start, it is the same
            // bars one width earlier.
            let (s, w) = (stream(a[3], |i| (1u64 << i) as f64), a[1].parse().unwrap());
            let get = |how: &str, stamp: &str| hto_rt::bar_until(&s, w, how, stamp, a[2].parse().ok());
            let (sum, count, start) = (get("sum", "at_end"), get("count", "at_end"), get("sum", "at_start"));
            assert_eq!(start.ts, sum.ts.iter().map(|t| t - w).collect::<Vec<i64>>(), "at_start: {}", line);
            let said: Vec<String> = (0..sum.len())
                .map(|i| {
                    let total = if sum.val[i].is_nan() { 0.0 } else { sum.val[i] };
                    assert_eq!(count.val[i], (total as u64).count_ones() as f64, "the count of a bar: {}", line);
                    assert_eq!(start.val[i].to_bits(), sum.val[i].to_bits(), "at_start: {}", line);
                    format!("{}:{}", sum.ts[i], total)
                })
                .collect();
            println!("= {}", said.join(","));
            continue;
        }
        if a[0] == "panel" {
            let (mut p, mut u) = (hto_rt::Panel::new(), hto_rt::Universe::new());
            for (k, r) in a[2].split(';').enumerate() {
                let mut s = stream(r, |_| 0.0);
                s.val = (0..s.ts.len()).map(|i| (1u64 << (12 * k + i)) as f64).collect();
                p.insert(k.to_string(), s);
            }
            for (k, r) in a[3].split(';').enumerate() {
                u.insert(k.to_string(), stream(r, |_| 0.0).ts);
            }
            let (count, sum) = (hto_rt::across_stream(&p, &u, "count"), hto_rt::across_stream(&p, &u, "sum"));
            // The best n, read back as their values so that one number says who they are.
            let top = hto_rt::top(&p, a[1].parse().unwrap());
            let best = hto_rt::across_stream(&p, &top, "sum");
            let or0 = |v: f64| if v.is_nan() { 0.0 } else { v };
            let said: Vec<String> = (0..count.len())
                .map(|i| format!("{}:{}:{}:{}", count.ts[i], count.val[i], or0(sum.val[i]), or0(best.val[i])))
                .collect();
            println!("= {}", said.join(","));
            continue;
        }
        if a[0] == "as_of" {
            let mut bt = hto_rt::Bitemporal { event_ts: vec![], known_ts: vec![], val: vec![] };
            for (i, r) in a[3].split(',').filter(|x| !x.is_empty()).enumerate() {
                let (known, event) = r.split_once(':').unwrap();
                bt.known_ts.push(known.parse().unwrap());
                bt.event_ts.push(event.parse().unwrap());
                bt.val.push(i as f64);
            }
            let out = hto_rt::as_of(&stream(a[2], |_| 0.0), &bt);
            let said: Vec<String> = out.val.iter().map(|v| if v.is_nan() { "-".to_string() } else { v.to_string() }).collect();
            println!("= {}", said.join(","));
            continue;
        }
        if a[0] == "align" {
            let (ts, x, y) = hto_rt::align_for_check(&stream(a[2], |i| i as f64), &stream(a[3], |i| i as f64));
            let side = |v: f64| if v.is_nan() { "-".to_string() } else { v.to_string() };
            let said: Vec<String> = (0..ts.len()).map(|i| format!("{}:{}:{}", ts[i], side(x[i]), side(y[i]))).collect();
            println!("= {}", said.join(","));
            continue;
        }
        if ["zscore", "minmax", "ewm mean", "ewm std"].contains(&a[0]) {
            // These do arithmetic, so the answers are held to the last bit.
            let mut s = stream(a[3], |_| 0.0);
            s.val = a[2].split(',').filter(|x| !x.is_empty()).map(|x| x.parse().map_or(f64::NAN, |v: f64| v / 8.0)).collect();
            let out = match a[0] {
                "zscore" => hto_rt::zscore(&s, "expanding"),
                "minmax" => hto_rt::minmax(&s, "expanding"),
                k => hto_rt::ewm(&s, a[1].parse().unwrap(), &k[4..]),
            };
            let said: Vec<String> =
                out.val.iter().map(|v| if v.is_nan() { "-".to_string() } else { v.to_bits().to_string() }).collect();
            println!("= {}", said.join(","));
            continue;
        }
        let val = if a[0] == "min" || a[0] == "max" {
            // The values come in the clock's place, x for a missing one.
            let mut s = stream(a[3], |_| 0.0);
            s.val = a[2].split(',').filter(|x| !x.is_empty()).map(|x| x.parse().unwrap_or(f64::NAN)).collect();
            hto_rt::rolling(&s, a[1].parse().unwrap(), "trailing", a[0], None).val
        } else if a[0] == "asof" {
            hto_rt::asof(&stream(a[2], |i| i as f64), &stream(a[3], |i| i as f64), "backward").val
        } else {
            // The runtime adds a trailing sum up in blocks and not with the loop
            // that was modelled. So a window is read off by its first row, its
            // last and its count, which go through that loop, and the sum is
            // held to them where the stamps are in order.
            let (s, w) = (stream(a[3], |i| (1u64 << i) as f64), a[1].parse().unwrap());
            let get = |how: &str| hto_rt::rolling(&s, w, a[0], how, None).val;
            let (first, last, count) = (get("first"), get("last"), get("count"));
            let sum = if s.ts.windows(2).all(|x| x[0] < x[1]) { Some(get("sum")) } else { None };
            (0..s.len())
                .map(|i| {
                    let total = 2.0 * last[i] - first[i];
                    assert_eq!(total, ((1u64 << count[i] as u32) - 1) as f64 * first[i], "the window has a gap");
                    if let Some(sum) = &sum {
                        assert_eq!(sum[i], total, "the sum of a window, against its rows: {}", line);
                    }
                    total
                })
                .collect()
        };
        let said: Vec<String> =
            val.iter().map(|v| if v.is_nan() { "-".to_string() } else { format!("{}", v) }).collect();
        println!("= {}", said.join(","));
    }
}
"""


ONE_PASS = ("zscore", "minmax", "ewm mean", "ewm std")
KINDS = ("asof", "trailing", "centred", "min", "max", "bar", "align", "panel", "as_of") + ONE_PASS
IN_ORDER = ("min", "max", "bar", "align", "panel", "as_of") + ONE_PASS  # their odd cases are in order too, with equal stamps

# The join inside `paired` is private to the runtime. The copy gets a way in.
DOOR = """
pub fn align_for_check(a: &Stream, b: &Stream) -> (Vec<i64>, Vec<f64>, Vec<f64>) { align_outer(a, b) }
"""


def find(name, *places):
    path = shutil.which(name)
    for place in places:
        path = path or (os.path.expanduser(place) if os.path.exists(os.path.expanduser(place)) else None)
    return path


def draw(rng, ordered, strict=False):
    """Stamps close enough together that ties and equal stamps are common."""
    span = rng.choice([3, 10, 40])
    ts = [rng.randint(-span, span) for _ in range(rng.randint(0, 12))]
    if strict and ordered:
        ts = list(set(ts))
    return sorted(ts) if ordered else ts


def text(field):
    """Stamps by commas, and the lists of several symbols by semicolons."""
    if field and isinstance(field[0], list):
        return ";".join(map(text, field))
    return ",".join(map(str, field))


def by_definition(kind, w, clock, rows):
    """What the theorems say the loops compute, written a third time."""
    if kind == "asof":
        return [max((i for i, u in enumerate(rows) if u <= t), default=None) for t in clock]
    if kind == "bar":
        ends = range(-(-rows[0] // w) * w, -(-clock[0] // w) * w + 1, w) if rows else ()
        return ["%d:%d" % (e, sum(2**i for i, u in enumerate(rows) if e - w < u <= e)) for e in ends]
    if kind in ("min", "max"):
        held = [[v for v, u in zip(clock, rows) if v != "x" and t - w < u <= t] for t in rows]
        return [(min if kind == "min" else max)(vs, default=None) for vs in held]
    if kind == "as_of":
        seen = [[(e, k, i) for i, (k, e) in enumerate(r.split(":") for r in rows) if int(k) <= t and int(e) <= t] for t in clock]
        return [max(((int(e), int(k), i) for e, k, i in s), default=(0, 0, None))[2] for s in seen]
    if kind == "panel":
        vals = [{t: 2 ** (12 * k + i) for i, t in enumerate(ts)} for k, ts in enumerate(clock)]
        out = []
        for t in sorted(set().union(*vals)):
            mem = [v[t] for v, m in zip(vals, rows) if t in v and t in m]
            best = sorted((v[t] for v in vals if t in v), reverse=True)[:w]
            out.append("%d:%d:%d:%d" % (t, len(mem), sum(mem), sum(best)))
        return out
    if kind == "align":
        side = lambda ts, t: ts.index(t) if t in ts else "-"  # noqa: E731
        return ["%d:%s:%s" % (t, side(clock, t), side(rows, t)) for t in sorted(set(clock) | set(rows))]
    if kind in ONE_PASS:
        return None  # arithmetic, which the other checks hold to pandas
    ahead = 0 if kind == "trailing" else w // 2
    return [sum(2**i for i, u in enumerate(rows) if t + ahead - w < u <= t + ahead) for t in rows]


def main():
    args = [a for a in sys.argv[1:] if a != "--require"]
    cases = int(args[0]) if args else 4000
    rng = random.Random(int(args[1]) if len(args) > 1 else 0)
    lean, rustc = find("lean", "~/.elan/bin/lean"), find("rustc", "~/.cargo/bin/rustc")
    if not (lean and rustc):
        print("skipped: this machine has no " + " and no ".join(n for n, p in (("lean", lean), ("rustc", rustc)) if not p))
        return 1 if "--require" in sys.argv else 0
    drawn = []
    for kind in KINDS:
        for i in range(cases):
            rows = draw(rng, i % 2 == 0 or kind in IN_ORDER, kind != "asof" and i % 2 == 0)
            if kind == "bar":
                clock = [max(rows, default=0) + rng.choice([0, 0, 1, 7, 30])]
            elif kind == "as_of":
                # Revisions in no order: published when, and about when.
                clock, about = rows, draw(rng, False)
                rows = ["%d:%d" % (e + rng.randint(-2, 9), e) for e in about]
            elif kind == "panel":
                # Three symbols, each with its rows and the bars at which it is a member.
                clock = [draw(rng, True, True) for _ in range(3)]
                rows = [draw(rng, True, True) for _ in range(3)]
            elif kind == "align":
                clock = draw(rng, True, i % 2 == 0)
            elif kind in ONE_PASS:
                clock = [rng.choice(["x", rng.randint(-99, 99), rng.randint(-99, 99), 7]) for _ in rows]
            elif kind in ("min", "max"):
                clock = [rng.choice(["x", rng.randint(-4, 4), rng.randint(-4, 4)]) for _ in rows]
            else:
                clock = draw(rng, i % 2 == 0) if kind == "asof" else []
            drawn.append((kind, rng.randint(1, 12), clock, rows))
    given = "".join("%s|%d|%s|%s\n" % (k, w % 4 if k == "panel" else w, text(a), text(b)) for k, w, a, b in drawn)
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(ROOT, "proofs", "HithertoSoundness.lean"), encoding="utf-8") as f:
            proof = f.read()
        with open(os.path.join(tmp, "Model.lean"), "w", encoding="utf-8") as f:
            f.write(proof + LEAN)
        shutil.copy(os.path.join(ROOT, "runtime", "hto_rt.rs"), tmp)
        with open(os.path.join(tmp, "hto_rt.rs"), "a") as f:
            f.write(DOOR)
        with open(os.path.join(tmp, "main.rs"), "w") as f:
            f.write(RUST)
        subprocess.run([rustc, "-O", "-Awarnings", "-o", "rs", "main.rs"], cwd=tmp, check=True)
        said = {}
        for name, cmd in (("lean", [lean, "--run", "Model.lean"]), ("rust", [os.path.join(tmp, "rs")])):
            r = subprocess.run(cmd, cwd=tmp, input=given, capture_output=True, text=True)
            if r.returncode != 0:
                print("%s failed:\n%s" % (name, (r.stderr or r.stdout)[:2000]))
                return 1
            # Lean prints its warnings about the file here as well.
            said[name] = [line[2:] for line in r.stdout.split("\n") if line.startswith("= ")]
    if not len(said["lean"]) == len(said["rust"]) == len(drawn):
        print("wanted %d answers, lean gave %d and rust %d" % (len(drawn), len(said["lean"]), len(said["rust"])))
        return 1
    leaks = 0
    for i, (kind, w, clock, rows) in enumerate(drawn):
        ml, rs = said["lean"][i], said["rust"][i]
        case = "case %d, %s, width %d, clock %s, rows %s" % (i, kind, w, clock, rows)
        if ml != rs:
            print("%s: lean says %s, rust says %s" % (case, ml, rs))
            return 1
        want = by_definition(kind, w % 4 if kind == "panel" else w, clock, rows)
        want = ml if want is None else ",".join("-" if v is None else str(v) for v in want)
        if (i % cases % 2 == 0 or kind == "bar") and ml != want:
            print("%s: both say %s, and by definition it is %s" % (case, ml, want))
            return 1
        if kind == "asof" and clock:
            leaks += any(v != "-" and rows[int(v)] > t for t, v in zip(clock, ml.split(",")))
    if not leaks:
        print("no case out of order read the future, so the cases are too tame to test the loops there")
        return 1
    print(
        "the Lean models of backward asof, trailing and centred rolling, the min and max queue, bar, the join of paired, the walk of across and top, as_of, expanding zscore and "
        "minmax and ewm agree with runtime/hto_rt.rs on %d cases each, %d of them in order (only asof and the two "
        "rolling windows get others); out of order, both asofs read the future in %d"
        % (cases, (cases + 1) // 2, leaks)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
