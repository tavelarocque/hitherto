"""Where the runtimes of the compiled backends are."""

import os

NATIVE_RUNTIMES = {"cpp": "hto_rt.hpp", "rust": "hto_rt.rs", "ocaml": "hto_rt_incr.ml"}


def runtime_dir():
    """The folder holding the runtimes that code from the cpp, rust and
    ocaml backends needs beside it. An installed package carries them in
    `hitherto/runtime/`; a checkout of the repository has them in
    `runtime/` next to the package. The installed copy is looked for
    first, so an install never picks up some other checkout's files."""
    package = os.path.dirname(os.path.abspath(__file__))
    for folder in (os.path.join(package, "runtime"), os.path.join(os.path.dirname(package), "runtime")):
        if all(os.path.isfile(os.path.join(folder, name)) for name in NATIVE_RUNTIMES.values()):
            return folder
    raise FileNotFoundError("the cpp, rust and ocaml runtimes are not beside this copy of hitherto (%s)" % package)
