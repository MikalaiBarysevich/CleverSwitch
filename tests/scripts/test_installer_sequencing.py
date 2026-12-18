"""Regression tests for installer step ordering and optional gesture setup flows.

Each Unix installer is run against a throwaway home and archive/project copy with stubbed helper commands. The
stubbed startup script captures whether a config exists at the moment startup is launched, so the test verifies the
real script order rather than just scanning source text.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from cleverswitch.config.config import _parse_edge_switch, _parse_swipe_switch
from cleverswitch.model.config.edge import Edge
from cleverswitch.model.config.swipe_direction import SwipeDirection

REPO_ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")
UNIX_INSTALLERS = ("linux-binary", "linux-source", "macos-binary", "macos-source")
CONFIG = Path(".config/cleverswitch/config.yaml")

UNIX_ONLY = pytest.mark.skipif(
    BASH is None or sys.platform == "win32",
    reason="these installers are bash scripts and do not run on Windows here",
)

# Records the config at launch time so tests can tell whether setup_startup ran before or after the wizard.
STARTUP_STUB = """\
if [ -f "$HOME/.config/cleverswitch/config.yaml" ]; then
    cp "$HOME/.config/cleverswitch/config.yaml" "$HOME/config-at-startup.yaml"
    printf 'config-present\\n' > "$HOME/startup-state"
else
    printf 'config-absent\\n' > "$HOME/startup-state"
