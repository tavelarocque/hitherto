"""Shared by the real-data scripts: which symbol-days have been exported,
how to load one as Hitherto inputs, and how to compile an example program."""

import json
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")
DATA = os.path.join(ROOT, "demo", "data")
DEFAULT = "AAPL_2019-12-30"

HOW_TO_EXPORT = (
    "there is no exported data in demo/data/. Make it with:\n"
    "    python3 scripts/export_itch.py\n"
    "which needs the tape ~/CODE/itch-data/tape/12302019.tape.gz"
)


def paths(name, data_dir=DATA):
    stem = os.path.join(data_dir, name)
    return stem + ".mid.parquet", stem + ".flow.parquet", stem + ".json"


def datasets(data_dir=DATA):
    """Every exported symbol-day in a folder, the default one first. Each is
    the description the exporter wrote, with its file stem added as `name`."""
    found = []
    if os.path.isdir(data_dir):
        for file in sorted(os.listdir(data_dir)):
            if not file.endswith(".json"):
                continue
            name = file[: -len(".json")]
            mid_path, flow_path, json_path = paths(name, data_dir)
            if os.path.exists(mid_path) and os.path.exists(flow_path):
                with open(json_path, encoding="utf-8") as f:
                    description = json.load(f)
                description["name"] = name
                found.append(description)
    found.sort(key=lambda d: (d["name"] != DEFAULT, d["name"]))
    return found


def read_stream(path):
    """One exported file as a stream: a Series of floats indexed by UTC timestamps."""
    import pandas as pd

    frame = pd.read_parquet(path)
    index = pd.DatetimeIndex(frame["ts"])
    if hasattr(index, "as_unit"):
        index = index.as_unit("ns")
    return pd.Series(frame["value"].to_numpy(dtype="float64"), index=index)


def load(name=DEFAULT, data_dir=DATA):
    """(mid, flow) for one exported symbol-day, or None when it is not there."""
    mid_path, flow_path, _ = paths(name, data_dir)
    if not (os.path.exists(mid_path) and os.path.exists(flow_path)):
        return None
    return read_stream(mid_path), read_stream(flow_path)


def compile_pipeline(file_name="pipeline.hto"):
    """The Python that htoc generates for one of the example programs."""
    if not os.path.exists(HTOC):
        raise SystemExit("htoc is not built. Run `dune build` first.")
    source = os.path.join(ROOT, "examples", file_name)
    compiled = subprocess.run([HTOC, source], capture_output=True, text=True)
    if compiled.returncode != 0:
        raise SystemExit("htoc rejected examples/%s:\n%s" % (file_name, compiled.stderr))
    return compiled.stdout


def compile_source(text):
    """Compile a program given as text. Returns (Python, None) when htoc
    accepts it and (None, the compiler's message) when it does not."""
    import tempfile

    if not os.path.exists(HTOC):
        raise SystemExit("htoc is not built. Run `dune build` first.")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "program.hto")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        compiled = subprocess.run([HTOC, "program.hto"], capture_output=True, text=True, cwd=tmp)
    if compiled.returncode != 0:
        return None, compiled.stderr
    return compiled.stdout, None


def load_run(code):
    """The `run` function defined by a piece of generated Python."""
    namespace = {}
    exec(compile(code, "pipeline.py", "exec"), namespace)
    return namespace["run"]


# --- many stocks ---

PANELS = os.path.join(DATA, "panels")

HOW_TO_EXPORT_PANEL = (
    "there is no exported panel in demo/data/panels/. Make it with:\n"
    "    python3 scripts/export_panel.py\n"
    "which needs the tape ~/CODE/itch-data/tape/01302020.tape.gz"
)


def panel_days(panels_dir=PANELS):
    """The days for which scripts/export_panel.py has written a panel, in order."""
    if not os.path.isdir(panels_dir):
        return []
    return sorted(
        day for day in os.listdir(panels_dir)
        if all(os.path.exists(os.path.join(panels_dir, day, file))
               for file in ("mid.parquet", "flow.parquet", "index.parquet", "panel.json"))
    )


def read_panel(path):
    """One exported panel file as a panel: a dict from symbol to a Series
    of floats indexed by UTC timestamps, in order of symbol."""
    import pandas as pd

    frame = pd.read_parquet(path)
    panel = {}
    for symbol, rows in frame.groupby("symbol", sort=True):
        index = pd.DatetimeIndex(rows["ts"])
        if hasattr(index, "as_unit"):
            index = index.as_unit("ns")
        panel[str(symbol)] = pd.Series(rows["value"].to_numpy(dtype="float64"), index=index)
    return panel


def load_panel(day, panels_dir=PANELS):
    """(mid, flow, index, description) for one exported day: two panels,
    one stream, and what the exporter wrote about them. A stock with a
    trade and no usable quote has rows in `flow` and none in `mid`, and
    is then missing from `mid` altogether, which a panel allows."""
    folder = os.path.join(panels_dir, day)
    with open(os.path.join(folder, "panel.json"), encoding="utf-8") as f:
        description = json.load(f)
    return (
        read_panel(os.path.join(folder, "mid.parquet")),
        read_panel(os.path.join(folder, "flow.parquet")),
        read_stream(os.path.join(folder, "index.parquet")),
        description,
    )
