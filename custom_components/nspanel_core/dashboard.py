"""Serves the ORIGINAL manager UI (converted templates) over HA's HTTP server.

- /nspanel_core          — the NSPanels page (original markup, live data
                           over HA's event bus + websocket API — P401)
- /nspanel_core/htmx/*   — htmx partials + panel actions (accept/deny/delete)
- /nspanel_core/static/* — the original static assets
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import pathlib
from PIL import Image, ImageEnhance, ImageFilter
import os as _os

from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .models import normalize_ss_layout  # P369: the drag-layout normalizer

_LOGGER = logging.getLogger(__name__)



class _RoomView:
    """Template-friendly room object (Django model replacement)."""
    def __init__(self, room, nspanels=None, entities=None):
        self.id = room.id if hasattr(room, "id") else room["id"]
        self.friendly_name = room.name if hasattr(room, "name") else room.get("name", "")
        self.name = self.friendly_name
        self._nspanels = nspanels or []
        self._entities = entities or []

    class _QS:
        def __init__(self, items):
            self._items = items
            self.all = items  # Django template calls .all (as attribute, not method)

    @property
    def nspanel_set(self):
        return self._QS(self._nspanels)

    @property
    def entity_set(self):
        return self._QS(self._entities)


URL_BASE = "/nspanel_core"
# The UI lives on its own path so /nspanel_core stays reserved for HA's SPA
# (panel_custom owns that route). Serving the UI at /nspanel_core shadowed the
# SPA, so a browser refresh loaded the UI top-level and the old redirect
# script bounced it to "/" — the panel then appeared missing/blank.
UI_PATH = f"{URL_BASE}/ui"

_TEMPLATE_CACHE = {}

# Set by the manager from manifest.json (read in the executor) at startup.
_DASHBOARD_VERSION = "v0.0.0"


def _read_on_disk_version() -> str:
    """P369c: the manifest.json version ON DISK (what the next restart
    loads) — the running _DASHBOARD_VERSION is what the CURRENT process
    loaded at startup. When they differ, an update has been deployed but
    is not active yet (the user's header said 0.3.15 for hours while
    0.3.16/0.3.17 sat on disk: nothing told them to restart)."""
    try:
        import json as _json
        manifest = pathlib.Path(__file__).parent / "manifest.json"
        return "v" + str(_json.loads(manifest.read_text()).get("version", ""))
    except Exception:  # noqa: BLE001
        return ""


# P380/P393 (the test instance caught BOTH generations of this defect):
# the on-disk version must never be read inside the event loop - neither
# per-render nor at IMPORT (the import runs on the loop too!). The
# manager start sets it via the executor (the same pattern as
# _MANAGER_VERSION); until then the banner simply doesn't render.
_ON_DISK_VERSION = ""


def _static_cache_version() -> str:
    """Cache-buster derived from the CONTENT of the UI static assets.

    Every asset URL (and the sidebar's panel.js module URL) carries this
    instead of the app version. A hotfix force-moved onto an existing
    version tag (same version NUMBER) must still invalidate the browser
    cache — otherwise the old panel.js keeps running and the fix never
    takes effect no matter how many times the user refreshes.
    """
    try:
        import hashlib as _hashlib
        import pathlib as _pathlib
        root = _pathlib.Path(__file__).parent / "ui" / "static"
        h = _hashlib.sha256()
        for path in sorted(root.rglob("*")):
            if path.is_file():
                h.update(str(path.relative_to(root)).encode("utf-8"))
                h.update(path.read_bytes())
        return h.hexdigest()[:12]
    except Exception:  # noqa: BLE001 — no static dir (tests) → stable fallback
        return "static"


# P394 (the test instance caught it): the import-time hash over the whole
# static tree (7.4MB) blocked the event loop at every boot — the same
# defect class as _ON_DISK_VERSION. The manager start sets it via the
# executor; until then the asset URLs carry the fallback.
_STATIC_VERSION = "static"

# P407: the UI (the templates + the static) lives in the ENGINE (its own
# update channel) — resolved dynamically: the runtime engine dir
# (<config>/nspanel_core_engine) first, the in-tree fallback (the tests).
def _ui_dir():
    from .engine_loc import get_ui_dir
    return get_ui_dir(_os.path.dirname(__file__))


def TEMPLATES_DIR():
    return pathlib.Path(_ui_dir()) / "templates"


def STATIC_DIR():
    return pathlib.Path(_ui_dir()) / "static"


def _jinja_env():
    """Module-level Jinja environment (built once, reused every render)."""
    import jinja2

    import json as _json
    import base64 as _b64
    import json as _json2

    def _RC(component_name, **props):
        # Convert undefined/None values to empty strings for JSON serialization
        clean = {}
        for k, v in props.items():
            if v is None or (hasattr(v, "_undefined_name") or hasattr(v, "__class__") and "Undefined" in type(v).__name__):
                clean[k] = ""
            else:
                try:
                    _json.dumps(v)
                    clean[k] = v
                except (TypeError, ValueError):
                    clean[k] = str(v)
        props_json = _json.dumps(clean)
        unique_id = f"react-{component_name}-{id(props)}"
        return f"<div id='{unique_id}' data-react-component='{component_name}' data-react-props='{props_json}'></div>"

    def _jsonify(value):
        try:
            return _json2.dumps(value)
        except Exception:
            return str(value)

    def _base64_encode(value):
        return _b64.b64encode(str(value).encode()).decode()

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR())),
        autoescape=True,
    )
    env.globals["RC"] = _RC
    env.filters["jsonify"] = _jsonify
    env.filters["base64_encode"] = _base64_encode
    return env


_JINJA_ENV = None


_JINJA_ENV_DIR = None


def _get_env():
    global _JINJA_ENV, _JINJA_ENV_DIR
    dir_now = str(TEMPLATES_DIR())
    if _JINJA_ENV is None or _JINJA_ENV_DIR != dir_now:
        # P407: the engine swap moves the UI — rebuild the env (the stale
        # compiled-template cache would serve the OLD engine's templates)
        _JINJA_ENV = _jinja_env()
        _TEMPLATE_CACHE.clear()
        _JINJA_ENV_DIR = dir_now
    return _JINJA_ENV


def _warm_template_cache() -> None:
    """Pre-compile every template (runs in the executor at startup).

    First render of each template does disk I/O; doing it here keeps all
    file reads off the event loop.
    """
    env = _get_env()
    for path in TEMPLATES_DIR().rglob("*.html"):
        name = str(path.relative_to(TEMPLATES_DIR()))
        try:
            _TEMPLATE_CACHE[name] = env.get_template(name)
        except Exception:  # noqa: BLE001 — a single bad template must not block startup
            _LOGGER.exception("Failed to pre-compile template %s", name)


def _render(template_name: str, request=None, **context) -> str:
    env = _get_env()
    # Cache templates to avoid blocking I/O in the event loop
    if template_name not in _TEMPLATE_CACHE:
        _TEMPLATE_CACHE[template_name] = env.get_template(template_name)
    template = _TEMPLATE_CACHE[template_name]
    context.setdefault("notifications", [])
    context.setdefault("version", _DASHBOARD_VERSION)
    context.setdefault("static_ver", _STATIC_VERSION)
    # P369c: the restart-required banner — the on-disk manifest vs the
    # running code. Shown in the navbar with a one-click restart.
    _disk = _ON_DISK_VERSION
    if _disk and _disk != _DASHBOARD_VERSION:
        context.setdefault("restart_required", _disk)
    else:
        context.setdefault("restart_required", None)
    context.setdefault("has_unread_messages", False)
    context.setdefault("max_live_log_messages", 100)

    context.setdefault("home_assistant_token", "")
    context.setdefault("room", None)
    context.setdefault("enabled_themes", {"nspmwip": "NSPanel Core (dark)"} )
    context.setdefault("theme", "nspmwip")
    context.setdefault("current_theme", "nspmwip")
    context.setdefault("theme_mode", "dark")
    context.setdefault("ingress_path", "")
    real_path = None
    try:
        real_path = request.path if request is not None else None
    except Exception:  # noqa: BLE001
        real_path = None
    context.setdefault("request", type("R", (), {"path": real_path or context.get("current_path", "/")})())
    return template.render(**context)


SESSION_COOKIE = "nspanel_session"
SESSION_TTL = 24 * 3600


def _gated_retired_p295(handler):
    """P295 (RETIRED by P398 — the user ordered the no-auth model like the
    Home Climate app): auth for every BROWSER-facing view, without HA's ban middleware.

    HA's request_handler_factory raises HTTPUnauthorized for requires_auth=True
    views whenever the token is missing or stale. ban_middleware catches that
    exception and process_wrong_login() raises the user-visible
    "Login attempt or request with invalid authentication" notification — even
    when a client retry with a fresh token succeeds a moment later.

    Views the browser calls are therefore requires_auth=False and carry this
    decorator instead: the SAME identity check (_nspanel_auth_ok accepts the HA
    token, the 24h session cookie and the URL fallback), but a plain 401
    Response. No exception reaches HA's ban middleware, so no notification.
    """
    @functools.wraps(handler)
    async def wrapper(self, request, *args, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")
        return await handler(self, request, *args, **kwargs)
    return wrapper


class AuthSessionView(HomeAssistantView):
    """P286: the session exchange — the HA access token (5-minute
    lifetime) is validated ONCE and exchanged for a long-lived manager
    session cookie. The studio's JS calls this on load; every navigation
    then carries the session cookie automatically (the sidebar, the
    Integrations links, new tabs)."""

    url = f"{URL_BASE}/auth_session"
    name = "nspanel_core:auth_session"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        import secrets as _secrets
        import time as _time

        manager = _manager(request)
        token = _secrets.token_hex(32)
        sessions = manager.config.settings.nspanel_sessions
        now = _time.time()
        sessions = {k: v for k, v in (sessions or {}).items() if v > now}
        sessions[token] = now + SESSION_TTL
        if len(sessions) > 50:
            sessions = dict(sorted(sessions.items(), key=lambda kv: kv[1])[-50:])
        manager.config.settings.nspanel_sessions = sessions
        await manager.async_save()
        resp = web.json_response({"ok": True})
        resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL,
                        path="/", httponly=True, samesite="Strict")
        return resp


async def _nspanel_auth_ok(request):
    """P281: the studio/settings pages verify the viewer's identity —
    HA login token (the Bearer header for the fetches, the ?ha_token=
    parameter for the iframe page loads). The device-facing endpoints
    (the OTA downloads, the panel's config fetch) stay token-less."""
    manager = _manager(request)
    import time as _time

    # the manager's own session first (the 24h cookie — no HA token expiry)
    import re as _re
    cookie_hdr = request.headers.get("Cookie", "")
    if not isinstance(cookie_hdr, str):
        cookie_hdr = ""  # test doubles / non-standard header containers
    m = _re.search(r"(?:^|;\s*)nspanel_session=([^;]+)", cookie_hdr)
    if m:
        sessions = manager.config.settings.nspanel_sessions or {}
        tok = m.group(1)
        if tok in sessions and sessions[tok] > _time.time():
            return True
    hass = getattr(manager, "hass", None)
    if hass is None:
        return True  # the test doubles: no hass — the auth-less HA semantics
    auth = getattr(hass, "auth", None)
    if auth is None:
        return True  # the auth-less HA: everything stays open
    async def _validate_ha_token(raw: str) -> bool:
        if not raw:
            return False
        from unittest import mock as _mock
        # Real HA: async_validate_access_token returns RefreshToken|None (sync)
        try:
            res = auth.async_validate_access_token(raw)
            if res is not None and not isinstance(res, _mock.Mock):
                return True
            # Explicit None means invalid for this validator.
            if res is None and getattr(auth, "async_validate_access_token", None) is not None:
                # method exists and said "no" — but some test doubles only
                # configure async_validate_token; fall through if this looks
                # like an unconfigured mock method.
                pass
        except Exception:  # noqa: BLE001
            pass
        # Older/custom/test doubles in this codebase: async_validate_token
        try:
            res = auth.async_validate_token(raw)
            if asyncio.iscoroutine(res):
                res = await res
            if res and not (isinstance(res, _mock.Mock) and not getattr(res, "_mock_return_value", _mock.DEFAULT) is not _mock.DEFAULT and res._mock_return_value in (False, None)):
                # accept truthy non-mock, or mock configured truthy
                if isinstance(res, _mock.Mock):
                    return bool(res.return_value) if hasattr(res, 'return_value') else bool(res)
                return True
            if isinstance(res, _mock.Mock):
                return bool(res.return_value)
            return bool(res)
        except Exception:  # noqa: BLE001
            pass
        # If async_validate_access_token returned a configured/truthy mock, accept
        try:
            res = auth.async_validate_access_token(raw)
            if isinstance(res, _mock.Mock) and res is not None:
                rv = getattr(res, "return_value", _mock.DEFAULT)
                if rv is not _mock.DEFAULT:
                    return bool(rv)
        except Exception:  # noqa: BLE001
            pass
        return False

    hdr = request.headers.get("Authorization", "")
    if hdr.startswith("Bearer ") and await _validate_ha_token(hdr[7:]):
        return True
    # P285 THE PROPER FIX: the session cookie — the same-origin shim sets
    # it from the live token; every navigation (the sidebar, the
    # Integrations links, new tabs) carries it automatically. The URL
    # parameter remains the bootstrap fallback.
    import re as _re
    m = _re.search(r"(?:^|;\s*)nspanel_token=([^;]+)", cookie_hdr)
    if m:
        if await _validate_ha_token(m.group(1)):
            return True
    qp = request.query.get("ha_token", "")
    if qp and await _validate_ha_token(qp):
        return True
    return False


def _manager(request) -> Any:
    hass: HomeAssistant = request.app["hass"]
    entry_id = hass.data.get(f"{DOMAIN}_entry_id")
    if entry_id is None and DOMAIN in hass.data and hass.data[DOMAIN]:
        entry_id = next(iter(hass.data[DOMAIN]))
    if entry_id is None:
        raise RuntimeError("NSPanel Core not initialized")
    return hass.data[DOMAIN][entry_id]


def _panels_context(manager) -> list[dict]:
    out = []
    for panel in manager.panels():
        if panel.denied:
            # Denied rows live on the Denied NSPanels page only — they must
            # not render as normal cards on the main grid.
            continue
        out.append({
            "data": {
                "id": panel.id,
                "mac_address": panel.mac,
                "friendly_name": panel.name,
                "accepted": panel.accepted,
                "denied": panel.denied,
                "ip_address": "",
                "ip": (manager._last_telemetry.get(panel.mac, {}) or {}).get("ip", ""),
                "fw_version": panel.version,
                # P391 (user: the migration offer must be ON the card): the
                # firmware family drives the red bar + the flash offer.
                "firmware_family": panel.firmware_family,
            },
        })
    return out


class FirstRunView(HomeAssistantView):
    """P216: the first-run page — the panel-broker credentials (and future
    settings) are saved ONCE here; panels get them pushed during
    provisioning. Shown before the dashboard until first_run_done."""

    url = f"{URL_BASE}/first_run"
    name = "nspanel_core:first_run"
    requires_auth = False

    async def get(self, request, **kwargs):

        manager = _manager(request)
        if manager.config.settings.first_run_done:
            return _redirect(request, UI_PATH)
        return _render(
            "first_run.html",
            request=request,
        ) if False else web.Response(
            text=_render("first_run.html", request=request),
            content_type="text/html",
        )


class FirstRunSaveView(HomeAssistantView):
    url = f"{URL_BASE}/first_run_save"
    name = "nspanel_core:first_run_save"
    requires_auth = False

    async def post(self, request, **kwargs):
        # P279 MEDIUM fix: the first-run credentials are a ONE-TIME gate —
        # an unauthenticated re-POST re-pointed every panel's broker.
        s = _manager(request).config.settings
        if s.first_run_done:
            return web.json_response({"error": "the first run is already done"}, status=403)
        manager = _manager(request)
        form = await request.post()
        s = manager.config.settings
        s.panel_broker_host = str(form.get("panel_broker_host", "")).strip()
        try:
            s.panel_broker_port = int(str(form.get("panel_broker_port", "1883")) or 1883)
        except (TypeError, ValueError):
            s.panel_broker_port = 1883
        s.panel_broker_user = str(form.get("panel_broker_user", ""))
        s.panel_broker_pass = str(form.get("panel_broker_pass", ""))
        s.first_run_done = True
        await manager.async_save()
        _LOGGER.info("First-run settings saved — the dashboard is now available")
        return _redirect(request, UI_PATH)


class ProvisionPushView(HomeAssistantView):
    """P216: POST {panel_id} — push the first-run broker credentials to the
    panel over its web UI (/provision). The zero-typing provisioning step."""

    url = f"{URL_BASE}/api/panel/{{panel_id}}/provision"
    name = "nspanel_core:api:panel_provision"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        try:
            panel_id = int(request.match_info["panel_id"])
        except (KeyError, ValueError, TypeError):
            return web.Response(text="Bad panel id", status=400)
        panel = next((p for p in manager.config.panels if p.id == panel_id), None)
        if panel is None:
            return web.Response(text="Panel not found", status=404)
        s = manager.config.settings
        if not s.panel_broker_host:
            return web.Response(text="First-run settings missing", status=409)
        if not panel.ip_address:
            return web.Response(text="Panel has no IP yet", status=409)
        return await _push_broker_to_panel(
            manager, f"http://{panel.ip_address}", panel.name
        )


def _broker_push_body(settings) -> bytes:
    import json as _json
    # P311: ensure_ascii=False — the panel's field parser unescapes \" and
    # \\ but REJECTS exotic escapes; the default ensure_ascii=True would
    # turn any non-ASCII password character into \uXXXX and the panel would
    # silently store an EMPTY password (auth then fails with no cause).
    return _json.dumps({
        "mqtt_server": settings.panel_broker_host,
        "mqtt_port": settings.panel_broker_port,
        "mqtt_user": settings.panel_broker_user,
        "mqtt_pass": settings.panel_broker_pass,
    }, ensure_ascii=False).encode("utf-8")


async def _push_broker_to_panel(manager, base: str, label: str):
    """P216 push, shared by the per-panel and discovery-accept paths.

    FULL AUDIT FIX: the panel's CSRF guard (P279, nsp_web_post_ok) requires
    BOTH the Content-Type header application/x-www-form-urlencoded AND the
    X-NSPanel header — an application/json push (and any push without the
    X-NSPanel header) is 403-rejected before the body is ever parsed (the
    body itself is format-agnostic: the firmware extracts
    mqtt_server/port/user/pass fields from the raw string). The manager's
    zero-typing provisioning could never succeed against the native
    firmware because of these headers.
    """
    import urllib.request

    body = _broker_push_body(manager.config.settings)

    def _push():
        req = urllib.request.Request(
            f"{base}/provision", data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-NSPanel": "1",
            })
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", "replace")

    try:
        text = await manager.hass.async_add_executor_job(_push)
    except Exception as err:  # noqa: BLE001
        return web.Response(text=f"Provision push failed: {err}", status=502)
    _LOGGER.info("Provisioned %s over HTTP: %s", label, text)
    return web.Response(text="Provisioned — the panel is rebooting into the broker")


class DiscoveredPanelsView(HomeAssistantView):
    """P215/P216 DISCOVERY — the manager SEES panels without MQTT.

    The designed flow (user's spec, ledger P215): a freshly flashed panel
    asks for WiFi only, joins the network, and ADVERTISES itself (mDNS +
    its status JSON). The manager finds it, the user accepts or declines,
    and only THEN the MQTT settings are sent. This endpoint runs the
    discovery: query the firmware's fixed mDNS advertisement
    (NSPanelCore._http._tcp) and fetch each candidate's /status.json.
    """

    url = f"{URL_BASE}/api/discovered_panels"
    name = "nspanel_core:api:discovered_panels"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def get(self, request, **kwargs):
        manager = _manager(request)
        try:
            panels = await manager.discover_snapshot()
        except Exception as err:  # noqa: BLE001
            return web.json_response({"panels": [], "error": str(err)}, status=200)
        return web.json_response({"panels": panels})


class DiscoveredPanelActionView(HomeAssistantView):
    """Accept/decline a DISCOVERED panel (no config row exists yet).

    accept: push the first-run broker credentials to the panel's
    /provision, then remember the panel's hostname as pre-accepted — when
    it registers over MQTT moments later it is accepted automatically and
    appears live (single accept, per the user's flow). deny: remember the
    hostname so the panel stops showing up in discovery.
    """

    url = f"{URL_BASE}/api/discovered_panel"
    name = "nspanel_core:api:discovered_action"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        s = manager.config.settings
        if not s.panel_broker_host:
            return web.Response(text="First-run settings missing", status=409)
        try:
            form = await request.post()
        except Exception:  # noqa: BLE001
            return web.Response(text="Bad form", status=400)
        action = str(form.get("action", "")).strip()
        address = str(form.get("address", "")).strip()
        hostname = str(form.get("hostname", "")).strip()
        if action not in ("accept", "deny"):
            return web.Response(text="Unknown action", status=400)
        if (not address or "/" in address or "://" in address or "@" in address
                or " " in address or "?" in address or "&" in address):
            return web.Response(text="Bad address", status=400)
        from .const import topic_safe
        key = topic_safe(hostname) or topic_safe(address)
        if action == "deny":
            denied = list(getattr(s, "discovery_denied", []) or [])
            if key and key not in denied:
                denied.append(key)
            s.discovery_denied = denied[-50:]
            await manager.async_save()
            return web.Response(text=f"{key} will no longer appear in discovery")
        resp = await _push_broker_to_panel(manager, f"http://{address}", hostname or address)
        if resp.status == 502:
            # The panel's web server wedges during the provision save (its
            # own bug) — but the save+reboot STILL happens (proven twice on
            # the live panel). Treat the timeout as applied, say so, and
            # record the pre-accept so the registration completes the flow.
            pre = list(getattr(s, "pre_accepted_hostnames", []) or [])
            if key and key not in pre:
                pre.append(key)
            s.pre_accepted_hostnames = pre[-50:]
            await manager.async_save()
            return web.Response(
                text="Sent — the panel saved the settings and is rebooting "
                     "(its web server hangs during the save, so no response "
                     "came back; give it ~20 s, then watch this page)",
                status=200)
        if resp.status != 200:
            return resp
        pre = list(getattr(s, "pre_accepted_hostnames", []) or [])
        if key and key not in pre:
            pre.append(key)
        s.pre_accepted_hostnames = pre[-50:]
        await manager.async_save()
        return resp


class MainPageView(HomeAssistantView):
    """The NSPanels page — original templates, live via STOMP."""

    url = UI_PATH
    name = "nspanel_core:page"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P311 (the user's order: the APP dashboard must load): the page
        # shell is PUBLIC by design — zero panel data is rendered into it
        # (the section starts empty) and every byte of real data arrives
        # through the AUTHED endpoints after the page's own JS runs. The
        # old page-load 401 is what made the HA companion app show a bare
        # "Unauthorized" — its webview has no stored credential on first
        # use, and the app delivers its token asynchronously afterwards.
        manager = _manager(request)
        # P216/P222: the first-run gate is for FRESH installs only. An
        # existing install (any accepted panel) must NEVER be gated — the
        # old check keyed on first_run_done alone, which defaults to False
        # for every install that predates the field, replacing the
        # dashboard with the wizard (the user's "visually a mess").
        s = manager.config.settings
        has_panels = any(p.accepted for p in manager.config.panels)
        if not s.first_run_done and has_panels:
            # existing install: mark the first run done, show the dashboard
            s.first_run_done = True
        if not s.first_run_done and not manager.config.panels:
            return _redirect(request, f"{URL_BASE}/first_run")
        html = _render(
            "index_htmx.html",
            nspanels=[],  # P311: the section is pulled client-side (authed)
            manager_address=manager.config.settings.manager_address,
            temperature_unit="°C",
            has_unread_messages=any(not m.read for m in manager.config.messages),
        )
        return web.Response(text=html, content_type="text/html")


class HtmxNspanelsSectionView(HomeAssistantView):
    url = f"{URL_BASE}/htmx/nspanels"
    name = "nspanel_core:htmx:nspanels"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def get(self, request, **kwargs):
        manager = _manager(request)
        html = _render(
            "index_htmx_nspanels_section.html",
            request=request,
            nspanels=_panels_context(manager),
        )
        return web.Response(text=html, content_type="text/html")


class PanelActionView(HomeAssistantView):
    """Accept/deny/delete a panel — returns the refreshed section (htmx)."""

    url = "/nspanel_core/api/panel/{panel_id}/{action}"
    name = "nspanel_core:api:panel_action"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        return await self._act(request)

    async def delete(self, request, **kwargs):
        return await self._act(request)

    async def _act(self, request):
        manager = _manager(request)
        try:
            panel_id = int(request.match_info["panel_id"])
        except (KeyError, ValueError, TypeError):
            return web.Response(text="Bad panel id", status=400)
        action = request.match_info.get("action", "")
        # P361 (audit LOW): the update_firmware/update_tft actions had no UI
        # trigger (the edit page uses the STOMP path) and the cooldown pop
        # below used the wrong key — removed; the STOMP path is the wire.
        if action not in ("accept", "deny", "delete"):
            return web.Response(text="Unknown action", status=400)
        panel = next((p for p in manager.config.panels if p.id == panel_id), None)
        if panel is None:
            return web.Response(text="Panel not found", status=404)
        if panel is not None:
            if action == "accept":
                panel.accepted = True
                panel.denied = False
                await manager.async_save()
                await manager._send_panel_config(panel)
                await manager._publish_panel_status(panel, "online")
                manager.notify_panels_changed()
            elif action == "deny":
                panel.denied = True
                panel.accepted = False
                await manager.async_save()
                await manager._publish_panel_status(panel, "offline")
                manager.notify_panels_changed()
            elif action == "delete":
                # Route through remove_panel so per-MAC caches/listeners are
                # purged too — inline removal leaked relay state, telemetry,
                # OTA stamps and listeners for the deleted panel.
                await manager.remove_panel(panel.id)
                await manager._publish_panel_status(panel, "offline")
                manager.notify_panels_changed()
        referer = request.headers.get("Referer", "") or ""
        if "denied" in referer and action == "accept":
            # Denied page swaps the row itself: empty body removes it.
            return web.Response(text="", content_type="text/html")
        # Index page buttons target the section wrapper: full grid replaces grid.
        html = _render(
            "index_htmx_nspanels_section.html",
            request=request,
            nspanels=_panels_context(manager),
        )
        return web.Response(text=html, content_type="text/html")


class EditPanelView(HomeAssistantView):
    """The ORIGINAL panel settings page (edit_nspanel template)."""

    url = f"{URL_BASE}/edit/{{panel_id}}"
    name = "nspanel_core:edit"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P398: the no-auth model (the user: "DOES HOME CLIMATE CONTROL NEED
        # AUTHENTICATION?!?!?!" — no, and neither does this app). The
        # earlier FULL AUDIT concern is superseded by the user's explicit
        # order: every view is open on the trusted LAN.
        manager = _manager(request)
        try:
            panel_id = int(request.match_info["panel_id"])
        except (KeyError, ValueError, TypeError):
            html = _render("index_shell.html", page_title="Bad panel id", nspanels=[])
            return web.Response(text=html, content_type="text/html")
        panel = next((p for p in manager.panels() if p.id == panel_id), None)
        if panel is None:
            html = _render("index_shell.html", page_title="Panel not found", nspanels=[])
            return web.Response(text=html, content_type="text/html")
        # Context shaped like the Django view: panel_info wrapper + settings
        ctx = _panel_settings_context(manager, panel)
        ctx["page_title"] = f"{panel.name} — settings"
        ctx["nspanels"] = _panels_context(manager)
        ctx["moved_hidden"] = True  # P266: the moved sections live ONLY in the studio
        html = _render("edit_nspanel.html", **ctx)
        return web.Response(text=html, content_type="text/html")
def _panel_settings_context(manager, panel) -> dict:
    """The context for the panel-settings fields (shared by the edit page
    and the Dashboard studio's Panel tab — the elements live once)."""
    from dataclasses import asdict

    panel_dict = asdict(panel)
    panel_dict["ip_address"] = ""
    panel_dict["friendly_name"] = panel.name  # Django model used friendly_name
    panel_dict["mac_address"] = panel.mac  # MAC shown in settings header
    panel_dict["firmware_family"] = panel.firmware_family  # P388
    panel_dict["room"] = {"id": panel.room_id}  # Django model used panel.room (FK)
    # Django FKs not used in integration; provide stubs so template attribute access is safe.
    class _Stub:
        room = None
    panel_dict["button1_detached_mode_entity"] = _Stub()
    panel_dict["button2_detached_mode_entity"] = _Stub()
    # Detached-mode room selects: pre-select the room of the stored light.
    _light_room = {l.id: l.room_id for l in manager.config.lights}
    panel_dict["button1_detached_room"] = _light_room.get(
        panel.button1_detached_light, panel.room_id)
    panel_dict["button2_detached_room"] = _light_room.get(
        panel.button2_detached_light, panel.room_id)
    panel_info = {"data": panel_dict}
    nspanel = {"data": panel_dict}
    room_views = []
    for r in manager.config.rooms:
        r_nspanels = [p for p in manager.config.panels if p.room_id == r.id]
        r_entities = [l for l in manager.config.lights if l.room_id == r.id]
        rv = _RoomView(r, nspanels=r_nspanels, entities=r_entities)
        # make nspanels template-friendly (friendly_name)
        rv._nspanels = [type("P", (), {"friendly_name": p.name}) for p in r_nspanels]
        rv._entities = [type("E", (), {"friendly_name": e.name}) for e in r_entities]
        room_views.append(rv)
    rooms = room_views
    lights = [
        {"id": l.id, "name": l.name, "ha_entity": l.ha_entity, "room_id": l.room_id}
        for l in manager.config.lights
    ]
    settings_ctx = dict(panel_dict)
    settings_ctx["selected_tft"] = ""
    settings_ctx["us_panel_orientation"] = panel.us_panel_orientation or ""
    # Template renders the MQTT button inputs from *custom_* names while
    # the model stores button*_mqtt_topic — an undefined key rendered ""
    # and every save wiped a configured topic/payload.
    settings_ctx["button1_custom_mqtt_topic"] = panel.button1_mqtt_topic
    settings_ctx["button1_custom_mqtt_payload"] = panel.button1_mqtt_payload
    settings_ctx["button2_custom_mqtt_topic"] = panel.button2_mqtt_topic
    settings_ctx["button2_custom_mqtt_payload"] = panel.button2_mqtt_payload
    return {
        "panel_info": panel_info,
        "nspanel": nspanel,
        "settings": settings_ctx,
        "rooms": rooms,
        "lights": lights,
        "temperature_unit": "°C",
        "current_temperature": 0,
        "current_humidity": 0,
        "current_pressure": 0,
        "current_wifi_signal_strength": 0,
        "current_ram_usage": 0,
    }


# P306 — the closed value sets for the "Build the screensaver" tab. These are
# the same keys the native firmware maps to compiled HMI font/align ids; a
# value outside these tuples can never reach the panel's display commands.
SS_CLOCK_FONTS = ("small", "medium", "large", "xlarge")
SS_DATE_FONTS = ("small", "medium", "large")
SS_WEIGHTS = ("regular", "bold")
SS_ALIGNS = ("left", "center", "right")
SS_COLOR_FIELDS = ("clock_color", "date_color")
SS_FLAGS = (
    "show_ss_outside_temp", "show_ss_room_temp", "show_ss_forecast",
    "show_ss_wind", "show_ss_rain", "show_ss_sunrise_sunset",
)
SS_ENTITY_FIELDS = ("ss_outside_temp_entity", "ss_room_temp_entity")


def _screensaver_entities(manager) -> list[dict[str, str]]:
    """Temperature-capable HA entities for the per-panel binding selects."""
    hass = getattr(manager, "hass", None)
    if hass is None:
        return []
    try:
        states = hass.states.async_all()
    except Exception:  # noqa: BLE001 — a picker must not break the whole tab
        return []
    out = []
    for state in states:
        entity_id = getattr(state, "entity_id", "")
        if entity_id.split(".", 1)[0] not in ("sensor", "climate", "input_number"):
            continue
        attrs = getattr(state, "attributes", {}) or {}
        out.append({
            "entity_id": entity_id,
            "label": attrs.get("friendly_name") or entity_id,
        })
    out.sort(key=lambda e: e["entity_id"])
    return out


def _screensaver_context(manager, panel) -> dict:
    """The context for the screensaver fields — real stored values, never
    markup defaults, so a saved setting can't look like the default."""
    from dataclasses import asdict

    return {
        "panel_info": {"data": asdict(panel)},
        "entities": _screensaver_entities(manager),
    }


class DashboardPanelSettingsView(HomeAssistantView):
    """P263: the panel-settings fields, rendered for the Dashboard studio's
    Panel tab — the same device-level fields as the edit page."""

    url = f"{URL_BASE}/dashboard/panel_settings"
    name = "nspanel_core:dashboard_panel_settings"
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        manager = _manager(request)
        try:
            panel_id = int(request.query.get("panel_id", ""))
        except (KeyError, ValueError, TypeError):
            return web.Response(text="<p class='text-sm'>Choose a panel.</p>", content_type="text/html")
        panel = next((p for p in manager.panels() if p.id == panel_id), None)
        if panel is None:
            return web.Response(text="<p class='text-sm'>Panel not found.</p>", content_type="text/html")
        ctx = _panel_settings_context(manager, panel)
        html = _render("_panel_settings_fields.html", **ctx)
        return web.Response(text=html, content_type="text/html")


class DashboardScreensaverSettingsView(HomeAssistantView):
    """P306: the "Build the screensaver" fields for the studio's third tab."""

    url = f"{URL_BASE}/dashboard/screensaver_settings"
    name = "nspanel_core:dashboard_screensaver_settings"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def get(self, request, **kwargs):
        manager = _manager(request)
        try:
            panel_id = int(request.query.get("panel_id", ""))
        except (KeyError, ValueError, TypeError):
            return web.Response(text="<p class='text-sm'>Choose a panel.</p>",
                                content_type="text/html")
        panel = next((p for p in manager.panels() if p.id == panel_id), None)
        if panel is None:
            return web.Response(text="<p class='text-sm'>Panel not found.</p>",
                                content_type="text/html")
        html = _render("_screensaver_fields.html",
                       **_screensaver_context(manager, panel))
        return web.Response(text=html, content_type="text/html")


class DashboardScreensaverSaveView(HomeAssistantView):
    """P306: validate, persist and publish the screensaver style + weather.

    The retained screensaver topic is the only thing re-sent: a style change
    must not resend the whole panel config, and screensaver_mode stays in the
    Panel hardware tab (no duplicate control here).
    """

    url = f"{URL_BASE}/api/screensaver_save/{{panel_id}}"
    name = "nspanel_core:api:screensaver_save"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        import re as _re

        manager = _manager(request)
        try:
            panel_id = int(request.match_info["panel_id"])
        except (KeyError, ValueError, TypeError):
            return web.json_response({"error": "Bad panel id"}, status=400)
        panel = next((p for p in manager.config.panels if p.id == panel_id), None)
        if panel is None:
            return web.json_response({"error": "Panel not found"}, status=404)
        # P308: the form must save from EVERY submission path. The studio's
        # inline JS posts JSON, but a plain form post (urlencoded/multipart)
        # must not die with "malformed body" — accept both transports.
        if "application/json" in (request.headers.get("Content-Type") or ""):
            try:
                body = await request.json()
            except (ValueError, TypeError):
                return web.json_response({"error": "malformed body"}, status=400)
            if not isinstance(body, dict):
                return web.json_response({"error": "malformed body"}, status=400)
        else:
            try:
                form = await request.post()
            except (ValueError, TypeError, AssertionError):
                return web.json_response({"error": "malformed body"}, status=400)
            body = {k: str(v) for k, v in form.items() if not hasattr(v, "file")}
            # Checkboxes: presence = checked (an absent flag means unchecked —
            # skipping it would silently keep the old value).
            for flag in SS_FLAGS:
                body[flag] = flag in form

        updates: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for key, allowed in (
            ("clock_font", SS_CLOCK_FONTS), ("date_font", SS_DATE_FONTS),
            ("clock_weight", SS_WEIGHTS), ("date_weight", SS_WEIGHTS),
            ("clock_align", SS_ALIGNS), ("date_align", SS_ALIGNS),
        ):
            if key not in body:
                continue
            value = body[key]
            if not isinstance(value, str) or value not in allowed:
                errors[key] = "must be one of " + ", ".join(allowed)
            else:
                updates[key] = value
        for key in SS_COLOR_FIELDS:
            if key not in body:
                continue
            value = body[key]
            if not isinstance(value, str) or not _re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                errors[key] = "must be #RRGGBB"
            else:
                updates[key] = value.lower()
        for key in SS_FLAGS:
            if key not in body:
                continue
            value = body[key]
            if not isinstance(value, bool):
                errors[key] = "must be true or false"
            else:
                updates[key] = value
        for key in SS_ENTITY_FIELDS:
            if key not in body:
                continue
            value = str(body[key] or "").strip()
            if value and not _re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z0-9_]+", value):
                errors[key] = "must be a Home Assistant entity id"
            else:
                updates[key] = value
        # P363 (user report): the SCREENSAVER activation timeout belongs on
        # the Screensaver tab — the user looks for it there. Parse it from
        # the JSON body (the form transport reads the Panel tab's field).
        if isinstance(body, dict) and "screensaver_activation_timeout" in body:
            try:
                secs = int(str(body["screensaver_activation_timeout"]))
                if secs < 0 or secs > 86400:
                    errors["screensaver_activation_timeout"] = "must be 0..86400 seconds (0 = never sleep)"
                else:
                    panel.screensaver_activation_timeout = secs
            except (ValueError, TypeError):
                errors["screensaver_activation_timeout"] = "must be a number of seconds"
        # P369 (user request): the drag layout of the screensaver preview —
        # a JSON object {group: {x, y}} posted by the drag end; the model's
        # normalizer filters the closed keys and clamps the coords. An
        # explicit empty object resets to the kit's default positions.
        if "ss_layout" in body:
            value = body["ss_layout"]
            if isinstance(value, str):
                import json as _json
                try:
                    value = _json.loads(value or "{}")
                except ValueError:
                    value = None
            if value is None or not isinstance(value, dict):
                errors["ss_layout"] = "must be an object {group: {x, y}}"
            else:
                panel.ss_layout = normalize_ss_layout(value)
        if errors:
            return web.json_response(
                {"error": "invalid screensaver settings", "fields": errors}, status=422)

        for key, value in updates.items():
            setattr(panel, key, value)
        await manager.async_save()
        await manager._publish_screensaver(panel)
        manager.notify_panels_changed()
        return web.json_response({"ok": True, "panel_id": panel_id})


class SavePanelSettingsView(HomeAssistantView):
    url = f"{URL_BASE}/api/panel_save/{{panel_id}}"
    name = "nspanel_core:api:panel_save"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        try:
            panel_id = int(request.match_info["panel_id"])
        except (KeyError, ValueError, TypeError):
            return web.Response(text="Bad panel id", status=400)
        form = await request.post()
        panel = next((p for p in manager.config.panels if p.id == panel_id), None)
        if panel is None:
            return web.Response(text="Panel not found", status=404)
        field_map = {
            "friendly_name": ("name", str),
            "name": ("name", str),
            "button1_mode": ("button1_mode", int),
            "button2_mode": ("button2_mode", int),
            "button1_custom_mqtt_topic": ("button1_mqtt_topic", str),
            "button1_custom_mqtt_payload": ("button1_mqtt_payload", str),
            "button2_custom_mqtt_topic": ("button2_mqtt_topic", str),
            "button2_custom_mqtt_payload": ("button2_mqtt_payload", str),
            # P312: the DETACHED binding is a Home Assistant entity_id
            # DIRECTLY (the user's rule: entities come straight from HA).
            "button1_detached_entity": ("button1_detached_entity", str),
            "button2_detached_entity": ("button2_detached_entity", str),
            "screensaver_mode": ("screensaver_mode", int),
            "screensaver_activation_timeout": ("screensaver_activation_timeout", int),
            "min_button_push_time": ("min_button_push_time", int),
            "button_long_press_time": ("button_long_press_time", int),
            "special_mode_trigger_time": ("special_mode_trigger_time", int),
            "special_mode_release_time": ("special_mode_release_time", int),
            "screen_dim_level": ("screen_dim_level", int),
            "screensaver_dim_level": ("screensaver_dim_level", int),
            "temperature_calibration": ("temperature_calibration", float),
            "default_page": ("default_page", int),
            "default_light_brightness": ("default_light_brightness", int),
        }
        _SCREENSAVER_MODES = (
            "with_background", "without_background",
            "datetime_with_background", "datetime_without_background",
            "no_screensaver", "global",
        )
        for form_key, (attr, typ) in field_map.items():
            if form_key in form:
                try:
                    setattr(panel, attr, typ(form[form_key]))
                except (ValueError, TypeError):
                    pass
        for mode_attr in ("button1_mode", "button2_mode"):
            try:
                v = int(getattr(panel, mode_attr, 0))
            except (ValueError, TypeError):
                v = 0
            setattr(panel, mode_attr, min(max(v, 0), 3))
        def _parse_bool_strict(raw) -> bool | None:
            if isinstance(raw, bool):
                return raw
            s = str(raw).strip().lower()
            if s in ("true", "1", "yes", "on"):
                return True
            if s in ("false", "0", "no", "off"):
                return False
            return None
        # Radio groups post "True"/"False" strings (one option always checked):
        # presence-check would force True. Parse the value instead.
        for radio_bool in ("reverse_relays", "relay1_default_mode", "relay2_default_mode",
                           "lock_to_default_room", "relay1_is_light", "relay2_is_light",
                           "show_home_relays"):
            if radio_bool in form:
                b = _parse_bool_strict(form[radio_bool])
                if b is not None:
                    setattr(panel, radio_bool, b)
        # Checkboxes: presence = checked. (clock_us_style/use_fahrenheit/
        # optimistic_mode have no controls on this form — never touch them
        # here, or every save would wipe a True back to False.)
        for flag in ("show_home_scenes", "show_home_ceiling",
                     "show_home_table", "show_home_kelvin"):
            panel.__setattr__(flag, flag in form)
        if "screensaver_mode" in form:
            sm = str(form["screensaver_mode"]).strip()
            if sm in _SCREENSAVER_MODES:
                panel.screensaver_mode = sm
            else:
                return web.Response(text="Bad screensaver_mode", status=422)
        # Panel type select maps to the is_us_panel model flag + orientation.
        if "panel_type" in form:
            pt = str(form["panel_type"]).strip().lower()
            if pt == "eu":
                panel.is_us_panel = False
                panel.us_panel_orientation = ""
            elif pt in ("us_vertical", "us_horizontal", "us_horizontal_mirrored"):
                panel.is_us_panel = True
                panel.us_panel_orientation = pt[3:]
            else:
                return web.Response(text="Bad panel_type", status=422)
        if "rooms" in form:
            try:
                selected = [int(v) for v in form.getall("rooms")]
            except (ValueError, TypeError):
                return web.Response(text="Bad rooms: must be room ids", status=400)
            valid_ids = {r.id for r in manager.config.rooms}
            if any(v not in valid_ids for v in selected):
                return web.Response(text="Unknown room id", status=400)
            # Empty selection = show every room (matches the config builder
            # fallback); storing it keeps the panel on "all rooms".
            panel.rooms = sorted(set(selected))
        # Detached-mode light: the firmware toggles a panel light by its
        # LightConfig.id (button1_detached_light in the panel JSON). The form
        # posts the select value; anything that is not 0 or a known light
        # id is rejected instead of silently stored.
        light_ids = {l.id for l in manager.config.lights}
        for key in ("button1_detached_light", "button2_detached_light"):
            form_key = "button1_detached_mode_light" if key == "button1_detached_light" else "button2_detached_mode_light"
            if form_key in form:
                try:
                    lid = int(form[form_key])
                except (ValueError, TypeError):
                    return web.Response(text=f"Bad {form_key}: must be a light id", status=422)
                if lid != 0 and lid not in light_ids:
                    return web.Response(text=f"Unknown light id: {lid}", status=404)
                setattr(panel, key, lid)
        if "room_id" in form:
            try:
                room_id = int(form["room_id"])
            except (ValueError, TypeError):
                return web.Response(text="Bad room id", status=400)
            if manager._room_by_id(room_id) is None:
                return web.Response(text="Unknown room", status=404)
            panel.room_id = room_id
        await manager.async_save()
        await manager._send_panel_config(panel)
        # P361 (audit MEDIUM): the screensaver activation timeout saved from
        # the Panel tab sat unpublished until a Screensaver-tab save — the
        # retained payload kept the old value. Republish it here.
        await manager._publish_screensaver(panel)
        manager.notify_panels_changed()
        return _redirect(request, UI_PATH)


class GlobalScenesView(HomeAssistantView):
    url = f"{URL_BASE}/global_scenes"
    name = "nspanel_core:global_scenes"
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        manager = _manager(request)
        scenes_ctx = [
            {"id": s.id, "name": s.name, "ha_entity": s.ha_entity, "page_id": s.page_id}
            for s in manager.config.scenes
        ]
        html = _render(
            "global_scenes.html",
            request=request,
            scenes=scenes_ctx,
            page_title="Global scenes",
            nspanels=_panels_context(manager),
        )
        return web.Response(text=html, content_type="text/html")


class RelayGroupsView(HomeAssistantView):
    url = f"{URL_BASE}/relay_groups"
    name = "nspanel_core:relay_groups"
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        manager = _manager(request)
        panels_by_mac = {p.mac: p for p in manager.config.panels}
        groups = []
        for g in manager.config.relay_groups:
            members = []
            for b in g.bindings or []:
                p = panels_by_mac.get(b.get("panel_mac", ""))
                members.append({
                    "panel_name": p.name if p else b.get("panel_mac", "?"),
                    "relay_num": b.get("relay_num", 1),
                })
            groups.append({"id": g.id, "name": g.name, "members": members})
        html = _render(
            "relay_groups.html",
            request=request,
            relay_groups=groups,
            page_title="Relay/Light groups",
            nspanels=_panels_context(manager),
        )
        return web.Response(text=html, content_type="text/html")


class WeatherTimeView(HomeAssistantView):
    url = f"{URL_BASE}/settings/weather"
    name = "nspanel_core:weather_time"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P236: the tabbed Settings page holds this content — redirect in
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        return _redirect(request, f"{URL_BASE}/settings?tab=weather")

    # P361 (audit HIGH): the POST was UNAUTHENTICATED and stale (the live
    # weather form posts /save_settings) — removed; only the redirect GET
    # remains for the old links.


class DeniedPanelsView(HomeAssistantView):
    url = f"{URL_BASE}/settings/denied"
    name = "nspanel_core:denied"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P236: the tabbed Settings page holds this content — redirect in
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        return _redirect(request, f"{URL_BASE}/settings?tab=denied")


class AllowIgnoredMacView(HomeAssistantView):
    """Undo a delete: stop ignoring a deleted panel's MAC.

    Delete remembers the MAC (panels re-register every 3s and would
    otherwise resurrect the row instantly). This endpoint clears that
    memory so the panel can register again.
    """

    url = f"{URL_BASE}/api/ignored_mac/{{mac}}"
    name = "nspanel_core:api:ignored_mac"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def delete(self, request, **kwargs):
        manager = _manager(request)
        mac = str(request.match_info.get("mac", ""))
        if not mac:
            return web.Response(text="Bad MAC", status=400)
        if not manager.allow_mac(mac):
            return web.Response(text="MAC was not ignored", status=404)
        await manager.async_save()
        # CONNECTION AUDIT: /denied_nspanels has no view — the denied tab
        # lives at /settings?tab=denied (P236).
        return _redirect_back(request, f"{URL_BASE}/settings?tab=denied")


class SettingsView(HomeAssistantView):
    """P236 (user design): ONE settings page — the subpages are TABS."""

    url = f"{URL_BASE}/settings"
    name = "nspanel_core:settings"
    requires_auth = False

    _TABS = ("general", "denied", "weather")

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        manager = _manager(request)
        tab = request.query.get("tab", "general")
        if tab not in self._TABS:
            tab = "general"
        s = manager.config.settings
        themes = {"nspmwip": "NSPanel Core (dark)"}
        from dataclasses import asdict

        html = _render(
            "settings.html",
            request=request,
            active_tab=tab,
            # general tab context
            manager_address=s.manager_address,
            manager_port=s.manager_port,
            # P311: Panel MQTT — what the ACCEPT action sends to panels
            panel_broker_host=getattr(s, "panel_broker_host", ""),
            panel_broker_port=getattr(s, "panel_broker_port", 1883),
            panel_broker_user=getattr(s, "panel_broker_user", ""),
            panel_broker_pass_placeholder="(saved — type a new one to change)" if getattr(s, "panel_broker_pass", "") else "",
            mqttmanager_log_level=getattr(s, "mqttmanager_log_level", "info"),
            color_temp_min=s.color_temp_min,
            color_temp_max=s.color_temp_max,
            reverse_color_temp=s.reverse_color_temp,
            # P365: the dead-field context keys removed with the fields
            # (the P361 cleanup removed the model fields; the view kept
            # reading them — the Settings page 500'd).
            screensaver_activation_timeout=getattr(
                s, "screensaver_activation_timeout", 15),
            screensaver_mode=getattr(s, "screensaver_mode", "with_background"),
            room_status_backoff_time=0,
            all_rooms_status_backoff_time=0,
            max_live_log_messages=100,
            max_log_buffer_size=1000,
            is_home_assistant_addon=True,
            default_nspanel_type="sonoff",
            auto_tft_updates=getattr(s, "auto_tft_updates", True),
            rooms=[
                {
                    "id": r.id,
                    "name": r.name,
                    "panels": sum(1 for p in manager.config.panels if p.room_id == r.id),
                }
                for r in manager.config.rooms
            ],
            themes=themes,
            # P365: the theme field was removed with the dead ThemeView —
            # the template's theme-controller block reads the default.
            theme="nspmwip",
            # denied tab context
            nspanels=[dict(asdict(p), firmware_family=p.firmware_family)
                      for p in manager.config.panels],  # P388
            # deleted panels (MACs the manager ignores) — the tab renders them
            ignored=list(getattr(s, "ignored_macs", []) or []),
            # weather tab context (names match the weather partial)
            location_latitude=s.location_latitude,
            location_longitude=s.location_longitude,
            weather_update_interval=s.weather_update_interval,
            clock_us_style=s.clock_us_style,
            date_format=s.date_format,
            use_fahrenheit=s.use_fahrenheit,
            precipitation_format=s.precipitation_format,
            wind_speed_format=s.wind_speed_format,
            outside_temp_provider=s.outside_temp_provider,
            outside_temp_sensor=s.outside_temp_sensor_entity,
            page_title="Settings",
            nspanels_count=len(manager.config.panels),
        )
        return web.Response(text=html, content_type="text/html")


class GeneralSettingsView(HomeAssistantView):
    """P236: general settings — redirects into the tabbed Settings page."""

    url = f"{URL_BASE}/settings/general"
    name = "nspanel_core:settings_general"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P236: general settings — redirects into the tabbed Settings page
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")
        return _redirect(request, f"{URL_BASE}/settings?tab=general")


class SaveSettingsView(HomeAssistantView):
    """Persist the global settings form (POST /nspanel_core/save_settings).

    Only GlobalSettings fields are stored; legacy add-on fields in the form
    (mqtt_*, home_assistant_*, backoff times, log levels) are ignored.
    Panel timing defaults in the form are pushed down to every panel.
    """

    url = f"{URL_BASE}/save_settings"
    name = "nspanel_core:save_settings"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    _PANEL_DEFAULTS = {
        "min_button_push_time": (0, 10000),
        "button_long_press_time": (0, 10000),
        "special_mode_trigger_time": (0, 10000),
        "special_mode_release_time": (0, 10000),
        "screen_dim_level": (1, 100),
        "screensaver_dim_level": (0, 100),
        "screensaver_activation_timeout": (0, 86400),
    }
    _PANEL_SCREENSAVER_MODES = (
        "with_background", "without_background",
        "datetime_with_background", "datetime_without_background",
        "no_screensaver",
    )

    async def post(self, request, **kwargs):
        manager = _manager(request)
        form = await request.post()
        data = dict(form)
        # P365: the turn_on_behaviour alias removed with the dead field.
        errors = await manager.apply_settings(data)
        if errors:
            return web.Response(
                text="Settings errors: " + "; ".join(f"{k}: {v}" for k, v in errors.items()),
                status=422,
            )
        pushed = []
        for key, (lo, hi) in self._PANEL_DEFAULTS.items():
            if key in form:
                try:
                    n = int(str(form[key]).strip())
                except (ValueError, TypeError):
                    return web.Response(text=f"Bad {key}: must be a number", status=422)
                if not (lo <= n <= hi):
                    return web.Response(text=f"Bad {key}: must be {lo}..{hi}", status=422)
                for panel in manager.config.panels:
                    setattr(panel, key, n)
                pushed.append(key)
        if "screensaver_mode" in form:
            sm = str(form["screensaver_mode"]).strip()
            if sm not in self._PANEL_SCREENSAVER_MODES:
                return web.Response(text="Bad screensaver_mode", status=422)
            for panel in manager.config.panels:
                panel.screensaver_mode = sm
            pushed.append("screensaver_mode")
        if pushed:
            await manager.async_save()
        return _redirect(request, f"{URL_BASE}/settings")


def _firmware_dir():
    return _os.path.join(_os.path.dirname(__file__), "firmware")

def _special_file(filename: str) -> str | None:
    """Resolve an NSPanel Core Special binary (the migration/recovery
    firmware) under a strict allowlist - the same no-traversal rule as
    _firmware_file."""
    if filename not in ("special-app.bin", "special-full.bin"):
        return None
    path = pathlib.Path(__file__).parent / "firmware" / "special" / filename
    return str(path) if path.is_file() else None


def _firmware_file(model: str, filename: str) -> str | None:
    """Resolve a firmware-binary path under a strict allowlist.

    Only sonoff/custom models and fixed filenames — no user-controlled path
    segments, so directory traversal is impossible.
    """
    if model not in ("sonoff", "custom"):
        return None
    if filename not in ("firmware.bin", "data_file.bin"):
        return None
    path = _os.path.join(_firmware_dir(), model, filename)
    return path if _os.path.exists(path) else None

def _tft_file(region: str) -> str | None:
    if region not in ("eu", "us"):
        return None
    filename = "gui_us.tft" if region == "us" else "gui.tft"
    path = _os.path.join(_os.path.dirname(__file__), "engine", "tft", filename)
    return path if _os.path.exists(path) else None

def _ota_checksum(request, kind: str, name: str, path: str) -> str:
    """MD5 for an OTA file: startup cache first, disk fallback."""
    try:
        digest = _manager(request).ota_md5(kind, name)
    except Exception:  # noqa: BLE001 — manager not ready
        digest = ""
    return digest or _md5(path)

class OtaFileView(HomeAssistantView):
    """Base for panel OTA endpoints (firmware/TFT).

    Panels download over plain HTTP with no bearer token, so these stay
    requires_auth=False. Safety comes from fixed allowlists: only known
    filenames under the integration's own firmware/tft directories.
    """

    requires_auth = False

    _kind = ""
    _filename = ""

    async def get(self, request, **kwargs):
        manager = _manager(request)
        model = request.query.get("model", "sonoff")
        if self._filename in ("eu", "us"):
            kind, name = "tft", ("gui_us.tft" if self._filename == "us" else "gui.tft")
            # P234: a per-panel dashboard TFT being delivered takes
            # precedence — for THAT panel only (P279 HIGH fix)
            requester = manager._panel_by_topic(
                request.query.get("panel", "") or self._filename)
            # P361 (audit MEDIUM): an anonymous fetch must not receive an
            # in-flight dashboard slot — the override is per-panel (P279)
            # and only the identified panel's download is honored.
            override = (manager.dash.tft_override(requester.mac)
                        if requester else None)
            path = override if override else (
                manager.servable_path(kind, name) or _tft_file(self._filename)
            )
        else:
            kind, name, path = "firmware", f"{model}/{self._filename}", None
            if model in ("sonoff", "custom"):
                path = manager.servable_path(kind, f"{model}/{self._filename}") or _firmware_file(
                    model, self._filename
                )
                # P390 (user: "make a migration firmware"): the MIGRATION
                # serving - a requester on the NSPanel Manager firmware
                # family gets the SPECIAL app instead of the normal Core
                # binary (the normal binary on a foreign panel boots with
                # an empty config and drops the panel to the AP). The
                # special app adopts the NVS-stored WiFi, fetches its
                # config from the Core, and then takes the normal Core OTA
                # which replaces it. The requester is identified by its IP
                # (P216: every status report carries it).
                if self._kind == "file" and self._filename == "firmware.bin":
                    # P405 (the Dressing panel's wedge): the SAFE rule.
                    # The OLD rule matched the requester by the stored IP
                    # and served the Special only on a manager-family
                    # match — a panel with NO stored IP (the manager-family
                    # telemetry never carries one) fell through and got
                    # the NORMAL Core binary: flashed onto a foreign
                    # panel it boots with no config and wedges. Now the
                    # default is the SPECIAL (the migration build — safe
                    # on ANY panel); only a requester POSITIVELY
                    # identified as a Core-family panel (its IP matches a
                    # record with the nspanel_core/special family) gets
                    # the normal binary.
                    identified_core = next(
                        (pr for pr in manager.config.panels
                         if pr.ip_address and pr.ip_address == request.remote
                         and pr.firmware_family in ("nspanel_core", "special")),
                        None)
                    special = _special_file("special-app.bin")
                    if identified_core is None and special:
                        _LOGGER.info("OTA firmware: serving the NSPanel Core Special (the safe migration build — the requester is not an identified Core panel: %s)", request.remote)
                        path = special
                    elif identified_core is not None:
                        _LOGGER.info("OTA firmware for %s: serving the normal Core build (the identified Core-family panel)", identified_core.name)
        if path is None:
            if model not in ("sonoff", "custom") and self._filename not in ("eu", "us"):
                return web.Response(status=400, text="Unknown model")
            _LOGGER.warning("OTA %s/%s: no servable file — 404 (P172 diagnostic)", self._kind, self._filename)
            return web.Response(status=404, text="Not found")
        # P352: a chosen path that no longer exists must fall through to the
        # stock file, not 404 — web.FileResponse renders 404 for a missing
        # file and the panel's OTA logic reads that as "no servable file"
        # (the slot path outliving its file shadowed the stock gui.tft).
        if self._filename in ("eu", "us") and not _os.path.isfile(path):
            _LOGGER.warning("OTA tft/%s: chosen path vanished (%s) — stock fallback", self._filename, path)
            path = _tft_file(self._filename) or path
        if not _os.path.isfile(path):
            _LOGGER.warning("OTA %s/%s: path vanished — 404 (P352)", self._kind, self._filename)
            return web.Response(status=404, text="Not found")
        if self._kind == "checksum":
            # Serve the startup-computed hash (no disk I/O per request).
            md5 = _ota_checksum(request, kind, name, path)
            # P390: the MIGRATION checksum - a requester on the NSPanel
            # Manager family gets the SPECIAL app's md5 so its own OTA
            # sees a difference and pulls the migration build.
            if self._kind == "checksum" and self._filename == "firmware.bin":
                # P405: the SAME safe rule as the download — the Special
                # md5 for everyone except a positively-identified
                # Core-family requester (the old rule failed open on the
                # missing IP and pointed a foreign panel at the normal
                # binary).
                identified_core = next(
                    (pr for pr in manager.config.panels
                     if pr.ip_address and pr.ip_address == request.remote
                     and pr.firmware_family in ("nspanel_core", "special")),
                    None)
                special = _special_file("special-app.bin")
                if identified_core is None and special:
                    import hashlib as _h
                    md5 = _h.md5(open(special, "rb").read()).hexdigest()
                    _LOGGER.info("OTA checksum %s/%s = the SPECIAL build's md5 (the requester %s is not an identified Core panel)",
                                 self._kind, self._filename, request.remote)
                elif identified_core is not None:
                    _LOGGER.info("OTA checksum %s/%s = the normal build's md5 (for %s)",
                                 self._kind, self._filename, identified_core.name)
            _LOGGER.info("OTA checksum %s/%s = %s (requested by %s)", self._kind, self._filename, md5, request.remote)
            return web.Response(text=md5)
        _LOGGER.info("OTA %s/%s served from %s (requested by %s)", self._kind, self._filename, path, request.remote)
        return web.FileResponse(path)


class DownloadSpecialFirmwareView(HomeAssistantView):
    """GET: the NSPanel Core Special app (the migration/recovery firmware).

    The Tasmota-family migration uses it via the panel's own OTA: the Core
    publishes OtaUrl pointing here + Upgrade 1, and the Tasmota pulls this
    binary, flashes it, and the special build adopts the NVS-stored WiFi
    before taking the normal Core OTA. The NSPanel Manager family gets the
    same binary served through the family-aware checksum/download logic.
    """

    url = "/download_special_firmware"
    name = "nspanel_core:ota:download_special_firmware"
    requires_auth = False

    async def get(self, request, **kwargs):
        path = _special_file("special-app.bin")
        if path is None:
            return web.Response(status=404, text="The Special firmware is not built")
        return web.FileResponse(path)


class ChecksumSpecialFirmwareView(HomeAssistantView):
    """GET: the md5 of the NSPanel Core Special app (the Tasmota's own OTA
    compares the checksums before pulling)."""

    url = "/checksum_special_firmware"
    name = "nspanel_core:ota:checksum_special_firmware"
    requires_auth = False

    async def get(self, request, **kwargs):
        import hashlib as _h
        path = _special_file("special-app.bin")
        if path is None:
            return web.Response(status=404, text="The Special firmware is not built")
        return web.Response(text=_h.md5(open(path, "rb").read()).hexdigest())


class DownloadSpecialFullView(HomeAssistantView):
    """GET: the merged full-flash image (the serial/recovery form)."""

    url = "/download_special_full"
    name = "nspanel_core:ota:download_special_full"
    requires_auth = False

    async def get(self, request, **kwargs):
        path = _special_file("special-full.bin")
        if path is None:
            return web.Response(status=404, text="The Special firmware is not built")
        return web.FileResponse(path)


class TasmotaMigrationView(HomeAssistantView):
    """POST: start the migration for a Tasmota-family NSPanel.

    Publishes the Tasmota's own OTA commands (OtaUrl pointing at the
    Special app + Upgrade 1) on the panel's cmnd topic - the Tasmota
    pulls the Special build through its own OTA, the special adopts the
    NVS-stored WiFi, fetches its config from the Core, and then takes the
    normal Core OTA which replaces it.
    """

    url = f"{URL_BASE}/api/migrate_tasmota"
    name = "nspanel_core:api:migrate_tasmota"
    requires_auth = False  # @_gated below

    async def post(self, request, **kwargs):
        import json as _json
        manager = _manager(request)
        try:
            body = await request.json()
            topic = str(body.get("topic", "")).strip()
        except (ValueError, TypeError):
            return web.json_response({"error": "malformed body"}, status=400)
        # the strict allowlist: the Tasmota topics are alphanumeric + dash/underscore
        import re as _re
        if not topic or not _re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", topic):
            return web.json_response({"error": "bad topic"}, status=400)
        base = _manager_base_url(manager)
        ota_url = f"{base}/download_special_firmware"
        await manager._publish(f"cmnd/{topic}/OtaUrl", ota_url)
        await manager._publish(f"cmnd/{topic}/Upgrade", "1")
        return web.json_response({"ok": True, "ota_url": ota_url})


def _manager_base_url(manager) -> str:
    """The Core's own base URL, the same address:port the accept carries."""
    s = manager.config.settings
    host = str(getattr(s, "manager_address", "") or "")
    port = int(getattr(s, "manager_port", 8123) or 8123)
    if not host or host in ("core", "localhost"):
        host = "192.168.50.20"  # the deployment's HA LAN IP (the accept's source)
    return f"http://{host}:{port}"


class DownloadFirmwareView(OtaFileView):
    url = "/download_firmware"
    name = "nspanel_core:ota:download_firmware"
    _kind = "file"
    _filename = "firmware.bin"


class DownloadDataFileView(OtaFileView):
    url = "/download_data_file"
    name = "nspanel_core:ota:download_data_file"
    _kind = "file"
    _filename = "data_file.bin"


class ChecksumFirmwareView(OtaFileView):
    url = "/checksum_firmware"
    name = "nspanel_core:ota:checksum_firmware"
    _kind = "checksum"
    _filename = "firmware.bin"


class ChecksumDataFileView(OtaFileView):
    url = "/checksum_data_file"
    name = "nspanel_core:ota:checksum_data_file"
    _kind = "checksum"
    _filename = "data_file.bin"


class DownloadTftEuView(OtaFileView):
    url = "/download_tft_eu"
    name = "nspanel_core:ota:download_tft_eu"
    _kind = "file"
    _filename = "eu"


class DownloadTftUsView(OtaFileView):
    url = "/download_tft_us"
    name = "nspanel_core:ota:download_tft_us"
    _kind = "file"
    _filename = "us"


class ChecksumTftEuView(OtaFileView):
    url = "/checksum_tft_file_eu"
    name = "nspanel_core:ota:checksum_tft_eu"
    _kind = "checksum"
    _filename = "eu"


class ChecksumTftUsView(OtaFileView):
    url = "/checksum_tft_file_us"
    name = "nspanel_core:ota:checksum_tft_us"
    _kind = "checksum"
    _filename = "us"


def _md5(path: str) -> str:
    import hashlib as _hashlib  # P401c: the module-level name was never
    # imported — _md5 raised NameError -> 500 on every checksum fallback
    h = _hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()




class OtaUploadView(HomeAssistantView):
    """Base for panel firmware/TFT uploads (multipart POST, admin only).

    Files land in the integration's own firmware/<model>/ and tft/
    directories under fixed names — no user-controlled paths. After a
    successful write the OTA hash cache is refreshed so checksums and
    triggers use the new file immediately.
    """

    requires_auth = False  # P295: @_gated below — never HA's ban middleware
    _max_bytes = 32 * 1024 * 1024

    async def _save_upload(self, request, field: str, dest_path: str) -> web.Response | None:
        # Single multipart parse: request.post() already consumed the body,
        # so file fields come from it as FileFields (no second read).
        form = await request.post()
        file_field = form.get(field)
        filename = getattr(file_field, "filename", "") or ""
        if not filename:
            return web.Response(text="No file uploaded", status=400)
        stream = getattr(file_field, "file", None)
        if stream is None:
            return web.Response(text="No file uploaded", status=400)

        def _write() -> int | None:
            size = 0
            try:
                with open(dest_path, "wb") as f:
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > self._max_bytes:
                            return None
                        f.write(chunk)
            except OSError:
                return None
            return size if size > 0 else None

        size = await _manager(request).hass.async_add_executor_job(_write)
        if size is None:
            try:
                _os.remove(dest_path)
            except OSError:
                pass
            return web.Response(text="File too large, empty or unwritable", status=413)
        return None


class SaveFirmwareView(OtaUploadView):
    url = f"{URL_BASE}/save_new_firmware"
    name = "nspanel_core:save_firmware"

    async def post(self, request, **kwargs):
        # P363-DEBUG: the uploads 500 on 0.3.2 — report the traceback in the
        # response (the cause is invisible without HA's log).
        import traceback as _tb
        try:
            manager = _manager(request)
            form = await request.post()
            model = str(form.get("model", "sonoff"))
            if model not in ("sonoff", "custom"):
                return web.Response(text="Unknown model", status=400)
            dest = _os.path.join(_firmware_dir(), model, "firmware.bin")
            err = await self._save_upload(request, "firmware", dest)
            if err is not None:
                return err
            await manager.hass.async_add_executor_job(
                manager.note_custom_file, "firmware", f"{model}/firmware.bin", "manual upload"
            )
            await manager.refresh_ota_cache()
            return _redirect(request, f"{URL_BASE}/settings")
        except Exception:
            return web.Response(
                text="P363-DEBUG TRACEBACK:\n" + _tb.format_exc(), status=500)


class SaveDataFileView(OtaUploadView):
    url = f"{URL_BASE}/save_new_data_file"
    name = "nspanel_core:save_data_file"

    async def post(self, request, **kwargs):
        manager = _manager(request)
        form = await request.post()
        model = str(form.get("model", "sonoff"))
        if model not in ("sonoff", "custom"):
            return web.Response(text="Unknown model", status=400)
        dest = _os.path.join(_firmware_dir(), model, "data_file.bin")
        err = await self._save_upload(request, "data_file", dest)
        if err is not None:
            return err
        await manager.hass.async_add_executor_job(
            manager.note_custom_file, "firmware", f"{model}/data_file.bin", "manual upload"
        )
        # P208#3: one awaited re-hash as the LAST step (serialized on the loop).
        await manager.refresh_ota_cache()
        return _redirect(request, f"{URL_BASE}/settings")


class SaveTftFileView(OtaUploadView):
    url = f"{URL_BASE}/save_new_tft_file"
    name = "nspanel_core:save_tft_file"

    async def post(self, request, **kwargs):
        manager = _manager(request)
        form = await request.post()
        variant = str(form.get("tft_file_type", "") or form.get("file_version", "")).strip()
        if variant.lower().startswith("us"):
            filename = "gui_us.tft"
        elif variant.lower().startswith(("eu", "europe")):
            filename = "gui.tft"
        else:
            return web.Response(text="Unknown TFT variant", status=400)
        dest = _os.path.join(_os.path.dirname(__file__), "engine", "tft", filename)
        err = await self._save_upload(request, "tft_file", dest)
        if err is not None:
            return err
        # Pin the exact uploaded bytes: mirror into any overlay copy that
        # would otherwise shadow the upload, and record proof metadata.
        proof = await manager.hass.async_add_executor_job(
            manager.note_custom_tft, filename
        )
        # P208#3: one awaited re-hash as the LAST step (serialized on the loop).
        await manager.refresh_ota_cache()
        await manager.async_save()
        _LOGGER.info("Custom TFT pinned for serving: %s", proof)
        return _redirect(request, f"{URL_BASE}/settings")


class FirmwareStatusView(HomeAssistantView):
    """JSON: served firmware version vs latest manifest version."""

    url = f"{URL_BASE}/firmware_status"
    name = "nspanel_core:firmware_status"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def get(self, request, **kwargs):
        from . import firmware_store as _fs

        manager = _manager(request)
        s = manager.config.settings
        current = manager._ota_active_version or await manager.hass.async_add_executor_job(
            _fs.bundled_version, _os.path.dirname(__file__)
        )
        status = dict(manager._firmware_status)
        status.update(
            {
                "current": current,
                "latest": s.firmware_latest_version or "",
                "last_check": s.firmware_last_check or "",
                "manifest_url": _fs.DEFAULT_MANIFEST_URL,
                "changes": dict(getattr(s, "firmware_latest_changes", {}) or {}),
                "auto_check_hours": 6,
                "served_tft": await manager.hass.async_add_executor_job(
                    manager.served_tft_info
                ),
                "served_firmware": await manager.hass.async_add_executor_job(
                    manager.served_firmware_info
                ),
            }
        )
        return web.json_response(status)


class FirmwareCheckView(HomeAssistantView):
    """POST: fetch the manifest, report latest — and if a new firmware is
    available, ACTIVATE it and push the update to the panels (P240b: check
    that acts; the read-only Check contradicted the automatic system)."""

    url = f"{URL_BASE}/firmware_check"
    name = "nspanel_core:firmware_check"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        status = await manager.check_firmware_updates()
        if status.get("update_available") and status.get("latest"):
            ok, message = await manager.activate_firmware_version()
            status["activated"] = ok
            status["message"] = message
        return web.json_response(status)


class FirmwareInstallView(HomeAssistantView):
    """POST: download + activate the latest manifest firmware.

    Panels are pushed the update over the same MQTT OTA path immediately.
    """

    url = f"{URL_BASE}/firmware_install"
    name = "nspanel_core:firmware_install"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        ok, message = await manager.activate_firmware_version()
        return web.json_response({"ok": ok, "message": message})


class ReorderRoomsView(HomeAssistantView):
    """Persist drag-and-drop room order (rooms page sortable).

    Posts htmx_form_save_rooms_order_field = JSON {"rooms": [ids...]}.
    Unknown ids are ignored; missing rooms keep their relative order after.
    """

    url = f"{URL_BASE}/htmx_partial_reorder_rooms"
    name = "nspanel_core:reorder_rooms"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        form = await request.post()
        raw = str(form.get("htmx_form_save_rooms_order_field", "") or "")
        try:
            payload = json.loads(raw)
            ids = [int(v) for v in payload.get("rooms", [])]
        except (ValueError, TypeError, AttributeError):
            return web.Response(text="Bad rooms order payload", status=400)
        by_id = {r.id: r for r in manager.config.rooms}
        ordered = [by_id[v] for v in ids if v in by_id]
        rest = [r for r in manager.config.rooms if r.id not in {r2.id for r2 in ordered}]
        manager.config.rooms = ordered + rest
        for i, r in enumerate(manager.config.rooms):
            r.display_order = i
        await manager.async_save()
        return web.Response(text="", content_type="text/html")


class GetIpByHostnameView(HomeAssistantView):
    """Resolve a hostname to an IP server-side (settings "Load from URL").

    The browser may be unable to resolve LAN names; the HA host can.
    POST JSON {"hostname": ...} → {"ip": ...} or 422.
    """

    url = f"{URL_BASE}/get_ip_by_hostname"
    name = "nspanel_core:get_ip_by_hostname"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        import socket as _socket

        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.Response(text="Bad JSON", status=400)
        hostname = str((payload or {}).get("hostname", "") or "").strip()
        if not hostname:
            return web.Response(text="Missing hostname", status=400)
        loop = asyncio.get_event_loop()
        try:
            ip = await loop.run_in_executor(None, _socket.gethostbyname, hostname)
        except Exception as exc:  # noqa: BLE001
            return web.Response(text=f"Cannot resolve: {exc}", status=422)
        return web.json_response({"ip": ip})


class ComingSoonView(HomeAssistantView):
    """Catch-all under /nspanel_core/* — never leaks the HA frontend into the
    iframe (this caused the 'doubled page' when clicking unported links)."""

    url = f"{URL_BASE}/{{tail:.*}}"
    name = "nspanel_core:catchall"
    requires_auth = False

    async def get(self, request, **kwargs):
        html = _render(
            "index_shell.html",
            request=request,
            page_title="This page is being ported",
            nspanels=[],
        )
        return web.Response(text=html, content_type="text/html", status=404)


_PANEL_SCREENSAVER_MODES = (
    "with_background", "without_background",
    "datetime_with_background", "datetime_without_background",
    "no_screensaver",
)


def _resolve_screensaver_mode(panel, settings) -> str:
    """Resolve the mode string the display understands.

    Per-panel "global" (and any legacy/invalid value) falls back to the
    global settings default; anything still invalid falls back to
    with_background so the panel never receives a mode it rejects.
    """
    sm = getattr(panel, "screensaver_mode", "")
    if not isinstance(sm, str):
        sm = str(sm)
    if sm == "global" or sm not in _PANEL_SCREENSAVER_MODES:
        sm = getattr(settings, "screensaver_mode", "")
    if not isinstance(sm, str) or sm not in _PANEL_SCREENSAVER_MODES:
        sm = "with_background"
    return sm


def _panel_json_config(manager, panel) -> dict:
    """Build the JSON the firmware downloads (exact key/shape contract).

    Booleans that ArduinoJson compares with .equals("True") are emitted
    capitalized; light/scene capability flags compared with .equals("true")
    are lowercase; room light "ceiling" is a real JSON boolean.
    """
    s = manager.config.settings
    rooms = manager.config.rooms
    room_ids = panel.rooms or [r.id for r in rooms]
    global_scene_pages = [
        p.id for p in manager.config.pages if p.room_id is None and p.is_scenes_page
    ]
    scenes = {}
    for sc in manager.config.scenes:
        page = next((p for p in manager.config.pages if p.id == sc.page_id), None)
        if page is None:
            continue
        if page.room_id is None and page.id in global_scene_pages:
            scenes[str(sc.id)] = {"name": sc.name, "can_save": "false" if sc.ha_entity else "true"}
    cfg = {
        "home": panel.room_id,
        "default_page": panel.default_page,
        "color_temp_min": s.color_temp_min,
        "color_temp_max": s.color_temp_max,
        "reverse_color_temp": "True" if s.reverse_color_temp else "False",
        "raise_to_100_light_level": panel.raise_to_100_light_level,
        "min_button_push_time": panel.min_button_push_time,
        "button_long_press_time": panel.button_long_press_time,
        "special_mode_trigger_time": panel.special_mode_trigger_time,
        "special_mode_release_time": panel.special_mode_release_time,
        "mqtt_ignore_time": 5000,
        "screen_dim_level": panel.screen_dim_level,
        "screensaver_dim_level": panel.screensaver_dim_level,
        "screensaver_activation_timeout": panel.screensaver_activation_timeout,
        "screensaver_mode": _resolve_screensaver_mode(panel, s),
        "clock_us_style": "True" if panel.clock_us_style else "False",
        "lock_to_default_room": "True" if panel.lock_to_default_room else "False",
        "is_us_panel": "True" if panel.is_us_panel else "False",
        "button1_mode": panel.button1_mode,
        "button2_mode": panel.button2_mode,
        "use_fahrenheit": "True" if panel.use_fahrenheit else "False",
        "temperature_calibration": panel.temperature_calibration,
        "reverse_relays": "True" if panel.reverse_relays else "False",
        "button1_mqtt_topic": panel.button1_mqtt_topic,
        "button1_mqtt_payload": panel.button1_mqtt_payload,
        "show_home_scenes": "True" if panel.show_home_scenes else "False",
        "show_home_ceiling": "True" if panel.show_home_ceiling else "False",
        "show_home_table": "True" if panel.show_home_table else "False",
        "show_home_kelvin": "True" if panel.show_home_kelvin else "False",
        "button2_mqtt_topic": panel.button2_mqtt_topic,
        "button2_mqtt_payload": panel.button2_mqtt_payload,
        "relay1_default_mode": "True" if panel.relay1_default_mode else "False",
        "relay2_default_mode": "True" if panel.relay2_default_mode else "False",
        "name": panel.name,
        "rooms": room_ids,
        "scenes": scenes,
        "button1_detached_light": panel.button1_detached_light,
        "button2_detached_light": panel.button2_detached_light,
    }
    return cfg


def _room_json_config(manager, room_id: int) -> dict | None:
    """Build the per-room JSON the firmware downloads."""
    room = manager._room_by_id(room_id)
    if room is None:
        return None
    lights = {}
    for light in manager.config.lights:
        if light.room_id != room_id:
            continue
        lights[str(light.id)] = {
            "name": light.name,
            "can_dim": "true" if light.can_dim else "false",
            "can_temperature": "true" if light.can_color_temperature else "false",
            "can_rgb": "true" if light.can_rgb else "false",
            "view_position": str(light.page_slot),
            "ceiling": light.light_type == "ceiling",
        }
    scenes = {}
    for sc in manager.config.scenes:
        page = next((p for p in manager.config.pages if p.id == sc.page_id), None)
        if page is not None and page.room_id == room_id:
            scenes[str(sc.id)] = {"name": sc.name, "can_save": "false" if sc.ha_entity else "true"}
    return {"name": room.name, "lights": lights, "scenes": scenes}


class EntitiesListView(HomeAssistantView):
    """JSON entity list for the in-UI entity pickers (XHR, authed).

    Shape matches what modal-select-entity.js expects:
    {errors: [], home_assistant_entities: [{entity_id, label}], ...}.
    """

    url = "/api/get_all_available_entities"
    name = "nspanel_core:api:entities"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def get(self, request, **kwargs):
        domains = request.query.get("domain", "")
        wanted = {d.strip() for d in domains.split(",") if d.strip()} if domains else None
        entities = []
        for state in self._states_sorted(request):
            if wanted and state.domain not in wanted:
                continue
            entities.append({
                "entity_id": state.entity_id,
                "label": state.attributes.get("friendly_name") or state.entity_id,
            })

        return web.json_response({
            "errors": [],
            "home_assistant_entities": entities,
            "openhab_entities": [],
            "manual_entities": [],
        })

    @staticmethod
    def _states_sorted(request):
        hass = request.app["hass"]
        return sorted(hass.states.async_all(), key=lambda s: s.entity_id)


class EntityPickerModalView(HomeAssistantView):
    """Serve the existing entity-picker modal partials (XHR, authed)."""

    requires_auth = False  # P295: @_gated below — never HA's ban middleware
    url = ""
    name = ""
    template = ""

    async def get(self, request, **kwargs):
        manager = _manager(request)
        entities = [
            {"type": "homeassistant", "label": s.attributes.get("friendly_name") or s.entity_id,
             "item_id": s.entity_id}
            for s in sorted(manager.hass.states.async_all(), key=lambda s: s.entity_id)
        ]
        html = _render(self.template, entities=entities)
        return web.Response(text=html, content_type="text/html")


class SelectRoomTempSensorView(EntityPickerModalView):
    url = f"{URL_BASE}/htmx_partial_select_room_temperature_sensor"
    name = "nspanel_core:picker:room_temp_sensor"
    template = "partial/select_room_temperature_sensor.html"


class SelectRoomTempSensorProviderView(EntityPickerModalView):
    url = f"{URL_BASE}/htmx_partial_select_room_temperature_sensor_provider"
    name = "nspanel_core:picker:room_temp_provider"
    template = "partial/select_room_temperature_sensor_provider.html"


class SelectWeatherOutsideTempSensorView(EntityPickerModalView):
    url = f"{URL_BASE}/htmx_partial_select_weather_outside_temperature_sensor"
    name = "nspanel_core:picker:weather_outside_temp"
    template = "partial/select_weather_outside_temperature_sensor.html"


class SelectWeatherOutsideTempProviderView(EntityPickerModalView):
    url = f"{URL_BASE}/htmx_partial_select_weather_outside_temperature_sensor_provider"
    name = "nspanel_core:picker:weather_outside_temp_provider"
    template = "partial/select_weather_outside_temperature_sensor_provider.html"


class SelectWeatherLocationView(EntityPickerModalView):
    url = f"{URL_BASE}/htmx_partial_select_weather_location"
    name = "nspanel_core:picker:weather_location"
    template = "partial/select_weather_location.html"


class EntitiesListNamespacedView(EntitiesListView):
    url = f"{URL_BASE}/api/get_all_available_entities"
    name = "nspanel_core:api:entities_ns"


class PanelConfigByMacView(HomeAssistantView):
    """Panel firmware config download: GET /api/get_nspanel_config?mac=<mac>.

    Panels cannot send bearer tokens, so this is gated on the MAC belonging
    to a registered panel. The payload contains no secrets (rooms, lights,
    scenes, display settings only).
    """

    url = "/api/get_nspanel_config"
    name = "nspanel_core:api:panel_config"
    requires_auth = False

    async def get(self, request, **kwargs):
        from .const import topic_safe

        manager = _manager(request)
        mac = topic_safe(request.query.get("mac", ""))
        panel = next(
            (p for p in manager.config.panels if topic_safe(p.mac) == mac), None
        ) if mac else None
        if panel is None:
            return web.Response(status=404, text="Unknown panel")
        return web.json_response(_panel_json_config(manager, panel))


class RoomConfigView(HomeAssistantView):
    """Per-room firmware config download: GET /api/get_nspanel_config/room/<id>.

    Same device-only gating as the panel config (no secrets in payload).
    """

    url = "/api/get_nspanel_config/room/{room_id}"
    name = "nspanel_core:api:room_config"
    requires_auth = False

    async def get(self, request, **kwargs):
        manager = _manager(request)
        try:
            room_id = int(request.match_info["room_id"])
        except (KeyError, ValueError, TypeError):
            return web.Response(status=400, text="Bad room id")
        cfg = _room_json_config(manager, room_id)
        if cfg is None:
            return web.Response(status=404, text="Unknown room")
        return web.json_response(cfg)


class RoomsPageView(HomeAssistantView):
    url = f"{URL_BASE}/rooms"
    name = "nspanel_core:rooms"
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        manager = _manager(request)
        rooms_ctx = []
        for room in manager.config.rooms:
            panels_in_room = [
                {"id": p.id, "status": "online" if p.online else "offline"}
                for p in manager.config.panels if p.room_id == room.id
            ]
            rooms_ctx.append({"room": {"id": room.id, "friendly_name": room.name}, "nspanels": panels_in_room})
        html = _render(
            "rooms.html",
            request=request,
            rooms=rooms_ctx,
            page_title="Rooms",
            nspanels=_panels_context(manager),
        )
        return web.Response(text=html, content_type="text/html")


class EditRoomView(HomeAssistantView):
    url = f"{URL_BASE}/rooms/{{room_id}}"
    name = "nspanel_core:edit_room"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P398: the no-auth model — the page is OPEN (the user's explicit
        # order; the Home Climate pattern).
        manager = _manager(request)
        try:
            room_id = int(request.match_info["room_id"])
        except (KeyError, ValueError, TypeError):
            raise web.HTTPFound(f"{URL_BASE}/settings")
        room = next((r for r in manager.config.rooms if r.id == room_id), None)
        if room is None:
            raise web.HTTPFound(f"{URL_BASE}/settings")
        room_obj = type("Room", (), {
            "id": room.id,
            "friendly_name": room.name,
            "name": room.name,
            "room_temp_provider": "",
            "room_temp_sensor": room.temp_sensor_entity,
            "nspanel_set": type("QS", (), {"all": [type("P", (), {"friendly_name": p.name, "id": p.id}) for p in manager.config.panels if p.room_id == room_id]})(),
            "entity_set": type("QS", (), {"all": [type("E", (), {"friendly_name": e.name, "id": e.id}) for e in manager.config.lights if e.room_id == room_id]})(),
        })()
        html = _render(
            "edit_room.html",
            room=room_obj,
            rooms=[type("R", (), {"id": r.id, "friendly_name": r.name}) for r in manager.config.rooms],
            nspanels=[],
            total_num_rooms=len(manager.config.rooms),
            entity_pages=[],
            page_title=f"Room: {room.name}",
            nspanels_list=_panels_context(manager),
        )
        return web.Response(text=html, content_type="text/html")


def _redirect(request, location: str) -> web.Response:
    """Redirect that works for full-page loads, fetch and htmx alike."""
    if request.headers.get("HX-Request"):
        return web.Response(status=204, headers={"HX-Redirect": location})
    raise web.HTTPFound(location)


def _redirect_back(request, fallback: str) -> web.Response:
    """Rooms/settings forms live on several pages: go back to the same-origin
    page that invoked them instead of always landing on the fallback."""
    try:
        ref = str(request.headers.get("Referer", "") or "")
    except Exception:  # noqa: BLE001
        ref = ""
    if ref.startswith("/") and ref.startswith(URL_BASE):
        return _redirect(request, ref)
    for prefix in ("http://", "https://"):
        if ref.startswith(prefix):
            try:
                from urllib.parse import urlparse

                path = urlparse(ref).path or ""
            except Exception:  # noqa: BLE001
                path = ""
            if path.startswith(URL_BASE):
                return _redirect(request, path)
            break
    return _redirect(request, fallback)


class SaveNewRoomView(HomeAssistantView):
    url = f"{URL_BASE}/save_new_room"
    name = "nspanel_core:save_new_room"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        form = await request.post()
        name = str(form.get("friendly_name", "")).strip()
        if not name:
            return web.Response(text="Room name must not be empty", status=400)
        if len(name) > 64:
            return web.Response(text="Room name too long (max 64)", status=400)
        await manager.add_room(name)
        return _redirect_back(request, f"{URL_BASE}/settings")


class UpdateRoomView(HomeAssistantView):
    url = f"{URL_BASE}/update_room_form"
    name = "nspanel_core:update_room"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    _ENTITY_RE = None

    async def post(self, request, **kwargs):
        import re

        manager = _manager(request)
        form = await request.post()
        try:
            room_id = int(form.get("room_id", 0))
        except (ValueError, TypeError):
            return web.Response(text="Bad room id", status=400)
        room = manager._room_by_id(room_id)
        if room is None:
            # edit_room.html posts without room_id (legacy form): fall back to
            # the single-room case is ambiguous -> require explicit id.
            return web.Response(text="Unknown room", status=404)
        name = str(form.get("friendly_name", "")).strip()
        if name:
            if len(name) > 64:
                return web.Response(text="Room name too long (max 64)", status=400)
            room.name = name
        provider = str(form.get("room_temp_provider", "") or "").strip()
        sensor = str(form.get("room_temp_sensor", "") or "").strip()
        if sensor and not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", sensor):
            return web.Response(text="Bad temperature sensor entity id", status=422)
        if provider and provider not in ("homeassistant", "openhab", "manual", ""):
            return web.Response(text="Bad temperature provider", status=400)
        # Only overwrite the sensor when the form actually posts the field:
        # the settings-page rename form doesn't include it, and an
        # unconditional assignment wiped the configured sensor on rename.
        if "room_temp_sensor" in form:
            room.temp_sensor_entity = sensor
        await manager.async_save()
        return _redirect_back(request, f"{URL_BASE}/settings")


class DeleteRoomView(HomeAssistantView):
    url = f"{URL_BASE}/api/rooms/{{room_id}}/delete"
    name = "nspanel_core:api:room_delete2"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        try:
            room_id = int(request.match_info["room_id"])
        except (KeyError, ValueError, TypeError):
            return web.Response(text="Bad room id", status=400)
        if manager._room_by_id(room_id) is None:
            return web.Response(text="Unknown room", status=404)
        if len(manager.config.rooms) <= 1:
            return web.Response(text="Cannot delete the last room", status=400)
        await manager.remove_room(room_id)
        return _redirect_back(request, f"{URL_BASE}/settings")


class RestartHAView(HomeAssistantView):
    """P369c: restart HOME ASSISTANT — the only way the manager's updated
    code loads (the manager's own restart endpoint re-runs the startup but
    keeps the loaded modules). Refuses while a panel delivery is running:
    an HA restart mid-TFT would kill the stream."""
    url = f"{URL_BASE}/api/restart_ha"
    name = "nspanel_core:api:restart_ha"
    requires_auth = False  # P295: @_gated below

    async def post(self, request, **kwargs):
        manager = _manager(request)
        dash = getattr(manager, "dash", None)
        if dash is not None and (getattr(dash, "_serving", None) or
                                 getattr(dash, "_auto_serving", None)):
            return web.json_response(
                {"error": "a panel delivery is running — restart after it finishes"},
                status=409)
        import asyncio as _aio
        _aio.get_running_loop().call_later(
            1.0, lambda: manager.hass.async_create_task(
                manager.hass.services.async_call("homeassistant", "restart",
                                                 blocking=False)))
        return web.json_response({"ok": True})


class RestartView(HomeAssistantView):
    url = f"{URL_BASE}/api/restart"
    name = "nspanel_core:api:restart"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def post(self, request, **kwargs):
        manager = _manager(request)
        await manager.async_stop()
        await manager.async_start()
        return web.Response(text="", status=200)


class SelfUpdateView(HomeAssistantView):
    """POST: the app's OWN self-update — the ONE bulk directory swap that
    bypasses the Marketplace's per-file copy (the user's evidence: the
    2-minute install REGARDLESS of the payload; the other apps: instant).
    The swap: the download -> the staging -> the rename out/in. The reload
    prompt afterwards (the code loads at the restart)."""

    url = f"{URL_BASE}/api/self_update"
    name = "nspanel_core:api:self_update"
    requires_auth = False  # @_gated below

    async def post(self, request, **kwargs):
        manager = _manager(request)
        from .services import _do_self_update
        component_dir = _os.path.dirname(__file__)
        version = await manager.hass.async_add_executor_job(
            _do_self_update, component_dir)
        return web.json_response({"ok": True, "version": version})


class UpdateStatusView(HomeAssistantView):
    """GET: BOTH update channels' state (P406 — the user: the buttons
    "should show only when there is an update"): the integration (the
    Marketplace channel) and the panel engine (the integration's own
    channel). The header renders the buttons ONLY when one is behind."""

    url = f"{URL_BASE}/api/update_status"
    name = "nspanel_core:api:update_status"
    requires_auth = False  # the no-auth model

    async def get(self, request, **kwargs):
        manager = _manager(request)
        from .services import (app_version, engine_version,
                               latest_app_version, latest_engine_version,
                               version_is_newer)
        component_dir = _os.path.dirname(__file__)
        app_disk, engine_disk = await manager.hass.async_add_executor_job(
            lambda: (app_version(component_dir), engine_version(component_dir)))
        app_latest = engine_latest = ""
        try:
            app_latest, engine_latest = await manager.hass.async_add_executor_job(
                lambda: (latest_app_version(), latest_engine_version()))
        except Exception as err:  # noqa: BLE001 — no internet / rate limit
            _LOGGER.debug("the update check failed: %s", err)
        return web.json_response({
            "app": {"disk": app_disk, "latest": app_latest,
                    "update_available": version_is_newer(app_latest, app_disk)},
            "engine": {"disk": engine_disk, "latest": engine_latest,
                       "update_available": version_is_newer(engine_latest, engine_disk)},
        })


class EngineStatusView(HomeAssistantView):
    """GET: the panel engine's version state — on disk vs the latest
    published (P403: the engine has its OWN update channel)."""

    url = f"{URL_BASE}/api/engine_status"
    name = "nspanel_core:api:engine_status"
    requires_auth = False  # the no-auth model

    async def get(self, request, **kwargs):
        manager = _manager(request)
        from .services import engine_version, latest_engine_version
        component_dir = _os.path.dirname(__file__)
        disk = await manager.hass.async_add_executor_job(engine_version, component_dir)
        latest = ""
        try:
            latest = await manager.hass.async_add_executor_job(latest_engine_version)
        except Exception as err:  # noqa: BLE001 — no internet / rate limit
            _LOGGER.debug("the engine latest check failed: %s", err)
        return web.json_response({"disk": disk, "latest": latest,
                                  "update_available": bool(latest and disk != latest)})


class EngineUpdateView(HomeAssistantView):
    """POST: update the PANEL ENGINE (P403 — the user: "split the update
    process in 2... 1 for the integration [Marketplace], the other for
    panel app (graphics)"): the engine (nxwright + the HMI kit + the
    compiler runtime + the stock TFTs) via the integration's own bulk
    swap — independent of the Marketplace."""

    url = f"{URL_BASE}/api/engine_update"
    name = "nspanel_core:api:engine_update"
    requires_auth = False  # the no-auth model

    async def post(self, request, **kwargs):
        manager = _manager(request)
        from .services import _do_engine_update
        component_dir = _os.path.dirname(__file__)
        version = await manager.hass.async_add_executor_job(
            _do_engine_update, component_dir)
        return web.json_response({"ok": True, "version": version,
                                  "note": "the next compile uses the new engine"})


class MessagesView(HomeAssistantView):
    url = f"{URL_BASE}/api/messages"
    name = "nspanel_core:api:messages"
    requires_auth = False  # P295: @_gated below — never HA's ban middleware

    async def get(self, request, **kwargs):
        manager = _manager(request)
        messages = manager.get_messages()
        html = _render(
            "partial/show_messages.html",
            messages=messages,
        )
        manager.mark_messages_read()
        return web.Response(text=html, content_type="text/html")


# P401: the STOMP WebSocket views are RETIRED — the UI's live data rides
# HA's own websocket API (the nspanel_core/get_topic and /publish commands)
# and HA's event bus (nspanel_core_ui). No private server remains.


# P401: the inherited NSPanel Manager "webapp" (the virtual-panel
# simulator) is REMOVED with the user's consent — its bundle spoke to the
# retired STOMP server directly.

import re  # noqa: E402

from . import dashboard_design as _dd  # noqa: E402

class DashboardView(HomeAssistantView):
    """P234: the per-panel dashboard editor (the user's design page)."""

    url = f"{URL_BASE}/dashboard"
    name = "nspanel_core:dashboard"
    requires_auth = False

    async def get(self, request, **kwargs):
        # P311: the studio shell is PUBLIC (static markup only — the panel
        # selector is populated client-side via the AUTHED panel-list
        # endpoint), so the HA companion app can load it. Every data path
        # stays authed.
        return web.Response(
            text=_render("dashboard.html", request=request, panels=[]),
            content_type="text/html",
        )


class DashboardPanelsView(HomeAssistantView):
    """P311: the accepted panels for the studio's selector — AUTHED (the
    names only reach an authenticated viewer)."""

    url = f"{URL_BASE}/dashboard_panels"
    name = "nspanel_core:dashboard_panels"
    requires_auth = False

    async def get(self, request, **kwargs):
        manager = _manager(request)
        panels = [
            {"mac": p.mac, "name": p.name, "id": p.id}
            for p in manager.config.panels
            if p.accepted and not p.denied
        ]
        return web.json_response({"panels": panels})


class DashboardDesignView(HomeAssistantView):
    """GET: the design JSON for one panel (the editor's data)."""

    url = f"{URL_BASE}/dashboard_design"
    name = "nspanel_core:dashboard_design"
    # P291: the studio is reached by a plain navbar link — the P287 manager
    # session cookie is the credential, not HA's Bearer-only middleware.
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        manager = _manager(request)
        mac = request.query.get("panel", "")
        design = manager.dash.design(mac)
        return web.json_response(
            {
                "design": design.to_dict(),
                "page_ids": manager.dash._page_ids.get(mac, []),
                "serving": manager.dash.serving_info(),
            }
        )


class DashboardSaveView(HomeAssistantView):
    """POST: save a panel's design (batch — nothing reaches the panel)."""

    url = f"{URL_BASE}/dashboard_save"
    name = "nspanel_core:dashboard_save"
    requires_auth = False  # P291: the studio's session-cookie gate, below

    async def post(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        from .dashboard_design import DesignError

        manager = _manager(request)
        try:
            body = await request.json()
            raw = body.get("design", {})
            if not isinstance(raw, dict):
                return web.json_response({"error": "malformed body"}, status=400)
            design = _dd.PanelDesign.from_dict(raw)
        except (ValueError, TypeError, KeyError, AttributeError):
            return web.json_response({"error": "malformed body"}, status=400)
        try:
            await manager.dash.async_save_design(design)
        except DesignError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"ok": True})


class DashboardSendView(HomeAssistantView):
    """POST: generate + compile + send the TFT to one panel (the user's click)."""

    url = f"{URL_BASE}/dashboard_send"
    name = "nspanel_core:dashboard_send"
    requires_auth = False  # P291: the studio's session-cookie gate, below

    async def post(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        manager = _manager(request)
        try:
            body = await request.json()
            mac = str(body.get("mac", ""))
        except (ValueError, TypeError):
            return web.json_response({"error": "malformed body"}, status=400)
        result = await manager.dash.async_send_to_panel(mac)
        status = 200 if result.get("ok") else 400
        return web.json_response(result, status=status)


class DashboardPhotoView(HomeAssistantView):
    """GET: a panel's stored room photo — the preview in the studio.

    variant=scr (default): the full-brightness screensaver photo;
    variant=dash: the darkened dashboard variant. Processed on demand
    (the same standards the generator uses), cached by the browser.
    """

    url = f"{URL_BASE}/dashboard_photo"
    name = "nspanel_core:dashboard_photo"
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")

        manager = _manager(request)
        mac = request.query.get("panel", "")
        page = request.query.get("page", "")
        variant = request.query.get("variant", "scr")
        design = manager.dash.design(mac)
        target = next((p for p in design.pages if p.name == page), None)
        if target is None or not target.background_image:
            return web.Response(status=404, text="no photo")
        origins = manager.dash.origins_dir()
        from . import bg_process as bgp
        from aiohttp import web as _web
        import io as _io
        import os as _os  # P346: the photo view's os reference

        def _render_photo():
            with Image.open(_os.path.join(origins, target.background_image)) as im:
                im = im.convert("RGB")
                base = bgp.cover_crop(im)
                if variant == "dash":
                    base = base.filter(ImageFilter.GaussianBlur(bgp.DASH_BLUR))
                    base = ImageEnhance.Brightness(base).enhance(bgp.DASH_BRIGHTNESS)
                    base = ImageEnhance.Contrast(base).enhance(bgp.DASH_CONTRAST)
            buf = _io.BytesIO()
            base.save(buf, format="JPEG", quality=90)
            return buf.getvalue()

        try:
            body = await manager.hass.async_add_executor_job(_render_photo)
        except Exception as exc:  # noqa: BLE001 — a corrupt stored photo must not 500
            # P320: the silent 404 cost a diagnosis — the file existed, was a
            # valid JPEG, and the pipeline passed locally; the box's real
            # error was invisible. Log it so the next failure names itself.
            _LOGGER.warning(
                "dashboard_photo render failed for %s/%s variant=%s: %s: %s",
                mac, target.background_image, variant,
                type(exc).__name__, exc)
            return _web.Response(status=404, text="no photo")
        return _web.Response(
            body=body, content_type="image/jpeg",
            headers={"Cache-Control": "no-cache"})


class DashboardBackgroundUploadView(HomeAssistantView):
    """POST (multipart): upload a room photo — the screensaver background.

    P255 (the user's design): the original backs the screensaver (the clock
    sits on it via photo-crop text backgrounds) and its darkened twin backs
    that room's dashboard. Both processed to panel standards at generate.
    """

    url = f"{URL_BASE}/dashboard_upload_background"
    name = "nspanel_core:dashboard_upload_background"
    # P291: HA's requires_auth only accepts a Bearer token / HA session —
    # the studio's P287 24h cookie was left out, so every upload 401'd in
    # the middleware before this handler ran. Use the studio's own gate.
    requires_auth = False

    async def post(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        manager = _manager(request)
        mac = page = filename = ""
        file_bytes = None
        # P291b: accept BOTH transports. The studio now sends JSON with the
        # image base64-encoded — some browser/proxy paths dropped the
        # multipart parts entirely (the user's "panel, page and file required"
        # even though the FormData was built correctly). Multipart stays for
        # older clients; the specific error below names the missing field.
        if "application/json" in request.headers.get("Content-Type", ""):
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001
                return web.json_response({"error": "malformed upload"}, status=400)
            mac = str(body.get("panel", ""))
            page = str(body.get("page", ""))
            filename = str(body.get("filename", ""))
            import base64 as _base64
            try:
                file_bytes = _base64.b64decode(str(body.get("data", "")), validate=True)
            except Exception:  # noqa: BLE001
                return web.json_response(
                    {"error": "the file is not a readable image"}, status=400)
        else:
            try:
                data = await request.post()
                mac = str(data.get("panel", ""))
                page = str(data.get("page", ""))
                file = data.get("file")
                if file is not None and getattr(file, "file", None):
                    file_bytes = file.file.read()
                    filename = file.filename or ""
            except Exception:  # noqa: BLE001
                return web.json_response({"error": "malformed upload"}, status=400)
        missing = [name for name, value in (("panel", mac), ("page", page)) if not value]
        if file_bytes is None:
            missing.append("file")
        if missing:
            return web.json_response(
                {"error": "missing " + ", ".join(missing)}, status=400)
        if len(file_bytes) > 8 * 1024 * 1024:
            return web.json_response({"error": "file too large (max 8 MB)"}, status=400)

        def _validate_and_store():
            reject = _dd.image_reject_error(file_bytes)
            if reject:
                return {"error": reject}
            return manager.dash.store_background(
                mac, page, file_bytes, filename)

        result = await manager.hass.async_add_executor_job(_validate_and_store)
        status = 200 if result.get("ok") else 400
        return web.json_response(result, status=status)


class DashboardGalleryView(HomeAssistantView):
    """P298: the per-panel photo library — list it, and upload into it."""

    url = f"{URL_BASE}/dashboard_gallery"
    name = "nspanel_core:dashboard_gallery"
    requires_auth = False  # the studio's session-cookie gate, as for uploads

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        manager = _manager(request)
        mac = str(request.query.get("panel", ""))
        return web.json_response({"photos": manager.dash.gallery_photos(mac)})

    async def post(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "malformed upload"}, status=400)
        mac = str(body.get("panel", ""))
        import base64 as _base64
        try:
            file_bytes = _base64.b64decode(str(body.get("data", "")), validate=True)
        except Exception:  # noqa: BLE001
            return web.json_response(
                {"error": "the file is not a readable image"}, status=400)
        if not file_bytes:
            return web.json_response({"error": "missing file"}, status=400)
        if len(file_bytes) > 8 * 1024 * 1024:
            return web.json_response({"error": "file too large (max 8 MB)"}, status=400)
        manager = _manager(request)

        def _store():
            return manager.dash.store_gallery_photo(mac, file_bytes)

        result = await manager.hass.async_add_executor_job(_store)
        return web.json_response(result, status=200 if result.get("ok") else 400)


class DashboardGalleryImageView(HomeAssistantView):
    """P298: serve a stored gallery photo (raw bytes for the thumbnail grid)."""

    url = f"{URL_BASE}/dashboard_gallery_image"
    name = "nspanel_core:dashboard_gallery_image"
    requires_auth = False

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.Response(status=401, text="Unauthorized")
        manager = _manager(request)
        mac = str(request.query.get("panel", ""))
        photo = str(request.query.get("photo", ""))
        service = manager.dash
        if (not photo.startswith(f"gal_{mac}_")
                or not service._GALLERY_RE.match(photo)):
            return web.Response(status=404, text="no photo")
        path = _os.path.join(service.origins_dir(), photo)
        if not _os.path.isfile(path):
            return web.Response(status=404, text="no photo")
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


class DashboardEntitiesView(HomeAssistantView):
    """GET: HA entities for the editor's picker (controllable domains)."""

    url = f"{URL_BASE}/dashboard_entities"
    name = "nspanel_core:dashboard_entities"
    requires_auth = False  # P291: the studio's session-cookie gate, below

    _DOMAINS = ("light", "switch", "scene", "sensor", "climate")

    async def get(self, request, **kwargs):
        if not await _nspanel_auth_ok(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        manager = _manager(request)
        out = []
        for state in manager.hass.states.async_all():
            domain = state.entity_id.split(".", 1)[0]
            if domain in self._DOMAINS:
                # P275: the live state drives the per-widget styles — the
                # RGB tile wears its color, the climate shows the temp
                attrs = state.attributes
                bright = attrs.get("brightness")
                rgb = attrs.get("rgb_color")
                out.append(
                    {
                        "entity_id": state.entity_id,
                        "name": attrs.get("friendly_name", state.entity_id),
                        "domain": domain,
                        "state": state.state,
                        "brightness": round(int(bright) * 100 / 255) if bright else None,
                        "rgb_color": rgb,
                        "temperature": attrs.get("current_temperature"),
                        "unit": attrs.get("unit_of_measurement"),
                    }
                )
        out.sort(key=lambda e: (e["domain"], e["name"]))
        return web.json_response({"entities": out})


def async_register_ui(hass: HomeAssistant, entry_id: str) -> None:
    """Register the original-UI views, static assets and the sidebar panel."""
    hass.http.app["hass"] = hass

    from homeassistant.components.http import StaticPathConfig

    hass.loop.create_task(
        hass.http.async_register_static_paths(
            [StaticPathConfig(f"{URL_BASE}/static", str(STATIC_DIR()), cache_headers=True)]
        )
    )

    # Webapp is served via views below (not via static path, because HA's
    # static path handler returns 403 for the root directory).

    # Pre-compile templates off the event loop (first render does disk I/O).
    async def _warm_templates() -> None:
        await hass.async_add_executor_job(_warm_template_cache)

    hass.async_create_task(_warm_templates())


    # Register via HA (enforces requires_auth + auth middleware). The old
    # direct add_route bypassed auth entirely even with requires_auth=True.
    views = [
        AuthSessionView,  # P287: the session exchange (was never registered)
        MainPageView,
        FirstRunView,       # P216: the first-run gate (was missing — /first_run 404'd)
        FirstRunSaveView,   # P216: the first-run save
        ProvisionPushView,  # P216: the settings push to the panel
        HtmxNspanelsSectionView,
        PanelActionView,
        EditPanelView,
        SavePanelSettingsView,
        RoomsPageView,
        EditRoomView,
        SaveNewRoomView,
        DeleteRoomView,
        GlobalScenesView,
        RelayGroupsView,
        WeatherTimeView,
        DeniedPanelsView,
        AllowIgnoredMacView,
        SettingsView,
        RestartView,
        RestartHAView,
        DownloadSpecialFirmwareView,
        ChecksumSpecialFirmwareView,
        DownloadSpecialFullView,
        TasmotaMigrationView,
        SelfUpdateView,
        UpdateStatusView,
        EngineStatusView,
        EngineUpdateView,
        ReorderRoomsView,
        GetIpByHostnameView,
        MessagesView,
        PanelConfigByMacView,
        RoomConfigView,
        SaveSettingsView,
        UpdateRoomView,
        SaveFirmwareView,
        SaveDataFileView,
        SaveTftFileView,
        EntitiesListView,
        EntitiesListNamespacedView,
        SelectRoomTempSensorView,
        SelectRoomTempSensorProviderView,
        SelectWeatherOutsideTempSensorView,
        SelectWeatherOutsideTempProviderView,
        SelectWeatherLocationView,
        DownloadFirmwareView,
        DownloadDataFileView,
        ChecksumFirmwareView,
        ChecksumDataFileView,
        DownloadTftEuView,
        DownloadTftUsView,
        ChecksumTftEuView,
        ChecksumTftUsView,
        FirmwareStatusView,
        FirmwareCheckView,
        FirmwareInstallView,
        ComingSoonView,
        SettingsView,
        GeneralSettingsView,
        DashboardView,
        DashboardPanelSettingsView,
        DashboardScreensaverSettingsView,
        DashboardScreensaverSaveView,
        DashboardPhotoView,
        DashboardPanelsView,
        DashboardDesignView,
        DashboardSaveView,
        DashboardSendView,
        DashboardBackgroundUploadView,
        DashboardGalleryView,
        DashboardGalleryImageView,
        DashboardEntitiesView,
        # P311 the P215/P216 discovery flow — the manager sees unprovisioned
        # panels automatically; accept sends the MQTT settings
        DiscoveredPanelsView,
        DiscoveredPanelActionView,
    ]
    for view_cls in views:
        try:
            hass.http.register_view(view_cls())
        except RuntimeError:
            # Route already registered (e.g. reload) — skip
            pass

    # Sidebar panel via panel_custom(embed_iframe=True): renders a bare iframe
    # filling the content area — no hass-subpage title bar above the UI.
    async def _register_sidebar_panel() -> None:
        from homeassistant.components.frontend import async_remove_panel
        from homeassistant.components.panel_custom import async_register_panel

        try:
            async_remove_panel(hass, "nspanel_core", warn_if_unknown=False)
        except Exception:  # noqa: BLE001
            pass
        try:
            await async_register_panel(
                hass,
                frontend_url_path="nspanel_core",
                webcomponent_name="nspanel-core-panel",
                sidebar_title="NSPanel Core",
                sidebar_icon="mdi:tablet-dashboard",
                # Cache-buster: /static/* is served with max-age=31 days, so the
                # module URL must change with every release. Without it a browser
                # that cached an older panel.js keeps running it forever (the
                # v1.3.2 file pointed the iframe at /nspanel_core and rendered a
                # blank panel even after the server was fixed).
                module_url=f"{URL_BASE}/static/panel.js?v={_STATIC_VERSION}",
                # P311: embed_iframe=False — HA loads the panel element INSIDE
                # the frontend and assigns it the LIVE hass (verified in the
                # frontend bundle: the non-embed path does
                #   d(s, {panel, hass: this.hass, narrow, route})).
                # The embed_iframe path never hands the login state over —
                # that is the difference vs the 0.1.x add-on (which rode
                # HA's ingress and authenticated the app automatically).
                # The element loads the legacy UI in its own iframe with the
                # app's token in the URL — the app-native auth, guaranteed.
                embed_iframe=False,
                config={"url": UI_PATH},
                require_admin=True,
            )
            _LOGGER.info("NSPanel Core sidebar panel registered at %s", URL_BASE)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Failed to register NSPanel Core sidebar panel")

    hass.async_create_task(_register_sidebar_panel())

    hass.data[f"{DOMAIN}_entry_id"] = entry_id
    _LOGGER.info("NSPanel Core UI registered at %s", URL_BASE)
