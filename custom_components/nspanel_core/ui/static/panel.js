// NSPanel Core sidebar panel (panel_custom, embed_iframe).
//
// Home Assistant renders a bare <iframe> (no hass-subpage title bar) for
// embed_iframe panels and writes a shim document into it. The shim loads this
// module, which renders the NSPanel Core UI in a full-size inner iframe.
//
// Auth strategy: HA pushes live updates (including the hass object) into the
// shim context. If HA assigns .hass to this element, forward the live access
// token to the UI iframe via postMessage — same origin throughout. This does
// NOT depend on browser token storage at all, so it keeps working when
// localStorage/sessionStorage is empty, partitioned, or wiped by privacy
// tools. Storage-based lookup in the UI remains as fallback.
class NSPanelCorePanel extends HTMLElement {
  _extractToken(h) {
    try {
      if (!h || !h.auth) return "";
      const a = h.auth;
      return (a.data && a.data.access_token) ||
             (typeof a.accessToken === "string" ? a.accessToken : "") ||
             (a.tokens && a.tokens.access_token) || "";
    } catch (e) { return ""; }
  }

  async _refreshTokenFromHass(h) {
    try {
      const a = h && h.auth;
      if (!a) return "";
      let t = this._extractToken(h);
      if (t) return t;
      if (typeof a.getAccessToken === "function") {
        try { t = await a.getAccessToken(); } catch (e1) {}
      }
      if (!t && typeof a.refreshAccessToken === "function") {
        try { await a.refreshAccessToken(); } catch (e2) {}
        t = (a.data && a.data.access_token) ||
            (typeof a.accessToken === "string" ? a.accessToken : "") ||
            (a.tokens && a.tokens.access_token) || "";
      }
      return (typeof t === "string" ? t : "") || "";
    } catch (e) { return ""; }
  }

  _applyToken(t) {
    /* P395 (user: "I'm sick and tired of your HA auth token"): the UI
     * rides the session cookie — no token forwarding, no cookie writes,
     * no postMessage. The machinery here is retired. */
  }

  set hass(h) {
    /* P395 (user: "I'm sick and tired of your HA auth token"): the token
     * chase is RETIRED — the UI page loads immediately and rides the
     * session cookie for every same-origin request, exactly like the
     * Home Climate app rides its panel. */
  }

  connectedCallback() {
    if (this._done) return;
    this._done = true;

    this.style.cssText = "display:block;width:100%;height:100%;min-height:100vh;";

    const iframe = document.createElement("iframe");
    /* P395: the iframe loads the UI DIRECTLY — the session cookie carries
     * the auth; no token, no URL parameter, no waiting. */
    iframe.src = "/nspanel_core/ui";
    iframe.title = "NSPanel Core";
    iframe.style.cssText = "border:0;width:100%;height:100%;min-height:100vh;display:block;";
    iframe.setAttribute("allowfullscreen", "");
    this._frame = iframe;

    this.appendChild(iframe);
    /* P311: the app delivers its token LATE. Keep reading the LIVE hass
     * and try async refresh/getAccessToken until we have a token. The
     * public shell still loads immediately and can self-authenticate. */
    /* P395: the token poll is retired with the rest of the chase — the
     * iframe loaded the UI directly above. */
  }

  _exchangeSession(token) {
    try {
      fetch("/nspanel_core/auth_session", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "Authorization": "Bearer " + token
        },
        body: "{}"
      }).catch(function () {});
    } catch (e) {}
  }

  _pushToken() {
    try {
      if (!this._liveToken || !this._frame || !this._frame.contentWindow) return;
      this._frame.contentWindow.postMessage(
        { type: "nspanel-hass-token", access_token: this._liveToken },
        window.location.origin
      );
    } catch (e) {}
  }
}

customElements.define("nspanel-core-panel", NSPanelCorePanel);
