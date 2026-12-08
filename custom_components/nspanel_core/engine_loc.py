"""P407: the panel engine's runtime location.

The engine (nxwright + the compiler runtime + the HMI kit + the stock
TFTs + the UI) does NOT live inside the integration's directory anymore:
HACS's update flow copies the ENTIRE existing component directory as a
backup before installing (utils/backup.py: shutil.copytree) — with the
~620-file engine inside, every Marketplace update copied ~900 files and
took ~2 minutes. Outside the component, HACS never touches the engine.

Runtime location: <config dir>/nspanel_core_engine/ — set by the manager
start. Fallback (the tests / the dev repo): the in-tree
custom_components/nspanel_core/engine.
"""
from __future__ import annotations

import os

_RUNTIME_DIR: str | None = None


def set_runtime_dir(path: str) -> None:
    """Pin the runtime engine dir (the manager start, from config_dir)."""
    global _RUNTIME_DIR
    _RUNTIME_DIR = path


def get_engine_dir(component_dir: str | None = None) -> str:
    """The engine dir: the runtime location, else the in-tree fallback."""
    if _RUNTIME_DIR:
        return _RUNTIME_DIR
    if component_dir:
        return os.path.join(component_dir, "engine")
    return os.path.join("custom_components", "nspanel_core", "engine")


def get_ui_dir(component_dir: str | None = None) -> str:
    """The UI dir (the templates + the static): the runtime engine's ui/,
    else the in-tree engine ui/ (the tests / the dev repo)."""
    if _RUNTIME_DIR:
        return os.path.join(_RUNTIME_DIR, "ui")
    if component_dir:
        return os.path.join(component_dir, "engine", "ui")
    return os.path.join("custom_components", "nspanel_core", "engine", "ui")
