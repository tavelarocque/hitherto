#!/usr/bin/env python3
"""The Python compiler as a thing people use: its command line, its
functions, and what `pip install` puts on a machine.

The differential tests compare the four stages of the two compilers one
at a time, by calling the Python ones directly. This script checks the
layers around them, which those tests never touch.

  1. The command line. `python -m hitherto` must print what `htoc`
     prints, to the byte and with the same exit code, in every mode, on
     every example file and on a few programs made to be refused.
  2. The functions. `hitherto.compile` must give the Python `htoc`
     gives, and for a refused program raise an error whose text is
     `htoc`'s message. That includes a program with letters outside
     ASCII, where the two count columns in bytes. `Program.run` is tried
     with inputs given every way, right and wrong.
  3. Compiling must not need pandas. Running does.
  4. Either compiler. The scripts in this folder compile with `htoc`
     where it is built and with the Python compiler where it is not, or
     where HITHERTO_COMPILER says. Which one they pick is checked for
     each setting, and the demo must print the same with both.
  5. The install. The package is built and installed by pip into an
     empty folder, from a copy that holds only what a release holds.
     Then a fresh Python, started somewhere else, with no OCaml and no
     `htoc` to be found, has to import it from there, compile a program
     and run it, and the command `hitherto` has to be there to call.

Needs `htoc` built, pandas, and for the last part pip and setuptools.
Usage, from the repo root after `dune build`:
    python3 scripts/check_package.py [--no-install]
"""

import glob
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")
sys.path.insert(0, ROOT)  # for the `hitherto` package

import hitherto  # noqa: E402

MODES = [[], ["--tokens"], ["--parse"], ["--ast"], ["--check"]]

# Programs made to be refused, one at each stage, and one whose mistake
# comes after letters that take two bytes each in UTF-8.
REFUSED = {
    "lexer.hto": "input a : Num\nlet b = a @ 2\n",
    "parser.hto": "input a : Num\nlet b = (a + \n",
    "checker.hto": "input a : Stream[event, lag 0ms]\nfeature b = lead(a, 1s)\n",
    "bytes.hto": "# caf\u00e9 \u00e0 la cr\u00e8me\ninput a : Num  # \u00e9\u00e9\u00e9\nlet b = a + nothing_here  # \u00e9\n",
    "bytes_lexer.hto": "input a : Num\nlet b = a + \u00e9\n",
}
# What is in a release: the files pyproject.toml needs and no others.
RELEASE = ["pyproject.toml", "setup.py", "MANIFEST.in", "WRITEUP.md", "LICENSE", "hitherto",
           os.path.join("runtime", "hto_rt.py"), os.path.join("runtime", "hto_rt_polars.py"), os.path.join("runtime", "hto_rt_stream.py"),
           os.path.join("runtime", "hto_rt.hpp"), os.path.join("runtime", "hto_rt.rs"), os.path.join("runtime", "hto_rt_incr.ml")]
NATIVE = ["hto_rt.hpp", "hto_rt.rs", "hto_rt_incr.ml"]

# A C++ program that runs the header compiled from examples/pipeline.hto
# on two short streams, to show that the installed hto_rt.hpp is enough.
CPP_MAIN = r"""
#include <cstdio>
#include "pipeline.hpp"
int main() {
  std::vector<std::int64_t> ts;
  std::vector<double> mid, flow;
  for (int i = 0; i < 120; ++i) {
    ts.push_back(1'000'000'000LL * 34200 + 250'000'000LL * i);
    mid.push_back(100.0 + 0.01 * (i % 7));
    flow.push_back((i % 3) - 1.0);
  }
  auto out = hitherto_gen::run(hto_rt::Stream::from_vecs(ts, mid), hto_rt::Stream::from_vecs(ts, flow));
  std::printf("%zu\n", out.momentum.size());
  return out.momentum.size() > 0 ? 0 : 1;
}
"""


def htoc(arguments, cwd=None):
    p = subprocess.run([HTOC] + arguments, capture_output=True, cwd=cwd)
    return p.stdout, p.stderr, p.returncode


