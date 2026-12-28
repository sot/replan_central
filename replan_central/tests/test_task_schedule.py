"""Check that task_schedule.cfg and the declared console scripts agree.

A typo or a removed module here only shows up in production as a task alert, so
catch it at test time instead. These tests only read files; they import nothing
from the modules they check.
"""

import ast
import re
import tomllib
from pathlib import Path

import pytest

PACKAGE_DIR = Path(__file__).parents[1]
REPO_DIR = PACKAGE_DIR.parent
TASK_SCHEDULE_PATH = PACKAGE_DIR / "task_schedule.cfg"
PYPROJECT_PATH = REPO_DIR / "pyproject.toml"

# "exec 10 : replan-central-get-iFOT-events --out ..." or "exec cmd ..."
EXEC_LINE_PATTERN = re.compile(r"^\s*exec\s+(?:\d+\s*:\s*)?(?P<command>\S+)")

# pyproject.toml is only present in a source checkout, not an installed package.
pytestmark = pytest.mark.skipif(
    not PYPROJECT_PATH.exists(), reason="needs a source checkout with pyproject.toml"
)


def get_console_scripts() -> dict[str, str]:
    """Return the [project.scripts] table of pyproject.toml."""
    if not PYPROJECT_PATH.exists():
        return {}
    pyproject = tomllib.loads(PYPROJECT_PATH.read_text())
    return pyproject["project"]["scripts"]


def get_task_schedule_commands() -> list[str]:
    """Return the command name of each exec line in task_schedule.cfg."""
    commands = []
    for line in TASK_SCHEDULE_PATH.read_text().splitlines():
        match = EXEC_LINE_PATTERN.match(line)
        if match:
            commands.append(match.group("command"))
    return commands


def test_task_schedule_has_exec_lines() -> None:
    commands = get_task_schedule_commands()
    assert "replan-central-get-iFOT-events" in commands
    assert "replan-central-make-timeline" in commands


@pytest.mark.parametrize(
    "command",
    [
        command
        for command in get_task_schedule_commands()
        if command.startswith("replan-central-")
    ],
)
def test_task_schedule_command_is_a_console_script(command: str) -> None:
    assert command in get_console_scripts()


@pytest.mark.parametrize("script_name", sorted(get_console_scripts()))
def test_console_script_target_exists(script_name: str) -> None:
    """Each console script points at a module file that defines the function."""
    target = get_console_scripts()[script_name]
    module_name, function_name = target.split(":")
    module_path = REPO_DIR / (module_name.replace(".", "/") + ".py")
    assert module_path.exists(), f"{script_name}: no module file {module_path}"

    module_tree = ast.parse(module_path.read_text())
    function_names = {
        node.name for node in module_tree.body if isinstance(node, ast.FunctionDef)
    }
    assert function_name in function_names, (
        f"{script_name}: {module_name} has no function {function_name}"
    )
