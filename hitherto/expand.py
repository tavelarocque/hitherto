"""Module import resolution and lag-polymorphic `fn` expansion for Hitherto.

Runs between parsing and type checking:
  1. Resolves `import path/to/mod` declarations relative to the importing
     file's directory (`mod.hto`), bringing exported `fn` definitions and
     pure `let` bindings into scope while rejecting circular imports.
  2. Hygienically monomorphizes / inlines calls to user-defined `fn`
     declarations (both single-expression `fn f(x) = expr` and multi-step
     `fn f(x) = let a = ... return expr`) into standard flat `let` bindings
     and expressions.

Because expansion happens before `checker.checked_program(...)`, every
user-defined function is automatically polymorphic over `Stream`, `Panel`,
`Universe`, `Num`, `Duration`, grids, and lags, and all downstream
backends (`pandas`, `polars`, `stream`) and `hitherto --lsp` work
identically with zero runtime call overhead.
"""

import os

from . import checker, lexer, parser

BUILTIN_NAMES = {
    "shift", "lead", "rolling", "paired", "bar", "asof", "as_of", "latest_revision",
    "zscore", "minmax", "ewm", "fill", "across", "present", "top", "ever",
    "abs", "log", "exp", "sqrt", "sign", "clip",
    "gt", "ge", "lt", "le", "eq", "ne", "where",
}


def _clone_node(node, subst):
    """Deep-clone an expression Node, substituting parameter names in `subst`."""
    if node.kind == "var" and node.text in subst:
        return subst[node.text]
    children = [_clone_node(c, subst) for c in node.children]
    cloned = parser.Node(
        node.kind,
        node.start,
        node.stop,
        node.text,
        children,
        name_span=node.name_span,
    )
    cloned.value = node.value
    return cloned


def _resolve_import_path(mod_path, base_dir, at):
    if base_dir is None:
        raise checker.CheckProblem(
            at,
            "cannot resolve `import %s` without a base directory (compile from a file or pass `base_dir`)"
            % mod_path,
        )
    parts = mod_path.split("/")
    candidate = os.path.normpath(os.path.join(base_dir, *parts) + ".hto")
    if not os.path.isfile(candidate):
        raise checker.CheckProblem(
            at,
            "imported module `%s` not found (looked for `%s`)" % (mod_path, candidate),
        )
    return os.path.abspath(candidate)


def _load_module(path, seen_stack, loaded_cache, at):
    if path in seen_stack:
        cycle = " -> ".join(os.path.basename(p) for p in seen_stack + [path])
        raise checker.CheckProblem(at, "circular import detected: %s" % cycle)
    if path in loaded_cache:
        return loaded_cache[path]
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        decls = parser.Parser(src).program()
    except (lexer.LexError, parser.SyntaxProblem) as e:
        raise checker.CheckProblem(
            at,
            "in imported module `%s`: %d:%d: %s" % (os.path.basename(path), e.line, e.col, e.message),
        )
    mod_dir = os.path.dirname(path)
    fns, lets = _collect_imports_and_fns(decls, mod_dir, seen_stack + [path], loaded_cache, is_imported=True)
    loaded_cache[path] = (fns, lets)
    return fns, lets


def _collect_imports_and_fns(decls, base_dir, seen_stack, loaded_cache, is_imported=False):
    fns = {}
    imported_lets = []
    seen_let_names = set()
    for d in decls:
        word = d["word"]
        if word == "import":
            target = _resolve_import_path(d["module"], base_dir, d["decl_span"][0])
            mod_fns, mod_lets = _load_module(target, seen_stack, loaded_cache, d["decl_span"][0])
            for fname, fdecl in mod_fns.items():
                if fname not in fns:
                    fns[fname] = fdecl
            for ld in mod_lets:
                if ld["name"] not in seen_let_names:
                    imported_lets.append(ld)
                    seen_let_names.add(ld["name"])
        elif word == "fn":
            fname = d["name"]
            if fname in BUILTIN_NAMES:
                raise checker.CheckProblem(
                    d["name_span"][0],
                    "cannot define function `%s`: that name is a built-in operator" % fname,
                )
            if fname in fns:
                first = fns[fname]["name_span"][0]
                raise checker.CheckProblem(
                    d["name_span"][0],
                    "function `%s` is already defined at %d:%d" % (fname, first[0], first[1]),
                )
            fns[fname] = d
        elif is_imported and word == "let":
            if d["name"] not in seen_let_names:
                imported_lets.append(d)
                seen_let_names.add(d["name"])
    return fns, imported_lets