def python_cli(arguments, cwd=None):
    p = subprocess.run([sys.executable, "-m", "hitherto"] + arguments, capture_output=True, cwd=cwd,
                       env=dict(os.environ, PYTHONPATH=ROOT))
    return p.stdout, p.stderr, p.returncode


def check_command_line(tmp):
    problems, compared = [], 0
    paths = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
    for name, text in REFUSED.items():
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        paths.append(path)
    for path in paths:
        for mode in MODES:
            got, want = python_cli(mode + [path]), htoc(mode + [path])
            compared += 1
            if got != want:
                problems.append("`hitherto %s` and `htoc %s` differ:\n  python: %r\n  htoc:   %r"
                                % (" ".join(mode + [path]), " ".join(mode + [path]), got, want))
    # Writing to a file, for a program that is accepted and one that is not.
    for path in (os.path.join(ROOT, "examples", "pipeline.hto"), os.path.join(tmp, "checker.hto")):
        outs = []
        for tool, call in (("python", python_cli), ("htoc", htoc)):
            out = os.path.join(tmp, "out_%s.py" % tool)
            if os.path.exists(out):
                os.remove(out)
            result = call([path, "-o", out])
            written = open(out, "rb").read() if os.path.exists(out) else None
            outs.append((result, written))
        compared += 1
        if outs[0] != outs[1]:
            problems.append("with `-o`, the two differ on %s:\n  python: %r\n  htoc:   %r" % (path, outs[0], outs[1]))
    # A file that is not there, and a command that makes no sense: the
    # same exit code, and each tool's own name in what it says.
    for arguments in (["no_such_file.hto"], ["--check"], []):
        got, want = python_cli(arguments, cwd=tmp), htoc(arguments, cwd=tmp)
        compared += 1
        if got[2] != want[2] or got[0] != want[0] or got[1].replace(b"hitherto", b"htoc") != want[1]:
            problems.append("`hitherto %s` and `htoc %s` differ:\n  python: %r\n  htoc:   %r"
                            % (" ".join(arguments), " ".join(arguments), got, want))
    version = python_cli(["--version"])
    compared += 1
    if version != htoc(["--version"]) or version[0].decode().strip() != hitherto.__version__:
        problems.append("the versions differ: `hitherto --version` %r, `htoc --version` %r, hitherto.__version__ %r"
                        % (version, htoc(["--version"]), hitherto.__version__))
    return problems, compared, paths


def check_functions(paths):
    problems = []
    for path in paths:
        with open(path, "rb") as f:
            raw = f.read()
        want_python, want_error, code = htoc([path])
        want_types = htoc(["--check", path])[0].decode("latin-1")
        # As text and as bytes: a file is bytes, and a notebook has text.
        for source in (raw, raw.decode("utf-8")):
            try:
                program = hitherto.compile(source, name=path)
                got = (program.python.encode("latin-1"), b"", 0)
            except hitherto.CompileError as refused:
                got = (b"", (str(refused) + "\n").encode("latin-1"), 1)
                if (refused.name, "%s:%d:%d: error: %s" % (refused.name, refused.line, refused.col, refused.message)) != (path, str(refused)):
                    problems.append("the parts of the error for %s do not make up its text" % path)
            if got != (want_python, want_error, code):
                problems.append("hitherto.compile and htoc differ on %s:\n  python: %r\n  htoc:   %r"
                                % (path, got, (want_python, want_error, code)))
            if code == 0:
                types = "".join("%s %s : %s\n" % row for row in hitherto.check(source, name=path))
                if types != want_types:
                    problems.append("hitherto.check and `htoc --check` differ on %s" % path)
                if program.types != {row[1]: row[2] for row in hitherto.check(source)}:
                    problems.append("Program.types is not what hitherto.check gives for %s" % path)
        try:
            from_file = (hitherto.compile_file(path).python.encode("latin-1"), b"", 0)
        except hitherto.CompileError as refused:
            from_file = (b"", (str(refused) + "\n").encode("latin-1"), 1)
        if from_file != (want_python, want_error, code):
            problems.append("hitherto.compile_file and htoc differ on %s:\n  python: %r\n  htoc:   %r"
                            % (path, from_file, (want_python, want_error, code)))
    return problems


