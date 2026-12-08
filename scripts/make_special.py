#!/usr/bin/env python3
"""Build the NSPanel Core SPECIAL firmware — the migration/recovery image.

P388-P390 (user design): a SEPARATE firmware artifact, outside the Core's
release train, with three roles:
  - MIGRATION: a panel on a foreign NSPanel firmware (NSPanel Manager et
    al) pulls it through its own update mechanism; it keeps the WiFi
    settings (the NVS credentials survive the app-slot flash and the
    special build adopts them on boot), fetches the panel config from the
    Core, and then takes the normal Core OTA which replaces it.
  - RECOVERY: flashed (serial/USB, the merged full image) onto a wedged
    panel to bring it back into a known-good state.
  - SPECIAL CASES: any situation needing a clean, self-configuring panel.

Outputs (into firmware/special/):
  nspanel-core-special-app.bin    the app-slot image (the OTA form)
  nspanel-core-special-full.bin   the merged full-flash image (the serial form)

Usage:
  scripts/make_special.py            (builds + assembles everything)
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "firmware-native" / ".pio" / "build" / "native_idf5"
OUT = ROOT / "firmware" / "special"
BUNDLED = ROOT / "custom_components" / "nspanel_core" / "firmware" / "special"


def main() -> int:
    # 1. the SPECIAL build (the adoption logic + the 0.99.0 version line,
    #    both gated by NSP_SPECIAL_BUILD in the source)
    env = dict(os.environ)
    env["NSP_SPECIAL_BUILD"] = "1"  # the CMake route (see CMakeLists.txt)
    # the clean build: the incremental cache would otherwise reuse the
    # NORMAL build's objects (the version-carrying descriptor included)
    subprocess.run(["pio", "run", "-d", str(ROOT / "firmware-native"), "-t", "clean"],
                   env=env, capture_output=True, text=True, timeout=600)
    proc = subprocess.run(
        ["pio", "run", "-d", str(ROOT / "firmware-native")],
        env=env, capture_output=True, text=True, timeout=1800,
    )
    if proc.returncode != 0:
        print(proc.stderr[-2000:] or proc.stdout[-2000:])
        return 1
    print("the special build: OK")

    app_bin = BUILD_DIR / "firmware.bin"
    if not app_bin.is_file():
        print("the special app binary is missing")
        return 1

    # 2. the app-slot artifact (the OTA/migration form)
    OUT.mkdir(parents=True, exist_ok=True)
    BUNDLED.mkdir(parents=True, exist_ok=True)
    shutil.copy(app_bin, OUT / "nspanel-core-special-app.bin")

    # 3. the merged full-flash artifact (the serial/recovery form) —
    #    the recovery-set generator assembles it from the special build
    rec = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_recovery_set.py"),
         "--version", "0.99.0",
         "--build-dir", str(BUILD_DIR),
         "--app", str(app_bin),
         "--data", str(ROOT / "firmware" / "releases" / "v0.2.11" / "data_file.bin"),
         "--out", "/tmp/opencode/special-rec"],
        capture_output=True, text=True, timeout=600,
    )
    if rec.returncode != 0:
        print(rec.stderr[-2000:] or rec.stdout[-2000:])
        return 1
    merged = pathlib.Path("/tmp/opencode/special-rec/recovery-merged-flash-special.bin")
    if not merged.is_file():
        # the generator names it by the version string
        cands = list(pathlib.Path("/tmp/opencode/special-rec").glob("recovery-merged-flash-*.bin"))
        merged = cands[0] if cands else None
    if merged is None:
        print("the merged image is missing")
        return 1
    shutil.copy(merged, OUT / "nspanel-core-special-full.bin")

    # 4. the bundled copies (the OTA serving reads the integration dir)
    shutil.copy(OUT / "nspanel-core-special-app.bin", BUNDLED / "special-app.bin")
    shutil.copy(OUT / "nspanel-core-special-full.bin", BUNDLED / "special-full.bin")

    for f in sorted(OUT.iterdir()):
        print(f"  {f.name}: {f.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    import os
    sys.exit(main())
