"""The command line of the Python compiler. It takes what `htoc` takes
and prints what `htoc` prints."""

import os
import sys

from . import checker, emit, emit_cpp, emit_ocaml, emit_polars, emit_rust, emit_stream, ir, lexer, linter, lsp, native, parser, support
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
    if arguments == ["--runtime-dir"]:
        try:
            print(native.runtime_dir())
        except FileNotFoundError as e:
            sys.stderr.write("hitherto: %s\n" % e)
            return 2
        return 0
    if arguments and arguments[0] == "--lsp":
        if arguments[1:] == []:
            return lsp.serve(ignore_labels=False)
        if arguments[1:] == ["--ignore-labels"]:
            return lsp.serve(ignore_labels=True)
        sys.stderr.write(USAGE)
        return 2
    if arguments and arguments[0] == "--audit":
        from . import auditing

        text, error, code = auditing.command(arguments[1:])
        sys.stdout.write(text)
        sys.stderr.write(error)
        return code
    modes = {
        "--tokens": lexer.run,
        "--parse": lambda path: parser.run(path, "parse"),
        "--ast": lambda path: parser.run(path, "ast"),
        "--check": checker.run,
        "--ir": ir.run,
        "--lint": linter.run,
    }
    out_path = None
    if arguments and arguments[0] == "--lint":
        ignore_labels = None
        fmt = None
        paths = []
        i = 1
        while i < len(arguments):
            arg = arguments[i]
            if arg == "--ignore-labels":
                ignore_labels = True
            elif arg == "--format":
                if i + 1 >= len(arguments) or arguments[i + 1] not in ("text", "json", "sarif", "html"):
                    sys.stderr.write(USAGE)
                    return 2
                fmt = arguments[i + 1]
                i += 1
            elif arg.startswith("--format="):
                fmt = arg.split("=", 1)[1]
                if fmt not in ("text", "json", "sarif", "html"):
                    sys.stderr.write(USAGE)
                    return 2
            elif arg.startswith("-"):
                sys.stderr.write(USAGE)
                return 2
            else:
                paths.append(arg)
            i += 1
        if not paths:
            sys.stderr.write(USAGE)
            return 2
        for p in paths:
            if not os.path.exists(p):
                sys.stderr.write("hitherto: no such file: %s\n" % p)
                return 2
        stdout_text, stderr_text, code = linter.run(paths, ignore_labels=ignore_labels, fmt=fmt)
        sys.stderr.buffer.write(stderr_text.encode("utf-8"))
        sys.stdout.buffer.write(stdout_text.encode("utf-8"))
        return code
    if len(arguments) >= 3 and arguments[0] == "--backend":
        backend = arguments[1]
        if backend not in ("pandas", "polars", "stream", "rust", "ocaml", "cpp"):
            sys.stderr.write(USAGE)
            return 2
        emitter = {
            "pandas": emit.run,
            "polars": emit_polars.run,
            "stream": emit_stream.run,
            "rust": emit_rust.run,
            "ocaml": emit_ocaml.run,
            "cpp": emit_cpp.run,
        }[backend]
        emitter = support.guarded(backend, emitter)
        rest = arguments[2:]
        if len(rest) == 1:
            action, path = emitter, rest[0]
        elif len(rest) == 3 and rest[1] == "-o":
            action, path, out_path = emitter, rest[0], rest[2]
        else:
            sys.stderr.write(USAGE)
            return 2
    elif len(arguments) == 2 and arguments[0] in modes:
        action, path = modes[arguments[0]], arguments[1]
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
