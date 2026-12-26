@echo off
setlocal EnableDelayedExpansion

:: Build the CleverSwitch Windows release archive: a PyInstaller onefile exe
:: packed with the docs, config example, and install scripts.
:: Output: dist\cleverswitch_windows_x64.zip

set "APP_NAME=cleverswitch"
set "EXE_NAME=cleverswitch.exe"
set "ARCHIVE=cleverswitch_windows_x64"

set "SCRIPT_DIR=%~dp0"
pushd "%SCRIPT_DIR%..\.." || (echo [ERROR] Could not locate project root. & exit /b 1)
set "ROOT_DIR=%CD%"

:: ── Preflight ─────────────────────────────────────────────────────────
:: Official builds always use the checksum-verified x64 DLL from the pinned release.
:: A local build may use a project-root x64 hidapi.dll instead. HIDAPI 0.16.0
:: or newer is required for safe handling of pending reads on Windows.

set "HIDAPI_VERSION=0.16.0"
set "HIDAPI_SHA256=ba51f9953914bb5071e8ca7b264271564f186d12f6e6c530f08c61f62e7fab3e"
set "HIDAPI_URL=https://github.com/libusb/hidapi/releases/download/hidapi-!HIDAPI_VERSION!/hidapi-win.zip"
set "HIDAPI_DIR=!ROOT_DIR!\build\hidapi\!HIDAPI_VERSION!"
set "HIDAPI_DLL=!ROOT_DIR!\hidapi.dll"

set "USE_PINNED_HIDAPI=1"
if not "!CLEVERSWITCH_RELEASE_BUILD!"=="1" if exist "!HIDAPI_DLL!" set "USE_PINNED_HIDAPI=0"
if "!USE_PINNED_HIDAPI!"=="1" (
    echo [INFO] Downloading hidapi !HIDAPI_VERSION!...
    if not exist "!HIDAPI_DIR!" (
        mkdir "!HIDAPI_DIR!" || (echo [ERROR] Could not create the hidapi build directory. & popd & exit /b 1)
    )
    set "HIDAPI_ZIP=!HIDAPI_DIR!\hidapi-win.zip"
    curl -fsSL -o "!HIDAPI_ZIP!" "!HIDAPI_URL!" || (echo [ERROR] Download failed: !HIDAPI_URL! & popd & exit /b 1)
    set "ACTUAL_SHA256="
    for /f "delims=" %%h in ('powershell -NoProfile -Command "(Get-FileHash -LiteralPath $env:HIDAPI_ZIP -Algorithm SHA256 -ErrorAction Stop).Hash"') do set "ACTUAL_SHA256=%%h"
    if /i not "!ACTUAL_SHA256!"=="!HIDAPI_SHA256!" (
        echo [ERROR] hidapi checksum mismatch: expected !HIDAPI_SHA256!, got !ACTUAL_SHA256!
        popd
        exit /b 1
    )
    set "HIDAPI_DLL=!HIDAPI_DIR!\x64\hidapi.dll"
    powershell -NoProfile -Command "if (Test-Path -LiteralPath $env:HIDAPI_DLL) { Remove-Item -LiteralPath $env:HIDAPI_DLL -ErrorAction Stop }; Expand-Archive -LiteralPath $env:HIDAPI_ZIP -DestinationPath $env:HIDAPI_DIR -Force -ErrorAction Stop" || (echo [ERROR] Extracting hidapi-win.zip failed. & popd & exit /b 1)
)
if not exist "!HIDAPI_DLL!" (
    echo [ERROR] hidapi.dll not found at "!HIDAPI_DLL!".
    popd
    exit /b 1
)
echo [INFO] Bundling !HIDAPI_DLL!

:: ── Step 1: Runtime dependencies ──────────────────────────────────────
:: PyInstaller only bundles what is importable at build time — it does NOT
:: read pyproject.toml. A missing runtime dep is silently dropped (build-log
:: warning only) and the exe then crashes at launch with ModuleNotFoundError.
:: This is exactly how the broken v1.2.5 release shipped.

echo [INFO] Installing runtime dependencies...
pip install . || (echo [ERROR] pip install . failed. & popd & exit /b 1)
pip install pyinstaller || (echo [ERROR] pip install pyinstaller failed. & popd & exit /b 1)

echo [INFO] Sanity-checking imports...
python -c "import yaml; print('pyyaml ok')" || (echo [ERROR] pyyaml not importable - aborting before a broken build. & popd & exit /b 1)

