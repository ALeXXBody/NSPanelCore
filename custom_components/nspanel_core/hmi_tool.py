"""P312: the nxwright toolchain, vendored INSIDE the integration.

The studio's Send compiles the design with nxwright — the manager runs
inside the Home Assistant environment, where the tool does not exist (it
was installed only on the development host). nxwright is NOT on PyPI, so a
manifest requirement cannot fetch it — the package is vendored here
(Apache-2.0/OFL, license file included) and loaded from this directory.
"""
from __future__ import annotations

import pathlib
import sys

# P407: the engine's runtime location (outside the component — HACS's
# update backup never touches it), resolved dynamically; the in-tree
# fallback serves the tests and the dev repo.
def _engine_base() -> pathlib.Path:
    from .engine_loc import get_engine_dir
    return pathlib.Path(get_engine_dir(str(pathlib.Path(__file__).resolve().parent)))


def vendored_dir() -> pathlib.Path:
    return _engine_base() / "nxwright"


def vendored_fw_dir() -> pathlib.Path:
    # P312: the Nextion Editor 1.68.2 runtime firmware the compiler
    # requires — vendored too (no download, no consent prompt)
    return _engine_base() / "nxwright_firmware"


def ensure_toolchain() -> None:
    """Put the vendored nxwright FIRST on sys.path (before any site-packages
    copy that may or may not exist in the HA environment)."""
    d = str(vendored_dir())
    if d in sys.path:
        return
    sys.path.insert(0, d)
