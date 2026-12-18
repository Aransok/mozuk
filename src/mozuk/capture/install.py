# SPDX-License-Identifier: AGPL-3.0-or-later
"""`mozuk capture install`: write the native messaging host manifest and its launcher under <data>/capture and PRINT the
steps that register them. It never writes the Windows registry or any browser folder itself."""
import json
import os
import stat
import sys
from pathlib import Path

from mozuk import capture

# The extension's manifest.json carries a fixed public key, so its id is the same on every machine (unpacked too).
EXTENSION_ID = "phnbicjpjiahokjmlbnhmlnenlbkchda"
REG_KEY = r"HKCU\Software\Google\Chrome\NativeMessagingHosts" + "\\" + capture.HOST_NAME


def extension_dir():
    return Path(__file__).resolve().parent / "extension"


def write_files(data_dir, extension_id=EXTENSION_ID, windows=None):
    """(manifest path, launcher path). The launcher runs this same Python: Chrome cannot pass `capture-host` itself."""
    windows = os.name == "nt" if windows is None else windows
    d = capture.state_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    if windows:
        launcher = d / "mozuk-capture-host.cmd"
        launcher.write_text(f'@echo off\r\n"{py}" -m mozuk capture-host %*\r\n', "utf-8")
    else:
        launcher = d / "mozuk-capture-host.sh"
        launcher.write_text(f'#!/bin/sh\nexec "{py}" -m mozuk capture-host "$@"\n', "utf-8")
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    manifest = d / f"{capture.HOST_NAME}.json"
    manifest.write_text(json.dumps({
        "name": capture.HOST_NAME,
        "description": "Mozuk capture: saves the claude.ai chats you open to your local Mozuk archive",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id}/"],
    }, indent=2), "utf-8")
    return manifest, launcher


def steps(manifest, extension_id=EXTENSION_ID, windows=None):
    windows = os.name == "nt" if windows is None else windows
    lines = [f"host manifest: {manifest}", ""]
    if windows:
        lines += ["1. Register the host (run once in a terminal; Mozuk does not touch the registry itself):",
                  f'   reg add "{REG_KEY}" /ve /t REG_SZ /d "{manifest}" /f']
    else:
        lines += ["1. Register the host (Mozuk does not do it for you):",
                  f'   Linux:  mkdir -p ~/.config/google-chrome/NativeMessagingHosts && cp "{manifest}" '
                  "~/.config/google-chrome/NativeMessagingHosts/",
                  f'   macOS:  mkdir -p ~/"Library/Application Support/Google/Chrome/NativeMessagingHosts" && cp '
                  f'"{manifest}" ~/"Library/Application Support/Google/Chrome/NativeMessagingHosts/"']
    lines += ["2. Load the extension:",
              "   open chrome://extensions, switch on Developer mode (top right), click Load unpacked,",
              f"   and pick this folder: {extension_dir()}",
              f"   Check that the card shows ID {extension_id}.",
              "3. Restart Chrome, open a chat on claude.ai, and click the Mozuk toolbar icon: it should say the host is OK.",
              "4. Captured chats stay out of search until reviewed: run `mozuk history classify`, then `mozuk history index`."]
    return "\n".join(lines)


def run(cfg, extension_id=EXTENSION_ID):
    manifest, _ = write_files(cfg["data_dir"], extension_id)
    print(steps(manifest, extension_id))
    return 0
