"""Zero-dependency Language Server Protocol (LSP 3.17) server for Hitherto.

Runs over stdio (`hitherto --lsp` or `hitherto --lsp --ignore-labels`) and
publishes live diagnostics on open, change, and save for both:
  * Python files (`.py`): pandas, Polars, and scikit-learn look-ahead checks
    via `hitherto.linter`, with cross-file `relatedInformation` links and a
    quick-fix code action to append `# hitherto: ignore`.
  * Hitherto files (`.hto`): full type-checker diagnostics via `hitherto.check`.
"""

import json
import os
import sys
import urllib.parse
import urllib.request

from . import api, linter
from .version import VERSION


def uri_to_path(uri):
    """Convert a `file://` URI to a local filesystem path."""
    if not uri or not uri.startswith("file://"):
        return uri or "<untitled>"
    parsed = urllib.parse.urlparse(uri)
    return urllib.request.url2pathname(parsed.path)


def path_to_uri(path):
    """Convert a local filesystem path to a `file://` URI."""
    abspath = os.path.abspath(path)
    return urllib.parse.urljoin("file:", urllib.request.pathname2url(abspath))


def _line_end_char(text, line_1based):
    lines = text.splitlines()
    if 1 <= line_1based <= len(lines):
        return len(lines[line_1based - 1])
    return 0


def _finding_to_diagnostic(finding, text, doc_uri):
    line0 = max(0, finding.line - 1)
    col0 = max(0, finding.col - 1)
    end_char = max(col0 + 1, _line_end_char(text, finding.line))
    code = "HTO002" if finding.lag == linter.FUTURE else "HTO001"
    msg_lines = [
        "%s reads the future (lag %s)" % (finding.target, linter.lag_text(finding.lag))
    ]
    related = []
    for c in finding.causes:
        if c.file and c.file != finding.path:
            msg_lines.append("cause: %s at %s:%d:%d" % (c.what, os.path.basename(c.file), c.line, c.col))
            rel_uri = path_to_uri(c.file)
        else:
            msg_lines.append("cause: %s at %d:%d" % (c.what, c.line, c.col))
            rel_uri = doc_uri
        msg_lines.append("hint: %s" % c.hint)
        c_line0 = max(0, c.line - 1)
        c_col0 = max(0, c.col - 1)
        related.append({
            "location": {
                "uri": rel_uri,
                "range": {
                    "start": {"line": c_line0, "character": c_col0},
                    "end": {"line": c_line0, "character": c_col0 + max(1, len(c.what))},
                },
            },
            "message": "%s (%s)" % (c.what, c.hint),
        })
    diag = {
        "range": {
            "start": {"line": line0, "character": col0},
            "end": {"line": line0, "character": end_char},
        },
        "severity": 1,
        "code": code,
        "source": "hitherto",
        "message": "\n".join(msg_lines),
    }
    if related:
        diag["relatedInformation"] = related
    return diag


def diagnose_document(uri, text, language_id=None, ignore_labels=False):
    """Compute LSP diagnostics for an in-memory document."""
    path = uri_to_path(uri)
    is_hto = (language_id == "hitherto") or path.endswith(".hto")
    if is_hto:
        try:
            api.check(text, name=path)
        except api.CompileError as err:
            line0 = max(0, err.line - 1)
            col0 = max(0, err.col - 1)
            end_char = max(col0 + 1, _line_end_char(text, err.line))
            return [{
                "range": {
                    "start": {"line": line0, "character": col0},
                    "end": {"line": line0, "character": end_char},
                },
                "severity": 1,
                "code": "HTO-COMPILE",
                "source": "hitherto",
                "message": err.message,
            }]
        return []
    try:
        findings = linter.lint(text, path=path, ignore_labels=ignore_labels)
    except SyntaxError as err:
        line1 = err.lineno or 1
        col1 = err.offset or 1
        line0 = max(0, line1 - 1)
        col0 = max(0, col1 - 1)
        end_char = max(col0 + 1, _line_end_char(text, line1))
        return [{
            "range": {
                "start": {"line": line0, "character": col0},
                "end": {"line": line0, "character": end_char},
            },
            "severity": 1,
            "code": "HTO000",
            "source": "hitherto",
            "message": "Python syntax error: %s" % err.msg,
        }]
    return [_finding_to_diagnostic(f, text, uri) for f in findings]