def check_run():
    import pandas as pd

    problems = []
    program = hitherto.compile(
        "input class : Stream[event, lag 0ms]\ninput scale : Num\ninput other : Stream[event, lag 0ms]\n"
        "let seconds = bar(class, 1s, last)\nfeature level = seconds * scale\nlabel next = lead(seconds, 1s)\n"
        "feature both = bar(class + other, 1s, sum)\n", name="named.hto")
    if (program.inputs, program.features, program.labels) != (["class", "scale", "other"], ["level", "both"], ["next"]):
        problems.append("the names of a program are wrong: %r %r %r" % (program.inputs, program.features, program.labels))
    stamps = pd.to_datetime(["2026-01-05 14:30:00.5", "2026-01-05 14:30:01.5", "2026-01-05 14:30:02.5"], utc=True)
    a, b = pd.Series([1.0, 2.0, 4.0], index=stamps), pd.Series([10.0, 20.0, 40.0], index=stamps)

    def shown(out):
        return {group: {name: [(str(t), v) for t, v in series.items()] for name, series in out[group].items()}
                for group in ("features", "labels")}

    seconds = [str(t) for t in pd.to_datetime(["2026-01-05 14:30:01", "2026-01-05 14:30:02", "2026-01-05 14:30:03"], utc=True)]
    want = {
        "features": {"level": list(zip(seconds, [3.0, 6.0, 12.0])), "both": list(zip(seconds, [11.0, 22.0, 44.0]))},
        "labels": {"next": [(str(pd.Timestamp("2026-01-05 14:30:00", tz="UTC")), 1.0)] + list(zip(seconds[:2], [2.0, 4.0]))},
    }
    ways = {
        "by position": lambda: program.run(a, 3, b),
        "by name": lambda: program.run(**{"class": a, "scale": 3, "other": b}),
        "by both": lambda: program.run(a, other=b, scale=3),
        "a second time": lambda: program.run(a, 3, b),
    }
    for how, call in ways.items():
        got = shown(call())
        if got != want:
            problems.append("run with inputs %s gives %r, and by hand it is %r" % (how, got, want))
    wrong = {
        "one missing": (lambda: program.run(a, 3), "was not given its input `other`"),
        "two missing": (lambda: program.run(a), "was not given its inputs `scale`, `other`"),
        "one too many": (lambda: program.run(a, 3, b, b), "takes 3 inputs"),
        "one unknown": (lambda: program.run(a, 3, b, extra=b), "has no input called `extra`"),
        "one twice": (lambda: program.run(a, 3, b, scale=4), "the input `scale` was given twice"),
    }
    for how, (call, words) in wrong.items():
        try:
            call()
            problems.append("run with %s did not complain" % how)
        except TypeError as said:
            if words not in str(said):
                problems.append("run with %s said %r, which lacks %r" % (how, str(said), words))
    for bad in (None, 3):
        try:
            hitherto.compile(bad)
            problems.append("compile took %r for a program" % (bad,))
        except TypeError:
            pass
    return problems


CHILD_WITHOUT_PANDAS = r"""
import sys
sys.modules["pandas"] = None  # any import of pandas now fails
sys.path.insert(0, %r)
import hitherto
program = hitherto.compile("input a : Stream[event, lag 0ms]\nfeature b = shift(a, 1s)\n")
assert "pandas" in program.python and hitherto.check("input a : Num\n") == [("input", "a", "Num")]
try:
    program.run(a=None)
except ImportError:
    print("compiled without pandas, and running asked for it")
"""

