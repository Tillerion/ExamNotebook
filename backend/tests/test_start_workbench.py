"""Tests for scripts/start_workbench.py dependency checks."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "start_workbench.py"


def _load_start_workbench():
    spec = importlib.util.spec_from_file_location("start_workbench_under_test", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_real_requirements_txt_is_satisfied() -> None:
    sw = _load_start_workbench()
    assert sw.find_dependency_mismatches() == []
    assert sw.python_dependencies_ready() is True


def test_markers_and_comments_are_parsed_correctly(tmp_path: Path, monkeypatch) -> None:
    sw = _load_start_workbench()
    req_file = tmp_path / "requirements.txt"
    req_file.write_text(
        "\n".join(
            [
                "# comment line",
                f'packaging>=20.0; sys_platform == "{sys.platform}"  # inline comment',
                'nonexistent-linux-only-pkg==9.9.9; sys_platform == "nonexistent-os"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sw, "REQUIREMENTS", req_file)
    assert sw.find_dependency_mismatches() == []
    assert sw.python_dependencies_ready() is True


def test_missing_or_mismatched_packages_report_details(tmp_path: Path, monkeypatch) -> None:
    sw = _load_start_workbench()
    req_file = tmp_path / "requirements.txt"
    req_file.write_text(
        "\n".join(
            [
                "packaging==0.0.1",
                "definitely-missing-examnotebook-pkg==1.0.0",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sw, "REQUIREMENTS", req_file)
    mismatches = sw.find_dependency_mismatches()
    assert len(mismatches) == 2
    assert any("packaging" in item and "==0.0.1" in item for item in mismatches)
    assert any("definitely-missing-examnotebook-pkg" in item for item in mismatches)
    assert sw.python_dependencies_ready() is False