def read_message(stream):
    """Read one LSP JSON-RPC message framed with `Content-Length`."""
    content_length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        decoded = line.decode("ascii", errors="replace").strip()
        if decoded.lower().startswith("content-length:"):
            content_length = int(decoded.split(":", 1)[1].strip())
    if content_length is None:
        return None
    body = stream.read(content_length)
    if not body:
        return None
    return json.loads(body.decode("utf-8"))


def write_message(stream, payload):
    """Write one LSP JSON-RPC message framed with `Content-Length`."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    header = ("Content-Length: %d\r\n\r\n" % len(raw)).encode("ascii")
    stream.write(header + raw)
    stream.flush()


class LanguageServer:
    def __init__(self, in_stream, out_stream, ignore_labels=False):
        self.in_stream = in_stream
        self.out_stream = out_stream
        self.ignore_labels = ignore_labels
        self.documents = {}  # uri -> (text, language_id)
        self.shutdown_requested = False

    def _send(self, payload):
        write_message(self.out_stream, payload)

    def _publish(self, uri, diagnostics):
        self._send({
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": uri, "diagnostics": diagnostics},
        })

    def _diagnose_and_publish(self, uri):
        entry = self.documents.get(uri)
        if entry is None:
            self._publish(uri, [])
            return
        text, lang_id = entry
        diags = diagnose_document(uri, text, language_id=lang_id, ignore_labels=self.ignore_labels)
        self._publish(uri, diags)

    def _code_actions(self, params):
        uri = params.get("textDocument", {}).get("uri", "")
        entry = self.documents.get(uri)
        if entry is None:
            return []
        text, _ = entry
        lines = text.splitlines()
        actions = []
        seen_lines = set()
        for diag in params.get("context", {}).get("diagnostics", []):
            if diag.get("source") != "hitherto":
                continue
            if diag.get("code") not in ("HTO001", "HTO002"):
                continue
            line0 = diag.get("range", {}).get("start", {}).get("line", 0)
            if line0 in seen_lines or not (0 <= line0 < len(lines)):
                continue
            seen_lines.add(line0)
            end_col = len(lines[line0])
            actions.append({
                "title": "Suppress with # hitherto: ignore",
                "kind": "quickfix",
                "diagnostics": [diag],
                "edit": {
                    "changes": {
                        uri: [
                            {
                                "range": {
                                    "start": {"line": line0, "character": end_col},
                                    "end": {"line": line0, "character": end_col},
                                },
                                "newText": "  # hitherto: ignore",
                            }
                        ]
                    }
                },
            })
        return actions

    def handle(self, msg):
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            self._send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "capabilities": {
                        "textDocumentSync": {
                            "openClose": True,
                            "change": 1,
                            "save": {"includeText": True},
                        },
                        "codeActionProvider": True,
                    },
                    "serverInfo": {"name": "hitherto", "version": VERSION},
                },
            })
            return True
        if method == "initialized":
            return True
        if method == "shutdown":
            self.shutdown_requested = True
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": None})
            return True
        if method == "exit":
            return False
        if method == "textDocument/didOpen":
            td = params.get("textDocument", {})
            uri = td.get("uri", "")
            self.documents[uri] = (td.get("text", ""), td.get("languageId"))
            self._diagnose_and_publish(uri)
            return True
        if method == "textDocument/didChange":
            uri = params.get("textDocument", {}).get("uri", "")
            changes = params.get("contentChanges") or []
            if changes and "text" in changes[-1]:
                _, lang_id = self.documents.get(uri, ("", None))
                self.documents[uri] = (changes[-1]["text"], lang_id)
                self._diagnose_and_publish(uri)
            return True
        if method == "textDocument/didSave":
            uri = params.get("textDocument", {}).get("uri", "")
            if "text" in params and params["text"] is not None:
                _, lang_id = self.documents.get(uri, ("", None))
                self.documents[uri] = (params["text"], lang_id)
            self._diagnose_and_publish(uri)
            return True
        if method == "textDocument/didClose":
            uri = params.get("textDocument", {}).get("uri", "")
            self.documents.pop(uri, None)
            self._publish(uri, [])
            return True
        if method == "textDocument/codeAction":
            self._send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": self._code_actions(params),
            })
            return True
        if msg_id is not None:
            self._send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": "Method not found: %s" % method},
            })
        return True

    def serve_forever(self):
        while True:
            msg = read_message(self.in_stream)
            if msg is None:
                break
            if not self.handle(msg):
                break
        return 0 if self.shutdown_requested else 1


def serve(ignore_labels=False):
    """Run the LSP server on standard input/output."""
    server = LanguageServer(sys.stdin.buffer, sys.stdout.buffer, ignore_labels=ignore_labels)
    return server.serve_forever()