CHILD_AFTER_INSTALL = r"""
import os, shutil, sys
target = %r
sys.path.insert(0, target)
assert shutil.which("htoc") is None and shutil.which("ocaml") is None and shutil.which("dune") is None, "OCaml is on the path"
import hitherto, hto_rt
for module in (hitherto, hto_rt):
    assert os.path.abspath(module.__file__).startswith(target + os.sep), "%%s came from %%s" %% (module.__name__, module.__file__)
import pandas as pd
program = hitherto.compile(open(%r).read(), name="pipeline.hto")
stamps = pd.date_range("2026-01-05 14:30:00", periods=600, freq="250ms", tz="UTC")
mid = pd.Series([100 + (i * 37 %% 11) / 10 for i in range(600)], index=stamps)
flow = pd.Series([(i * 53 %% 7) - 3.0 for i in range(600)], index=stamps)
out = program.run(mid=mid, flow=flow)
print("version %%s, features %%s, labels %%s, %%d rows, sums %%r %%r %%r" %% (
    hitherto.__version__, sorted(out["features"]), sorted(out["labels"]), len(out["features"]["imbalance"]),
    float(out["features"]["momentum"].sum()), float(out["features"]["imbalance"].sum()), float(out["labels"]["fwd_ret"].sum())))
"""


def check_without_pandas():
    p = subprocess.run([sys.executable, "-c", CHILD_WITHOUT_PANDAS % ROOT], capture_output=True, text=True, cwd=tempfile.gettempdir())
    if p.returncode != 0 or p.stdout.strip() != "compiled without pandas, and running asked for it":
        return ["compiling needs pandas, or running does not ask for it:\n%s%s" % (p.stdout, p.stderr)]
    return []


def check_either_compiler():
    """Which compiler the scripts pick, and that the demo does not care."""
    sys.path.insert(0, HERE)
    import itch_inputs

    problems = []
    python = [sys.executable, "-m", "hitherto"]
    built, missing = itch_inputs.HTOC, os.path.join(ROOT, "_build", "nothing", "htoc.exe")
    # (is htoc built, what HITHERTO_COMPILER says) -> the command, or None for a refusal
    cases = [
        (True, "", [built]), (True, "htoc", [built]), (True, "python", python), (True, "ocaml", None),
        (False, "", python), (False, "htoc", None), (False, "python", python),
    ]
    kept = os.environ.get("HITHERTO_COMPILER")
    try:
        for is_built, choice, want in cases:
            itch_inputs.HTOC = built if is_built else missing
            os.environ["HITHERTO_COMPILER"] = choice
            try:
                got = itch_inputs.compiler()[0]
            except SystemExit:
                got = None
            if got != want:
                problems.append("with htoc %s and HITHERTO_COMPILER=%r the scripts would run %r, and it should be %r"
                                % ("built" if is_built else "not built", choice, got, want))
    finally:
        itch_inputs.HTOC = built
        if kept is None:
            del os.environ["HITHERTO_COMPILER"]
        else:
            os.environ["HITHERTO_COMPILER"] = kept
    printed = {}
    for choice in ("htoc", "python"):
        p = subprocess.run([sys.executable, os.path.join(HERE, "demo.py"), "--invented"], capture_output=True, text=True,
                           cwd=tempfile.gettempdir(), env=dict(os.environ, HITHERTO_COMPILER=choice))
        printed[choice] = (p.returncode, p.stdout, p.stderr)
    if printed["htoc"][0] != 0 or printed["htoc"] != printed["python"]:
        problems.append("the demo does not print the same with the two compilers:\n  htoc: %r\n  python: %r"
                        % (printed["htoc"], printed["python"]))
    return problems


