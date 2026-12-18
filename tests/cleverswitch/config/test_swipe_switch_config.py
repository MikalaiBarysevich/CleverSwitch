"""Parsing of the swipe_switch config section and its interaction with edge switch."""

import argparse
import logging

import pytest

from src.cleverswitch.config.config import _parse, default_config, load
from src.cleverswitch.model.config.edge import Edge
from src.cleverswitch.model.config.modifier import Modifier
from src.cleverswitch.model.config.swipe_direction import SwipeDirection
from src.cleverswitch.model.config.swipe_switch_config import SwipeSwitchConfig


def _swipe_section(**overrides):
    return {"modifier": "ctrl", "distance_counts": 200, "directions": {"right": 2}, **overrides}


def _swipe(section):
    return _parse({"swipe_switch": section}, argparse.Namespace(verbose_extra=None)).swipe_switch


def test_missing_section_is_disabled():
    assert _parse({}, argparse.Namespace(verbose_extra=None)).swipe_switch == default_config().swipe_switch
    assert not default_config().swipe_switch.enabled


@pytest.mark.parametrize("section", [None, {"enabled": False}])
def test_null_or_disabled_section_needs_no_required_keys(section, caplog):
    assert not _swipe(section).enabled
    assert not caplog.records


@pytest.mark.parametrize("section", ["yes", "[]", "0", "false", '"not a mapping"'])
def test_malformed_swipe_section_leaves_edge_and_other_config_intact(tmp_path, caplog, section):
    path = tmp_path / "config.yaml"
    path.write_text(f"swipe_switch: {section}\nedge_switch:\n  edges: {{left: 1}}\nlogging:\n  level: DEBUG\n")

    cfg = load(argparse.Namespace(config=str(path), verbose_extra=None))

    assert not cfg.swipe_switch.enabled
    assert cfg.edge_switch.enabled
    assert cfg.edge_switch.edges == {Edge.LEFT: 0}
    assert cfg.logging.level == logging.DEBUG
    assert "'swipe_switch' must be a mapping" in caplog.text


def test_full_section_and_unknown_key(caplog):
    cfg = _swipe(
        _swipe_section(
            modifier=[" Control ", "OPTION", "super", "ctrl"],
            distance_counts=100_000,
            cooldown_ms=60_000,
            directions={"left": 1, " RIGHT ": 3, "up": 2, "down": 1},
            extra=True,
        )
    )

    assert cfg == SwipeSwitchConfig(
        enabled=True,
        modifiers=Modifier.CTRL | Modifier.ALT | Modifier.META,
        distance_counts=100_000,
        cooldown_ms=60_000,
        directions={SwipeDirection.LEFT: 0, SwipeDirection.RIGHT: 2, SwipeDirection.UP: 1, SwipeDirection.DOWN: 0},
    )
    assert "swipe_switch has unknown key 'extra'" in caplog.text


def test_minimum_distance_and_zero_cooldown_are_allowed():
    cfg = _swipe(_swipe_section(distance_counts=1, cooldown_ms=0))
    assert cfg.enabled
    assert cfg.distance_counts == 1
    assert cfg.cooldown_ms == 0


@pytest.mark.parametrize("key", ["modifier", "distance_counts", "directions"])
def test_missing_required_key_disables_swipe(key, caplog):
    section = _swipe_section()
    del section[key]
    assert not _swipe(section).enabled
    assert f"'{key}'" in caplog.text


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("enabled", "false"),
        ("enabled", 1),
        ("enabled", None),
        ("modifier", []),
        ("modifier", ["ctrl", "hyper"]),
        ("modifier", False),
        ("distance_counts", True),
        ("distance_counts", 0),
        ("distance_counts", 100_001),
        ("distance_counts", "200"),
        ("distance_counts", 200.0),
        ("directions", ["right"]),
    ],
)
def test_invalid_required_value_disables_swipe(key, value, caplog):
    assert not _swipe(_swipe_section(**{key: value})).enabled
    assert f"'{key}'" in caplog.text


@pytest.mark.parametrize("cooldown", [-1, 60_001, "1000", 10.0, False, None])
def test_invalid_cooldown_falls_back_to_default(cooldown, caplog):
    cfg = _swipe(_swipe_section(cooldown_ms=cooldown))
    assert cfg.enabled
    assert cfg.cooldown_ms == 1000
    assert "swipe_switch 'cooldown_ms'" in caplog.text


@pytest.mark.parametrize("host", [0, 4, "1", True, 1.0, None])
def test_invalid_direction_entries_are_skipped(host, caplog):
    cfg = _swipe(_swipe_section(directions={"top": 3, "up": host, "right": 2}))
    assert cfg.enabled
    assert cfg.cooldown_ms == 1000
    assert cfg.directions == {SwipeDirection.RIGHT: 1}
    assert "unknown direction 'top'" in caplog.text
    assert "direction 'up' has invalid host" in caplog.text


@pytest.mark.parametrize("directions", [{}, {"top": 2, "right": 0}])
def test_no_valid_directions_disables_swipe(directions, caplog):
    assert not _swipe(_swipe_section(directions=directions)).enabled
    assert "no valid directions" in caplog.text


@pytest.mark.parametrize(
    ("edge_modifier", "swipe_modifier"),
    [("ctrl", "ctrl"), (["option", "control"], ["ctrl", "alt"])],
)
def test_identical_modifier_chords_allow_both_features(edge_modifier, swipe_modifier, caplog):
    cfg = _parse(
        {
            "edge_switch": {"modifier": edge_modifier, "edges": {"left": 1}},
            "swipe_switch": _swipe_section(modifier=swipe_modifier),
        },
        argparse.Namespace(verbose_extra=None),
    )
    assert cfg.edge_switch.enabled
    assert cfg.swipe_switch.enabled
    assert cfg.edge_switch.modifiers == cfg.swipe_switch.modifiers
    assert not caplog.records


@pytest.mark.parametrize(
    ("edge_modifier", "swipe_modifier"),
    [("ctrl", ["ctrl", "alt"]), (["ctrl", "alt"], "ctrl")],
)
def test_strict_subset_modifier_chords_only_warn(edge_modifier, swipe_modifier, caplog):
    cfg = _parse(
        {
            "edge_switch": {"modifier": edge_modifier, "edges": {"left": 1}},
            "swipe_switch": _swipe_section(modifier=swipe_modifier),
        },
        argparse.Namespace(verbose_extra=None),
    )
    assert cfg.edge_switch.enabled
    assert cfg.swipe_switch.enabled
    assert "a strict subset of the other" in caplog.text
    assert caplog.records[0].levelno == logging.WARNING


@pytest.mark.parametrize(
    "edge_switch",
    [
        {"modifier": ["ctrl", "shift"], "edges": {"left": 1}},
        {"modifier": ["ctrl", "alt"], "edges": {"left": 1}, "enabled": False},
    ],
)
def test_chord_warnings_require_both_features_enabled_and_a_subset(edge_switch, caplog):
    cfg = _parse(
        {"edge_switch": edge_switch, "swipe_switch": _swipe_section(modifier=["ctrl", "alt"])},
        argparse.Namespace(verbose_extra=None),
    )
    assert cfg.swipe_switch.enabled
    assert not caplog.records
