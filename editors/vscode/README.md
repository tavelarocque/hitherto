# Hitherto for VS Code and Cursor

Live look-ahead bias diagnostics for Python (`pandas`, `Polars`, `scikit-learn`) and Hitherto (`.hto`) files, powered by `hitherto --lsp`.

## Prerequisites

Install Hitherto (`>= 0.3.0`):

```bash
pip install hitherto
```

Verify `hitherto --version` works on your `PATH` (or point `hitherto.command` in VS Code settings to your venv's `python` and set `hitherto.args` to `["-m", "hitherto", "--lsp"]`).

## Local install

```bash
cd editors/vscode
npm install
npx @vscode/vsce package
code --install-extension hitherto-0.3.0.vsix
```

For Cursor, replace `code` with `cursor`.

## Settings

- `hitherto.enable` (boolean, default `true`): toggle live diagnostics.
- `hitherto.command` (string, default `"hitherto"`): executable to launch the LSP server.
- `hitherto.args` (string[], default `["--lsp"]`): CLI arguments passed to `hitherto.command`.
- `hitherto.ignoreLabels` (boolean, default `false`): pass `--ignore-labels` to skip label-named targets while still flagging downstream feature reuse.
