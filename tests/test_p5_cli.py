"""Unit tests for Rich Typer CLI commands (Phase P5)."""

from pathlib import Path

from typer.testing import CliRunner

from datasetu.cli import app

runner = CliRunner()


MESSY = "tests/fixtures/made_up/scheme_spend_messy.csv"


def test_version():
    assert "2.0.0" in runner.invoke(app, ["version"]).output


def test_inspect_lists_changes_and_open_rows():
    result = runner.invoke(app, ["inspect", MESSY])
    assert result.exit_code == 0
    assert "310 rows" in result.output
    assert "Windows-1252" in result.output
    assert "to review" in result.output


def test_clean_writes_a_file(tmp_path: Path):
    out = tmp_path / "out.csv"
    result = runner.invoke(app, ["clean", MESSY, "--out", str(out)])
    assert result.exit_code == 0
    assert "lgd_district_code" in out.read_text(encoding="utf-8").splitlines()[0]


def test_bench():
    result = runner.invoke(app, ["bench", MESSY, "-n", "5"])
    assert result.exit_code == 0
    assert "Clean and match" in result.output


def test_sdk(tmp_path: Path):
    out = tmp_path / "client.py"
    assert runner.invoke(app, ["sdk", MESSY, "--out", str(out)]).exit_code == 0
    compile(out.read_text(encoding="utf-8"), str(out), "exec")


def test_missing_file_is_explained():
    result = runner.invoke(app, ["inspect", "no_such_file.csv"])
    assert result.exit_code == 1
    assert "File not found" in result.output
