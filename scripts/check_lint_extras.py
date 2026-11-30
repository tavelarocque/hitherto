#!/usr/bin/env python3
"""Verify linter upgrades: self.* class tracking, [tool.hitherto] pyproject.toml
config loading, and standalone --format html audit reports."""

import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import hitherto  # noqa: E402


def check_class_attr_tracking():
    src = """
class Strategy:
    def prepare(self, df):
        self.lo = df["close"].min()
        self.df["future_ret"] = df["close"].shift(-1)

    def generate_signals(self, df):
        df["sig_from_attr"] = df["close"] - self.lo
        df["sig_from_df"] = self.df["future_ret"] * 2
        return df
"""
    findings = hitherto.lint(src, path="strat.py")
    targets = [f.target for f in findings]
    assert "self.df['future_ret']" in targets, targets
    assert "df['sig_from_attr']" in targets, targets
    assert "df['sig_from_df']" in targets, targets


def check_pyproject_config_and_html():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "legacy"))
        with open(os.path.join(tmp, "pyproject.toml"), "w", encoding="utf-8") as f:
            f.write(
                '[tool.hitherto]\n'
                'ignore-labels = true\n'
                'exclude = ["legacy/*"]\n'
                'format = "html"\n'
            )
        # Label leak (should be ignored by config) + real feature leak
        with open(os.path.join(tmp, "alpha.py"), "w", encoding="utf-8") as f:
            f.write(
                'def make(df):\n'
                '    df["fwd_ret"] = df["close"].shift(-1)\n'
                '    df["bad_feat"] = df["close"].rolling(5, center=True).mean()\n'
                '    return df\n'
            )
        # Excluded legacy leak (should be skipped by config)
        with open(os.path.join(tmp, "legacy", "old.py"), "w", encoding="utf-8") as f:
            f.write('def old(df):\n    df["x"] = df["close"].bfill()\n')

        cfg = hitherto.load_config(tmp)
        assert cfg["ignore_labels"] is True and cfg["format"] == "html" and cfg["exclude"] == ["legacy/*"], cfg

        p = subprocess.run(
            [sys.executable, "-m", "hitherto", "--lint", tmp],
            capture_output=True,
            text=True,
            env=dict(os.environ, PYTHONPATH=ROOT),
        )
        assert p.returncode == 1, (p.returncode, p.stdout, p.stderr)
        assert "<!doctype html>" in p.stdout
        assert "bad_feat" in p.stdout
        assert "fwd_ret" not in p.stdout
        assert "old.py" not in p.stdout


def main():
    check_class_attr_tracking()
    check_pyproject_config_and_html()
    print(
        "hitherto --lint extras verified: self.* & self.df class-attribute tracking, "
        "[tool.hitherto] pyproject.toml config (ignore-labels, exclude, format), and --format html audit report"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
