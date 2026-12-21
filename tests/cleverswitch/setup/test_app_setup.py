"""Unit tests for setup/app_setup.py."""

from __future__ import annotations

import argparse

import pytest

from cleverswitch.model.context.app_context import AppContext


def _cli_args(**overrides):
    defaults = {"config": None, "verbose": False, "verbose_extra": False}
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


@pytest.fixture(autouse=True)
def mock_configure_logging(mocker):
    return mocker.patch("cleverswitch.setup.app_setup.configure_logging")


def test_setup_context_returns_app_context(mocker):
    mocker.patch("cleverswitch.setup.app_setup.check")
    mocker.patch("cleverswitch.setup.app_setup.cfg_module.load")
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")

    from cleverswitch.setup.app_setup import setup_context

    ctx = setup_context(_cli_args())
    assert isinstance(ctx, AppContext)
    assert ctx.device_registry is not None
    assert ctx.topics.hid_event is not None
    assert ctx.topics.write is not None
    assert ctx.topics.device_info is not None
    assert ctx.topics.flags is not None


def test_setup_context_exits_on_config_error(mocker):
    from cleverswitch.errors.errors import ConfigError

    mocker.patch("cleverswitch.setup.app_setup.check")
    mocker.patch("cleverswitch.setup.app_setup.cfg_module.load", side_effect=ConfigError("bad"))
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")

    from cleverswitch.setup.app_setup import setup_context

    with pytest.raises(SystemExit) as exc:
        setup_context(_cli_args())
    assert exc.value.code == 1


def test_config_error_configures_default_logging_before_logging_it(mocker, mock_configure_logging, caplog):
    from cleverswitch.errors.errors import ConfigError
    from cleverswitch.model.config.logging_config import LoggingConfig

    mocker.patch("cleverswitch.setup.app_setup.check")
    mocker.patch("cleverswitch.setup.app_setup.cfg_module.load", side_effect=ConfigError("bad yaml"))

    from cleverswitch.setup.app_setup import _load_config

    with caplog.at_level("ERROR"), pytest.raises(SystemExit):
        _load_config(_cli_args(verbose=True))

    mock_configure_logging.assert_called_once_with(LoggingConfig(), True)
    assert "bad yaml" in caplog.text


def test_load_config_configures_logging_from_config_before_subscribers(mocker, mock_configure_logging):
    mocker.patch("cleverswitch.setup.app_setup.check")
    mock_load = mocker.patch("cleverswitch.setup.app_setup.cfg_module.load")
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")
    calls = []
    mock_configure_logging.side_effect = lambda *a: calls.append("logging")
    mocker.patch("cleverswitch.setup.app_setup._init_subscribers", side_effect=lambda *a: calls.append("subscribers"))
    mocker.patch("cleverswitch.setup.app_setup._setup_topics", side_effect=lambda: calls.append("topics"))

    from cleverswitch.setup.app_setup import setup_context

    setup_context(_cli_args(verbose_extra=True))

    mock_configure_logging.assert_called_once_with(mock_load.return_value.logging, True)
    assert calls == ["logging", "topics", "subscribers"]


def test_setup_context_initializes_subscribers(mocker):
    mocker.patch("cleverswitch.setup.app_setup.check")
    mocker.patch("cleverswitch.setup.app_setup.cfg_module.load")
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")

    mock_init = mocker.patch("cleverswitch.setup.app_setup._init_subscribers")

    from cleverswitch.setup.app_setup import setup_context

    setup_context(_cli_args())
    mock_init.assert_called_once()


@pytest.mark.parametrize("enabled", [False, True])
def test_setup_context_wires_swipe_subscriber_only_when_enabled(mocker, enabled):
    mocker.patch("cleverswitch.setup.app_setup.check")
    load = mocker.patch("cleverswitch.setup.app_setup.cfg_module.load")
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")
    mocker.patch("cleverswitch.setup.app_setup._setup_device_cache")
    swipe = mocker.patch("cleverswitch.setup.app_setup.SwipeSwitchSubscriber")
    load.return_value.swipe_switch.enabled = enabled

    from cleverswitch.setup.app_setup import setup_context

    ctx = setup_context(_cli_args())

    if enabled:
        swipe.assert_called_once_with(ctx.config.swipe_switch, ctx.topics, ctx.shutdown.is_set)
    else:
        swipe.assert_not_called()


def test_setup_context_wires_shutdown_guard_into_set_report_flag_subscriber(mocker):
    mocker.patch("cleverswitch.setup.app_setup.check")
    mocker.patch("cleverswitch.setup.app_setup.cfg_module.load")
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")
    mocker.patch("cleverswitch.setup.app_setup._setup_device_cache")
    set_report = mocker.patch("cleverswitch.setup.app_setup.SetReportFlagSubscriber")

    from cleverswitch.setup.app_setup import setup_context

    ctx = setup_context(_cli_args())

    args = set_report.call_args.args
    assert args[0] is ctx.device_registry
    assert args[1] is ctx.topics
    assert args[2]() is False
    ctx.shutdown.set()
    assert args[2]() is True


def test_shutdown_signal_handler_sets_event(mocker):
    mock_signal = mocker.patch("cleverswitch.setup.app_setup.signal.signal")

    from cleverswitch.setup.app_setup import _setup_shutdown

    shutdown = _setup_shutdown()
    handler = mock_signal.call_args.args[1]

    handler(15, None)

    assert shutdown.is_set()


def test_shutdown_signal_handler_skips_set_when_already_shutting_down(mocker):
    mock_signal = mocker.patch("cleverswitch.setup.app_setup.signal.signal")

    from cleverswitch.setup.app_setup import _setup_shutdown

    shutdown = _setup_shutdown()
    handler = mock_signal.call_args.args[1]
    shutdown.set()
    spy = mocker.spy(shutdown, "set")

    handler(15, None)

    spy.assert_not_called()


def test_setup_context_wires_one_transport_connection_subscriber(mocker):
    mocker.patch("cleverswitch.setup.app_setup.check")
    mocker.patch("cleverswitch.setup.app_setup.cfg_module.load")
    mocker.patch("cleverswitch.setup.app_setup.signal.signal")
    mocker.patch("cleverswitch.setup.app_setup._setup_device_cache")
    transport = mocker.patch("cleverswitch.setup.app_setup.TransportConnectionSubscriber")

    from cleverswitch.setup.app_setup import setup_context

    ctx = setup_context(_cli_args())

    transport.assert_called_once_with(ctx.device_registry, ctx.topics)