:: ── Step 2: Version resource ──────────────────────────────────────────
:: Without it the exe reports 0.0.0.0 in Properties and the crash event log (issue #115).
:: Generated from the installed package metadata, the same source as --version.

echo [INFO] Generating version resource...
python scripts\windows\gen_version_info.py build\version_info.txt || (echo [ERROR] Version resource generation failed. & popd & exit /b 1)

:: ── Step 3: PyInstaller ───────────────────────────────────────────────
:: --hidden-import yaml is a safety net against a missed auto-detect.

echo [INFO] Building binary with PyInstaller...
pyinstaller --onefile --name %APP_NAME% --paths src --hidden-import yaml --copy-metadata cleverswitch --version-file build\version_info.txt --add-binary "!HIDAPI_DLL!;." src\cleverswitch\__main__.py || (echo [ERROR] PyInstaller build failed. & popd & exit /b 1)

:: ── Step 4: Smoke-test ────────────────────────────────────────────────
:: Catch a dropped dependency here instead of on a user's machine.
:: The runtime import enforces the minimum HIDAPI version.

echo [INFO] Smoke-testing the binary...
"dist\%EXE_NAME%" --version > "build\binary-version.txt" || (
    echo [ERROR] Binary failed to start - check the build dependencies.
    echo [INFO] Check that "!HIDAPI_DLL!" is an x64 DLL from HIDAPI 0.16.0 or newer.
    popd
    exit /b 1
)
type "build\binary-version.txt"

pyi-archive_viewer --list "dist\%EXE_NAME%" | findstr /l /c:"'hidapi.dll'" >nul || (
    echo [ERROR] hidapi.dll is missing from the binary.
    popd
    exit /b 1
)
if "!USE_PINNED_HIDAPI!"=="1" (
    findstr /l /c:" (hidapi !HIDAPI_VERSION!, " "build\binary-version.txt" >nul || (
        echo [ERROR] Binary did not report hidapi !HIDAPI_VERSION!.
        popd
        exit /b 1
    )
) else (
    findstr /l /c:"hidapi unknown" "build\binary-version.txt" >nul && (
        echo [ERROR] Bundled hidapi.dll did not report a version.
        echo Replace "!HIDAPI_DLL!" with an x64 DLL from HIDAPI 0.16.0 or newer.
        popd
        exit /b 1
    )
)

:: Confirm the version resource was stamped.
set "FILE_VERSION="
for /f "delims=" %%v in ('powershell -NoProfile -Command "(Get-Item 'dist\%EXE_NAME%').VersionInfo.ProductVersion"') do set "FILE_VERSION=%%v"
echo [INFO] Version resource: !FILE_VERSION!
if "!FILE_VERSION!"=="" (
    echo [ERROR] Binary has no version resource - see the version resource step.
    popd
    exit /b 1
)

:: ── Step 5: Assemble archive ──────────────────────────────────────────

echo [INFO] Assembling %ARCHIVE%.zip...
set "STAGE=dist\%ARCHIVE%"
if exist "%STAGE%" rmdir /s /q "%STAGE%"
mkdir "%STAGE%"
copy /y "dist\%EXE_NAME%" "%STAGE%\" >nul
copy /y README.md "%STAGE%\" >nul
copy /y LICENSE.txt "%STAGE%\" >nul
mkdir "%STAGE%\docs" >nul 2>nul
mkdir "%STAGE%\docs\features" >nul 2>nul
copy /y docs\*.md "%STAGE%\docs\" >nul
copy /y docs\features\*.md "%STAGE%\docs\features\" >nul
copy /y config.example.yaml "%STAGE%\" >nul
copy /y scripts\windows\install.bat "%STAGE%\" >nul
copy /y scripts\windows\configure_edge_switch.ps1 "%STAGE%\" >nul
copy /y scripts\windows\uninstall.bat "%STAGE%\" >nul
copy /y scripts\windows\setup_startup_windows.bat "%STAGE%\" >nul
copy /y scripts\windows\set_user_path.ps1 "%STAGE%\" >nul
powershell -Command "Compress-Archive -Path '%STAGE%\*' -DestinationPath 'dist\%ARCHIVE%.zip' -Force" || (echo [ERROR] Compress-Archive failed. & popd & exit /b 1)
rmdir /s /q "%STAGE%"

:: ── Done ─────────────────────────────────────────────────────────────

echo [OK] Release archive ready: dist\%ARCHIVE%.zip
popd
