# Milestone 25: checks on every push, and a check that needs no OCaml

## Where this starts

After milestone 24 the compiler installs with `pip` and runs with no OCaml. Three things were still missing around that.

A visitor to the repository had to take every count in the README on trust. Nothing ran the checks where they could see it.

Every check compared the Python compiler with `htoc`. So none of them could run on the machine the package is for, the one with no OCaml.

And the first thing the README tells a reader to try, `python3 scripts/demo.py`, stopped with "htoc is not built" on that machine.

## What was built

`.github/workflows/ci.yml` runs on every push to the public repository. It has two kinds of job.

The first builds the OCaml compiler and runs the checks that hold the two compilers to each other: the expect tests, the four differentials on a thousand random programs each, the generated code against the reference interpreter with the future changed, the demo's numbers by a second route, and the check of the package. It installs OCaml, dune, Menhir and ppx_expect from the packages of Ubuntu 24.04. Those are the versions the project was built with, OCaml 4.14.1 and ppx_expect v0.16.0 among them, because the machine it was built on is the same system.

The second has no OCaml in it. It does `pip install .` and then runs one script. It runs four times: on Python 3.11 with pandas 2.3.3, on 3.12 with pandas 3.0.5, and on 3.13 with each.

`scripts/check_without_ocaml.py` is that script. It never calls `htoc`. It needs something to hold the Python compiler to that does not come from the Python compiler, and it has three such things.

The leak programs. Each `examples/leak_*.hto` has a file beside it with the exact message it must be refused with, and `scripts/diff_check.py` already requires `htoc` to print exactly that. So those four files are `htoc`'s words, kept in the repository. The Python compiler has to print the same from its command line in two modes and raise the same from `hitherto.compile`.

The other six examples. Each must compile to text that parses as Python, and run on invented data, returning every feature and label it declares, with a value somewhere in what comes back.

The demo's numbers. `scripts/check_demo.py` reaches them a second way, in plain pandas, on one invented hour. Here it runs with the Python compiler doing the compiling.

With `--installed` it also requires that the package and the runtime module were imported from where `pip` put them, and not from the repository it is standing in. That is how the CI job runs it.

Last, the scripts work with either compiler. `scripts/itch_inputs.py` has one function, `compiler`, that every script goes through to compile. It gives `htoc` where that has been built and the Python compiler where it has not. `HITHERTO_COMPILER=python` or `=htoc` forces one. So `python3 scripts/demo.py` works on a fresh clone with pandas and nothing else.

## One number was lowered

Milestone 24 said the package needs Python 3.10 or later, and said that only 3.13 had run it. This machine has 3.11, 3.12 and 3.13 and no 3.10. The job with no OCaml was rehearsed here in a fresh virtual environment for each of four pairs, with `pip install .` fetching its own build tools, and all four pass. The package now says 3.11 or later, which is what was tried.

## What was checked, and what was not

The script passes from the repository, and from a fresh virtual environment on Python 3.11, 3.12 and 3.13 with pandas 2.3.3 and 3.0.5, with no `_build` folder present and a path that held nothing but the environment.

Three scripts were run with each compiler and print the same, byte for byte: the smallest demo, the demo on the invented hour, and the demo's check, which includes the real day of Apple.

`scripts/check_package.py` gained a part for this. It asks which compiler the scripts would pick in seven cases: `htoc` built or not, and the setting empty, `htoc`, `python` or a word that is neither. And the demo must print the same with both.

Four bugs were planted in the function that picks the compiler, and all four are caught. The four bugs planted in the demo at milestone 15 were tried again, since the demo's compile step changed, and all four are still caught.

The workflow file itself has not run. Nothing here can run GitHub Actions. Its steps are the commands this machine runs, on the same system, and the job with no OCaml was rehearsed step by step. Whether it is green is known after the first push, and the badge at the top of the README shows it.

## The full run of planted bugs

Every planted bug is run against every check that applies to it, and the run lists all the checks that catch it. With a sixth check added in milestone 23 and more than a hundred new bugs, that run had grown to close to four hours on this machine. Two were started, on the trees of milestones 23 and 24, and stopped part way: 62 of 62 and 130 of 130 caught.

`scripts/planted_bugs.py` now takes `--first`. With it, the checks for a bug stop at the first one that catches it. The run still says of every bug whether some check catches it, which is the thing required. It no longer says which other checks would have. A check that does not finish, or is stopped by a signal, has caught nothing and the next one still runs.

The full run was then done once with `--first`, on the tree of this milestone, which holds everything from milestones 23 and 24. All 492 planted bugs are caught, in 30 minutes. No check failed to finish and none was stopped.

## Limits

The CI runs a thousand random programs for each differential on one seed. The three seeds of three thousand, the planted bugs and every check on real market data are run by hand before a milestone and not on a push. The planted bugs alone take half an hour with `--first` and several hours without it, and the market data is not in the repository.

The jobs are told to run in the public repository only. In a private copy the same file does nothing.

Python 3.10 and anything older was not tried, and neither was a pandas older than 2.3.3, macOS or Windows.

## What can be said now

The checks run on every push, where anyone can see them.

One check needs no OCaml, and it is run on four pairs of Python and pandas after a plain `pip install`.

Cannot say the CI is green until it has run.
