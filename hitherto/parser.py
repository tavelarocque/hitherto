"""The parser of the Python compiler.

The parser of the OCaml compiler is a table-driven LR parser generated
by Menhir from lib/parser.mly, with operator precedence declared in the
grammar. This one is a hand-written recursive-descent parser that
handles operators by precedence climbing, on top of the tokenizer in
this package. The two share no code and no technique, so a mistake in
one is unlikely to be repeated in the other. scripts/diff_parser.py
compares them.

Output matches `htoc --parse` (mode "parse") and `htoc --ast` (mode "ast").
On the first error nothing is printed to stdout, the message goes to
stderr as "file:line:col: error: message", and the exit code is 1.

Grammar:
    program ::= decl* EOF
    decl    ::= "input" IDENT ":" type
              | "let" IDENT (":" type)? "=" expr
              | "feature" IDENT "=" expr
              | "label" IDENT "=" expr
    type    ::= "Num" | "Duration"
              | ("Stream" | "Panel" | "Universe") "[" grid "," "lag" signed "]"
    grid    ::= "event" | "bar" DURATION
    signed  ::= ("+" | "-")? DURATION
    expr    ::= expr ("+" | "-" | "*" | "/") expr     left-grouping, * / bind tighter
              | "-" expr                              binds tighter than any binary operator
              | (IDENT | "bar") "(" (expr ("," expr)*)? ")"
              | NUMBER | DURATION | IDENT | "(" expr ")"
"""

from . import lexer

UNITS = [("min", 60 * 10**9), ("s", 10**9), ("ms", 10**6), ("us", 10**3), ("ns", 1)]
BINARY = {"PLUS": ("+", 1), "MINUS": ("-", 1), "STAR": ("*", 2), "SLASH": ("/", 2)}


