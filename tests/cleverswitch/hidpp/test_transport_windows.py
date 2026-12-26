"""Windows DLL lookup and minimum version checks, without loading a real DLL."""

import ctypes
import runpy
import sys
from pathlib import Path

import pytest

from cleverswitch import hidpp


@pytest.fixture
def windows_loader(mocker, tmp_path):
    mocker.patch("cleverswitch.util.util.get_system", return_value="Windows")
    mocker.patch.object(sys, "prefix", str(tmp_path))
    mocker.patch.object(sys, "_MEIPASS", None, create=True)
    load = mocker.patch.object(ctypes, "CDLL")
    load.return_value.hid_version_str.return_value = b"0.16.0"
    return load


def _import_transport():
    source = Path(hidpp.__file__).with_name("transport.py")
    runpy.run_path(str(source), run_name="cleverswitch.hidpp._windows_transport")


def test_source_install_prefers_active_interpreter_scripts(windows_loader, tmp_path):
    _import_transport()
    windows_loader.assert_called_once_with(str(tmp_path / "Scripts" / "hidapi.dll"))


def test_release_prefers_bundled_dll(windows_loader, tmp_path, mocker):
    bundle = tmp_path / "bundle"
    mocker.patch.object(sys, "_MEIPASS", str(bundle))
    _import_transport()
    windows_loader.assert_called_once_with(str(bundle / "hidapi.dll"))


def test_missing_dll_reports_exact_install_path(windows_loader, tmp_path):
    windows_loader.side_effect = OSError("missing")
    with pytest.raises(ImportError, match=r"0\.16\.0") as error:
        _import_transport()
    assert str(tmp_path / "Scripts" / "hidapi.dll") in str(error.value)


def test_missing_bundled_dll_prompts_reinstall(windows_loader, tmp_path, mocker):
    mocker.patch.object(sys, "_MEIPASS", str(tmp_path / "bundle"))
    windows_loader.side_effect = OSError("missing")

    with pytest.raises(ImportError, match="Reinstall") as error:
        _import_transport()

    assert str(tmp_path / "Scripts") not in str(error.value)


def test_windows_rejects_015_before_opening_devices(windows_loader):
    windows_loader.return_value.hid_version_str.return_value = b"0.15.0"
    with pytest.raises(ImportError, match=r"loaded HIDAPI 0\.15\.0"):
        _import_transport()
    windows_loader.return_value.hid_open_path.assert_not_called()


def test_outdated_bundled_dll_prompts_reinstall(windows_loader, tmp_path, mocker):
    mocker.patch.object(sys, "_MEIPASS", str(tmp_path / "bundle"))
    windows_loader.return_value.hid_version_str.return_value = b"0.15.0"

    with pytest.raises(ImportError, match="Reinstall") as error:
        _import_transport()

    assert str(tmp_path / "Scripts") not in str(error.value)
