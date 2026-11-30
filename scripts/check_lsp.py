#!/usr/bin/env python3
"""End-to-end stdio JSON-RPC test suite for `hitherto --lsp`.

Spawns `python3 -m hitherto --lsp` over real stdin/stdout pipes and verifies:
  1. `initialize` capabilities and `serverInfo`.
  2. `textDocument/didOpen` on leaky Python code (finta STOCHRSI) -> HTO002
     diagnostic with `relatedInformation` causes and hints.
  3. `textDocument/codeAction` quick-fix offering `# hitherto: ignore`.
  4. `textDocument/didChange` applying `# hitherto: ignore` -> clears to [].
  5. `textDocument/didOpen` on Python syntax error -> HTO000 without crash.
  6. `textDocument/didOpen` on leaky `.hto` program -> HTO-COMPILE diagnostic,
     then `didChange` to trailing -> clears to [].
  7. `textDocument/didClose` -> publishes empty diagnostics.
  8. `shutdown` + `exit` -> clean exit code 0.
  9. `hitherto --lsp --ignore-labels` skips label targets while still flagging
     downstream feature reuse.
"""

import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from hitherto import lsp  # noqa: E402


def _start_lsp(*extra_args):
    return subprocess.Popen(
        [sys.executable, "-m", "hitherto", "--lsp", *extra_args],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _rpc(proc, msg):
    lsp.write_message(proc.stdin, msg)
    return lsp.read_message(proc.stdout)


def test_full_session():
    proc = _start_lsp()
    try:
        # 1. initialize
        init_resp = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        caps = init_resp["result"]["capabilities"]
        assert caps["codeActionProvider"] is True, caps
        assert init_resp["result"]["serverInfo"]["name"] == "hitherto", init_resp
        lsp.write_message(proc.stdin, {"jsonrpc": "2.0", "method": "initialized", "params": {}})

        # 2. didOpen leaky Python (finta STOCHRSI)
        py_uri = lsp.path_to_uri(os.path.join(tempfile.gettempdir(), "strat.py"))
        leaky_py = (
            "import pandas as pd\n"
            "def stochrsi(rsi):\n"
            "    return ((rsi - rsi.min()) / (rsi.max() - rsi.min())).rolling(14).mean()\n"
        )
        diag_msg = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": py_uri, "languageId": "python", "version": 1, "text": leaky_py}},
        })
        assert diag_msg["method"] == "textDocument/publishDiagnostics", diag_msg
        diags = diag_msg["params"]["diagnostics"]
        assert len(diags) == 1, diags
        d = diags[0]
        assert d["code"] == "HTO002" and d["source"] == "hitherto", d
        assert d["range"]["start"]["line"] == 2, d
        assert len(d.get("relatedInformation", [])) == 3, d

        # 3. codeAction quickfix
        ca_resp = _rpc(proc, {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "textDocument/codeAction",
            "params": {
                "textDocument": {"uri": py_uri},
                "range": d["range"],
                "context": {"diagnostics": diags},
            },
        })
        actions = ca_resp["result"]
        assert len(actions) == 1 and "# hitherto: ignore" in actions[0]["title"], actions
        edit = actions[0]["edit"]["changes"][py_uri][0]
        assert edit["newText"] == "  # hitherto: ignore", edit

        # 4. didChange with inline ignore -> clears to []
        fixed_py = leaky_py.rstrip("\n") + "  # hitherto: ignore\n"
        clear_msg = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": py_uri, "version": 2},
                "contentChanges": [{"text": fixed_py}],
            },
        })
        assert clear_msg["params"]["diagnostics"] == [], clear_msg

        # 5. Syntax error -> HTO000 without crash
        bad_uri = lsp.path_to_uri(os.path.join(tempfile.gettempdir(), "broken.py"))
        syn_msg = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": bad_uri, "languageId": "python", "version": 1, "text": "def broken(:\n"}},
        })
        assert len(syn_msg["params"]["diagnostics"]) == 1, syn_msg
        assert syn_msg["params"]["diagnostics"][0]["code"] == "HTO000", syn_msg

        # 6. .hto file diagnostics (leaky -> HTO-COMPILE, fixed -> [])
        hto_uri = lsp.path_to_uri(os.path.join(tempfile.gettempdir(), "pipe.hto"))
        leaky_hto = (
            "input mid : Stream[event, lag 0ms]\n"
            "let m = bar(mid, 1s, last)\n"
            "feature smooth = rolling(m, 10s, centred, mean)\n"
        )
        hto_msg = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": hto_uri, "languageId": "hitherto", "version": 1, "text": leaky_hto}},
        })
        hto_diags = hto_msg["params"]["diagnostics"]
        assert len(hto_diags) == 1 and hto_diags[0]["code"] == "HTO-COMPILE", hto_diags
        assert "centred" in hto_diags[0]["message"], hto_diags

        clean_hto = leaky_hto.replace("centred", "trailing")
        hto_clear = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didChange",
            "params": {
                "textDocument": {"uri": hto_uri, "version": 2},
                "contentChanges": [{"text": clean_hto}],
            },
        })
        assert hto_clear["params"]["diagnostics"] == [], hto_clear

        # 7. didClose
        close_msg = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didClose",
            "params": {"textDocument": {"uri": py_uri}},
        })
        assert close_msg["params"]["diagnostics"] == [], close_msg

        # 8. shutdown + exit
        shut_resp = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None})
        assert shut_resp["result"] is None, shut_resp
        lsp.write_message(proc.stdin, {"jsonrpc": "2.0", "method": "exit", "params": None})
        proc.stdin.close()
        rc = proc.wait(timeout=5)
        assert rc == 0, "expected exit code 0, got %d (stderr=%r)" % (rc, proc.stderr.read())
    finally:
        if proc.poll() is None:
            proc.kill()


def test_ignore_labels_flag():
    proc = _start_lsp("--ignore-labels")
    try:
        _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        uri = lsp.path_to_uri(os.path.join(tempfile.gettempdir(), "labels.py"))
        src = (
            "def f(df):\n"
            '    df["fwd_ret"] = df["close"].shift(-1)\n'
            '    df["signal"] = df["fwd_ret"] * 2\n'
        )
        diag_msg = _rpc(proc, {
            "jsonrpc": "2.0",
            "method": "textDocument/didOpen",
            "params": {"textDocument": {"uri": uri, "languageId": "python", "version": 1, "text": src}},
        })
        diags = diag_msg["params"]["diagnostics"]
        assert len(diags) == 1 and "df['signal']" in diags[0]["message"], diags
        _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None})
        lsp.write_message(proc.stdin, {"jsonrpc": "2.0", "method": "exit", "params": None})
        proc.stdin.close()
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


def main():
    test_full_session()
    test_ignore_labels_flag()
    print("hitherto --lsp verified: initialize, Python/HTO diagnostics, relatedInformation, quick-fix codeAction, syntax error handling, --ignore-labels, clean shutdown")
    return 0


if __name__ == "__main__":
    sys.exit(main())
