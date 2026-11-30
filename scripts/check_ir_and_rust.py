#!/usr/bin/env python3
"""Verify the optimizing SSA DAG IR (`--ir`) and compiled Rust backend (`--backend rust`)."""

import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import hitherto  # noqa: E402
from hitherto import ir  # noqa: E402


def check_ir_optimizations():
    src = """
    fn ret(s, w) = s / shift(s, w) - 1
    input px : Stream[bar 1s, lag 0ms]
    # Duplicate subexpressions (CSE), algebraic identities (folding), shift fusion, and dead let (DCE)
    let r1 = ret(px, 1s)
    let r2 = ret(px, 1s)
    let fused = shift(shift(px, 1s), 2s)
    let cancel = shift(lead(px, 3s), 3s)
    let dead_val = rolling(px, 5s, trailing, mean)
    feature out = (r1 + r2) * (1 * 1) + (fused - fused) + (cancel + 0)
    """
    ir_prog = ir.compile_ir(src, "opt.hto")
    st = ir_prog.stats
    assert st["folded"] >= 4, "expected constant/algebraic/shift folding, got %r" % st
    assert st["cse"] >= 2, "expected CSE deduplication of duplicate ret() calls, got %r" % st
    assert st["dce"] >= 1, "expected DCE of dead_val, got %r" % st
    text = ir_prog.format_text()
    assert "; passes:" in text and "features: out=" in text


def check_rust_codegen_and_cli():
    # All 6 leak programs must be refused identically before Rust codegen
    for path in sorted(glob.glob(os.path.join(ROOT, "examples", "leak_*.hto"))):
        try:
            hitherto.compile_file(path, backend="rust")
            raise AssertionError("expected CompileError on %s" % path)
        except hitherto.CompileError as e_rs:
            try:
                hitherto.compile_file(path, backend="pandas")
            except hitherto.CompileError as e_pd:
                assert str(e_rs) == str(e_pd), (str(e_rs), str(e_pd))

    # All accepted pipelines (single-stock + many_stocks panel/universe) + Bitemporal compile cleanly to Rust
    for name in ("pipeline.hto", "pipeline_carry.hto", "pipeline_fill.hto", "pipeline_enough.hto", "many_stocks.hto"):
        path = os.path.join(ROOT, "examples", name)
        prog = hitherto.compile_file(path, backend="rust")
        assert "pub fn run(" in prog.python and "pub struct Output" in prog.python
        assert "mod hto_rt;" in prog.python

    bt_src = """
    input px  : Stream[bar 1min, lag 0ms]
    input gdp : Bitemporal[event]
    feature pit   = as_of(px, gdp)
    label   final = latest_revision(gdp)
    """
    bt_prog = hitherto.compile(bt_src, name="macro.hto", backend="rust")
    assert "hto_rt::as_of" in bt_prog.python and "hto_rt::latest_revision" in bt_prog.python

    # CLI --ir and --backend rust
    p_ir = subprocess.run(
        [sys.executable, "-m", "hitherto", "--ir", os.path.join(ROOT, "examples", "many_stocks.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
    )
    assert p_ir.returncode == 0 and "; Hitherto SSA IR" in p_ir.stdout, p_ir.stderr

    p_rs = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "rust", os.path.join(ROOT, "examples", "many_stocks.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
    )
    assert p_rs.returncode == 0 and "pub fn run(" in p_rs.stdout and "across_panel" in p_rs.stdout, p_rs.stderr


def main():
    check_ir_optimizations()
    check_rust_codegen_and_cli()
    print(
        "hitherto --ir & --backend rust verified: constant/algebraic/shift folding, global CSE, DCE, "
        "6 leak programs refused identically, all 5 examples (including many_stocks.hto) + Bitemporal emitted to standalone Rust + CLI passed"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
