/* NSPanel Core — the app UI.
 * A panel_custom web component INSIDE Home Assistant: HA hands it the live
 * hass object; every byte of data rides HA's own websocket. No auth code —
 * there is none.
 *
 * P509: the presentation is a FAITHFUL port of the approved glasshouse mock
 * (the exact OKLCH palette, the cards, the tabs, the studio layout). The
 * app carries its own dark look — identical in HA's light AND dark themes.
 * The logic (the websocket flows, the validated saves, the send) is the
 * verified P501–P508 code, unchanged. */
class NSPanelCoreApp extends HTMLElement {
  constructor() {
    super();
    this._hass = null;
    this._unsub = null;
    this._view = "panels";
    this._data = { panels: [], discovered: [], rooms: [], events: [] };
    this._detail = null;
    this._detailMac = null;
    this._detailTab = "settings";
    this._design = null;
    this._designMac = null;
    this._selPage = 0;
    this._selTile = -1;
    this._entityQuery = "";
    this._status = "";
    this._updates = null;
  }
  get hass() { return this._hass; }
  set hass(h) {
    const first = !this._hass;
    this._hass = h;
    if (first && !this._unsub) this._boot();
  }
  connectedCallback() {
    if (!this._rendered) { this._renderShell(); this._rendered = true; }
    if (this._hass && !this._unsub) this._boot();
    this._paint();
  }
  disconnectedCallback() {
    if (this._unsub) { try { this._unsub(); } catch (e) {} this._unsub = null; }
  }
  async _boot() {
    try {
      this._data = await this._ws({ type: "nspanel_core/get_state" });
      this._unsub = await this.hass.connection.subscribeMessage(
        (m) => this._onPush(m), { type: "nspanel_core/subscribe" });
      // P511: the LIVE states for the 1:1 preview — the entity changes
      // update the tiles in place, exactly as the panel would render them
      try {
        this._unsubStates = await this.hass.connection.subscribeEvents(
          (e) => this._onHassState(e), "state_changed");
      } catch (e2) {}
      if (this._view === "updates") this._loadUpdates();
      this._paint();
    } catch (e) { this._status = "error: " + (e.message || e); this._paint(); }
  }
  _onPush(m) {
    if (m.kind === "status") {
      const p = this._data.panels.find((x) => x.mac === m.mac);
      if (p) { p.online = true; p.version = m.data.version || p.version; }
      if (this._detailMac === m.mac && this._detail) this._detail.telemetry = m.data;
      return; // P506: the status push never repaints (the typing survives)
    } else if (m.kind === "discovered") {
      if (!this._data.discovered.find((x) => x.node === m.panel.node))
        this._data.discovered.push(m.panel);
    } else if (m.kind === "log") {
      if (this._detailMac && this._detail && this._detail.panel.mac === m.ident)
        this._detail.logs.push(m.line);
    } else if (m.kind === "panels_changed" || m.kind === "rooms_changed") {
      this._refresh();
      return;
    }
    this._paintSafe();
  }
  _paintSafe() {
    try {
      const f = this.querySelector(":focus");
      if (f && (f.tagName === "INPUT" || f.tagName === "SELECT" || f.tagName === "TEXTAREA")) return;
    } catch (e) {}
    this._paint();
  }
  _stageButtonPress(n) {
    // P514: the simulated physical button — the configured action, exactly
    // what the panel will do after Send: the follow -> the relay command
    // on the wire; the detached -> the bound entity
    const p = this._data.panels.find((x) => x.mac === this._designMac);
    if (!p) return;
    if (p["button" + n + "_mode"] === "detached") {
      const ent = p["button" + n + "_entity"];
      if (ent) this._tilePress(ent);
      this._status = "the button " + n + " (detached) -> " + (ent || "no entity");
    } else {
      // P514: the follow -> the panel's OWN relay entity (created by the
      // app's MQTT discovery, the 0.4.4 manager's function): the toggle
      // goes out on the firmware's rN_cmd through HA, like the real press
      const slug = String(p.name || p.mac).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
      const eid = "switch." + slug + "_relay_" + n;
      const st = this._hass.states[eid];
      if (st) {
        this._hass.callService("switch", "toggle", { entity_id: eid });
        this._status = "the button " + n + " (the follow) -> the relay " + n;
      } else {
        const eid2 = "light." + slug + "_relay_" + n;
        if (this._hass.states[eid2]) {
          this._hass.callService("light", "toggle", { entity_id: eid2 });
          this._status = "the button " + n + " (the follow) -> the relay " + n;
        } else {
          this._status = "the relay " + n + " has no entity yet (the panel offline since the discovery)";
        }
      }
    }
    this._paint();
  }
  _onHassState(e) {
    // the 1:1 preview: the changed entity's tile updates in place —
    // no repaint, no focus loss, exactly the panel's immediate feedback
    const eid = e.data.entity_id;
    const st = e.data.new_state;
    if (!st) return;
    this.querySelectorAll(`[data-tileentity="${eid}"]`).forEach((el) => {
      const kind = el.dataset.tilekind;
      let v, lit = false;
      const s = String(st.state).toLowerCase();
      if (kind === "light" || kind === "switch" || kind === "fan") { v = s === "on" ? "ON" : "OFF"; lit = s === "on"; }
      else if (kind === "cover") { v = s === "open" ? "OPEN" : "CLOSED"; lit = s === "open"; }
      else if (kind === "climate") {
        const temp = st.attributes ? st.attributes.current_temperature : null;
        v = temp != null ? parseFloat(temp).toFixed(1) + "°" : "—";
      } else if (kind === "sensor") {
        if (s === "unknown" || s === "unavailable") v = "—";
        else { const unit = st.attributes && st.attributes.unit_of_measurement ? st.attributes.unit_of_measurement : ""; v = (s + unit).slice(0, 8); }
      } else { v = s === "on" ? "ON" : "—"; lit = s === "on"; }
      const vel = el.querySelector(".v");
      if (vel) vel.textContent = v;
      el.classList.toggle("lit", lit);
    });
  }
  _ws(msg) { return this.hass.callWS(msg); }
  _refresh() { return this._ws({ type: "nspanel_core/get_state" }).then((s) => { this._data = s; this._paint(); }); }

