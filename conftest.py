"""Root conftest — makes the repo's custom_components discoverable by the
HA loader in tests (the pytest plugin ships its own custom_components
package that would otherwise shadow ours)."""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import custom_components as _cc

    ours = str(ROOT / "custom_components")
    if ours not in _cc.__path__:
        _cc.__path__.insert(0, ours)
except ImportError:  # pragma: no cover
    pass

import asyncio


def pytest_runtest_setup(item):
    """Python 3.13 removed the implicit main-thread loop; the HA plugin's
    fixtures still call asyncio.get_event_loop(). Guarantee one exists."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