def duration_text(ns):
    """Canonical spelling: the largest unit that divides the value exactly."""
    if ns == 0:
        return "0s"
    sign = "-" if ns < 0 else ""
    size = abs(ns)
    for name, per in UNITS:
        if size % per == 0:
            return "%s%d%s" % (sign, size // per, name)
    raise AssertionError("unreachable: every integer is a whole number of ns")


class SyntaxProblem(Exception):
    def __init__(self, line, col, message):
        super().__init__(message)
        self.line = line
        self.col = col
        self.message = message


class Node:
    """An expression node. start and stop are (line, col) pairs."""

    def __init__(self, kind, start, stop, text="", children=(), name_span=None):
        self.kind = kind  # number, duration, var, neg, binop, call
        self.start = start
        self.stop = stop
        self.text = text  # literal text, variable name, operator or function name
        self.children = list(children)
        self.name_span = name_span  # for calls: the span of the function name
        self.value = None  # for durations: nanoseconds


class Parser:
    def __init__(self, src):
        self.tokens = lexer.scan(src)
        self.current = None  # the token being looked at, fetched lazily
        self.last_stop = None  # (line, col) just after the last consumed token

    # --- token handling ---

    def peek(self):
        if self.current is None:
            self.current = next(self.tokens)  # may raise lexer.LexError
        return self.current

    def kind(self):
        return self.peek()[2].split(" ")[0]

    def here(self):
        token = self.peek()
        return (token[0], token[1])

    def fail(self):
        line, col, _, raw = self.peek()
        if raw == "":
            raise SyntaxProblem(line, col, "syntax error: unexpected end of file")
        raise SyntaxProblem(line, col, "syntax error: unexpected `%s`" % raw)

    def take(self, kind):
        """Consume a token of the given kind and return it, or fail on it."""
        if self.kind() != kind:
            self.fail()
        token = self.current
        self.current = None
        line, col, _, raw = token
        self.last_stop = (line, col + len(raw))
        return token

    # --- declarations and types ---

    def program(self):
        decls = []
        while self.kind() in ("INPUT", "LET", "FEATURE", "LABEL") or (
            self.kind() == "IDENT" and self.peek()[3] in ("fn", "import")
        ):
            if self.kind() == "IDENT" and self.peek()[3] == "import":
                decls.append(self.import_decl())
            elif self.kind() == "IDENT" and self.peek()[3] == "fn":
                decls.append(self.fn_decl())
            else:
                decls.append(self.decl())
        self.take("EOF")
        return decls

    def import_decl(self):
        start = self.here()
        self.take("IDENT")  # 'import'
        first = self.take("IDENT")
        mod_start = (first[0], first[1])
        parts = [first[3]]
        while self.kind() == "SLASH":
            self.take("SLASH")
            seg = self.take("IDENT")
            parts.append(seg[3])
        mod_name = "/".join(parts)
        return {
            "word": "import",
            "name": mod_name,
            "module": mod_name,
            "decl_span": (start, self.last_stop),
            "name_span": (mod_start, self.last_stop),
            "type_text": None,
            "type_span": None,
            "type_struct": None,
            "body": None,
        }

    def fn_decl(self):
        start = self.here()
        self.take("IDENT")  # 'fn'
        name = self.take("IDENT")
        name_span = ((name[0], name[1]), self.last_stop)
        self.take("LPAREN")
        params = []
        if self.kind() != "RPAREN":
            p = self.take("IDENT")
            params.append(p[3])
            while self.kind() == "COMMA":
                self.take("COMMA")
                p = self.take("IDENT")
                params.append(p[3])
        self.take("RPAREN")
        self.take("EQUALS")
        local_lets = []
        while self.kind() == "LET":
            local_lets.append(self.decl())
        if local_lets:
            if self.kind() != "IDENT" or self.peek()[3] != "return":
                self.fail()
            self.take("IDENT")  # 'return'
        elif self.kind() == "IDENT" and self.peek()[3] == "return":
            self.take("IDENT")
        body = self.expr(1)
        return {
            "word": "fn",
            "name": name[3],
            "params": params,
            "lets": local_lets,
            "decl_span": (start, self.last_stop),
            "name_span": name_span,
            "type_text": None,
            "type_span": None,
            "type_struct": None,
            "body": body,
        }

    def decl(self):
        start = self.here()
        word = self.kind()
        self.take(word)
        name = self.take("IDENT")
        name_span = ((name[0], name[1]), self.last_stop)
        type_text, type_span, type_struct, body = None, None, None, None
        if word == "INPUT" or (word == "LET" and self.kind() == "COLON"):
            self.take("COLON")
            type_start = self.here()
            type_text = self.type()
            type_span = (type_start, self.last_stop)
            type_struct = self.type_struct
        if word != "INPUT":
            self.take("EQUALS")
            body = self.expr(1)
        return {
            "word": word.lower(),
            "name": name[3],
            "decl_span": (start, self.last_stop),
            "name_span": name_span,
            "type_text": type_text,
            "type_span": type_span,
            "type_struct": type_struct,
            "body": body,
        }

    def type(self):
        """Parse a type and return its canonical text. The same type is left in
        self.type_struct as ("num",), ("duration",) or (kind, bar_ns, lag_ns),
        where kind is "stream", "panel" or "universe" and bar_ns is None for
        the event grid."""
        kind = self.kind()
        if kind == "NUM":
            self.take("NUM")
            self.type_struct = ("num",)
            return "Num"
        if kind == "DURATION_KW":
            self.take("DURATION_KW")
            self.type_struct = ("duration",)
            return "Duration"
        if kind == "IDENT" and self.peek()[3] == "Bitemporal":
            self.take("IDENT")
            self.take("LBRACKET")
            bar_ns = self.grid()
            self.take("RBRACKET")
            self.type_struct = ("bitemporal", bar_ns, None)
            grid_text = "event" if bar_ns is None else "bar " + duration_text(bar_ns)
            return "Bitemporal[%s]" % grid_text
        word = {"PANEL": "Panel", "UNIVERSE": "Universe"}.get(kind, "Stream")
        self.take(word.upper())
        self.take("LBRACKET")
        bar_ns = self.grid()
        self.take("COMMA")
        self.take("LAG")
        lag = self.signed()
        self.take("RBRACKET")
        self.type_struct = (word.lower(), bar_ns, lag)
        grid_text = "event" if bar_ns is None else "bar " + duration_text(bar_ns)
        return "%s[%s, lag %s]" % (word, grid_text, duration_text(lag))

    def grid(self):
        """Return None for the event grid, or the bar length in nanoseconds."""
        if self.kind() == "EVENT":
            self.take("EVENT")
            return None
        self.take("BAR")
        return self.duration()

    def duration(self):
        token = self.take("DURATION")
        return int(token[2].split(" ")[1])

    def signed(self):
        kind = self.kind()
        if kind == "MINUS":
            self.take("MINUS")
            return -self.duration()
        if kind == "PLUS":
            self.take("PLUS")
        return self.duration()

    # --- expressions, by precedence climbing ---

    def expr(self, floor):
        """Parse an expression whose binary operators all bind at least as
        tightly as floor."""
        left = self.unary()
        while self.kind() in BINARY and BINARY[self.kind()][1] >= floor:
            symbol, strength = BINARY[self.kind()]
            self.take(self.kind())
            right = self.expr(strength + 1)  # +1 makes operators group to the left
            left = Node("binop", left.start, right.stop, symbol, [left, right])
        return left

    def unary(self):
        if self.kind() == "MINUS":
            start = self.here()
            self.take("MINUS")
            operand = self.unary()
            return Node("neg", start, operand.stop, children=[operand])
        return self.primary()

    def primary(self):
        kind = self.kind()
        start = self.here()
        if kind == "NUMBER":
            token = self.take("NUMBER")
            return Node("number", start, self.last_stop, token[3])
        if kind == "DURATION":
            value = self.duration()
            node = Node("duration", start, self.last_stop)
            node.value = value
            return node
        if kind == "LPAREN":
            self.take("LPAREN")
            inner = self.expr(1)
            self.take("RPAREN")
            inner.start, inner.stop = start, self.last_stop  # widen over the parentheses
            return inner
        if kind == "BAR":
            self.take("BAR")
            return self.call("bar", start, self.last_stop)
        token = self.take("IDENT")  # anything else is a syntax error on this token
        name_stop = self.last_stop
        if self.kind() == "LPAREN":
            return self.call(token[3], start, name_stop)
        return Node("var", start, name_stop, token[3])

    def call(self, name, start, name_stop):
        self.take("LPAREN")
        args = []
        if self.kind() != "RPAREN":
            args.append(self.expr(1))
            while self.kind() == "COMMA":
                self.take("COMMA")
                args.append(self.expr(1))
        self.take("RPAREN")
        return Node("call", start, self.last_stop, name, args, name_span=(start, name_stop))


# --- printing ---


def strength_of(node):
    if node.kind == "binop":
        return BINARY_STRENGTH[node.text]
    if node.kind == "neg":
        return 3
    return 4  # atoms and calls never need parentheses


BINARY_STRENGTH = {"+": 1, "-": 1, "*": 2, "/": 2}


def expr_text(node):
    """Canonical text with parentheses only where the tree needs them."""
    if node.kind in ("number", "var"):
        return node.text
    if node.kind == "duration":
        return duration_text(node.value)
    if node.kind == "call":
        return "%s(%s)" % (node.text, ", ".join(expr_text(a) for a in node.children))
    if node.kind == "neg":
        return "-" + wrapped(node.children[0], weaker_than=3)
    mine = BINARY_STRENGTH[node.text]
    left, right = node.children
    # The left side may be equally strong. The right side must be stronger.
    return "%s %s %s" % (
        wrapped(left, weaker_than=mine),
        node.text,
        wrapped(right, weaker_than=mine + 1),
    )


def wrapped(node, weaker_than):
    text = expr_text(node)
    return "(" + text + ")" if strength_of(node) < weaker_than else text


def span_text(span):
    (l1, c1), (l2, c2) = span
    return "%d:%d-%d:%d" % (l1, c1, l2, c2)


def expr_lines(node, indent):
    span = span_text((node.start, node.stop))
    if node.kind == "number":
        detail = "number " + node.text
    elif node.kind == "duration":
        detail = "duration " + duration_text(node.value)
    elif node.kind == "var":
        detail = "var " + node.text
    elif node.kind == "neg":
        detail = "neg"
    elif node.kind == "binop":
        detail = "binop " + node.text
    else:
        detail = "call %s %s" % (node.text, span_text(node.name_span))
    lines = ["%sexpr %s %s" % (" " * indent, span, detail)]
    for child in node.children:
        lines += expr_lines(child, indent + 2)
    return lines


def decl_text(d):
    if d["word"] == "import":
        return "import " + d["module"]
    if d["word"] == "fn":
        head = "fn %s(%s) = " % (d["name"], ", ".join(d["params"]))
        if d.get("lets"):
            inner = "; ".join(decl_text(ld) for ld in d["lets"])
            return head + inner + "; return " + expr_text(d["body"])
        return head + expr_text(d["body"])
    head = "%s %s" % (d["word"], d["name"])
    if d["type_text"] is not None:
        head += " : " + d["type_text"]
    if d["body"] is not None:
        head += " = " + expr_text(d["body"])
    return head


def run(path, mode):
    """Return (stdout_text, stderr_text, exit_code), like htoc --parse or --ast."""
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        decls = Parser(src).program()
    except (lexer.LexError, SyntaxProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1
    out = []
    for d in decls:
        out.append(decl_text(d))
        if mode == "ast":
            out.append("  decl " + span_text(d["decl_span"]))
            out.append("  name " + span_text(d["name_span"]))
            if d["type_span"] is not None:
                out.append("  type " + span_text(d["type_span"]))
            if d["body"] is not None:
                out += expr_lines(d["body"], 2)
    return "".join(line + "\n" for line in out), "", 0

