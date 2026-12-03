#!/usr/bin/env python3
"""Tests for the Jane Street Incremental OCaml backend (`--backend ocaml`)."""

import glob
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hitherto

STREAM_EXAMPLES = [
    "examples/pipeline_fill.hto",
    "examples/pipeline_carry.hto",
    "examples/pipeline_math.hto",
    "examples/pipeline_ewm.hto",
    "examples/pipeline_scale.hto",
]


def main():
    # 1. Compile causal stream examples to OCaml Incremental modules
    for rel in STREAM_EXAMPLES:
        path = os.path.join(ROOT, rel)
        if not os.path.exists(path):
            continue
        prog = hitherto.compile_file(path, backend="ocaml")
        code = prog.python
        assert "module Incr = Hto_rt_incr.Incr" in code, f"missing Incr module in {rel}"
        assert "let create" in code, f"missing create in {rel}"
        assert "let flush t =" in code, f"missing flush in {rel}"
        assert "Incr.stabilize ()" in code, f"missing stabilize in {rel}"
        for feat in prog.features:
            assert f"let {feat} t :" in code, f"missing feature observer {feat} in {rel}"
        print(f"  OK compile_file(backend='ocaml'): {rel} ({len(code.splitlines())} lines)")

    # 2. Panels, universes and across
    path = os.path.join(ROOT, "examples", "many_stocks.hto")
    prog = hitherto.compile_file(path, backend="ocaml")
    code = prog.python
    for needle in (
        "mid_var : Hto_rt_incr.panel Incr.Var.t",
        "index_var : Hto_rt_incr.event list Incr.Var.t",
        "let push_mid t ~sym ~ts value =",
        "let push_index t ~ts value =",
        "Hto_rt_incr.panel_each ~flush",
        "Hto_rt_incr.panel_pair ~flush",
        "Hto_rt_incr.panel_stream_pair ~flush ~reads:true ~stream_left:false",
        "Hto_rt_incr.panel_stream_pair ~flush ~reads:false ~stream_left:false",
        "Hto_rt_incr.bar_step ~end_ns:(fun () -> !max_ts)",
        "Hto_rt_incr.present",
        "Hto_rt_incr.top ~flush",
        'Hto_rt_incr.across_stream ~flush',
        'Hto_rt_incr.across_panel ~flush',
    ):
        assert needle in code, f"missing `{needle}` in many_stocks"
    for feat in prog.features:
        assert f"let {feat} t : Hto_rt_incr.panel =" in code, f"missing panel observer {feat}"
    print(f"  OK compile_file(backend='ocaml'): examples/many_stocks.hto ({len(code.splitlines())} lines)")
    print("     (native build and pandas parity: scripts/check_ocaml_panels.py, needs core + incremental)")

    # 3. Verify all planted look-ahead leak programs are refused before codegen
    leak_files = sorted(glob.glob(os.path.join(ROOT, "examples", "leak_*.hto")))
    assert len(leak_files) >= 6, f"expected >= 6 leak examples, got {len(leak_files)}"
    for lf in leak_files:
        try:
            hitherto.compile_file(lf, backend="ocaml")
            raise AssertionError(f"leak program was not refused: {lf}")
        except hitherto.CompileError:
            pass
    print(f"  OK refused all {len(leak_files)} look-ahead leak programs")

    # 4. Verify CLI `--backend ocaml`
    ex = os.path.join(ROOT, "examples", "pipeline_fill.hto")
    res = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "ocaml", ex],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Hto_rt_incr.bar ~flush" in res.stdout
    assert "Hto_rt_incr.asof" in res.stdout
    assert "Hto_rt_incr.rolling" in res.stdout
    assert res.stderr == ""
    print("  OK CLI `python -m hitherto --backend ocaml examples/pipeline_fill.hto`")

    # 5. Verify runtime file exists
    rt_path = os.path.join(ROOT, "runtime", "hto_rt_incr.ml")
    assert os.path.exists(rt_path), "missing runtime/hto_rt_incr.ml"
    print(f"  OK runtime/hto_rt_incr.ml present ({os.path.getsize(rt_path)} bytes)")
    print("ALL OCAML INCREMENTAL BACKEND CHECKS PASSED")


if __name__ == "__main__":
    main()
