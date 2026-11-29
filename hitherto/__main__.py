"""The command line of the Python compiler. It takes what `htoc` takes
and prints what `htoc` prints."""

import os
import sys

from . import checker, emit, lexer, linter, parser
from .version import VERSION

USAGE = """usage: hitherto <file.hto>            compile to Python and print it
       hitherto <file.hto> -o <out.py>  compile to Python and write it to a file
       hitherto --tokens <file.hto>   print the tokens
       hitherto --parse <file.hto>    parse and print the program back
       hitherto --ast <file.hto>      the same, with source spans
       hitherto --check <file.hto>    type check and print each declaration's type
       hitherto --version
"""


def main(arguments=None):
    """Returns the exit code: 0, or 1 for a program that is refused, or 2
    for a command that makes no sense."""
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments == ["--version"]:
        print(VERSION)
        return 0
    modes = {
        "--tokens": lexer.run,
        "--parse": lambda path: parser.run(path, "parse"),
        "--ast": lambda path: parser.run(path, "ast"),
        "--check": checker.run,
        "--lint": linter.run,
    }
    out_path = None
    if len(arguments) == 2 and arguments[0] in modes:
        action, path = modes[arguments[0]], arguments[1]
    elif len(arguments) == 3 and arguments[0] == "--lint" and "--ignore-labels" in arguments[1:]:
        rest = [a for a in arguments[1:] if a != "--ignore-labels"]
        if len(rest) != 1:
            sys.stderr.write(USAGE)
            return 2
        action, path = (lambda p: linter.run(p, ignore_labels=True)), rest[0]
    elif len(arguments) == 1:
        action, path = emit.run, arguments[0]
    elif len(arguments) == 3 and arguments[1] == "-o":
        action, path, out_path = emit.run, arguments[0], arguments[2]
    else:
        sys.stderr.write(USAGE)
        return 2
    if not os.path.exists(path):
        sys.stderr.write("hitherto: no such file: %s\n" % path)
        return 2
    stdout_text, stderr_text, code = action(path)
    # Programs are read and written a byte at a time, as `htoc` does.
    sys.stderr.buffer.write(stderr_text.encode("latin-1"))
    if code == 0 and out_path is not None:
        with open(out_path, "wb") as f:
            f.write(stdout_text.encode("latin-1"))
    else:
        sys.stdout.buffer.write(stdout_text.encode("latin-1"))
    return code


if __name__ == "__main__":
    sys.exit(main())
