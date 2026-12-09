/* P401 (the user: "why is STOMP needed?!?" — it wasn't): the private
 * STOMP server and the stomp.js client are RETIRED. The UI rides HA's
 * OWN websocket (/api/websocket) with HA's OWN authentication — the
 * Home Climate pattern. The global function names (stomp_subscribe,
 * stomp_send, stomp_unsubscribe and the callback shims) are KEPT so the
 * components and templates are untouched: they are now thin maps onto
 * HA's websocket API:
 *   - live data: HA event bus event "nspanel_core_ui" {topic, message}
 *     (subscribed through HA's own subscribe_events command);
 *   - the last value of a topic: the nspanel_core/get_topic command
 *     (the retained-delivery semantics the STOMP server had);
 *   - sends: the nspanel_core/publish command (the command bridge). */

var stomp_subscription_callbacks = {};
var stomp_subscription_destinations = {}; // compat: topic -> true once flushed
var stomp_auth_failures = 0;

var _nsp_ws = null;
var _nsp_ws_id = 0;
var _nsp_ws_ready = false;
var _nsp_ws_backoff = 2000;
var _nsp_ws_pending_topics = {};   // topic -> true (awaiting the connection)
var _nsp_ws_awaiting = {};         // ws id -> topic (get_topic in flight)

function stomp_connected_callback() {
  console.log("Connected to Home Assistant's websocket. Subscribing...");
  stomp_auth_failures = 0;
  _nsp_ws_ready = true;
  _nsp_ws_backoff = 2000;
  try { $("#ws_connection_in_progress_notification").addClass("hidden"); } catch (e) {}

  // The live feed: HA's own subscribe_events command.
  _nspWsSend({ type: "subscribe_events", event_type: "nspanel_core_ui" });

  // The retained values of every registered topic.
  for (const topic in _nsp_ws_pending_topics) {
    _nspWsFetchRetained(topic);
  }
}

function stomp_disconnected_callback() {
  _nsp_ws_ready = false;
  try { $("#ws_connection_in_progress_notification").removeClass("hidden"); } catch (e) {}
}

function stomp_websocket_close_callback() { stomp_disconnected_callback(); }
function stomp_websocket_error_callback() { stomp_disconnected_callback(); }

function stomp_error_callback(err) {
  // Retired with the STOMP server: HA's auth errors arrive as
  // "auth_invalid" messages, handled in _nspWsHandle. Kept for compat.
  stomp_disconnected_callback();
}

function stomp_message_callback(message) {
  var topic = message && message.headers && message.headers.destination;
  var cbs = stomp_subscription_callbacks[topic];
  if (!cbs) return;
  cbs.callbacks.forEach(function (cb) { try { cb(message); } catch (e) { console.error(e); } });
}

/* -- the HA websocket connection -------------------------------------- */

function _nspWsUrl() {
  var proto = location.protocol === "https:" ? "wss://" : "ws://";
  // Behind a reverse proxy / Nabu Casa the port is empty (default 443/80);
  // appending a bare ":" would produce an invalid URL.
  return proto + location.hostname + (location.port ? ":" + location.port : "") + "/api/websocket";
}

function _nspWsNextId() { return ++_nsp_ws_id; }

function _nspWsSend(obj) {
  if (!_nsp_ws || _nsp_ws.readyState !== WebSocket.OPEN) return false;
  obj.id = _nspWsNextId();
  try { _nsp_ws.send(JSON.stringify(obj)); return obj.id; } catch (e) { return false; }
}

function _nspWsFetchRetained(topic) {
  var id = _nspWsSend({ type: "nspanel_core/get_topic", topic: topic });
  if (id) _nsp_ws_awaiting[id] = topic;
}

function stomp_subscribe(topic, callback) {
  if (!stomp_subscription_callbacks[topic]) {
    stomp_subscription_callbacks[topic] = { callbacks: [callback] };
  } else if (!stomp_subscription_callbacks[topic].callbacks.includes(callback)) {
    stomp_subscription_callbacks[topic].callbacks.push(callback);
  }
  if (_nsp_ws_ready) {
    /* P401b (the user: "WHY IS STILL SHOWING THE PANEL AS UNKNOWN!!!!"):
     * EVERY new subscription gets the current value delivered — the htmx
     * section refreshes re-create the card elements (the components
     * re-subscribe), and the fresh elements start EMPTY: without the
     * retained delivery they sit on "Unknown state" forever. The old
     * STOMP server re-delivered the retained value on every SUBSCRIBE;
     * this bridge must do the same. The value goes to the NEW callback
     * only — the earlier callbacks of the topic already hold it. */
    var id = _nspWsSend({ type: "nspanel_core/get_topic", topic: topic });
    if (id) _nsp_ws_awaiting[id] = { topic: topic, only: callback };
  } else {
    _nsp_ws_pending_topics[topic] = true; // flushed on connect
  }
}

function stomp_unsubscribe(topic, callback) {
  var cbs = stomp_subscription_callbacks[topic];
  if (!cbs) return;
  var i = cbs.callbacks.indexOf(callback);
  if (i !== -1) cbs.callbacks.splice(i, 1);
  if (cbs.callbacks.length === 0) {
    delete stomp_subscription_callbacks[topic];
    delete stomp_subscription_destinations[topic];
  }
}

