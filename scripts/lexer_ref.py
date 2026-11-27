#!/usr/bin/env python3
"""An independent reference tokenizer for Hitherto.

It is written by hand as a character scanner and shares no code with
lib/lexer.mll. Its only job is to disagree with the real lexer when one
of the two is wrong. scripts/diff_lexer.py compares them.

Output matches `htoc --tokens`: one "line:col-line:col<TAB>TOKEN" per
line, giving where the token starts and the position just after it. On the
first error nothing is printed to stdout, the message goes to stderr as
"file:line:col: error: message", and the exit code is 1.
"""

import sys

KEYWORDS = {
    "input": "INPUT",
    "let": "LET",
    "feature": "FEATURE",
    "label": "LABEL",
    "Stream": "STREAM",
    "Panel": "PANEL",
    "Universe": "UNIVERSE",
    "Num": "NUM",
    "Duration": "DURATION_KW",
    "event": "EVENT",
    "bar": "BAR",
    "lag": "LAG",
}

NS_PER_UNIT = {
    "ns": 1,
    "us": 10**3,
    "ms": 10**6,
    "s": 10**9,
    "min": 60 * 10**9,
}

PUNCTUATION = {
    ":": "COLON",
    "=": "EQUALS",
    ",": "COMMA",
    "(": "LPAREN",
    ")": "RPAREN",
    "[": "LBRACKET",
    "]": "RBRACKET",
    "+": "PLUS",
    "-": "MINUS",
    "*": "STAR",
    "/": "SLASH",
}

INT64_MAX = 2**63 - 1
DIGITS = "0123456789"
LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
NAME_START = LETTERS + "_"
NAME_REST = NAME_START + DIGITS


class LexError(Exception):
    def __init__(self, line, col, message):
        super().__init__(message)
        self.line = line
        self.col = col
        self.message = message


def escaped(ch):
    """Spell a character the way OCaml's Char.escaped does."""
    specials = {"'": "\\'", "\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r", "\b": "\\b"}
    if ch in specials:
        return specials[ch]
    if 32 <= ord(ch) <= 126:
        return ch
    return "\\%03d" % ord(ch)


def scan(src):
    """Yield (line, col, token_text, raw_source_text) one token at a time.

    src is a str of bytes (latin-1). A token never spans lines, so its stop
    column is col + len(raw). The generator is lazy on purpose: a LexError
    is raised only when the scan reaches the bad spot, which is how the real
    lexer behaves when the parser pulls tokens from it one by one."""
    i, n = 0, len(src)
    line, col = 1, 1
    while i < n:
        ch = src[i]
        if ch == "\n":
            i += 1
            line += 1
            col = 1
            continue
        if ch in " \t\r":
            i += 1
            col += 1
            continue
        if ch == "#":
            while i < n and src[i] != "\n":
                i += 1
                col += 1
            continue

        start_col = col
        if ch in DIGITS:
            j = i
            while j < n and src[j] in DIGITS:
                j += 1
            whole = src[i:j]
            fractional = False
            if j + 1 < n and src[j] == "." and src[j + 1] in DIGITS:
                fractional = True
                j += 1
                while j < n and src[j] in DIGITS:
                    j += 1
            number_text = src[i:j]
            k = j
            if k < n and src[k] in NAME_START:
                while k < n and src[k] in NAME_REST:
                    k += 1
            suffix = src[j:k]
            if suffix:
                if fractional:
                    raise LexError(
                        line,
                        start_col,
                        "a duration must be a whole number of its unit; write 1500ms, not 1.5s",
                    )
                if suffix not in NS_PER_UNIT:
                    raise LexError(
                        line,
                        start_col,
                        "unknown duration unit `%s`; expected ns, us, ms, s or min" % suffix,
                    )
                value = int(whole) * NS_PER_UNIT[suffix]
                if value > INT64_MAX:
                    raise LexError(line, start_col, "duration is too large")
                yield (line, start_col, "DURATION %d" % value, src[i:k])
            else:
                yield (line, start_col, "NUMBER " + number_text, src[i:k])
            col += k - i
            i = k
            continue

        if ch in NAME_START:
            j = i
            while j < n and src[j] in NAME_REST:
                j += 1
            word = src[i:j]
            yield (line, start_col, KEYWORDS.get(word, "IDENT " + word), word)
            col += j - i
            i = j
            continue

        if ch in PUNCTUATION:
            yield (line, start_col, PUNCTUATION[ch], ch)
            i += 1
            col += 1
            continue

        raise LexError(line, start_col, "unexpected character `%s`" % escaped(ch))

    yield (line, col, "EOF", "")


def tokenize(src):
    """Return every token as a list, or raise LexError at the first bad spot."""
    return list(scan(src))


def run(path):
    """Return (stdout_text, stderr_text, exit_code) for one file, like htoc --tokens."""
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        toks = tokenize(src)
    except LexError as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1
    lines = [
        "%d:%d-%d:%d\t%s\n" % (line, col, line, col + len(raw), text)
        for line, col, text, raw in toks
    ]
    return "".join(lines), "", 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.stderr.write("usage: lexer_ref.py <file.hto>\n")
        sys.exit(2)
    stdout_text, stderr_text, code = run(sys.argv[1])
    sys.stdout.write(stdout_text)
    sys.stderr.write(stderr_text)
    sys.exit(code)