  _nav(view) {
    this._view = view;
    if (view === "updates") this._loadUpdates();
    if (view === "studio" && !this._design && this._data.panels.length)
      this._openStudio(this._data.panels[0].mac);
    this._paint();
  }
  _openDetail(mac) {
    this._view = "detail"; this._detailMac = mac; this._detailTab = "settings";
    this._ws({ type: "nspanel_core/get_panel_detail", mac }).then((d) => {
      this._detail = d; this._paint();
    });
    this._paint();
  }
  _openStudio(mac) {
    this._view = "studio"; this._designMac = mac; this._selPage = 0; this._selTile = -1;
    this._ws({ type: "nspanel_core/get_design", mac }).then((r) => {
      this._design = r.design;
      if (!this._design.pages) this._design.pages = [];
      this._paint();
    });
    this._paint();
  }
  _sendToPanel() {
    this._ws({ type: "nspanel_core/studio_send", mac: this._designMac })
      .then((r) => { this._status = "sent — " + (r.pages || "?") + " pages, the panel is updating"; this._paint(); })
      .catch((e) => { this._status = "the send failed: " + (e.message || e); this._paint(); });
  }
  _saveDesign() {
    this._ws({ type: "nspanel_core/save_design", design: this._design })
      .then(() => { this._status = "the design saved"; this._paint(); })
      .catch((e) => { this._status = "the save failed: " + (e.message || e); this._paint(); });
  }
  _sendCommand(mac, command, confirmText) {
    if (confirmText && !confirm(confirmText)) return;
    this._ws({ type: "nspanel_core/send_command", mac, command })
      .then(() => { this._status = command + " sent to " + mac; this._paint(); })
      .catch((e) => { this._status = "failed: " + (e.message || e); this._paint(); });
  }
  _accept(node) {
    const name = prompt("Panel name", node);
    if (name === null) return;
    this._ws({ type: "nspanel_core/accept_panel", mac: node, name: name || node })
      .then(() => this._refresh()).catch((e) => { this._status = String(e.message || e); this._paint(); });
  }
  _deny(node) { this._ws({ type: "nspanel_core/deny_panel", mac: node }).then(() => this._refresh()); }
  _addRoom() {
    const input = this.querySelector("#room_name");
    const name = (input?.value || "").trim();
    if (!name) { this._status = "type a room name first"; this._paint(); return; }
    this._ws({ type: "nspanel_core/add_room", name })
      .then(() => {
        this._status = "the room \"" + name + "\" created";
        if (input) { input.value = ""; input.blur(); }
        this._refresh();
      })
      .catch((e) => { this._status = "the room add failed: " + (e.message || e); this._paint(); });
  }
  _delRoom(id) {
    this._ws({ type: "nspanel_core/delete_room", room_id: id })
      .then(() => { this._status = "the room deleted"; this._refresh(); })
      .catch((e) => { this._status = "the delete failed: " + (e.message || e); this._paint(); });
  }
  _savePanelFields(mac, fields, stay) {
    this._ws({ type: "nspanel_core/set_panel", mac, fields })
      .then((r) => {
        this._status = "saved (" + Object.keys(r.applied || {}).length + " fields)";
        this._refresh();
        if (stay) { this._paint(); } else { this._openDetail(mac); }
      })
      .catch((e) => { this._status = String(e.message || e); this._paint(); });
  }
  _designOps() {
    const self = this;
    return {
      addPage() {
        const title = "Page " + (self._design.pages.length + 1);
        self._design.pages.push({ name: "page_" + Date.now().toString(36), title, tiles: [] });
        self._selPage = self._design.pages.length - 1;
        self._paint();
      },
      delPage(i) {
        if (!confirm("Delete this page?")) return;
        self._design.pages.splice(i, 1);
        self._selPage = 0; self._paint();
      },
      addTile(entityId, label, domain) {
        const page = self._design.pages[self._selPage];
        if (!page) return;
        page.tiles.push({ entity_id: entityId, label: label || entityId.split(".")[1], kind: domain });
        self._selTile = page.tiles.length - 1;
        self._paint();
      },
      delTile(i) {
        const page = self._design.pages[self._selPage];
        if (!page) return;
        page.tiles.splice(i, 1);
        self._selTile = -1; self._paint();
      },
    };
  }
  _entityOptions(current, domains) {
    const states = this._hass ? this.hass.states : {};
    const opts = [`<option value="">— none —</option>`];
    const names = [];
    for (const eid in states) {
      const domain = eid.split(".")[0];
      if (!domains.includes(domain)) continue;
      const st = states[eid];
      const name = st.attributes && st.attributes.friendly_name ? st.attributes.friendly_name : eid;
      names.push({ eid, name });
    }
    names.sort((a, b) => a.name.localeCompare(b.name));
    for (const { eid, name } of names)
      opts.push(`<option value="${eid}" ${current === eid ? "selected" : ""}>${name}</option>`);
    return opts.join("");
  }
  _entities() {
    const q = (this._entityQuery || "").toLowerCase().trim();
    const states = this._hass ? this.hass.states : {};
    const out = [];
    for (const eid in states) {
      const domain = eid.split(".")[0];
      if (!["light", "switch", "climate", "cover", "scene", "script", "sensor", "fan"].includes(domain)) continue;
      const st = states[eid];
      const name = st.attributes && st.attributes.friendly_name ? st.attributes.friendly_name : eid;
      if (q && !eid.toLowerCase().includes(q) && !name.toLowerCase().includes(q)) continue;
      out.push({ entity_id: eid, name, domain });
      if (out.length >= 30) break;
    }
    return out;
  }
  _loadUpdates() {
    this._ws({ type: "nspanel_core/update_status" }).then((u) => {
      this._updates = u; this._paint();
    }).catch(() => { this._updates = null; this._paint(); });
  }
  _updateEngine() {
    this._ws({ type: "nspanel_core/update_engine" })
      .then((r) => { this._status = "the engine updated to " + (r.version || "?"); this._loadUpdates(); })
      .catch((e) => { this._status = "the engine update failed: " + (e.message || e); this._loadUpdates(); });
  }
  _packTiles(tiles) {
    // P514: the EXACT mirror of display.py _place_tiles — the preview
    // geometry = the compiled geometry, slot for slot
    const COLS = 2, ROWS = 2;
    const slots = [[false, false], [false, false]];
    const out = [];
    for (const tile of tiles) {
        const w = Math.max(1, Math.min(2, parseInt(tile.w, 10) || 1));
        const h = Math.max(1, Math.min(2, parseInt(tile.h, 10) || 1));
        let placed = null;
        for (let row = 0; row < ROWS && !placed; row++) {
            for (let col = 0; col < COLS && !placed; col++) {
                let ok = true;
                for (let dh = 0; dh < h && ok; dh++)
                    for (let dc = 0; dc < w && ok; dc++)
                        if (col + dc >= COLS || row + dh >= ROWS || slots[row + dh][col + dc]) ok = false;
                if (ok) {
                    for (let dh = 0; dh < h; dh++)
                        for (let dc = 0; dc < w; dc++) slots[row + dh][col + dc] = true;
                    placed = { col, row, w, h };
                }
            }
        }
        if (!placed) continue;
        const x = 20 + placed.col * 230;
        const y = 60 + placed.row * 110;
        const wpx = placed.w * 210 + (placed.w - 1) * 20;
        const hpx = placed.h * 96 + (placed.h - 1) * 14;
        out.push({ x, y, wpx, hpx });
    }
    return out;
  }
  _tileState(tl) {
    // P511: the tile shows the REAL entity state, exactly like the panel
    const st = this._hass ? this._hass.states[tl.entity_id] : null;
    const s = st ? String(st.state).toLowerCase() : "unknown";
    const kind = tl.kind;
    if (kind === "light" || kind === "switch" || kind === "fan")
      return { v: s === "on" ? "ON" : "OFF", lit: s === "on" };
    if (kind === "climate") {
      const temp = st && st.attributes ? st.attributes.current_temperature : null;
      return { v: temp != null ? parseFloat(temp).toFixed(1) + "°" : "—", lit: false };
    }
    if (kind === "cover") return { v: s === "open" ? "OPEN" : "CLOSED", lit: s === "open" };
    if (kind === "sensor") {
      if (s === "unknown" || s === "unavailable") return { v: "—", lit: false };
      const unit = st.attributes && st.attributes.unit_of_measurement ? st.attributes.unit_of_measurement : "";
      return { v: (s + unit).slice(0, 8), lit: false };
    }
    return { v: s === "on" ? "ON" : "—", lit: s === "on" };
  }
  _tilePress(entityId) {
    // P511: the 1:1 press — the same routing the panel's touch does
    if (!entityId) return;
    const st = this._hass.states[entityId];
    if (!st) return;
    const domain = entityId.split(".")[0];
    if (["light", "switch", "fan"].includes(domain)) {
      // P511: the press = TOGGLE (the 0.4.4 semantics, no state race)
      this._hass.callService(domain, "toggle", { entity_id: entityId });
    } else if (domain === "scene" || domain === "script") {
      this._hass.callService(domain, "turn_on", { entity_id: entityId });
    } else if (domain === "input_button") {
      this._hass.callService(domain, "press", { entity_id: entityId });
    } else if (domain === "cover") {
      const service = st.state === "open" ? "close_cover" : "open_cover";
      this._hass.callService(domain, service, { entity_id: entityId });
    }
    // climate/sensor: nothing to press — the panel shows them read-only too
  }
  _ssWeatherRow(p) {
    const parts = [];
    if (p.show_weather && p.ss_outside_temp) parts.push("☁ 6.2°C");
    if (p.ss_room_temp) parts.push("⌂ 23.1°C");
    if (p.show_weather && p.ss_forecast) parts.push("Tue Wed Thu Fri Sat · 8° 7° 6° 6° 7°");
    if (p.show_weather && p.ss_wind) parts.push("↯ 12 km/h");
    if (p.show_weather && p.ss_rain) parts.push("☂ 40%");
    if (p.show_weather && p.ss_sunrise_sunset) parts.push("↑08:12 ↓15:48");
    return parts.map((x) => `<span class="ss-wxi">${x}</span>`).join("") ||
           `<span class="ss-wxi" style="opacity:.35">the weather row off</span>`;
  }
  _ssPreviewUpdate() {
    // the live preview inside the Display tab — only the preview re-renders
    const clock = this.querySelector("#sspv_clock");
    if (!clock) return;
    const val = (f) => { const el = this.querySelector(`[data-ss="${f}"]`); return el ? (el.type === "checkbox" ? el.checked : el.value) : ""; };
    const chk = val;
    clock.style.color = val("clock_color");
    clock.style.fontSize = ({ small: 22, medium: 30, large: 40, xlarge: 52 })[val("clock_size")] || 40;
    clock.style.fontWeight = chk("clock_bold") ? "700" : "200";
    clock.style.display = chk("clock_hidden") ? "none" : "";
    const date = this.querySelector("#sspv_date");
    if (date) {
      date.style.color = val("date_color");
      date.style.fontSize = ({ small: 11, medium: 14, large: 18 })[val("date_size")] || 14;
      date.style.fontWeight = chk("date_bold") ? "700" : "400";
      date.style.display = chk("date_hidden") ? "none" : "";
    }
    const wx = this.querySelector("#sspv_wx");
    if (wx) wx.innerHTML = this._ssWeatherRow({
      show_weather: chk("show_weather"), ss_outside_temp: chk("ss_outside_temp"),
      ss_room_temp: chk("ss_room_temp"), ss_forecast: chk("ss_forecast"),
      ss_wind: chk("ss_wind"), ss_rain: chk("ss_rain"),
      ss_sunrise_sunset: chk("ss_sunrise_sunset") });
  }

