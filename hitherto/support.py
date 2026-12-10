"""Which functions each backend can compile.

The pandas backend compiles the whole language. A function added to the
language reaches the other backends one at a time, and until it reaches
one, that backend refuses a program that uses it with a message saying
so, at the place the function is called, instead of failing part way
through generating code.
"""

from . import checker, lexer, parser

# backend -> the functions it does not compile yet
NOT_YET = {
    "polars": ("paired",),
    "ocaml": ("paired",),
}


def _calls(node):
    if node is None:
        return
    if node.kind == "call":
        yield node
    for child in node.children:
        yield from _calls(child)


def first_unsupported(src, backend, base_dir=None, source_path=None):
    """(line, col, name) of the first call in `src` that `backend` does
    not compile yet, or None. A program the checker refuses gives None,
    so that the backend reports the checker's error as it always has."""
    missing = NOT_YET.get(backend, ())
    if not missing:
        return None
    try:
        decls = parser.Parser(src).program()
        if any(d["word"] in ("fn", "import") for d in decls):
            from . import expand

            decls = expand.expand_program(decls, base_dir=base_dir, source_path=source_path)
        checker.checked_program(decls)
    except (lexer.LexError, parser.SyntaxProblem, checker.CheckProblem):
        return None
    for decl in decls:
        for call in _calls(decl.get("body")):
            if call.text in missing:
                line, col = call.name_span[0]
                return line, col, call.text
    return None


def message(backend, name):
    return "`%s` is not supported by the %s backend yet: compile this program with the pandas backend" % (
        name,
        backend,
    )


def guarded(backend, run):
    """`run(path)` for a backend, refusing first a program that uses a
    function the backend does not compile yet."""

    def go(path):
        import os

        with open(path, "rb") as f:
            src = f.read().decode("latin-1")
        found = first_unsupported(
            src, backend, base_dir=os.path.dirname(os.path.abspath(path)), source_path=path
        )
        if found:
            line, col, name = found
            return "", "%s:%d:%d: error: %s\n" % (path, line, col, message(backend, name)), 1
        return run(path)

    return go
