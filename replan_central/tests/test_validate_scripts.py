"""Tests that the validate/ scripts never delete anything they did not make.

The scripts live in the repository's validate/ folder, not in the installed
package, so these tests are skipped outside a source checkout.
"""

import importlib.util
import logging
import shutil
from pathlib import Path
from types import ModuleType

import pytest

VALIDATE_DIR = Path(__file__).resolve().parents[2] / "validate"
COMM_FILE = Path(__file__).parent / "data" / "dsn_summary" / "comm_2026_357.rdb"

pytestmark = pytest.mark.skipif(
    not VALIDATE_DIR.is_dir(), reason="needs the validate/ folder of a checkout"
)


def load_script(name: str) -> ModuleType:
    """Import validate/<name>.py as a module."""
    spec = importlib.util.spec_from_file_location(name, VALIDATE_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_work_dir_with_unrelated_file(tmp_path: Path) -> tuple[Path, Path]:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    unrelated_path = work_dir / "keep_me.txt"
    unrelated_path.write_text("not the script's\n")
    return work_dir, unrelated_path


@pytest.mark.parametrize(
    "script_name", ["replay_dsn_summary", "dsn_hourly_watch_scenarios"]
)
def test_make_run_dir_is_new_and_inside_work_dir(
    tmp_path: Path, script_name: str
) -> None:
    work_dir, unrelated_path = make_work_dir_with_unrelated_file(tmp_path)
    script = load_script(script_name)

    first_run_dir = script.make_run_dir(work_dir)
    second_run_dir = script.make_run_dir(work_dir)

    assert first_run_dir.parent == work_dir
    assert second_run_dir.parent == work_dir
    assert first_run_dir != second_run_dir
    assert list(first_run_dir.iterdir()) == []
    assert unrelated_path.read_text() == "not the script's\n"


def test_replay_keeps_unrelated_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replay run writes only in its own new subfolder of --work-dir."""
    dsn_logger = logging.getLogger("replan_central.dsn_summary")
    # replay() adds a handler and stops propagation; restore both afterwards
    monkeypatch.setattr(dsn_logger, "propagate", dsn_logger.propagate)
    monkeypatch.setattr(dsn_logger, "handlers", list(dsn_logger.handlers))
    comm_dir = tmp_path / "comm"
    comm_dir.mkdir()
    shutil.copy(COMM_FILE, comm_dir / "2026:357:12:00:00.000.rdb")
    work_dir, unrelated_path = make_work_dir_with_unrelated_file(tmp_path)
    script = load_script("replay_dsn_summary")

    assert script.replay(comm_dir, work_dir) == 0

    assert unrelated_path.read_text() == "not the script's\n"
    (run_dir,) = [path for path in work_dir.iterdir() if path.is_dir()]
    assert (run_dir / "out" / "dsn_summary.yaml").exists()
