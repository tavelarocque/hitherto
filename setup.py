"""Puts the runtimes of the compiled backends into the package.

Code from `--backend cpp`, `--backend rust` and `--backend ocaml` needs
`hto_rt.hpp`, `hto_rt.rs` or `hto_rt_incr.ml` beside it. They live in
runtime/ with the Python runtimes, outside the package, so a build
copies them into `hitherto/runtime/`, where `hitherto --runtime-dir`
finds them. Everything else is in pyproject.toml.
"""

import os
import shutil

from setuptools import setup
from setuptools.command.build_py import build_py

NATIVE = ["hto_rt.hpp", "hto_rt.rs", "hto_rt_incr.ml"]


class BuildWithNative(build_py):
    def run(self):
        super().run()
        here = os.path.dirname(os.path.abspath(__file__))
        out = os.path.join(self.build_lib, "hitherto", "runtime")
        os.makedirs(out, exist_ok=True)
        for name in NATIVE:
            shutil.copyfile(os.path.join(here, "runtime", name), os.path.join(out, name))


setup(cmdclass={"build_py": BuildWithNative})