def check_install(tmp):
    """Build and install from a copy holding only what a release holds,
    then use it from a Python that cannot see this repository or OCaml."""
    release, target = os.path.join(tmp, "release"), os.path.join(tmp, "installed")
    for item in RELEASE:
        src, dst = os.path.join(ROOT, item), os.path.join(release, item)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(src, dst)
    # A release is an sdist and a wheel built from it, so the install goes
    # the same way: what MANIFEST.in leaves out of the sdist is missing here.
    sdists = os.path.join(tmp, "sdist")
    p = subprocess.run([sys.executable, "-c", "import sys, setuptools.build_meta as b; print(b.build_sdist(sys.argv[1]))", sdists],
                       capture_output=True, text=True, cwd=release)
    if p.returncode != 0:
        return ["setuptools could not build an sdist:\n%s%s" % (p.stdout, p.stderr)], None
    sdist = os.path.join(sdists, p.stdout.strip().splitlines()[-1])
    p = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--no-build-isolation",
                        "--disable-pip-version-check", "--root-user-action", "ignore", "--target", target, sdist],
                       capture_output=True, text=True)
    if p.returncode != 0:
        return ["pip could not install the package:\n%s%s" % (p.stdout, p.stderr)], None
    # pip compiles what it installs unless told not to, and the compiled
    # runtime module goes into a `__pycache__` beside it. That folder is
    # pip's and not the package's. The machine this was written on has
    # pip set not to compile, so the first run anywhere else, which was
    # the first run on GitHub, failed here on a correct install.
    installed = sorted(name for name in os.listdir(target) if not name.endswith(".dist-info") and name != "__pycache__")
    if installed != ["bin", "hitherto", "hto_rt.py", "hto_rt_polars.py", "hto_rt_stream.py"]:
        return ["pip installed %r, and it should be the package, the runtime module and the command" % installed], None
    pipeline = os.path.join(ROOT, "examples", "pipeline.hto")
    # No OCaml: the path holds nothing but the folder Python itself is in.
    env = {"PATH": os.path.dirname(os.path.realpath(sys.executable)), "HOME": tmp}
    child = subprocess.run([sys.executable, "-c", CHILD_AFTER_INSTALL % (os.path.realpath(target), pipeline)],
                           capture_output=True, text=True, cwd=tmp, env=env)
    if child.returncode != 0:
        return ["the installed package does not work by itself:\n%s%s" % (child.stdout, child.stderr)], None
    # The same program and data through htoc's output and the runtime in this repository.
    here = subprocess.run(
        [sys.executable, "-c", (CHILD_AFTER_INSTALL % ("TARGET", pipeline))
         .replace('assert shutil.which("htoc")', "0 and shutil.which(\"htoc\")")
         .replace("target = 'TARGET'\nsys.path.insert(0, target)", "sys.path.insert(0, %r); sys.path.insert(0, %r); target = ''" % (ROOT, os.path.join(ROOT, "runtime")))
         .replace('assert os.path.abspath(module.__file__).startswith(target + os.sep)', "assert True")
         .replace('program = hitherto.compile(open(%r).read(), name="pipeline.hto")' % pipeline,
                  "import subprocess, types\nns = {}\nexec(subprocess.run([%r, %r], capture_output=True, text=True).stdout, ns)\n"
                  "program = types.SimpleNamespace(run=lambda mid, flow: ns['run'](mid, flow))" % (HTOC, pipeline))],
        capture_output=True, text=True, cwd=tmp)
    if here.returncode != 0 or here.stdout != child.stdout:
        return ["the installed package and htoc give different results on the same data:\n  installed: %s\n  htoc: %s%s"
                % (child.stdout, here.stdout, here.stderr)], None
    command = subprocess.run([os.path.join(target, "bin", "hitherto"), "--check", pipeline], capture_output=True,
                             env=dict(env, PYTHONPATH=target))
    if (command.stdout, command.stderr, command.returncode) != htoc(["--check", pipeline]):
        return ["the installed command `hitherto --check` does not print what `htoc --check` prints:\n%r" % (command,)], None
    found, built = check_native(tmp, target, env, pipeline)
    if found:
        return found, None
    return [], child.stdout.strip() + "; " + built


