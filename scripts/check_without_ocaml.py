#!/usr/bin/env python3
"""What someone with no OCaml gets, checked with no OCaml.

Every other check in this folder compares the Python compiler with
`htoc`, so it needs `htoc`. This one must run where there is none: on a
machine that has done `pip install` and nothing else. It never calls
`htoc`, and it has two things to hold the Python compiler to that do
not come from it.

  1. The leak programs. Each `examples/leak_*.hto` has a file beside it
     with the exact message it must be refused with. Those files are
     checked against `htoc` by scripts/diff_check.py. Here the Python
     compiler must print the same, from its command line and from
     `hitherto.compile`.
  2. The other examples must compile to something that parses as
     Python, and run on invented data, giving every feature and label
     the program declares, with a value in at least one row of each
     program.
  3. The demo's numbers. scripts/check_demo.py reaches them by a second
     route written in plain pandas, on one invented hour. It is run here
     with the Python compiler doing the compiling.
  4. The leak of the published strategies. scripts/shipped_leak.py
     measures it on 200 invented days, again with a second route, and
     is run here the same way.

With --installed it also requires that the package and the runtime
module were imported from where pip put them and not from this
repository. The CI job with no OCaml runs it that way.

Needs pandas. Usage, from the repo root:
    python3 scripts/check_without_ocaml.py [--installed]
"""

import ast
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
INSTALLED = "--installed" in sys.argv[1:]
if not INSTALLED:
    sys.path.insert(0, ROOT)  # the package in this repository

# The scripts this one calls must not reach for htoc even where it is built.
os.environ["HITHERTO_COMPILER"] = "python"

try:
    import hitherto
except ImportError:
    print("the package `hitherto` is not installed. From the repo root: python3 -m pip install .")
    sys.exit(2)

EXAMPLES = os.path.join(ROOT, "examples")
SYMBOLS = ["AA", "B", "CCC", "D"]


def under_repo(path):
    return os.path.abspath(path).startswith(ROOT + os.sep)


def command_line(arguments, cwd):
    """The Python command line, run so that it finds the package this
    process found."""
    home = os.path.dirname(os.path.dirname(os.path.abspath(hitherto.__file__)))
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([home] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    p = subprocess.run([sys.executable, "-m", "hitherto"] + arguments, capture_output=True, cwd=cwd, env=env)
    return p.stdout, p.stderr, p.returncode


def check_leaks():
    problems, count = [], 0
    for expected_path in sorted(glob.glob(os.path.join(EXAMPLES, "*.expected"))):
        name = os.path.basename(expected_path)[: -len(".expected")] + ".hto"
        with open(expected_path, "rb") as f:
            want = f.read()
        count += 1
        for mode in (["--check"], []):
            out, err, code = command_line(mode + [name], cwd=EXAMPLES)
            if (out, err, code) != (b"", want, 1):
                problems.append("`hitherto %s` does not refuse it the way examples/%s says:\n--- printed (exit code %d):\n%s%s--- expected:\n%s"
                                % (" ".join(mode + [name]), os.path.basename(expected_path), code,
                                   out.decode("latin-1"), err.decode("latin-1"), want.decode("latin-1")))
        with open(os.path.join(EXAMPLES, name), encoding="utf-8") as f:
            source = f.read()
        try:
            hitherto.compile(source, name=name)
            problems.append("hitherto.compile accepts examples/%s" % name)
        except hitherto.CompileError as refused:
            if (str(refused) + "\n").encode("latin-1") != want:
                problems.append("hitherto.compile refuses examples/%s with other words:\n%s" % (name, refused))
    return problems, count


def invented(type_text, seed):
    """Data for one input, made from its type: a few hundred rows over
    ten minutes, on the grid if it has one."""
    import pandas as pd

    def series(offset):
        if "[bar " in type_text:
            width = pd.Timedelta(type_text.split("[bar ")[1].split(",")[0])
            stamps = pd.date_range("2026-01-05 14:30:00", periods=int(pd.Timedelta("10min") / width), freq=width, tz="UTC")
        else:
            stamps = pd.to_datetime(
                [1_767_623_400_000 + 250 * i + (i * (7 + offset) % 5) * 40 for i in range(offset, 2400, 3 + offset)],
                unit="ms", utc=True)
        values = [100.0 + ((i * (37 + 11 * offset + seed)) % 23) / 10 - 1.0 for i in range(len(stamps))]
        return pd.Series(values, index=stamps)

    if type_text.startswith("Stream["):
        return series(0)
    if type_text.startswith("Panel["):
        return {symbol: series(1 + n) for n, symbol in enumerate(SYMBOLS)}
    if type_text == "Num":
        return 2
    raise ValueError("no invented data for an input of type %s" % type_text)


def check_examples():
    problems, ran, rows = [], 0, 0
    leaks = {os.path.basename(p)[: -len(".expected")] + ".hto" for p in glob.glob(os.path.join(EXAMPLES, "*.expected"))}
    for path in sorted(glob.glob(os.path.join(EXAMPLES, "*.hto"))):
        name = os.path.basename(path)
        if name in leaks:
            continue
        out, err, code = command_line(["--check", name], cwd=EXAMPLES)
        if code != 0 or err:
            problems.append("`hitherto --check %s` fails:\n%s" % (name, err.decode("latin-1")))
            continue
        program = hitherto.compile_file(path)
        try:
            ast.parse(program.python)
        except SyntaxError as problem:
            problems.append("what examples/%s compiles to is not Python: %s" % (name, problem))
            continue
        result = program.run(**{n: invented(program.types[n], seed) for seed, n in enumerate(program.inputs)})
        got = (list(result["features"]), list(result["labels"]))
        if got != (program.features, program.labels):
            problems.append("examples/%s returns %r and declares %r" % (name, got, (program.features, program.labels)))
        valued = 0
        for group in ("features", "labels"):
            for output in result[group].values():
                for one in (output.values() if isinstance(output, dict) else [output]):
                    valued += int(one.notna().sum())
        if not valued:
            problems.append("examples/%s gives no value at all on the invented data" % name)
        ran, rows = ran + 1, rows + valued
    return problems, ran, rows


def main():
    problems = []
    if INSTALLED and under_repo(hitherto.__file__):
        problems.append("the package was imported from this repository, %s, and not from where pip put it" % hitherto.__file__)
    found, leaks = check_leaks()
    problems += found
    found, ran, rows = check_examples()
    problems += found
    import hto_rt  # after a program has run, so this is the module the generated code got

    if INSTALLED and under_repo(hto_rt.__file__):
        problems.append("the runtime module was imported from this repository, %s, and not from where pip put it" % hto_rt.__file__)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print("with no htoc: %d leak programs are refused with exactly the expected message, three ways each; "
          "%d other examples compile, parse as Python and run on invented data (%d values); hitherto %s from %s"
          % (leaks, ran, rows, hitherto.__version__, os.path.dirname(os.path.abspath(hitherto.__file__))))
    sys.path.insert(0, HERE)
    import check_demo
    import shipped_leak

    return check_demo.main() or shipped_leak.main()


if __name__ == "__main__":
    sys.exit(main())