  /* ================= the shell: the mock's design system ================= */
  _renderShell() {
    this.innerHTML = `
      <style>
        nspanel-core-ui {
          /* the EXACT approved mock palette (OKLCH) */
          --bg: oklch(0.16 0.012 250);
          --bg-deep: oklch(0.12 0.01 250);
          --glass: color-mix(in oklab, white 5%, transparent);
          --glass-2: color-mix(in oklab, white 9%, transparent);
          --line: color-mix(in oklab, white 7%, transparent);
          --line-2: color-mix(in oklab, white 14%, transparent);
          --txt: oklch(0.93 0.01 240);
          --txt2: oklch(0.80 0.015 240);
          --muted: oklch(0.62 0.02 245);
          --muted2: oklch(0.48 0.02 245);
          --cyan: oklch(0.86 0.13 210);
          --green: oklch(0.80 0.15 162);
          --amber: oklch(0.83 0.12 75);
          --red: oklch(0.68 0.19 25);
          --radius: 16px;
          --radius-sm: 12px;
        }
        nspanel-core-ui {
          display: block; box-sizing: border-box;
          /* P510: fill the ENTIRE panel area — the app's background ends
             where the content ends otherwise, and HA's theme background
             shows below it (the two-tone "background for a background") */
          min-height: 100vh;
          color: var(--txt);
          font-family: system-ui, -apple-system, 'Segoe UI', sans-serif; font-size: 14px;
          background: linear-gradient(180deg, var(--bg), var(--bg-deep));
          padding: 22px 30px 70px;
        }
        nspanel-core-ui * { box-sizing: border-box; }
        nspanel-core-ui .brandrow {
          display: flex; align-items: center; gap: 12px; margin-bottom: 18px;
        }
        nspanel-core-ui .brandrow img { width: 32px; height: 32px; border-radius: 9px;
          box-shadow: 0 0 14px color-mix(in oklab, var(--cyan) 20%, transparent); }
        nspanel-core-ui .brandrow b { font-size: 15px; font-weight: 650; letter-spacing: .2px; }
        nspanel-core-ui .brandrow .ver { margin-left: auto; }
        nspanel-core-ui .ver {
          border: 1px solid var(--line-2); border-radius: 999px; padding: 5px 14px;
          font-size: 11.5px; color: var(--txt2); background: var(--glass); white-space: nowrap;
        }
        nspanel-core-ui .ver b { color: var(--cyan); font-weight: 650; }
        nspanel-core-ui .app-nav {
          display: flex; gap: 4px; margin-bottom: 20px;
          border-bottom: 1px solid var(--line);
        }
        nspanel-core-ui .app-nav-item {
          padding: 9px 18px 11px; font-size: 13.5px; color: var(--muted);
          cursor: pointer; border-bottom: 2px solid transparent; font-weight: 600;
          margin-bottom: -1px; user-select: none;
        }
        nspanel-core-ui .app-nav-item:hover { color: var(--txt2); }
        nspanel-core-ui .app-nav-item.active { color: var(--cyan); border-bottom-color: var(--cyan); }
        nspanel-core-ui .new-dot {
          display: inline-block; width: 7px; height: 7px; border-radius: 999px;
          background: var(--cyan); margin-left: 5px; vertical-align: 2px;
          box-shadow: 0 0 8px color-mix(in oklab, var(--cyan) 60%, transparent);
        }
        nspanel-core-ui .top { display: flex; align-items: center; justify-content: space-between; margin-bottom: 20px; gap: 14px; flex-wrap: wrap; }
        nspanel-core-ui .top h1 { font-size: 20px; font-weight: 650; margin: 0; letter-spacing: .2px; }
        nspanel-core-ui .top .sub { color: var(--muted); font-size: 12.5px; margin-top: 3px; }
        nspanel-core-ui .card {
          background: linear-gradient(160deg, rgba(255,255,255,.055), rgba(255,255,255,.02) 55%, rgba(0,0,0,.14));
          border: 1px solid var(--line);
          border-radius: var(--radius);
          padding: 16px 18px;
          margin-bottom: 12px;
          transition: border-color .15s;
        }
        nspanel-core-ui .card:hover { border-color: var(--line-2); }
        nspanel-core-ui .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
        nspanel-core-ui .row > div:first-child { min-width: 0; }
        nspanel-core-ui .row .name { overflow-wrap: anywhere; }
        nspanel-core-ui .row .btns { flex: 0 0 auto; }
        nspanel-core-ui .name { font-size: 15px; font-weight: 600; }
        nspanel-core-ui .meta { color: var(--muted); font-size: 12px; margin-top: 3px; line-height: 1.55; }
        nspanel-core-ui .pill {
          border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 650;
          background: var(--glass-2); color: var(--muted); display: inline-block; white-space: nowrap;
        }
        nspanel-core-ui .pill.on { background: color-mix(in oklab, var(--green) 16%, transparent); color: var(--green); }
        nspanel-core-ui .pill.off { background: color-mix(in oklab, var(--red) 15%, transparent); color: var(--red); }
        nspanel-core-ui .pill.new { background: color-mix(in oklab, var(--cyan) 14%, transparent); color: var(--cyan); }
        nspanel-core-ui .pill.amber { background: color-mix(in oklab, var(--amber) 15%, transparent); color: var(--amber); }
        nspanel-core-ui .btns { display: flex; gap: 8px; flex-wrap: wrap; }
        nspanel-core-ui .btn {
          border: 1px solid var(--line-2); background: var(--glass-2);
          color: var(--txt); border-radius: 12px; padding: 7px 14px; font-size: 12.5px;
          cursor: pointer; font-family: inherit; transition: all .12s; white-space: nowrap;
        }
        nspanel-core-ui .btn:hover { background: color-mix(in oklab, white 13%, transparent); transform: translateY(-1px); }
        nspanel-core-ui .btn.primary { border-color: color-mix(in oklab, var(--cyan) 45%, transparent); color: var(--cyan); }
        nspanel-core-ui .btn.primary:hover { background: color-mix(in oklab, var(--cyan) 10%, transparent); box-shadow: 0 0 20px color-mix(in oklab, var(--cyan) 12%, transparent); }
        nspanel-core-ui .btn.danger { border-color: color-mix(in oklab, var(--red) 40%, transparent); color: var(--red); }
        nspanel-core-ui .btn.ghost { border-color: transparent; color: var(--muted); }
        nspanel-core-ui .btn.ghost:hover { color: var(--txt); }
        nspanel-core-ui input[type=text], nspanel-core-ui input[type=number], nspanel-core-ui select {
          background: color-mix(in oklab, white 6%, transparent);
          border: 1px solid var(--line-2); color: var(--txt);
          border-radius: 12px; padding: 9px 13px; font-size: 13.5px;
          font-family: inherit; outline: none; width: 100%;
        }
        nspanel-core-ui input:focus, nspanel-core-ui select:focus {
          border-color: color-mix(in oklab, var(--cyan) 55%, transparent);
          box-shadow: 0 0 0 3px color-mix(in oklab, var(--cyan) 10%, transparent);
        }
        nspanel-core-ui input[type=color] { width: 100%; height: 34px; border: 1px solid var(--line-2);
          border-radius: 10px; background: var(--glass); padding: 2px; cursor: pointer; }
        nspanel-core-ui input[type=range] { width: 100%; accent-color: var(--cyan); }
        nspanel-core-ui input[type=checkbox] { accent-color: var(--cyan); width: auto; }
        nspanel-core-ui label { display: block; color: var(--muted); font-size: 11.5px;
          margin: 12px 0 5px; text-transform: uppercase; letter-spacing: .8px; }
        nspanel-core-ui label.inline { display: flex; align-items: center; gap: 7px;
          text-transform: none; letter-spacing: 0; font-size: 12.5px; color: var(--txt2); margin: 8px 0 0; }
        nspanel-core-ui h2.sec { font-size: 11.5px; text-transform: uppercase; letter-spacing: 1.4px;
          color: var(--muted); margin: 24px 0 10px; font-weight: 650; }
        nspanel-core-ui hr.thin { border: none; border-top: 1px solid var(--line); margin: 13px 0; }
        nspanel-core-ui .empty { color: var(--muted2); font-size: 13px; padding: 8px 0; }
        nspanel-core-ui .status { position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%);
          background: rgba(10,13,17,.94); border: 1px solid color-mix(in oklab, var(--cyan) 40%, transparent);
          color: var(--cyan); font-size: 12.5px; padding: 9px 18px; border-radius: 999px;
          box-shadow: 0 6px 24px rgba(0,0,0,.45); z-index: 50; max-width: 70vw; text-align: center;
          opacity: 0; pointer-events: none; transition: opacity .25s; }
        nspanel-core-ui .status.show { opacity: 1; }
        nspanel-core-ui .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 22px; }
        nspanel-core-ui .stat {
          border-radius: var(--radius); padding: 14px 16px;
          background: linear-gradient(160deg, rgba(255,255,255,.055), rgba(255,255,255,.02) 55%, rgba(0,0,0,.14));
          border: 1px solid var(--line);
        }
        nspanel-core-ui .stat .v { font-size: 23px; font-weight: 700; }
        nspanel-core-ui .stat .k { color: var(--muted); font-size: 10.5px; text-transform: uppercase; letter-spacing: 1.1px; margin-top: 3px; }
        nspanel-core-ui .c-cyan { color: var(--cyan); }
        nspanel-core-ui .c-green { color: var(--green); }
        nspanel-core-ui .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
        nspanel-core-ui .tabs { display: flex; gap: 4px; margin-bottom: 14px; background: var(--glass); padding: 4px; border-radius: 12px; width: fit-content; }
        nspanel-core-ui .tab { padding: 7px 16px; border-radius: 10px; font-size: 12.5px; color: var(--muted); cursor: pointer; user-select: none; }
        nspanel-core-ui .tab.active { color: var(--cyan); background: color-mix(in oklab, var(--cyan) 10%, transparent); font-weight: 600; }
        nspanel-core-ui .chip { border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600;
          background: color-mix(in oklab, var(--cyan) 9%, transparent); color: var(--txt2); display: inline-block; margin: 2px 4px 2px 0; }
        nspanel-core-ui .mode-toggle { display: flex; gap: 4px; background: var(--glass); padding: 4px; border-radius: 12px; width: fit-content; }
        nspanel-core-ui .mode-opt { padding: 7px 18px; border-radius: 10px; font-size: 12.5px; color: var(--muted); cursor: pointer; user-select: none; }
        nspanel-core-ui .mode-opt.active { color: var(--cyan); background: color-mix(in oklab, var(--cyan) 10%, transparent); font-weight: 600; }
        nspanel-core-ui .stage-wrap { max-width: 560px; margin: 0 auto 12px; }
        /* P517: the REPLICATED device — matched to the real product photo:
           one continuous glass face (the screen AND the buttons sit under
           it), the lighter matte button band with the seams, the rim
           light on the edges, the reflection sweep across everything */
        nspanel-core-ui .stage-device { position: relative; aspect-ratio: 1/1;
          border-radius: 3.5% / 3.3%;
          background:
            linear-gradient(180deg, #212429 0%, #17191d 34%, #101216 78%, #0d0f12 100%);
          box-shadow:
            0 20px 60px rgba(0,0,0,.6),
            0 4px 14px rgba(0,0,0,.45),
            inset 0 0 0 1px rgba(255,255,255,.09),
            inset 0 1px 0 rgba(255,255,255,.16),
            inset 0 -1px 0 rgba(0,0,0,.55); }
        nspanel-core-ui .stage-device.stage-device--us { aspect-ratio: 0.5; border-radius: 12px; }
        nspanel-core-ui .stage-face { position: absolute; inset: 0; border-radius: inherit;
          background: radial-gradient(140% 100% at 28% -4%, rgba(255,255,255,.07), transparent 55%); }
        nspanel-core-ui .stage-glare { position: absolute; inset: 0; border-radius: inherit; pointer-events: none;
          background: linear-gradient(118deg,
            rgba(255,255,255,.13) 0%, rgba(255,255,255,.06) 16%,
            rgba(255,255,255,.015) 30%, transparent 44%,
            transparent 82%, rgba(255,255,255,.045) 100%); }
        /* the black glass surround (the measured: 93.8% x 57% at 3.5%/8.3%) */
        nspanel-core-ui .stage-screen { position: absolute; left: 3.5%; top: 8.3%; width: 93.8%; height: 57%;
          overflow: hidden; background: #07090c; border-radius: 2px;
          box-shadow: inset 0 0 0 1px rgba(0,0,0,.85), inset 0 0 26px rgba(0,0,0,.5); }
        nspanel-core-ui .stage-screen::after { content: ""; position: absolute; inset: 0; pointer-events: none;
          background: linear-gradient(118deg, rgba(255,255,255,.10) 0%, rgba(255,255,255,.03) 24%, transparent 42%);
          border-radius: inherit; }
        /* the ACTIVE display area inside the glass — the measured 480x320
           region: 83.7% x 91.6% of the glass at 6.9%/3.3% */
        nspanel-core-ui .stage-active { position: absolute; left: 6.9%; top: 3.3%; width: 83.7%; height: 91.6%;
          overflow: hidden; }
        /* the 120-type: the portrait face (~0.5), the portrait screen
           (the active 272x480), the buttons band at the bottom */
        nspanel-core-ui .stage-device--us .stage-screen { left: 6%; top: 3.5%; width: 88%; height: 76%; }
        nspanel-core-ui .stage-device--us .stage-active { left: 4%; top: 3%; width: 92%; height: 94%; }
        nspanel-core-ui .stage-usnote { position: absolute; inset: 0; display: grid; place-items: center;
          color: var(--muted); font-size: 11px; text-align: center; padding: 0 10%; }
        nspanel-core-ui .stage-pagebg { position: absolute; inset: 0; }
        nspanel-core-ui .stage-tiles { position: absolute; inset: 0; }
        nspanel-core-ui .stage-tiles .nsp-tile { position: absolute; border-radius: 6px; padding: 2% 2.5%;
          display: flex; flex-direction: column; justify-content: space-between; cursor: pointer;
          transition: filter .12s; }
        nspanel-core-ui .stage-tiles .nsp-tile:hover { filter: brightness(1.3); }
        nspanel-core-ui .stage-tiles .nsp-tile.sel { outline: 1px solid color-mix(in oklab, var(--cyan) 65%, transparent); }
        nspanel-core-ui .stage-editoverlay { position: absolute; inset: 0; pointer-events: none; }
        /* the physical buttons: the lighter matte band, the seams, the
           rounded inner corners — like the real device */
        /* the buttons: the measured band 73.4%..94%, the halves with the
           divider at 50.1% */
        nspanel-core-ui .stage-btn { position: absolute; top: 73.4%; height: 20.6%;
          background: linear-gradient(180deg, #34383e 0%, #2b2e33 60%, #23262a 100%);
          cursor: pointer; transition: filter .12s, box-shadow .12s;
          box-shadow: inset 0 0 0 1px rgba(0,0,0,.4), inset 0 1px 0 rgba(255,255,255,.10); }
        nspanel-core-ui .stage-btn1 { left: 3.6%; width: 45.1%; border-radius: 4px 0 0 4px; }
        nspanel-core-ui .stage-btn2 { left: 50.2%; width: 46.4%; border-radius: 0 4px 4px 0;
          border-left: 1px solid rgba(0,0,0,.55); }
        nspanel-core-ui .stage-btn:hover { filter: brightness(1.18);
          box-shadow: inset 0 0 0 1px rgba(0,0,0,.4), inset 0 0 22px color-mix(in oklab, var(--cyan) 12%, transparent); }
        nspanel-core-ui .stage-device--us .stage-btn { top: 81.5%; height: 12.5%; }
        nspanel-core-ui .studio { display: grid; grid-template-columns: 240px 1fr 300px; gap: 12px; align-items: start; }
        @media (max-width: 1100px) { nspanel-core-ui .studio { grid-template-columns: 1fr; } }
        nspanel-core-ui .pages-list .pg { display: flex; align-items: center; gap: 9px; padding: 9px 12px; border-radius: var(--radius-sm);
          cursor: pointer; border: 1px solid transparent; font-size: 13px; }
        nspanel-core-ui .pages-list .pg:hover { background: var(--glass); }
        nspanel-core-ui .pages-list .pg.active { border-color: color-mix(in oklab, var(--cyan) 30%, transparent); background: color-mix(in oklab, var(--cyan) 8%, transparent); color: var(--cyan); }
        nspanel-core-ui .pg .n { width: 22px; height: 22px; border-radius: 8px; background: var(--glass-2);
          display: grid; place-items: center; font-size: 11px; font-weight: 700; }
        nspanel-core-ui .nsp-screen { aspect-ratio: 1.5/1; width: 100%; max-width: 460px; margin: 0 auto;
          border-radius: 18px; border: 1px solid var(--line-2);
          background: linear-gradient(180deg, #05070a, #0a0e14); padding: 14px;
          display: flex; flex-direction: column; gap: 10px;
          box-shadow: inset 0 0 40px rgba(0,0,0,.5), 0 0 30px rgba(0,0,0,.4); }
        nspanel-core-ui .nsp-time { text-align: center; font-size: 30px; font-weight: 200; color: #dfe7ee; letter-spacing: 2px; }
        nspanel-core-ui .nsp-date { text-align: center; color: var(--muted); font-size: 11px; margin-top: -6px; }
        nspanel-core-ui .nsp-tiles { display: grid; grid-template-columns: repeat(4, 1fr); gap: 9px; flex: 1; }
        nspanel-core-ui .nsp-tile { border-radius: 12px; background: linear-gradient(160deg, rgba(255,255,255,.05), rgba(0,0,0,.25));
          border: 1px solid var(--line); padding: 9px; cursor: pointer;
          display: flex; flex-direction: column; justify-content: space-between; min-height: 52px; }
        nspanel-core-ui .nsp-tile:hover { border-color: var(--line-2); }
        nspanel-core-ui .nsp-tile.sel { border-color: color-mix(in oklab, var(--cyan) 55%, transparent); }
        nspanel-core-ui .nsp-tile .t { color: var(--muted); font-size: 10px; }
        nspanel-core-ui .nsp-tile .v { color: var(--txt); font-size: 14px; font-weight: 600; }
        nspanel-core-ui .nsp-tile.lit .v { color: var(--amber); }
        nspanel-core-ui .ss-preview { background: linear-gradient(180deg, #05070a, #0a0e14);
          border: 1px solid var(--line-2); border-radius: 14px; padding: 20px;
          display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 5px;
          box-shadow: inset 0 0 40px rgba(0,0,0,.5); }
        nspanel-core-ui .ss-clock { font-weight: 200; letter-spacing: 2px; }
        nspanel-core-ui .ss-wx { display: flex; gap: 12px; flex-wrap: wrap; justify-content: center;
          color: var(--muted); font-size: 11.5px; margin-top: 8px; }
        nspanel-core-ui .ss-wxi { white-space: nowrap; }
        nspanel-core-ui .logbox { font-family: ui-monospace, 'SF Mono', Menlo, monospace; font-size: 11.5px;
          background: rgba(0,0,0,.35); border: 1px solid var(--line); border-radius: var(--radius-sm);
          padding: 12px 14px; color: var(--txt2); line-height: 1.75; max-height: 320px; overflow-y: auto; }
        nspanel-core-ui .entlist { max-height: 260px; overflow-y: auto; }
        nspanel-core-ui .ent { display: flex; justify-content: space-between; gap: 8px; padding: 7px 10px;
          border-radius: 10px; cursor: pointer; font-size: 12.5px; }
        nspanel-core-ui .ent:hover { background: var(--glass); }
        nspanel-core-ui .ent .d { color: var(--muted); font-size: 11px; }
        nspanel-core-ui .hwrow { display: grid; grid-template-columns: 240px 1fr; gap: 18px; align-items: start; }
        @media (max-width: 900px) { nspanel-core-ui .hwrow { grid-template-columns: 1fr; } }
        nspanel-core-ui .hwrow .hwfield select { max-width: 420px; }
      </style>
      <div class="brandrow">
        <img src="/nspanel_core_static/logo.png" alt="" draggable="false">
        <b>NSPanel Core</b>
        <span class="ver">v<b>1.0.0</b></span>
      </div>
      <div class="app-nav">
        <div class="app-nav-item" data-v="panels">Panels</div>
        <div class="app-nav-item" data-v="studio">Studio</div>
        <div class="app-nav-item" data-v="rooms">Rooms</div>
        <div class="app-nav-item" data-v="updates">Updates</div>
        <div class="app-nav-item" data-v="logs">Logs</div>
      </div>
      <div class="status"></div>
      <div id="content"></div>
    `;
    this.querySelectorAll(".app-nav-item").forEach((item) => {
      item.addEventListener("click", () => this._nav(item.dataset.v));
    });
  }
  _paint() {
    if (!this._rendered) this._renderShell();
    this.querySelectorAll(".app-nav-item").forEach((x) => {
      x.classList.toggle("active", x.dataset.v === this._view ||
        (x.dataset.v === "panels" && this._view === "detail"));
      // P509: the new-dot only when the discovery actually has candidates
      let dot = x.querySelector(".new-dot");
      if (x.dataset.v === "panels" && this._data.discovered.length > 0 && !dot)
        x.insertAdjacentHTML("beforeend", `<span class="new-dot"></span>`);
      else if (dot && !(x.dataset.v === "panels" && this._data.discovered.length > 0))
        dot.remove();
    });
    const st = this.querySelector(".status");
    if (st) {
      st.textContent = this._status || "";
      st.classList.toggle("show", !!this._status);
      if (this._status) {
        clearTimeout(this._statusTimer);
        this._statusTimer = setTimeout(() => {
          this._status = "";
          if (st.isConnected) { st.textContent = ""; st.classList.remove("show"); }
        }, 4000);
      }
    }
    const c = this.querySelector("#content");
    if (!c) return;
    const fn = this["_view_" + this._view];
    c.innerHTML = fn ? fn.call(this) : "";
    this._bind(c);
  }
  _bind(root) {
    root.querySelectorAll("[data-cmd]").forEach((b) => {
      b.addEventListener("click", () => this._sendCommand(b.dataset.cmd, b.dataset.command, b.dataset.confirm));
    });
    root.querySelectorAll("[data-accept]").forEach((b) => {
      b.addEventListener("click", () => this._accept(b.dataset.accept));
    });
    root.querySelectorAll("[data-deny]").forEach((b) => {
      b.addEventListener("click", () => this._deny(b.dataset.deny));
    });
    root.querySelectorAll("[data-open]").forEach((b) => {
      b.addEventListener("click", () => this._openDetail(b.dataset.open));
    });
    root.querySelectorAll("[data-studio]").forEach((b) => {
      b.addEventListener("click", () => this._openStudio(b.dataset.studio));
    });
    root.querySelectorAll("[data-autotoggle]").forEach((s) => {
      s.addEventListener("click", () => {
        const p = this._data.panels.find((x) => x.mac === s.dataset.autotoggle);
        if (p) this._savePanelFields(p.mac, { auto_update: !p.auto_update });
      });
    });
    root.querySelectorAll("[data-delroom]").forEach((b) => {
      b.addEventListener("click", () => {
        const room = this._data.rooms.find((r) => r.id === parseInt(b.dataset.delroom, 10));
        const panels = this._data.panels.filter((p) => p.room_id === room?.id && !p.denied);
        const warn = panels.length
          ? `Delete the room "${room?.name}"? The ${panels.length} panel(s) in it will be unassigned.`
          : `Delete the room "${room?.name}"?`;
        if (confirm(warn)) this._delRoom(parseInt(b.dataset.delroom, 10));
      });
    });
    const roomAdd = root.querySelector("#room_add");
    if (roomAdd) roomAdd.addEventListener("click", () => this._addRoom());
    const roomName = root.querySelector("#room_name");
    if (roomName) roomName.addEventListener("keydown", (e) => { if (e.key === "Enter") this._addRoom(); });
    // the detail's tabs
    root.querySelectorAll("[data-tab]").forEach((t) => {
      t.addEventListener("click", () => { this._detailTab = t.dataset.tab; this._paint(); });
    });
    // the dim slider: the live %
    const dim = root.querySelector('[data-f="screen_dim"]');
    if (dim) dim.addEventListener("input", () => {
      const out = root.querySelector("#dimv");
      if (out) out.textContent = dim.value + "%";
    });
    const saveP = root.querySelector("#panel_save");
    if (saveP) saveP.addEventListener("click", () => {
      const fields = {};
      root.querySelectorAll("[data-f]").forEach((el) => {
        const f = el.dataset.f;
        if (f === "screen_dim" || f === "dim_after_min" || f === "ss_timeout") {
          const n = parseInt(el.value, 10);
          if (!isNaN(n)) fields[f] = n;
        } else if (f === "room_id") {
          fields[f] = parseInt(el.value, 10) || 0;
        } else {
          fields[f] = el.value;
        }
      });
      this._savePanelFields(this._detailMac, fields);
    });
    const saveD = root.querySelector("#display_save");
    if (saveD) saveD.addEventListener("click", () => {
      const fields = {};
      root.querySelectorAll("[data-ss]").forEach((el) => {
        const f = el.dataset.ss;
        if (f === "ss_timeout") {
          const n = parseInt(el.value, 10);
          if (!isNaN(n)) fields[f] = n;
        } else if (el.type === "checkbox") {
          fields[f] = el.checked;
        } else {
          fields[f] = el.value;
        }
      });
      this._savePanelFields(this._detailMac, fields);
    });
    this._bindUpdates(root);
    root.querySelectorAll("[data-tilelabel]").forEach((inp) => {
      inp.addEventListener("tilelabel", (e) => {
        const page = this._design.pages[this._selPage];
        if (page && page.tiles[e.detail.i] !== undefined) {
          page.tiles[e.detail.i].label = String(e.detail.value).slice(0, 24);
          this._saveDesign();
        }
      });
    });
    const sendBtn = root.querySelector("#studio_send");
    if (sendBtn) sendBtn.addEventListener("click", () => this._sendToPanel());
    const saveDsn = root.querySelector("#design_save");
    if (saveDsn) saveDsn.addEventListener("click", () => this._saveDesign());
    const pageAdd = root.querySelector("#page_add");
    if (pageAdd) pageAdd.addEventListener("click", () => {
      const inp = root.querySelector("#page_title");
      const title = (inp?.value || "").trim() || "Page " + (this._design.pages.length + 1);
      this._design.pages.push({ name: "page_" + Date.now().toString(36), title, tiles: [] });
      this._selPage = this._design.pages.length - 1;
      if (inp) inp.value = "";
      this._paint();
    });
    root.querySelectorAll("[data-delpage]").forEach((b) => {
      b.addEventListener("click", () => {
        if (!confirm("Delete this page?")) return;
        this._design.pages.splice(parseInt(b.dataset.delpage, 10), 1);
        this._selPage = 0; this._paint();
      });
    });
    root.querySelectorAll("[data-deltile]").forEach((b) => {
      b.addEventListener("click", () => {
        this._design.pages[this._selPage].tiles.splice(parseInt(b.dataset.deltile, 10), 1);
        this._selTile = -1; this._paint();
      });
    });
    root.querySelectorAll("[data-selpage]").forEach((el) => {
      el.addEventListener("click", () => { this._selPage = parseInt(el.dataset.selpage, 10); this._paint(); });
    });
    root.querySelectorAll("[data-seltile]").forEach((el) => {
      el.addEventListener("click", () => {
        this._selTile = parseInt(el.dataset.seltile, 10);
        // P514: the press = the panel's touch in BOTH modes; the Customise
        // also opens the tile's editor
        if (el.dataset.tileentity) this._tilePress(el.dataset.tileentity);
        this._paint();
      });
    });
    // the Customise / Preview modes
    root.querySelectorAll("[data-mode]").forEach((m) => {
      m.addEventListener("click", () => { this._studioMode = m.dataset.mode; this._paint(); });
    });
    // the simulated physical buttons: the configured action
    root.querySelectorAll("[data-stagebtn]").forEach((b) => {
      b.addEventListener("click", () => this._stageButtonPress(parseInt(b.dataset.stagebtn, 10)));
    });
    // the tile size
    root.querySelectorAll("[data-tilesize]").forEach((s) => {
      s.addEventListener("change", () => {
        const i = parseInt(s.dataset.tilesize, 10);
        const tile = this._design.pages[this._selPage].tiles[i];
        const parts = s.value.split("x");
        tile.w = parseInt(parts[0], 10); tile.h = parseInt(parts[1], 10);
        this._paint();
      });
    });
    // the tile colours: the live preview + the design
    root.querySelectorAll("[data-tilebg]").forEach((c) => {
      c.addEventListener("input", () => {
        const i = parseInt(c.dataset.tilebg, 10);
        this._design.pages[this._selPage].tiles[i].bg = c.value;
        this._paint();
      });
    });
    root.querySelectorAll("[data-tilefg]").forEach((c) => {
      c.addEventListener("input", () => {
        const i = parseInt(c.dataset.tilefg, 10);
        this._design.pages[this._selPage].tiles[i].fg = c.value;
        this._paint();
      });
    });
    // the page bg colour
    root.querySelectorAll("[data-pagebg]").forEach((c) => {
      c.addEventListener("input", () => {
        this._design.pages[this._selPage].bg = c.value;
        this._paint();
      });
    });
    const studioSel = root.querySelector("#studio_panel");
    if (studioSel) studioSel.addEventListener("change", () => {
      this._openStudio(studioSel.value);
    });
    const entSearch = root.querySelector("#entity_search");
    if (entSearch) entSearch.addEventListener("input", () => {
      this._entityQuery = entSearch.value; this._paint();
    });
    root.querySelectorAll("[data-addentity]").forEach((b) => {
      b.addEventListener("click", () => {
        this._designOps().addTile(b.dataset.addentity, b.dataset.name, b.dataset.domain);
      });
    });
    // the live screensaver preview (the studio + the Display tab)
    root.querySelectorAll("[data-ss]").forEach((el) => {
      el.addEventListener("input", () => this._ssPreviewUpdate());
      el.addEventListener("change", () => this._ssPreviewUpdate());
    });
    const ssSave2 = root.querySelector("#ss_save");
    if (ssSave2) ssSave2.addEventListener("click", () => {
      const fields = {};
      root.querySelectorAll("[data-ss]").forEach((el) => {
        const f = el.dataset.ss;
        if (f === "ss_timeout") {
          const n = parseInt(el.value, 10);
          if (!isNaN(n)) fields[f] = n;
        } else if (el.type === "checkbox") {
          fields[f] = el.checked;
        } else {
          fields[f] = el.value;
        }
      });
      this._savePanelFields(this._designMac, fields, true);
    });
    root.querySelectorAll('[data-f="button1_mode"],[data-f="button2_mode"]').forEach((s) => {
      s.addEventListener("change", () => {
        if (this._view !== "studio" || !this._designMac) return;
        this._savePanelFields(this._designMac, { [s.dataset.f]: s.value }, true);
      });
    });
    const hwSave = root.querySelector("#hw_save");
    if (hwSave) hwSave.addEventListener("click", () => {
      const fields = {};
      root.querySelectorAll("[data-f]").forEach((el) => {
        const f = el.dataset.f;
        fields[f] = f === "room_id" ? (parseInt(el.value, 10) || 0) : el.value;
      });
      this._savePanelFields(this._designMac, fields, true);
    });
  }
  _bindUpdates(root) {
    const btn = root.querySelector("[data-updengine]");
    if (btn) btn.addEventListener("click", () => this._updateEngine());
  }