def check_native(tmp, target, env, pipeline):
    """The installed package must carry the runtimes the cpp, rust and
    ocaml backends need, say where they are, and be enough by itself to
    build what those backends give."""
    hitherto_cmd = os.path.join(target, "bin", "hitherto")
    env = dict(env, PYTHONPATH=target)
    p = subprocess.run([hitherto_cmd, "--runtime-dir"], capture_output=True, text=True, env=env, cwd=tmp)
    folder = p.stdout.strip()
    if p.returncode != 0 or os.path.realpath(folder) != os.path.realpath(os.path.join(target, "hitherto", "runtime")):
        return ["`hitherto --runtime-dir` from the install should name the folder inside it, and printed %r %r"
                % (p.stdout, p.stderr)], None
    for name in NATIVE:
        with open(os.path.join(ROOT, "runtime", name), "rb") as a, open(os.path.join(folder, name), "rb") as b:
            if a.read() != b.read():
                return ["the installed %s is not the one in runtime/" % name], None
    built = []
    work = os.path.join(tmp, "native")
    os.makedirs(work)
    # CXX picks the compiler, as it does for make. Set and not found is an
    # error, so a CI step that asks for g++ cannot quietly get clang++.
    if os.environ.get("CXX"):
        cxx = shutil.which(os.environ["CXX"])
        if not cxx:
            return ["CXX is %r, and no such compiler is on the path" % os.environ["CXX"]], None
    else:
        cxx = next((shutil.which(c) for c in ("clang++", "g++", "c++") if shutil.which(c)), None)
    if cxx:
        p = subprocess.run([hitherto_cmd, "--backend", "cpp", pipeline, "-o", os.path.join(work, "pipeline.hpp")],
                           capture_output=True, text=True, env=env)
        with open(os.path.join(work, "main.cpp"), "w") as f:
            f.write(CPP_MAIN)
        exe = os.path.join(work, "pipeline_cpp")
        c = subprocess.run([cxx, "-std=c++20", "-O1", "-I", folder, "-I", work, os.path.join(work, "main.cpp"), "-o", exe],
                           capture_output=True, text=True) if p.returncode == 0 else p
        r = subprocess.run([exe], capture_output=True, text=True) if c.returncode == 0 else c
        if r.returncode != 0:
            return ["C++ from the installed command does not build and run with the installed hto_rt.hpp:\n%s%s"
                    % (r.stdout, r.stderr)], None
        built.append("its C++ builds with %s against the installed hto_rt.hpp and gives %s momentum rows"
                     % (os.path.basename(cxx), r.stdout.strip()))
    else:
        built.append("no C++ compiler, so the C++ build was not tried")
    rustc = shutil.which("rustc")
    if rustc:
        crate = os.path.join(work, "rust")
        os.makedirs(crate)
        shutil.copy(os.path.join(folder, "hto_rt.rs"), crate)
        p = subprocess.run([hitherto_cmd, "--backend", "rust", pipeline, "-o", os.path.join(crate, "pipeline.rs")],
                           capture_output=True, text=True, env=env)
        r = subprocess.run([rustc, "--edition", "2021", "--crate-type", "lib", os.path.join(crate, "pipeline.rs"),
                            "--out-dir", crate], capture_output=True, text=True) if p.returncode == 0 else p
        if r.returncode != 0:
            return ["Rust from the installed command does not build with the installed hto_rt.rs:\n%s%s"
                    % (r.stdout, r.stderr)], None
        built.append("its Rust builds with rustc against the installed hto_rt.rs")
    else:
        built.append("no rustc, so the Rust build was not tried")
    return [], ", ".join(built)


def main():
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2
    install = "--no-install" not in sys.argv[1:]
    with tempfile.TemporaryDirectory() as tmp:
        problems, compared, paths = check_command_line(tmp)
        problems += check_functions(paths)
        problems += check_run()
        problems += check_without_pandas()
        problems += check_either_compiler()
        result = None
        if install and not problems:
            found, result = check_install(tmp)
            problems += found
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print("the command line prints what htoc prints in %d calls on %d programs; hitherto.compile and hitherto.check "
          "give what htoc gives for each of them, as text and as bytes; compiling does not need pandas; "
          "the scripts pick the right compiler in 7 cases and the demo prints the same with both"
          % (compared, len(paths)))
    if install:
        print("installed by pip into an empty folder and used from there with no OCaml on the path: %s" % result)
    else:
        print("the install was not tried")
    return 0


if __name__ == "__main__":
    sys.exit(main())