function stomp_send(destination, message) {
  if (!_nsp_ws_ready) return false; // the old client also failed silently
  return _nspWsSend({ type: "nspanel_core/publish", topic: destination, message: String(message) });
}

/* Token plumbing — the same silent sources the pages already use
 * (nspanelGetToken in base.js: the frontend hass via postMessage /
 * storage, the URL fallback). HA authenticates the websocket itself. */
function _nspWsToken() {
  try {
    if (typeof nspanelGetToken === "function") {
      var t = nspanelGetToken();
      if (t) return t;
    }
  } catch (e) {}
  return "";
}

function _nspWsTokenAsync(cb) {
  var t = _nspWsToken();
  if (t) { cb(t); return; }
  if (typeof nspanelFrontendHass !== "function") { cb(""); return; }
  nspanelFrontendHass().then(function (hass) {
    try {
      if (!hass || !hass.auth) { cb(""); return; }
      var a = hass.auth;
      var done = function (tok) {
        try {
          if (typeof tok === "string" && tok) { nspanelLiveToken = tok; cb(tok); return; }
        } catch (e) {}
        cb("");
      };
      if (typeof a.getAccessToken === "function") {
        Promise.resolve(a.getAccessToken()).then(done, function () { cb(""); });
      } else if (typeof a.refreshAccessToken === "function") {
        Promise.resolve(a.refreshAccessToken()).then(function () {
          done((a.data && a.data.access_token) || "");
        }, function () { cb(""); });
      } else {
        done((a.data && a.data.access_token) || "");
      }
    } catch (e) { cb(""); }
  }, function () { cb(""); });
}

function _nspWsHandle(msg) {
  var data;
  try { data = JSON.parse(msg.data); } catch (e) { return; }
  if (data.type === "auth_required") {
    _nspWsTokenAsync(function (tok) {
      if (!tok || !_nsp_ws || _nsp_ws.readyState !== WebSocket.OPEN) return;
      _nsp_ws.send(JSON.stringify({ type: "auth", access_token: tok }));
    });
    // The token may arrive a moment later (the chase is async): retry
    // the auth if we are still unauthenticated.
    var tries = 0;
    var poll = setInterval(function () {
      tries++;
      var stillWaiting = _nsp_ws && _nsp_ws.readyState === WebSocket.OPEN &&
        !_nsp_ws_ready && _nsp_ws._nsp_auth_pending;
      if (!stillWaiting || tries > 30) { clearInterval(poll); return; }
      var t = _nspWsToken();
      if (t) {
        clearInterval(poll);
        try { _nsp_ws.send(JSON.stringify({ type: "auth", access_token: t })); } catch (e) {}
      }
    }, 1000);
    return;
  }
  if (data.type === "auth_invalid") {
    // Refresh once, then reconnect cleanly (HA's own rejection).
    stomp_auth_failures += 1;
    if (stomp_auth_failures <= 3 && typeof nspanelRefreshTokenIfNeeded === "function") {
      try { nspanelRefreshTokenIfNeeded(true); } catch (e) {}
    }
    try { _nsp_ws.close(); } catch (e) {}
    return;
  }
  if (data.type === "auth_ok") {
    _nsp_ws._nsp_auth_pending = false;
    stomp_connected_callback();
    return;
  }
  if (data.type === "event") {
    var ev = data.event || {};
    if (ev.event_type === "nspanel_core_ui" && ev.data) {
      stomp_message_callback({ headers: { destination: ev.data.topic }, body: ev.data.message });
    }
    return;
  }
  if (data.type === "result" && data.success && data.id in _nsp_ws_awaiting) {
    var info = _nsp_ws_awaiting[data.id];
    delete _nsp_ws_awaiting[data.id];
    var topic = info && info.topic ? info.topic : info;
    var value = data.result && data.result.message;
    if (value !== null && value !== undefined) {
      if (info && info.only) {
        // deliver to the NEW callback only (the fresh card element after
        // an htmx refresh — the earlier callbacks already hold the value)
        try { info.only({ headers: { destination: topic }, body: value }); } catch (e) { console.error(e); }
      } else {
        stomp_message_callback({ headers: { destination: topic }, body: value });
      }
    }
  }
}

function _nspWsConnect() {
  if (_nsp_ws && (_nsp_ws.readyState === WebSocket.OPEN || _nsp_ws.readyState === WebSocket.CONNECTING)) return;
  try { _nsp_ws = new WebSocket(_nspWsUrl()); } catch (e) { return; }
  _nsp_ws._nsp_auth_pending = true;
  _nsp_ws.onmessage = _nspWsHandle;
  _nsp_ws.onclose = function () {
    var wasReady = _nsp_ws_ready;
    stomp_disconnected_callback();
    _nsp_ws = null;
    if (_nsp_ws_ready) _nsp_ws_ready = false;
    setTimeout(_nspWsConnect, _nsp_ws_backoff);
    _nsp_ws_backoff = Math.min(_nsp_ws_backoff * 2, 30000);
    if (wasReady) {} // reconnected transparently by the timeout above
  };
  _nsp_ws.onerror = function () { try { _nsp_ws.close(); } catch (e) {} };
}

$(document).ready(function () {
  // Only connect once the whole document has loaded and all callbacks
  // have been registered.
  _nspWsConnect();
});