  /* ================= the views ================= */
  _top(title, sub, ver) {
    return `<div class="top">
      <div><h1>${title}</h1><div class="sub">${sub}</div></div>
      ${ver ? `<span class="ver">${ver}</span>` : ""}
    </div>`;
  }
  _view_panels() {
    const accepted = this._data.panels.filter((p) => !p.denied);
    return `
      ${this._top("Panels", "The detail, the settings, the hardware — per panel.",
        `${accepted.filter((p) => p.online).length} / ${accepted.length} online`)}
      <div class="stats" style="grid-template-columns:repeat(2, 1fr)">
        <div class="stat"><div class="v c-green">${accepted.filter((p) => p.online).length} / ${accepted.length}</div><div class="k">panels online</div></div>
        <div class="stat"><div class="v">${this._data.rooms.length}</div><div class="k">rooms</div></div>
      </div>
      ${this._data.discovered.length === 0 ? "" : `
      <h2 class="sec">New on the network</h2>
      <div class="card">
        ${this._data.discovered.map((d) => `
          <div class="row">
            <div><div class="name">${d.node} <span class="pill new">new</span></div>
            <div class="meta">${d.project || ""} ${d.version ? "· v" + d.version : ""} · via mDNS</div></div>
            <div class="btns">
              <button class="btn primary" data-accept="${d.node}">Accept</button>
              <button class="btn danger" data-deny="${d.node}">Ignore</button>
            </div>
          </div><hr class="thin">`).join("")}
        <div class="meta">Accepted panels never appear here again — the discovery forgets them the moment you accept.</div>
      </div>`}
      <h2 class="sec">Your panels</h2>
      ${accepted.length === 0 ? `<div class="card"><div class="empty">No panels yet — new panels appear here the moment they join the network.</div></div>`
        : accepted.map((p) => `
          <div class="card">
            <div class="row">
              <div><div class="name">${p.name} <span class="pill ${p.online ? "on" : "off"}">${p.online ? "online" : "offline"}</span>
                ${p.auto_update ? `<span class="pill amber">auto</span>` : ""}</div>
              <div class="meta">${p.mac} · ${p.family} · ${p.version ? "v" + p.version : "no version"} · ${p.ip || "no ip"}</div></div>
              <div class="btns">
                <button class="btn" data-open="${p.mac}">Open</button>
                <button class="btn" data-studio="${p.mac}">Studio</button>
              </div>
            </div>
          </div>`).join("")}`;
  }
  _view_detail() {
    if (!this._detail) return `<div class="card"><div class="empty">Loading…</div></div>`;
    const p = this._detail.panel;
    const t = this._detail.telemetry || {};
    const logs = this._detail.logs || [];
    const roomOpts = [`<option value="0">— none —</option>`].concat(
      this._data.rooms.map((r) => `<option value="${r.id}" ${p.room_id === r.id ? "selected" : ""}>${r.name}</option>`));
    const tabs = ["settings", "display", "hardware", "logs"];
    const tabTitles = { settings: "Settings", display: "Display", hardware: "Hardware", logs: "Logs" };
    const panes = {
      settings: `
        <div class="grid2">
          <div><label>Display name</label><input type="text" data-f="name" value="${p.name}"></div>
          <div><label>Room</label><select data-f="room_id">${roomOpts.join("")}</select></div>
        </div>
        <div class="grid2" style="margin-top:14px">
          <div><div class="meta" style="margin-top:0">Hostname: <b style="color:var(--txt2)">${p.hostname || p.mac}</b></div>
               <div class="meta">MAC: <b style="color:var(--txt2)">${p.mac}</b></div></div>
          <div><label>Temperature unit</label>
            <select data-f="temp_unit">
              <option value="c" ${p.temp_unit === "c" ? "selected" : ""}>Celsius</option>
              <option value="f" ${p.temp_unit === "f" ? "selected" : ""}>Fahrenheit</option>
            </select></div>
        </div>
        <h2 class="sec">Panel model</h2>
        <div class="grid2">
          <div><label>Region / model</label>
            <select data-f="model">
              <option value="eu" ${p.model === "eu" ? "selected" : ""}>EU — 480×320</option>
              <option value="us" ${p.model === "us" ? "selected" : ""}>US — 480×272</option>
              ${p.model ? "" : `<option value="" selected>auto (not detected yet)</option>`}
            </select>
            <div class="meta">Detected automatically the first time the panel pulls its graphics. The Studio's preview uses the panel's real aspect.</div></div>
          <div></div>
        </div>
        <h2 class="sec">Physical buttons</h2>
        <div class="grid2">
          <div><label>Button 1</label>
            <select data-f="button1_mode">
              <option value="follow" ${p.button1_mode === "follow" ? "selected" : ""}>Follow relay 1 (the default)</option>
              <option value="detached" ${p.button1_mode === "detached" ? "selected" : ""}>Detached — control an entity</option>
            </select>
            ${p.button1_mode === "detached" ? `<label>Button 1 toggles</label>
              <select data-f="button1_entity">${this._entityOptions(p.button1_entity, ["switch", "light", "fan", "scene", "script", "cover", "input_button"])}</select>` : ""}</div>
          <div><label>Button 2</label>
            <select data-f="button2_mode">
              <option value="follow" ${p.button2_mode === "follow" ? "selected" : ""}>Follow relay 2 (the default)</option>
              <option value="detached" ${p.button2_mode === "detached" ? "selected" : ""}>Detached — control an entity</option>
            </select>
            ${p.button2_mode === "detached" ? `<label>Button 2 toggles</label>
              <select data-f="button2_entity">${this._entityOptions(p.button2_entity, ["switch", "light", "fan", "scene", "script", "cover", "input_button"])}</select>` : ""}</div>
        </div>
        <div class="row" style="margin-top:16px">
          <div><div class="name" style="font-size:13.5px">Auto-update</div>
          <div class="meta">Flash new firmware when the app updates it</div></div>
          <div class="switch ${p.auto_update ? "on" : ""}" data-autotoggle="${p.mac}"
               style="position:relative;width:42px;height:24px;border-radius:999px;background:var(--glass);border:1px solid var(--line-2);cursor:pointer"></div>
        </div>
        <div class="btns" style="margin-top:16px">
          <button class="btn primary" id="panel_save">Save</button>
          <button class="btn" data-cmd="${p.mac}" data-command="firmware_update"
                  data-confirm="Flash the current firmware to this panel?">Update firmware</button>
          <button class="btn ghost" data-cmd="${p.mac}" data-command="reboot"
                  data-confirm="Reboot this panel?">Reboot</button>
          <button class="btn danger" data-delpanel="${p.mac}">Delete panel</button>
        </div>`,
      display: `
        <div class="grid2">
          <div class="ss-preview">
            <div class="ss-clock" id="sspv_clock" style="color:${p.clock_color};font-size:${({ small: 22, medium: 30, large: 40, xlarge: 52 })[p.clock_size] || 40}px;${p.clock_bold ? "font-weight:700" : ""};${p.clock_hidden ? "display:none" : ""}">21:36</div>
            <div class="ss-clock" id="sspv_date" style="color:${p.date_color};font-size:${({ small: 11, medium: 14, large: 18 })[p.date_size] || 14}px;${p.date_bold ? "font-weight:700" : ""};${p.date_hidden ? "display:none" : ""}">Tuesday 9 December</div>
            <div class="ss-wx" id="sspv_wx">${this._ssWeatherRow(p)}</div>
          </div>
          <div>
            <label>Screensaver mode</label>
            <select data-ss="screensaver_mode">
              ${["clock", "photo", "blank"].map((m) => `<option value="${m}" ${p.screensaver_mode === m ? "selected" : ""}>${m === "clock" ? "clock + weather" : m === "photo" ? "with background" : "off (blank)"}</option>`).join("")}
            </select>
            <label>Awake time (seconds, 0 = never)</label>
            <input type="number" data-ss="ss_timeout" value="${p.ss_timeout}" min="0" max="3600">
            <label>Clock font size</label>
            <select data-ss="clock_size">
              ${["small", "medium", "large", "xlarge"].map((s) => `<option value="${s}" ${p.clock_size === s ? "selected" : ""}>${s}</option>`).join("")}
            </select>
            <label class="inline"><input type="checkbox" data-ss="clock_bold" ${p.clock_bold ? "checked" : ""}> bold clock</label>
            <label class="inline"><input type="checkbox" data-ss="clock_hidden" ${p.clock_hidden ? "checked" : ""}> hide clock</label>
          </div>
        </div>
        <div class="grid2" style="margin-top:14px">
          <div><label>Clock color</label><input type="color" data-ss="clock_color" value="${p.clock_color}">
               <label>Date color</label><input type="color" data-ss="date_color" value="${p.date_color}"></div>
          <div><label>Date font size</label>
            <select data-ss="date_size">
              ${["small", "medium", "large"].map((s) => `<option value="${s}" ${p.date_size === s ? "selected" : ""}>${s}</option>`).join("")}
            </select>
            <label class="inline"><input type="checkbox" data-ss="date_bold" ${p.date_bold ? "checked" : ""}> bold date</label>
            <label class="inline"><input type="checkbox" data-ss="date_hidden" ${p.date_hidden ? "checked" : ""}> hide date</label></div>
        </div>
        <h2 class="sec">Weather on the screensaver</h2>
        <label class="inline"><input type="checkbox" data-ss="show_weather" ${p.show_weather ? "checked" : ""}> weather row</label>
        <label class="inline"><input type="checkbox" data-ss="ss_outside_temp" ${p.ss_outside_temp ? "checked" : ""}> outside temperature</label>
        <label class="inline"><input type="checkbox" data-ss="ss_room_temp" ${p.ss_room_temp ? "checked" : ""}> room temperature</label>
        <label class="inline"><input type="checkbox" data-ss="ss_forecast" ${p.ss_forecast ? "checked" : ""}> 5-day forecast</label>
        <label class="inline"><input type="checkbox" data-ss="ss_wind" ${p.ss_wind ? "checked" : ""}> wind</label>
        <label class="inline"><input type="checkbox" data-ss="ss_rain" ${p.ss_rain ? "checked" : ""}> rain</label>
        <label class="inline"><input type="checkbox" data-ss="ss_sunrise_sunset" ${p.ss_sunrise_sunset ? "checked" : ""}> sunrise / sunset</label>
        <div class="grid2" style="margin-top:10px">
          <div><label>Outside temp override (max 24)</label><input type="text" data-ss="outside_override" value="${p.outside_override || ""}" maxlength="24"></div>
          <div><label>Room temp override (max 24)</label><input type="text" data-ss="room_override" value="${p.room_override || ""}" maxlength="24"></div>
        </div>
        <h2 class="sec">Screen</h2>
        <label>Screen dim level — <b id="dimv" style="color:var(--cyan)">${p.screen_dim}%</b></label>
        <input type="range" min="5" max="100" value="${p.screen_dim}" data-f="screen_dim">
        <label>Dim after (minutes)</label>
        <input type="number" data-f="dim_after_min" value="${p.dim_after_min}" min="1" max="120" style="max-width:140px">
        <div class="btns" style="margin-top:16px"><button class="btn primary" id="display_save">Save display</button></div>`,
      hardware: `
        <div class="meta" style="line-height:1.9">
          Temperature <b style="color:var(--txt2)">${t.temperature != null ? t.temperature + "°C" : "—"}</b><br>
          Wi-Fi <b style="color:var(--txt2)">${t.rssi != null ? t.rssi + " dBm" : "—"}</b> ·
          RAM <b style="color:var(--txt2)">${t.ram_usage != null ? t.ram_usage + "%" : "—"}</b><br>
          IP <b style="color:var(--txt2)">${t.ip || p.ip || "—"}</b> ·
          firmware <b style="color:var(--txt2)">${p.version || "not reported"}</b>
        </div>`,
      logs: logs.length ? `<div class="logbox">${logs.map((l) => `<div>${l}</div>`).join("")}</div>`
                         : `<div class="empty">No log lines yet — the panel's own log lands here as it reports.</div>`,
    };
    return `
      ${this._top(p.name, `${p.mac} · ${p.hostname || "no hostname"}`,
        `<span class="pill ${p.online ? "on" : "off"}">${p.online ? "online" : "offline"}</span>`)}
      <div class="card" style="padding:0;overflow:hidden">
        <div style="padding:16px 18px 0">
          <div class="tabs">
            ${tabs.map((tb) => `<div class="tab ${this._detailTab === tb ? "active" : ""}" data-tab="${tb}">${tabTitles[tb]}</div>`).join("")}
          </div>
        </div>
        <div style="padding:18px">${panes[this._detailTab] || panes.settings}</div>
      </div>`;
  }
  _view_studio() {
    if (!this._design) return `<div class="card"><div class="empty">Loading the design…</div></div>`;
    const pages = this._design.pages || [];
    const page = pages[this._selPage];
    const entities = this._entities();
    const p = this._data.panels.find((x) => x.mac === this._designMac) ||
              { screensaver_mode: "clock", clock_color: "#c8cbce", clock_size: "large",
                clock_bold: false, clock_hidden: false, date_color: "#8b93a1",
                date_size: "medium", date_bold: false, date_hidden: false,
                show_weather: true, ss_outside_temp: true, ss_room_temp: true,
                ss_forecast: false, ss_wind: false, ss_rain: false,
                ss_sunrise_sunset: false, ss_timeout: 15,
                outside_override: "", room_override: "",
                button1_mode: "follow", button2_mode: "follow",
                button1_entity: "", button2_entity: "", model: "eu" };
    const modelPill = p.model ? `<span class="pill ${p.model === "eu" ? "new" : "amber"}">${p.model.toUpperCase()}</span>` : `<span class="pill">model?</span>`;
    const panelOpts = this._data.panels.filter((x) => !x.denied)
      .map((x) => `<option value="${x.mac}" ${x.mac === this._designMac ? "selected" : ""}>${x.name}</option>`).join("");
    const selTile = page && page.tiles[this._selTile];
    // the stage: the EXACT generator geometry (480x320, the 2x2 slots)
    const pageBg = page && page.bg ? page.bg : "#0f1921";
    const placements = page ? this._packTiles(page.tiles) : [];
    const mode = this._studioMode || "customise";
    const tileHtml = (interactive) => {
      if (!page) return "";
      let out = "";
      for (let ti = 0; ti < page.tiles.length && ti < placements.length; ti++) {
        const tl = page.tiles[ti], pl = placements[ti];
        const stt = this._tileState(tl);
        const bg = tl.bg || "#141c26";
        const fg = tl.fg || "#c8cbce";
        const litBg = tl.bg ? this._lightenHex(tl.bg) : "";
        const style = `left:${(pl.x / 480 * 100).toFixed(2)}%;top:${(pl.y / 320 * 100).toFixed(2)}%;` +
                      `width:${(pl.wpx / 480 * 100).toFixed(2)}%;height:${(pl.hpx / 320 * 100).toFixed(2)}%;` +
                      `background:${stt.lit && litBg ? litBg : bg};color:${fg};`;
        out += `<div class="nsp-tile ${stt.lit ? "lit" : ""} ${ti === this._selTile && mode === "customise" ? "sel" : ""}"
                  style="${style}" data-seltile="${ti}" data-tileentity="${tl.entity_id}" data-tilekind="${tl.kind}"
                  title="${tl.entity_id}${interactive ? " — press to toggle" : ""}">
                  <div class="t">${(tl.label || "").toUpperCase().slice(0, 16)}</div>
                  <div class="v">${stt.v}</div>
                </div>`;
      }
      return out;
    };

    return `
      ${this._top("Studio", "The design drives every pixel — nothing fixed.", `${modelPill} <span class="pill on">${mode === "customise" ? "customise" : "preview"}</span>`)}
      <div class="card">
        <div class="row">
          <div class="row" style="gap:12px;flex:1;min-width:0">
            <div class="mode-toggle">
              <div class="mode-opt ${mode === "customise" ? "active" : ""}" data-mode="customise">Customise</div>
              <div class="mode-opt ${mode === "preview" ? "active" : ""}" data-mode="preview">Preview</div>
            </div>
            <select id="studio_panel" style="width:auto;min-width:190px">${panelOpts}</select>
          </div>
          <div class="btns">
            <button class="btn" id="design_save">Save design</button>
            <button class="btn primary" id="studio_send">Send to panel</button>
          </div>
        </div>
      </div>
      <div class="stage-wrap">
        <div class="stage-device ${p.model === "us" ? "stage-device--us" : ""}">
          <div class="stage-face"></div>
          <div class="stage-glare"></div>
          ${page ? `
          <div class="stage-screen" id="stage_screen">
            <div class="stage-active" id="stage_active">
              <div class="stage-pagebg" style="background:${pageBg}"></div>
              <div class="stage-tiles">${tileHtml(mode === "preview")}</div>
              ${mode === "customise" ? `<div class="stage-editoverlay"></div>` : ""}
            </div>
          </div>
          ${p.model === "us" ? `<div class="stage-usnote">The US pages are portrait (272×480) — the portrait kit is the next step; the EU design is shown here until then.</div>` : ""}` : ""}
          <div class="stage-btn stage-btn1" data-stagebtn="1" title="The physical button 1: ${p.button1_mode === "detached" ? ("detached → " + (p.button1_entity || "no entity")) : "follow relay 1"}"></div>
          <div class="stage-btn stage-btn2" data-stagebtn="2" title="The physical button 2: ${p.button2_mode === "detached" ? ("detached → " + (p.button2_entity || "no entity")) : "follow relay 2"}"></div>
        </div>
        ${page && mode === "customise" ? `<div class="meta" style="text-align:center;margin-top:6px">This is the page exactly as it compiles — the background, the tiles, the colours. Click a tile to customise it.</div>` : ""}
        ${page && mode === "preview" ? `<div class="meta" style="text-align:center;margin-top:6px">The press works exactly as after Send — the tiles toggle, the buttons work their configured function.</div>` : ""}
      </div>
      ${mode === "customise" ? `
      <div class="studio" style="margin-top:12px">
        <div class="card" style="padding:12px">
          <div class="name" style="font-size:13px;margin-bottom:8px">Pages</div>
          <div class="pages-list">
            ${pages.map((pg, i) => `
              <div class="pg ${i === this._selPage ? "active" : ""}" data-selpage="${i}">
                <span class="n">${i + 1}</span> ${pg.title || pg.name}
                <button class="btn ghost" style="margin-left:auto;padding:2px 6px" data-delpage="${i}">✕</button>
              </div>`).join("")}
            <div class="pg" style="border-style:dashed;justify-content:center;color:var(--muted)" id="page_add_btn">
              + Add page
            </div>
          </div>
          ${page ? `
            <hr class="thin">
            <label>Page background colour</label>
            <input type="color" value="${pageBg}" data-pagebg="${this._selPage}">
            <div class="meta" style="margin-top:8px">Every pixel of this page is yours — the colour drives the compiled panel.</div>` : ""}
        </div>
        <div class="card" style="padding:12px">
          <div class="name" style="font-size:13px;margin-bottom:2px">${selTile ? "Tile — " + (selTile.label || selTile.entity_id) : "The tiles"}</div>
          <div class="meta" style="margin-bottom:8px">${selTile ? selTile.entity_id + " · " + selTile.kind : "Click a tile on the panel to customise it."}</div>
          ${selTile ? `
            <label>Label on the panel</label>
            <input type="text" value="${selTile.label}" data-tilelabel="${this._selTile}"
                   onchange="this.dispatchEvent(new CustomEvent('tilelabel', {bubbles: true, detail: {i: ${this._selTile}, value: this.value}}))">
            <label>Size on the grid</label>
            <select data-tilesize="${this._selTile}">
              <option value="1x1" ${(parseInt(selTile.w, 10) || 1) === 1 && (parseInt(selTile.h, 10) || 1) === 1 ? "selected" : ""}>Small — 1×1</option>
              <option value="2x1" ${(parseInt(selTile.w, 10) || 1) === 2 && (parseInt(selTile.h, 10) || 1) === 1 ? "selected" : ""}>Wide — 2×1</option>
              <option value="1x2" ${(parseInt(selTile.w, 10) || 1) === 1 && (parseInt(selTile.h, 10) || 1) === 2 ? "selected" : ""}>Tall — 1×2</option>
              <option value="2x2" ${(parseInt(selTile.w, 10) || 1) === 2 && (parseInt(selTile.h, 10) || 1) === 2 ? "selected" : ""}>Big — 2×2</option>
            </select>
            <div class="grid2" style="margin-top:10px">
              <div><label>Tile colour</label><input type="color" value="${selTile.bg || "#141c26"}" data-tilebg="${this._selTile}"></div>
              <div><label>Text colour</label><input type="color" value="${selTile.fg || "#c8cbce"}" data-tilefg="${this._selTile}"></div>
            </div>
            <button class="btn danger" style="width:100%;margin-top:12px" data-deltile="${this._selTile}">Remove tile</button>
            <hr class="thin">` : ""}
          <input type="text" id="entity_search" placeholder="Search your entities…" value="${this._entityQuery}">
          <div class="entlist" style="margin-top:8px">
            ${entities.map((e) => `
              <div class="ent" data-addentity="${e.entity_id}" data-name="${e.name}" data-domain="${e.domain}">
                <span>${e.name}</span><span class="d">${e.domain}</span>
              </div>`).join("")}
            ${entities.length === 0 ? `<div class="empty">No matching entities.</div>` : ""}
          </div>
        </div>
      </div>

      <h2 class="sec">Screensaver</h2>
      <div class="card">
        <div class="studio" style="grid-template-columns:300px 1fr">
          <div class="ss-preview" style="aspect-ratio:1.5/1">
            <div class="ss-clock" id="sspv_clock" style="color:${p.clock_color};font-size:${({ small: 20, medium: 26, large: 34, xlarge: 44 })[p.clock_size] || 34}px;${p.clock_bold ? "font-weight:700" : ""};${p.clock_hidden ? "display:none" : ""}">21:36</div>
            <div class="ss-clock" id="sspv_date" style="color:${p.date_color};font-size:${({ small: 10, medium: 13, large: 17 })[p.date_size] || 13}px;${p.date_bold ? "font-weight:700" : ""};${p.date_hidden ? "display:none" : ""}">Tuesday 9 December</div>
            <div class="ss-wx" id="sspv_wx">${this._ssWeatherRow(p)}</div>
          </div>
          <div>
            <div class="grid2">
              <div><label>Screensaver mode</label>
                <select data-ss="screensaver_mode">
                  ${["clock", "photo", "blank"].map((m) => `<option value="${m}" ${p.screensaver_mode === m ? "selected" : ""}>${m === "clock" ? "clock + weather" : m === "photo" ? "with background" : "off (blank)"}</option>`).join("")}
                </select>
                <label>Awake time (seconds, 0 = never)</label>
                <input type="number" data-ss="ss_timeout" value="${p.ss_timeout}" min="0" max="3600"></div>
              <div>
                <label class="inline"><input type="checkbox" data-ss="show_weather" ${p.show_weather ? "checked" : ""}> weather row</label>
                <label class="inline"><input type="checkbox" data-ss="ss_outside_temp" ${p.ss_outside_temp ? "checked" : ""}> outside temperature</label>
                <label class="inline"><input type="checkbox" data-ss="ss_room_temp" ${p.ss_room_temp ? "checked" : ""}> room temperature</label>
                <label class="inline"><input type="checkbox" data-ss="ss_forecast" ${p.ss_forecast ? "checked" : ""}> 5-day forecast</label>
                <label class="inline"><input type="checkbox" data-ss="ss_wind" ${p.ss_wind ? "checked" : ""}> wind</label>
                <label class="inline"><input type="checkbox" data-ss="ss_rain" ${p.ss_rain ? "checked" : ""}> rain</label>
                <label class="inline"><input type="checkbox" data-ss="ss_sunrise_sunset" ${p.ss_sunrise_sunset ? "checked" : ""}> sunrise / sunset</label>
              </div>
            </div>
            <div class="grid2" style="margin-top:10px">
              <div>
                <label>Clock colour</label><input type="color" data-ss="clock_color" value="${p.clock_color}">
                <label class="inline"><input type="checkbox" data-ss="clock_bold" ${p.clock_bold ? "checked" : ""}> bold</label>
                <label class="inline"><input type="checkbox" data-ss="clock_hidden" ${p.clock_hidden ? "checked" : ""}> hide clock</label>
                <label>Clock font size</label>
                <select data-ss="clock_size">
                  ${["small", "medium", "large", "xlarge"].map((s) => `<option value="${s}" ${p.clock_size === s ? "selected" : ""}>${s}</option>`).join("")}
                </select></div>
              <div>
                <label>Date colour</label><input type="color" data-ss="date_color" value="${p.date_color}">
                <label class="inline"><input type="checkbox" data-ss="date_bold" ${p.date_bold ? "checked" : ""}> bold</label>
                <label class="inline"><input type="checkbox" data-ss="date_hidden" ${p.date_hidden ? "checked" : ""}> hide date</label>
                <label>Date font size</label>
                <select data-ss="date_size">
                  ${["small", "medium", "large"].map((s) => `<option value="${s}" ${p.date_size === s ? "selected" : ""}>${s}</option>`).join("")}
                </select></div>
            </div>
            <div class="grid2" style="margin-top:10px">
              <div><label>Outside temp override (max 24)</label><input type="text" data-ss="outside_override" value="${p.outside_override || ""}" maxlength="24"></div>
              <div><label>Room temp override (max 24)</label><input type="text" data-ss="room_override" value="${p.room_override || ""}" maxlength="24"></div>
            </div>
            <div class="btns" style="margin-top:14px">
              <button class="btn primary" id="ss_save">Save screensaver</button>
            </div>
          </div>
        </div>
      </div>

      <h2 class="sec">Physical buttons — this panel</h2>
      <div class="card">
        <div class="hwrow">
          <div class="hwlabel"><div class="name" style="font-size:13.5px">Button 1</div>
            <div class="meta">The left physical button behind the screen.</div></div>
          <div class="hwfield">
            <select data-f="button1_mode">
              <option value="follow" ${p.button1_mode === "follow" ? "selected" : ""}>Follow relay 1 (the default)</option>
              <option value="detached" ${p.button1_mode === "detached" ? "selected" : ""}>Detached — control a Home Assistant entity instead</option>
            </select>
            ${p.button1_mode === "detached" ? `<label style="margin-top:8px">Button 1 toggles</label>
              <select data-f="button1_entity">${this._entityOptions(p.button1_entity, ["switch", "light", "fan", "scene", "script", "cover", "input_button"])}</select>` : ""}
          </div>
        </div>
        <hr class="thin">
        <div class="hwrow">
          <div class="hwlabel"><div class="name" style="font-size:13.5px">Button 2</div>
            <div class="meta">The right physical button behind the screen.</div></div>
          <div class="hwfield">
            <select data-f="button2_mode">
              <option value="follow" ${p.button2_mode === "follow" ? "selected" : ""}>Follow relay 2 (the default)</option>
              <option value="detached" ${p.button2_mode === "detached" ? "selected" : ""}>Detached — control a Home Assistant entity instead</option>
            </select>
            ${p.button2_mode === "detached" ? `<label style="margin-top:8px">Button 2 toggles</label>
              <select data-f="button2_entity">${this._entityOptions(p.button2_entity, ["switch", "light", "fan", "scene", "script", "cover", "input_button"])}</select>` : ""}
          </div>
        </div>
        <div class="meta" style="margin-top:10px">Follow = the button works its own relay, like the hardware default. Detached = the button does NOT touch the relay; it toggles the entity you pick. The panel's own relay switches live in Home Assistant already — the app never binds a panel's relay to itself.</div>
        <div class="btns" style="margin-top:14px">
          <button class="btn primary" id="hw_save">Save buttons</button>
        </div>
      </div>` : `
      <div class="card">
        <div class="meta">This is what the panel will show after Send — the pages, the tiles, the colours and the presses, exactly as compiled. Switch to Customise to edit.</div>
      </div>`}`;
  }
  _lightenHex(hex, amount = 0.22) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ""));
    if (!m) return hex;
    const n = parseInt(m[1], 16);
    const f = (c) => Math.min(255, Math.round(c + (255 - c) * amount));
    const r = f((n >> 16) & 255), g = f((n >> 8) & 255), b = f(n & 255);
    return "#" + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
  }
  _view_rooms() {
    const byRoom = {};
    for (const p of this._data.panels) {
      if (p.denied) continue;
      byRoom[p.room_id] = byRoom[p.room_id] || [];
      byRoom[p.room_id].push(p);
    }
    return `
      ${this._top("Rooms", "The rooms organise the panels and the studio.", `${this._data.rooms.length} rooms`)}
      <div class="card">
        ${this._data.rooms.length === 0 ? `<div class="empty" style="padding:14px 0">No rooms yet — create the first one below.</div>`
          : this._data.rooms.map((r) => {
              const panels = byRoom[r.id] || [];
              return `
                <div class="row" style="margin-top:10px">
                  <div>
                    <div class="name" style="font-size:13.5px">${r.name}
                      <span class="pill" style="margin-left:6px">${panels.length} panel${panels.length === 1 ? "" : "s"}</span></div>
                    <div class="meta">${panels.length ? panels.map((x) => `<span class="chip">${x.name}</span>`).join("") : "No panels assigned yet."}</div>
                  </div>
                  <div class="btns">
                    <button class="btn danger" data-delroom="${r.id}">Delete</button>
                  </div>
                </div><hr class="thin">`;
            }).join("")}
        <div class="row" style="margin-top:14px">
          <input type="text" id="room_name" placeholder="New room name — type and press Enter or Add room">
          <button class="btn primary" id="room_add" style="flex:0 0 auto">Add room</button>
        </div>
      </div>`;
  }
  _view_updates() {
    const u = this._updates;
    const ch = (title, meta, disk, latest, available) => `
      <div class="card">
        <div class="row">
          <div><div class="name">${title}</div>
          <div class="meta">${meta}<br>installed: ${disk || "—"} ${latest ? "· available: " + latest : ""}</div></div>
          ${available
            ? (title.includes("engine")
                ? `<button class="btn primary" data-updengine>Update engine</button>`
                : `<span class="pill amber">update via the Marketplace</span>`)
            : `<span class="pill on">current</span>`}
        </div>
      </div>`;
    return `
      ${this._top("Updates", "The engine, the graphics and the panel firmware — explicit actions only.", "")}
      ${u ? `
        ${ch("The panel engine", "The compiler, the HMI kit, the stock graphics — updated by the app in one atomic swap. No restart.", u.engine.disk, u.engine.latest, u.engine.update_available)}
        <h2 class="sec">Panel firmware</h2>
        ${this._data.panels.filter((x) => !x.denied).length === 0
          ? `<div class="card"><div class="empty">No panels yet.</div></div>`
          : this._data.panels.filter((x) => !x.denied).map((x) => `
            <div class="card">
              <div class="row">
                <div><div class="name">${x.name} <span class="pill ${x.online ? "on" : "off"}">${x.online ? "online" : "offline"}</span></div>
                <div class="meta">${x.mac} · ${x.version ? "v" + x.version : "no version reported"} · ${x.auto_update ? "auto-update ON" : "manual"}</div></div>
                <div class="btns">
                  <button class="btn" data-open="${x.mac}">Open</button>
                  ${x.auto_update ? "" : `<button class="btn" data-cmd="${x.mac}" data-command="firmware_update" data-confirm="Flash the current firmware to ${x.name}?">Update firmware</button>`}
                </div>
              </div>
            </div>`).join("")}
        <div class="card"><div class="meta">The NSPanel Core integration itself updates through the Marketplace — there is no update button here by design.</div></div>`
      : `<div class="card"><div class="empty">Checking the update channels…</div></div>`}`;
  }
  _view_logs() {
    const evs = (this._data.events || []).slice().reverse();
    const fmt = (e) => {
      const when = new Date().toTimeString().slice(0, 8);
      if (e.kind === "status") return `${when} · status · ${e.mac} online`;
      if (e.kind === "log") return `${when} · log · ${e.ident}: ${e.line}`;
      if (e.kind === "discovered") return `${when} · discovery · ${e.panel.node} appeared`;
      return `${when} · ${e.kind || "event"}`;
    };
    return `
      ${this._top("Logs", "What the app did, most recent first.", "")}
      <div class="card">
        ${evs.length ? `<div class="logbox">${evs.map((e) => `<div>${fmt(e)}</div>`).join("")}</div>`
                     : `<div class="empty">Nothing yet — the events appear as the panels connect and the settings change.</div>`}
      </div>
      <div class="card">
        <div class="meta">The per-panel logs live on each panel's page (Panels → Open → Logs).</div>
      </div>`;
  }
}
customElements.define("nspanel-core-ui", NSPanelCoreApp);
// the element created BEFORE the define ran (HA creates the panel element
// when the frontend boots, the module loads after): render + boot it now.
document.querySelectorAll("nspanel-core-ui").forEach((el) => {
  el._renderShell();
  el._rendered = true;
  if (el._hass && !el._unsub) el._boot();
  el._paint();
});
