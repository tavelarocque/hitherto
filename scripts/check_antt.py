#!/usr/bin/env python3
"""Check the mathematics of the Rattle draft in proofs/rattle with AnTT.

Rattle's own compiler has not read the draft: it needs more memory than was at
hand. AnTT, the proof checker underneath it, is much smaller. This gives it
specs/Lib.antt, with the import lines for Rattle swapped for AnTT's own, and
Loop.antt, which proves that the loop computes what the contract says.

    python3 scripts/check_antt.py ANTT_FOLDER

ANTT_FOLDER is `antt/` in a copy of github.com/anthropics/rattle, built there
with `cargo build --release -p antt`.
"""

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DRAFT = os.path.join(ROOT, "proofs", "rattle")

# In Rattle a specification gets these names from a generated prelude.
IMPORTS = """from Prim.Native.Nat use ℕ, ◌≤◌
from native.Bool use leb
from std.Bool use cond
from std.List use List, [], map, ◌∷◌
from std.Option use Option, none as None, some as Some

abbrev pub ⊤ : Type 0
⊤ = Unit

"""
FIRST = "-- Every stamp of the list"


def read(*path):
    with open(os.path.join(DRAFT, *path), encoding="utf-8") as f:
        return f.read()


def main():
    if len(sys.argv) != 2:
        print("usage: check_antt.py ANTT_FOLDER")
        return 2
    antt = os.path.abspath(sys.argv[1])
    with tempfile.TemporaryDirectory() as tmp:
        os.mkdir(os.path.join(tmp, "src"))
        spec = read("specs", "Lib.antt")
        files = {
            "antt-project.json": json.dumps({
                "name": "hitherto",
                "mounts": {"std": antt + "/lib", "native": antt + "/lib/native"},
                "native-extensions": ["nat"],
            }),
            "src/Lib.antt": "pub mod Spec\npub mod Loop\n",
            "src/Spec.antt": IMPORTS + spec[spec.index(FIRST):],
            "src/Loop.antt": read("Loop.antt"),
        }
        for name, text in files.items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                f.write(text)
        r = subprocess.run(
            [os.path.join(antt, "target", "release", "antt"), "check", "--no-cache", "src"],
            cwd=tmp, capture_output=True, text=True,
        )
        print((r.stdout + r.stderr).strip())
        return r.returncode


if __name__ == "__main__":
    sys.exit(main())
