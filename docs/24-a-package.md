# Milestone 24: a package

## Where this starts

After milestone 23 every stage of the compiler existed in Python, as four scripts in `scripts/` that the tests imported. A program could be compiled with no OCaml, by someone who had cloned the repository and knew which script to run. This milestone makes that something a person installs and calls.

```
pip install git+https://github.com/tavelarocque/hitherto
```

```python
import hitherto

program = hitherto.compile(source)
out = program.run(mid=prices, flow=signed_volume)
```

## What was built

The four scripts became a package, `hitherto/`: `lexer.py`, `parser.py`, `checker.py` and `emit.py`. They are the same code, moved, and they import one another as parts of a package now. The differential tests import the package where they imported the scripts. Nothing in what the tests compare changed, and their numbers are the numbers of milestone 23.

Around those four there are three new things.

`hitherto/api.py` is what a program calls. `compile` takes a program as text and returns a `Program`, which holds the generated Python as text, the names of the inputs, features and labels, and the checked type of every name. `Program.run` runs it on pandas data. `check` type checks without generating anything. `compile_file` reads a file. A program that is refused raises `CompileError`, and its text is exactly the message the command line prints.

`hitherto/__main__.py` is a command line. `python -m hitherto` takes what `htoc` takes: a file to compile, `-o` to write the result, and `--tokens`, `--parse`, `--ast`, `--check` and `--version`. Installed, it is the command `hitherto`.

`pyproject.toml` says what `pip` installs. That is two things: the package, and `hto_rt`, the one module the generated code imports. The generated code says `import hto_rt` whichever compiler wrote it, so the module has to be there under that name, beside the package and not inside it.

## Three decisions

Compiling does not need pandas. Only running does. Someone can type check a program on a machine that has Python and nothing else, and the generated text is the same there. The package imports pandas the first time a program is run and not before.

Text is read as bytes. The OCaml compiler reads a file a byte at a time and its messages count columns in bytes. The Python stages were written to match and take one character for each byte. A notebook hands over text, so `compile` turns it into UTF-8 bytes first. With that, a letter outside ASCII gives the same message from both compilers, where reading the text directly would show one character and `htoc` would show the first byte of two.

The module name `checker` is not `check`. The package has a function called `check`, and a function and a module of the same name in one package fight over it. The first version had that mistake and the command line failed on its first run with it.

## The test

The differential tests call the four Python stages directly. Nothing they do touches the three new layers, so those have a test of their own, `scripts/check_package.py`. It has four parts.

The command line. `python -m hitherto` and `htoc` are run on every example file and on five programs made to be refused, in all five modes, and must print the same bytes and exit with the same code. Writing with `-o` is compared for a program that is accepted and one that is not. A missing file and a command that makes no sense are compared too, where the two differ only in the name each calls itself. That is 81 calls on 15 programs.

The functions. `hitherto.compile` must give the Python `htoc` gives, and for a refused program raise an error whose text is `htoc`'s message. Each program is given twice, as bytes and as text. `hitherto.check` must give what `htoc --check` prints. `Program.run` is given its inputs by position, by name, by both, and a second time, and the result is compared with values worked out by hand. Then it is given them wrong five ways and must say what was wrong.

Without pandas. A Python where importing pandas fails has to compile and type check, and then fail on `run` with an import error.

The install. The files a release holds are copied to an empty folder: `pyproject.toml`, the package, `runtime/hto_rt.py`, the licence and the one-page writeup. `pip` builds and installs from that copy into a second empty folder. Then a new Python is started somewhere else, with a path that holds nothing but the folder Python itself is in. It checks that no `htoc`, `ocaml` or `dune` can be found, that the package and the runtime it imported both came from the folder `pip` wrote, and then compiles `examples/pipeline.hto` and runs it on 600 rows of invented data. The same program and data go through `htoc` and the runtime in the repository, and the two results must be the same. Last, the installed command `hitherto --check` is run and compared with `htoc --check`.

## The first difference found

The command line test failed once, on something small. `htoc --check` with no file after it treats `--check` as the name of a file and says there is no such file. The Python command line printed its usage. Both exit with 2, so nothing depended on it, and it was the Python side that was changed to match: the rule for this project is that the two compilers do the same thing, and the place to argue about what that should be is the one both follow.

## Planted bugs

Bugs can now be planted in the Python compiler as well as the OCaml one, and they have to be: it is a thing people install.

22 were planted in the Python tokenizer, parser and type checker. They are run against every check, like the bugs in the OCaml compiler. The comparison of the two compilers does not care which side is wrong, so a bug in either shows. All 22 are caught.

20 were planted in the three new layers: the functions, the command line and what `pip` installs. They are run against `scripts/check_package.py`. The first trial caught 19. The one missed made `compile_file` call the program by its file name alone, without its folder, and the test only looked at `compile_file` for programs that are accepted, where the name does not show. It now compares a refused program too, and all 20 are caught.

That brings the planted bugs to 488: 335 in the OCaml compiler and the runtime, 4 in the demo, 51 in the Python generator, 22 in the other Python stages, 20 in the package, and 56 in the scripts for real market data.

## What the README example is

The example in the README's install section is run as written by the check that produced this walkthrough, with a Series of invented prices. It is not part of the test suite. If it is edited, it should be run again.

## State

The four differentials and `scripts/diff_emit.py` print what they printed at milestone 23, on three seeds and on both versions of pandas. Moving the code changed nothing they can see.

`scripts/check_package.py` passes on pandas 3.0.5 and 2.3.3: 81 calls of the command line on 15 programs, the functions on each of them as text and as bytes, the run of a program four ways right and five ways wrong, compiling without pandas, and the install.

The checks on real market data print what they printed at milestone 22.

A run of all 488 planted bugs was started on this tree and stopped at 130 of 130 caught, because it would have taken close to four hours with every check run for every bug. The runner was given a way to stop at the first check that catches a bug, and the full run was done once, on the tree of milestone 25. It is reported in `docs/25-ci-and-no-ocaml.md`.

## Limits

`pip install` was tried from a copy of the files on this machine, with pip 26.2.1 and setuptools 84.2.1 on Python 3.13, and with pandas already present. Installing from GitHub, on another version of Python, or onto a machine with no pandas was not tried. At this milestone the package says it needs Python 3.10 or later and pandas 2.3 or later. Only Python 3.13 with pandas 2.3.3 and 3.0.5 has run it.

It is not on PyPI. `pip install hitherto` installs something else or nothing.

The version is 0.0.1 in both compilers and nothing has been released under it.

The functions take one program at a time. There is nothing for a project of several files, because the language has no imports.

## What can be said now

Hitherto installs with `pip` and runs with no OCaml. A program is compiled and run from Python in two lines.

There are two compilers, one in OCaml and one in Python, and every output of one is compared with the other: tokens, tree, types, errors and generated code.

Cannot say it is on PyPI, or that it has been installed anywhere but one machine.