class _Expander:
    def __init__(self, fns):
        self.fns = fns
        self._counter = 0

    def _fresh(self, base):
        self._counter += 1
        return "__fn_%s_%d" % (base, self._counter)

    def expand_expr(self, node, call_stack, hoisted_lets):
        """Recursively expand any user `fn` calls inside `node`."""
        if node.kind in ("number", "duration", "var"):
            return node
        if node.kind == "neg":
            inner = self.expand_expr(node.children[0], call_stack, hoisted_lets)
            return parser.Node("neg", node.start, node.stop, children=[inner])
        if node.kind == "binop":
            l = self.expand_expr(node.children[0], call_stack, hoisted_lets)
            r = self.expand_expr(node.children[1], call_stack, hoisted_lets)
            return parser.Node("binop", node.start, node.stop, node.text, [l, r])
        # node.kind == "call"
        fname = node.text
        expanded_args = [self.expand_expr(a, call_stack, hoisted_lets) for a in node.children]
        if fname not in self.fns:
            return parser.Node(
                "call",
                node.start,
                node.stop,
                fname,
                expanded_args,
                name_span=node.name_span,
            )
        fdecl = self.fns[fname]
        if fname in call_stack:
            cycle = " -> ".join(call_stack + [fname])
            raise checker.CheckProblem(
                node.name_span[0],
                "recursive function call is not allowed: %s" % cycle,
            )
        params = fdecl["params"]
        if len(expanded_args) != len(params):
            raise checker.CheckProblem(
                node.start,
                "`%s` takes %d argument%s (%s), but got %d"
                % (
                    fname,
                    len(params),
                    "" if len(params) == 1 else "s",
                    ", ".join(params),
                    len(expanded_args),
                ),
            )
        # Bind each parameter: hoist non-trivial expressions to avoid duplicate evaluation,
        # while substituting pure atoms (var, number, duration) directly so compile-time
        # durations, mode keywords (trailing/centred/expanding), and counts keep working!
        subst = {}
        for pname, arg_node in zip(params, expanded_args):
            if arg_node.kind in ("var", "number", "duration"):
                subst[pname] = arg_node
            else:
                tmp = self._fresh(pname)
                hoisted_lets.append(
                    {
                        "word": "let",
                        "name": tmp,
                        "decl_span": (arg_node.start, arg_node.stop),
                        "name_span": (arg_node.start, arg_node.stop),
                        "type_text": None,
                        "type_span": None,
                        "type_struct": None,
                        "body": arg_node,
                    }
                )
                subst[pname] = parser.Node("var", arg_node.start, arg_node.stop, tmp)

        # Expand local `let` bindings inside multi-step `fn` bodies
        for local_let in fdecl.get("lets", ()):
            lname = local_let["name"]
            cloned_body = _clone_node(local_let["body"], subst)
            expanded_body = self.expand_expr(cloned_body, call_stack + [fname], hoisted_lets)
            fresh_local = self._fresh(lname)
            hoisted_lets.append(
                {
                    "word": "let",
                    "name": fresh_local,
                    "decl_span": local_let["decl_span"],
                    "name_span": local_let["name_span"],
                    "type_text": local_let["type_text"],
                    "type_span": local_let["type_span"],
                    "type_struct": local_let["type_struct"],
                    "body": expanded_body,
                }
            )
            subst[lname] = parser.Node("var", local_let["name_span"][0], local_let["name_span"][1], fresh_local)

        cloned_ret = _clone_node(fdecl["body"], subst)
        return self.expand_expr(cloned_ret, call_stack + [fname], hoisted_lets)


def expand_program(decls, base_dir=None, source_path=None):
    """Expand `import` and `fn` declarations into a flat list of core declarations."""
    has_ext = any(d["word"] in ("fn", "import") for d in decls)
    if not has_ext:
        return decls
    seen_stack = [os.path.abspath(source_path)] if source_path else []
    loaded_cache = {}
    fns, imported_lets = _collect_imports_and_fns(decls, base_dir, seen_stack, loaded_cache, is_imported=False)

    # Combine imported `let` constants (if not shadowed by main) + main declarations
    main_names = {d["name"] for d in decls if d["word"] not in ("import", "fn")}
    work_decls = [d for d in imported_lets if d["name"] not in main_names] + [
        d for d in decls if d["word"] not in ("import", "fn")
    ]

    expander = _Expander(fns)
    out = []
    for d in work_decls:
        if d["word"] == "input":
            out.append(d)
            continue
        hoisted = []
        new_body = expander.expand_expr(d["body"], [], hoisted)
        out.extend(hoisted)
        nd = dict(d)
        nd["body"] = new_body
        out.append(nd)
    return out
