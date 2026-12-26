#!/bin/bash
set -euo pipefail

# Build the CleverSwitch macOS release archive: a PyInstaller onefile binary
# packed with the docs, config example, and install scripts.
# Output: dist/cleverswitch_macOS.tar.gz

APP_NAME="cleverswitch"
ARCHIVE="cleverswitch_macOS"

# ── Helpers ──────────────────────────────────────────────────────────

info()  { printf "\033[1;34m==> %s\033[0m\n" "$*"; }
ok()    { printf "\033[1;32m==> %s\033[0m\n" "$*"; }
warn()  { printf "\033[1;33m==> %s\033[0m\n" "$*"; }
error() { printf "\033[1;31m==> %s\033[0m\n" "$*"; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$ROOT_DIR"

export MACOSX_DEPLOYMENT_TARGET=14.0

# ── Step 1: Runtime dependencies ─────────────────────────────────────
# PyInstaller only bundles what is importable at build time — it does NOT
# read pyproject.toml. A missing runtime dep is silently dropped (build-log
# warning only) and the binary then crashes at launch with ModuleNotFoundError.
# This is exactly how the broken v1.2.5 release shipped. `pip install .` pulls
# in pyyaml plus the macOS-only bleak + pyobjc.

info "Installing runtime dependencies..."
pip install .
pip install pyinstaller

info "Sanity-checking imports..."
python -c "import yaml; print('pyyaml ok')" || error "pyyaml not importable — aborting before a broken build."

# GattChannel catches ImportError at runtime. Check its private Bleak API before packaging.
python - <<'PY' || error "Bleak/CoreBluetooth support unavailable — aborting build."
from cleverswitch.gateway import gatt_channel

if not gatt_channel._BLE_OK or not callable(gatt_channel.CentralManagerDelegate.wait_until_ready):
    raise SystemExit("Cannot load the CoreBluetooth backend used by GattChannel")
print("bleak/CoreBluetooth ok")
PY

# ── Step 2: PyInstaller ──────────────────────────────────────────────
# libhidapi is loaded at runtime via ctypes.CDLL, which PyInstaller cannot
# detect — it must be bundled explicitly or the binary only works on machines
# that already have `brew install hidapi`. transport.py looks for it in _MEIPASS.
# --hidden-import yaml is a safety net.

HIDAPI_DYLIB=""
expected_hidapi_version=""
if [ "${CLEVERSWITCH_RELEASE_BUILD:-}" != "1" ]; then
    HIDAPI_DYLIB="$(brew --prefix hidapi 2>/dev/null || true)/lib/libhidapi.dylib"
fi
if [ ! -f "$HIDAPI_DYLIB" ]; then
    expected_hidapi_version="$(scripts/build_hidapi.sh --version)"
    scripts/build_hidapi.sh
    HIDAPI_DYLIB="$ROOT_DIR/build/hidapi/install/lib/libhidapi.dylib"
    [ -f "$HIDAPI_DYLIB" ] || error "hidapi source build did not produce $HIDAPI_DYLIB."
fi
info "Bundling $HIDAPI_DYLIB"

info "Building binary with PyInstaller..."
pyinstaller --onefile --name "$APP_NAME" --paths src --hidden-import yaml --copy-metadata cleverswitch \
    --add-binary "$HIDAPI_DYLIB:." \
    src/cleverswitch/__main__.py

# ── Step 3: Smoke-test ───────────────────────────────────────────────
# Catch a dropped dependency here instead of on a user's machine.

info "Smoke-testing the binary..."
version_output="$("dist/$APP_NAME" --version)" || error "Binary failed to start — check the build dependencies."
printf '%s\n' "$version_output"
# The binary can fall back to Homebrew hidapi, so also check the archive.
pyi-archive_viewer --list "dist/$APP_NAME" | grep -F "'libhidapi.dylib'" >/dev/null \
    || error "libhidapi.dylib is missing from the binary — it would fail on Macs without Homebrew hidapi."
if [ -n "$expected_hidapi_version" ] && [[ "$version_output" != *" (hidapi $expected_hidapi_version, "* ]]; then
    error "Binary did not report hidapi $expected_hidapi_version."
fi

# ── Step 4: Assemble archive ─────────────────────────────────────────
# .tar.gz preserves the executable bit; zip does not reliably.

info "Assembling $ARCHIVE.tar.gz..."
stage="dist/$ARCHIVE"
rm -rf "$stage"
mkdir -p "$stage"
cp "dist/$APP_NAME" README.md LICENSE.txt config.example.yaml "$stage/"
mkdir -p "$stage/docs/features"
cp docs/*.md "$stage/docs/"
cp docs/features/*.md "$stage/docs/features/"
cp scripts/mac/install.command scripts/mac/uninstall.command scripts/mac/setup_startup.command "$stage/"
cp scripts/edge_switch_setup.sh "$stage/"
tar -czf "dist/$ARCHIVE.tar.gz" -C dist "$ARCHIVE"
rm -rf "$stage"

# ── Done ─────────────────────────────────────────────────────────────

ok "Release archive ready: dist/$ARCHIVE.tar.gz"
