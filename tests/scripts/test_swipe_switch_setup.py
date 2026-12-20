"""Drive the installer prompts with a temporary home and parse the resulting YAML."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from cleverswitch.config.config import _parse_edge_switch, _parse_swipe_switch
from cleverswitch.model.config.edge import Edge
from cleverswitch.model.config.modifier import Modifier
from cleverswitch.model.config.swipe_direction import SwipeDirection

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture(params=["linux", "macos", "windows"])
def wizard(request, tmp_path):
    platform = request.param
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), HYPRLAND_INSTANCE_SIGNATURE="")
    config = tmp_path / ".config/cleverswitch/config.yaml"
    if platform == "windows":
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            pytest.skip("PowerShell unavailable")
        command = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "windows/configure_edge_switch.ps1"]
    else:
        if sys.platform == "win32" or not shutil.which("bash"):
            pytest.skip("Requires Unix bash")
        env.update(XDG_SESSION_TYPE="x11")
        command = [
            "bash",
            "-c",
            f"set -euo pipefail; . ./edge_switch_setup.sh; es_configure_{platform}; es_configure_swipe {platform}",
        ]

    def run(answers, **session):
        result = subprocess.run(
            command, cwd=SCRIPTS, env=env | session, input=answers, capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    return platform, config, run


def test_shared_ctrl_and_default_distance(wizard):
    platform, config, run = wizard
    output = run("y\n\n1\n3\n\n\ny\n\n\n2\n3\n\n\n")
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    edge = _parse_edge_switch(data)
    swipe = _parse_swipe_switch(data, edge)
    assert swipe.enabled and edge.enabled
    assert swipe.modifiers == edge.modifiers == Modifier.CTRL
    assert edge.edges == {Edge.LEFT: 0, Edge.RIGHT: 2}
    assert swipe.distance_counts == 200
    assert swipe.directions == {SwipeDirection.LEFT: 1, SwipeDirection.RIGHT: 2}
    if platform == "linux":
        assert "libevdev" in output
    if platform == "macos":
        assert "Input Monitoring" in output


def test_swipe_alone_reprompts_and_maps_vertical_directions(wizard):
    _, config, run = wizard
    run("n\ny\n9\n2\n0\n1.5\n100001\n100000\n\n\n4\n3\n1\n")
    data = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert set(data) == {"swipe_switch"}
    swipe = _parse_swipe_switch(data, _parse_edge_switch(data))
    assert swipe.distance_counts == 100000
    assert swipe.modifiers == Modifier.ALT
    assert swipe.directions == {SwipeDirection.UP: 2, SwipeDirection.DOWN: 0}


def test_no_mappings_or_declining_at_eof_keeps_existing_config(wizard):
    _, config, run = wizard
    run("n\ny\n\n\n\n\n\n\n")
    assert not config.exists()
    run("n\ny\n\n\n2\n\n\n\n")
    before = config.read_bytes()
    run("n\ny\n\n300\n3\n\n\n\n")
    assert config.read_bytes() == before


def test_replace_only_swipe_after_declining_edge_replacement(wizard):
    _, config, run = wizard
    config.parent.mkdir(parents=True)
    config.write_text(
        "edge_switch:\n  edges:\n    left: 3\n# swipe_switch: example\n"
        "swipe_switch:\n  enabled: false\nswipe_switch:\n  enabled: false\n"
        "# café\nhooks:\n  swipe_switch: keep\n",
        encoding="utf-8",
    )
    run("y\n\n2\n\n\n\nn\ny\n4\n1\n\n1\n\n\ny\n")
    text = config.read_text(encoding="utf-8")
    assert "# swipe_switch: example" in text and "# café" in text
    assert text.splitlines().count("swipe_switch:") == 1
    data = yaml.safe_load(text)
    assert data["edge_switch"] == {"edges": {"left": 3}}
    assert data["hooks"] == {"swipe_switch": "keep"}
    assert data["swipe_switch"]["directions"] == {"right": 1}


def test_replace_edge_section_with_column_zero_comment(wizard):
    _, config, run = wizard
    config.parent.mkdir(parents=True)
    config.write_text(
        "edge_switch:\n"
        "  enabled: true\n"
        "  modifier: alt\n"
        "# keep edge comment\n"
        "  edges:\n"
        "    left: 3\n"
        "    right: 2\n"
        "\n"
        "hooks:\n"
        "  h:\n"
        "    path: /bin/true\n"
        "    type: CONNECT\n",
        encoding="utf-8",
    )
    run("y\n1\n2\n\n\n\ny\nn\n")
    text = config.read_text(encoding="utf-8")
    assert "# keep edge comment" in text
    assert "left: 3" not in text and "right: 2" not in text
    assert text.splitlines().count("edge_switch:") == 1
    data = yaml.safe_load(text)
    edge = _parse_edge_switch(data)
    assert edge.enabled and edge.modifiers == Modifier.CTRL
    assert edge.edges == {Edge.LEFT: 1}
    assert data["hooks"] == {"h": {"path": "/bin/true", "type": "CONNECT"}}


def test_replace_swipe_section_with_column_zero_comment(wizard):
    _, config, run = wizard
    config.parent.mkdir(parents=True)
    config.write_text(
        "edge_switch:\n"
        "  edges:\n"
        "    left: 3\n"
        "# keep edge comment\n"
        "swipe_switch:\n"
        "  enabled: true\n"
        "  modifier: alt\n"
        "# keep swipe comment\n"
        "  distance_counts: 500\n"
        "  directions:\n"
        "    right: 3\n"
        "    left: 2\n"
        "\n"
        "hooks:\n"
        "  h:\n"
        "    path: /bin/true\n"
        "    type: CONNECT\n",
        encoding="utf-8",
    )
    run("n\ny\n2\n\n\n1\n\n\ny\n")
    text = config.read_text(encoding="utf-8")
    assert "# keep edge comment" in text and "# keep swipe comment" in text
    assert "distance_counts: 500" not in text
    assert "right: 3" not in text and "left: 2" not in text
    assert text.splitlines().count("swipe_switch:") == 1
    data = yaml.safe_load(text)
    edge = _parse_edge_switch(data)
    swipe = _parse_swipe_switch(data, edge)
    assert edge.edges == {Edge.LEFT: 2}
    assert swipe.enabled and swipe.modifiers == Modifier.ALT
    assert swipe.distance_counts == 200
    assert swipe.directions == {SwipeDirection.RIGHT: 0}
    assert data["hooks"] == {"h": {"path": "/bin/true", "type": "CONNECT"}}


@pytest.mark.parametrize("wizard", ["linux"], indirect=True)
def test_swipe_available_where_edge_is_unsupported(wizard):
    _, config, run = wizard
    run("y\n\n\n2\n\n\n\n", XDG_SESSION_TYPE="wayland", WAYLAND_DISPLAY="wayland-0", XDG_CURRENT_DESKTOP="sway")
    assert yaml.safe_load(config.read_text())["swipe_switch"]["directions"] == {"left": 2}