fi
"""

WIZARD_FAILING_STUB = """\
es_configure_linux() { return 1; }
es_configure_macos() { return 1; }
es_configure_swipe() { return 1; }
"""

NOOP_STUB = "#!/bin/bash\nexit 0\n"
PYTHON_STUB = '#!/bin/bash\nif [ "$1" = "--version" ]; then echo "Python 3.14.0"; fi\nexit 0\n'

# Accepted edge and swipe answers: ctrl modifier, left edge -> host 1, left swipe -> host 2.
GESTURE_ANSWERS = ["y", "1", "1", "", "", "", "y", "1", "", "2", "", "", ""]

UDEV_RULES_SOURCE = "installer-test-rule\n"


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _failing_stub(command: str) -> str:
    return f"#!/bin/bash\nprintf '{command} must not be invoked by installer tests: %s\\n' \"$*\" >&2\nexit 99\n"


def _stage_tool_stubs(bin_dir: Path) -> None:
    # Any unexpected yes answer must fail the test instead of modifying /etc or reloading udev rules.
    _write_executable(bin_dir / "sudo", _failing_stub("sudo"))
    _write_executable(bin_dir / "udevadm", _failing_stub("udevadm"))
    # Pretend bundled and installed rules always differ without reading the host's /etc/udev rules.
    _write_executable(bin_dir / "cmp", "#!/bin/bash\nexit 1\n")


def _base_env(home: Path, bin_dir: Path) -> dict[str, str]:
    return {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(home),
        "XDG_SESSION_TYPE": "x11",
        "DISPLAY": ":0",
        "XDG_CURRENT_DESKTOP": "",
    }


def _copy_helper(destination: Path) -> Path:
    shutil.copy2(REPO_ROOT / "scripts/edge_switch_setup.sh", destination)
    return destination


def _write_startup_stub(path: Path, name: str) -> None:
    (path / name).write_text(STARTUP_STUB, encoding="utf-8")


def _stage_binary_installer(tmp_path: Path, bin_dir: Path, platform: str) -> tuple[Path, Path, Path, list[str]]:
    archive = tmp_path / "archive"
    archive.mkdir()
    linux = platform == "linux"
    script_dir = "linux" if linux else "mac"
    name = "install.sh" if linux else "install.command"
    script = archive / name
    shutil.copy2(REPO_ROOT / "scripts" / script_dir / name, script)
    helper = _copy_helper(archive / "edge_switch_setup.sh")
    _write_executable(archive / "cleverswitch", NOOP_STUB)
    _write_startup_stub(archive, "setup_startup.sh" if linux else "setup_startup.command")

    if linux:
        (archive / "42-cleverswitch.rules").write_text(UDEV_RULES_SOURCE, encoding="utf-8")
        return script, helper, archive, ["n"]
    return script, helper, archive, []


def _stage_source_installer(tmp_path: Path, bin_dir: Path, platform: str) -> tuple[Path, Path, Path, list[str]]:
    project = tmp_path / "project"
    script_dir = project / "scripts" / ("linux" if platform == "linux" else "mac")
    script_dir.mkdir(parents=True)
    script = script_dir / "install_from_sources.sh"
    shutil.copy2(
        REPO_ROOT / "scripts" / ("linux" if platform == "linux" else "mac") / "install_from_sources.sh", script
    )
    helper = _copy_helper(project / "scripts/edge_switch_setup.sh")
    _write_startup_stub(script_dir, "setup_startup.sh" if platform == "linux" else "setup_startup.command")

    if platform == "linux":
        (project / "rules.d").mkdir()
        (project / "rules.d/42-cleverswitch.rules").write_text(UDEV_RULES_SOURCE, encoding="utf-8")
        _write_executable(bin_dir / "python3", PYTHON_STUB)
        prefix = ["n"]
    else:
        brew_prefix = tmp_path / "brew"
        _write_executable(brew_prefix / "libexec/bin/python", PYTHON_STUB)
        _write_executable(
            bin_dir / "brew",
            "#!/bin/bash\n"
            'if [ "$1" = "list" ] && [ "$2" = "python" ]; then exit 0; fi\n'
            'if [ "$1" = "--prefix" ]; then\n'
            f"    echo '{brew_prefix}'\n"
            "    exit 0\n"
            "fi\n"
            "exit 0\n",
        )
        prefix = []

    _write_executable(bin_dir / "pipx", NOOP_STUB)
    _write_executable(bin_dir / "cleverswitch", NOOP_STUB)
    return script, helper, project, prefix


def _stage(tmp_path: Path, installer: str) -> tuple[Path, Path, Path, list[str]]:
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stage_tool_stubs(bin_dir)

    platform, kind = installer.split("-")
    if kind == "binary":
        return _stage_binary_installer(tmp_path, bin_dir, platform)
    return _stage_source_installer(tmp_path, bin_dir, platform)


def _run(script: Path, home: Path, bin_dir: Path, answers: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(script)],
        input="\n".join(answers) + "\n",
        text=True,
        capture_output=True,
        env=_base_env(home, bin_dir),
        cwd=home,
        timeout=30,
        check=False,
    )


@UNIX_ONLY
@pytest.mark.parametrize("installer", UNIX_INSTALLERS)
def test_gesture_config_is_written_before_startup_is_launched(tmp_path, installer):
    script, _helper, home, prefix = _stage(tmp_path, installer)

    result = _run(script, home, tmp_path / "bin", [*prefix, *GESTURE_ANSWERS, "y"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert (home / "startup-state").read_text(encoding="utf-8") == "config-present\n"
    at_startup = yaml.safe_load((home / "config-at-startup.yaml").read_text(encoding="utf-8"))
    edge = _parse_edge_switch(at_startup)
    swipe = _parse_swipe_switch(at_startup, edge)
    assert edge.enabled and swipe.enabled
    assert edge.edges == {Edge.LEFT: 0}
    assert swipe.directions == {SwipeDirection.LEFT: 1}


@UNIX_ONLY
@pytest.mark.parametrize("installer", UNIX_INSTALLERS)
def test_skipping_gesture_wizards_still_launches_startup(tmp_path, installer):
    script, _helper, home, prefix = _stage(tmp_path, installer)

    result = _run(script, home, tmp_path / "bin", [*prefix, "n", "n", "y"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert (home / "startup-state").read_text(encoding="utf-8") == "config-absent\n"
    assert not (home / CONFIG).exists()


@UNIX_ONLY
@pytest.mark.parametrize("installer", UNIX_INSTALLERS)
def test_missing_wizard_helper_warns_and_still_launches_startup(tmp_path, installer):
    script, helper, home, prefix = _stage(tmp_path, installer)
    helper.unlink()

    result = _run(script, home, tmp_path / "bin", [*prefix, "y"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipping edge and swipe setup" in result.stdout
    assert (home / "startup-state").read_text(encoding="utf-8") == "config-absent\n"


@UNIX_ONLY
@pytest.mark.parametrize("installer", UNIX_INSTALLERS)
def test_wizard_failure_warns_and_still_launches_startup(tmp_path, installer):
    script, helper, home, prefix = _stage(tmp_path, installer)
    helper.write_text(WIZARD_FAILING_STUB, encoding="utf-8")

    result = _run(script, home, tmp_path / "bin", [*prefix, "y"])

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Edge switch setup failed; continuing without changes." in result.stdout
    assert "Swipe switch setup failed; continuing without changes." in result.stdout
    assert (home / "startup-state").read_text(encoding="utf-8") == "config-absent\n"


def test_windows_installer_configures_gestures_before_launching_startup():
    # install.bat needs cmd.exe, so pin the ordering of the commands that run the wizard and startup script.
    text = (REPO_ROOT / "scripts/windows/install.bat").read_text(encoding="utf-8")
    helper = text.index('set "EDGE_SETUP=')
    wizard = text.index('powershell -NoProfile -ExecutionPolicy Bypass -File "!EDGE_SETUP!"')
    startup_choice = text.index('set /p "STARTUP_CHOICE=')
    startup_call = text.index('call "!STARTUP_SCRIPT!"')

    assert helper < wizard < startup_choice < startup_call
    assert "configure_edge_switch.ps1 failed - continuing without changing configuration." in text
