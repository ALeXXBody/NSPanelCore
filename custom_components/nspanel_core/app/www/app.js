/* NSPanel Core — the app UI.
 * A panel_custom web component INSIDE Home Assistant: HA hands it the live
 * hass object; every byte of data rides HA's own websocket. No auth code —
 * there is none.
 *
 * P509: the presentation is a FAITHFUL port of the approved glasshouse mock
 * (the exact OKLCH palette, the cards, the tabs, the studio layout). The
 * app carries its own dark look — identical in HA's light AND dark themes.
 * The logic (the websocket flows, the validated saves, the send) is the
 * verified P501–P508 code, unchanged.
 *
 * P555: every user/MQTT-controlled string (the panel and room names, the
 * discovered hostnames, the card labels, the entity friendly names) is
 * escaped before it touches innerHTML — a rogue LAN device publishing a
 * crafted status payload must not inject script into HA's panel. */
const esc = (s) => String(s == null ? "" : s)
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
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
    // P522: the free screensaver — the selected element group
    this._ssSelEl = "";
    /* the kit's screensaver geometry: the group anchor (the FIRST comp of
     * the group — the same anchor the compile's normalize_ss_layout uses)
     * + the group's bounding box for the clamps. 480x320 page. */
    this._SS_KIT = {
      clock:     { ax: 150, ay: 91,  bx: 150, by: 91,  bw: 200, bh: 88 },
      date:      { ax: 175, ay: 202, bx: 175, by: 202, bw: 300, bh: 56 },
      wx:        { ax: 24,  ay: 236, bx: 24,  by: 236, bw: 64,  bh: 64 },
      outtemp:   { ax: 100, ay: 240, bx: 100, by: 240, bw: 190, bh: 52 },
      roomtemp:  { ax: 100, ay: 288, bx: 100, by: 288, bw: 190, bh: 32 },
      forecast0: { ax: 310, ay: 120, bx: 262, by: 120, bw: 210, bh: 40 },
      forecast1: { ax: 310, ay: 160, bx: 262, by: 160, bw: 210, bh: 40 },
      forecast2: { ax: 310, ay: 200, bx: 262, by: 200, bw: 210, bh: 40 },
      forecast3: { ax: 310, ay: 240, bx: 262, by: 240, bw: 210, bh: 40 },
      forecast4: { ax: 310, ay: 280, bx: 262, by: 280, bw: 210, bh: 40 },
    };
    this._SS_LABELS = {
      clock: "Clock", date: "Date", wx: "Weather icon",
      outtemp: "Outside temperature", roomtemp: "Room temperature",
      forecast0: "Forecast row 1", forecast1: "Forecast row 2",
      forecast2: "Forecast row 3", forecast3: "Forecast row 4",
      forecast4: "Forecast row 5",
    };
    /* the .zi truth — the digit advance per compiled font size (baked from
     * the real fonts). The preview measures the SAME typeface in the
     * browser and scales the text by the ratio, so the preview's widths
     * equal the panel's (the compiler rasterises at ~0.76x the browser's
     * nominal px for the same em size). */
    this._SS_ZI_ADV = { 24: 10, 32: 13, 48: 20, 64: 27 };
    this._SS_RATIO = null; // measured once against the loaded webfont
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
      this._paint();
    } catch (e) { this._status = "error: " + (e.message || e); this._paint(); }
  }
  _onPush(m) {
    if (m.kind === "status") {
      const p = this._data.panels.find((x) => x.mac === m.mac);
      if (p) { p.online = true; p.version = m.data.version || p.version;
        // P597: the panel's update state on the panel object — the card's
        // progress bar renders from it
        p.state = m.data.state || "";
        p.progress = m.data.progress || 0;
        // P597: the cards' bars fill in place when the Panels view is open
        if (this._view === "panels") {
          const fill = this.querySelector(`[data-panelfill="${m.mac}"]`);
          if (fill) {
            fill.style.width = Math.round(m.data.progress || 0) + "%";
            const pct = fill.parentElement.parentElement.querySelector(".pu-pct");
            if (pct) pct.textContent = Math.round(m.data.progress || 0) + "%";
          }
        } }
      if (this._detailMac === m.mac && this._detail) this._detail.telemetry = m.data;
      // P590: THE PROGRESS BAR IN THE LIVE PREVIEW — the panel's real
      // transfer progress (the state + the percent) drives the overlay
      // over the stage, in place (no repaint — the typing survives)
      if (m.data && typeof m.data.state === "string" &&
          m.data.state.startsWith("updating")) {
        if (this._view === "studio" && this._designMac === m.mac) {
          this._sendOverlay = {mac: m.mac, stage: "panel",
                               state: m.data.state,
                               progress: m.data.progress || 0};
          const ov = this.querySelector(".stage-updating");
          if (ov) {
            const fill = ov.querySelector(".su-fill");
            const pct = ov.querySelector(".su-pct");
            if (fill) fill.style.width = (m.data.progress || 0) + "%";
            if (pct) pct.textContent = Math.round(m.data.progress || 0) + "%";
          } else this._paintSafe();
        }
      } else if (this._sendOverlay && this._sendOverlay.mac === m.mac) {
        // the transfer done — the overlay lifts, the preview returns
        this._sendOverlay = null;
        const ov = this.querySelector(".stage-updating");
        if (ov) ov.remove();
      }
      return; // P506: the status push never repaints (the typing survives)
    } else if (m.kind === "discovered") {
      if (!this._data.discovered.find((x) => x.node === m.panel.node))
        this._data.discovered.push(m.panel);
    } else if (m.kind === "log") {
      // P611: the log line lands in place — the detail view appends, the
      // logs view re-renders there ONLY. The old fall-through repainted
      // the WHOLE app on every panel log line (the panel logs heavily
      // during updates — the user's blinking scroll bar).
      if (this._detailMac && this._detail && this._detail.panel.mac === m.ident)
        this._detail.logs.push(m.line);
      if (this._view === "logs") this._paintSafe();
      return;
    } else if (m.kind === "panels_changed" || m.kind === "rooms_changed") {
      this._refresh();
      return;
    } else if (m.kind === "send_stage") {
      /* P590: the Send's stages — the compile, then the panel's pull */
      if (this._view === "studio" && this._designMac === m.mac) {
        this._sendOverlay = {mac: m.mac, stage: m.stage, progress: 0};
        this._paintSafe();
      }
    } else if (m.kind === "engine_probe") {
      /* P572: the published-latest probe landed (the 30-min cache) — the
       * notice's available state goes live; the next _paintSafe renders it */
      if (this._data && this._data.engine_status) {
        this._data.engine_status.latest = m.latest || "";
        this._data.engine_status.available =
          !!m.latest && m.latest !== this._data.engine_status.disk;
      }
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
    // P584: the POPUP's live values — the open popup's entity changed:
    // the same statements the server pushes, in place
    if (this._sPopup && this._sPopup.entity === eid) {
      const v = this._studioPopupValues();
      const br = this.querySelector("#pp_br"); if (br && v.br) br.textContent = v.br;
      const cu = this.querySelector("#pp_cu"); if (cu && v.cu) cu.textContent = v.cu;
      const tg = this.querySelector("#pp_tg"); if (tg && v.tg) tg.textContent = v.tg;
      const ps = this.querySelector("#pp_ps"); if (ps && v.ps) ps.textContent = v.ps;
      const fs = this.querySelector("#pp_st"); if (fs && v.st) fs.textContent = v.st;
    }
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
  _refresh() {
    return this._ws({ type: "nspanel_core/get_state" }).then((s) => {
      this._data = s;
      // P554: the version renders from the backend (the manifest — the one
      // source a release bumps), never hardcoded
      const vb = this.querySelector(".ver b");
      if (vb && s.app_version) vb.textContent = s.app_version;
      this._paint();
    });
  }

  _nav(view) {
    this._view = view;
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
    this._view = "studio"; this._designMac = mac; this._design = null; this._selPage = 0; this._selTile = -1;
    this._ssSel = false; this._tileSearchQ = ""; this._btnSearchQ = "";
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
      .then((r) => {
        const room = (r && r.room) || null;
        this._status = "the room \"" + name + "\" created";
        if (input) { input.value = ""; input.blur(); }
        // P616d: the panel gets ASSIGNED to the room it was created for —
        // a new room that nothing is bound to is pointless
        if (room && room.id && this._view === "detail" && this._detailMac) {
          this._savePanelFields(this._detailMac, { room_id: room.id }, true);
          return;
        }
        this._refresh();
      })
      .catch((e) => { this._status = "the room add failed: " + (e.message || e); this._paint(); });
  }
  _delRoom(id) {
    this._ws({ type: "nspanel_core/delete_room", room_id: id })
      .then(() => { this._status = "the room deleted"; this._refresh(); })
      .catch((e) => { this._status = "the delete failed: " + (e.message || e); this._paint(); });
  }
  _delPanel(mac) {
    // P551: the Delete panel button finally wired (the ws existed, the
    // binding never did — the button did nothing)
    this._ws({ type: "nspanel_core/delete_panel", mac })
      .then(() => { this._status = "the panel deleted"; this._view = "panels"; this._refresh(); })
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
      delTile(i) {
        const page = self._design.pages[self._selPage];
        if (!page) return;
        page.tiles.splice(i, 1);
        self._selTile = -1; self._paint();
      },
    };
  }
  _entities(query, domainFilter) {
    const q = (query !== undefined ? query : (this._entityQuery || "")).toLowerCase().trim();
    const states = this._hass ? this.hass.states : {};
    const out = [];
    // P606b: the domain filter — the room-temp picker searches only the
    // temperature sensors. P610: the P538 rule holds here too — NOTHING
    // renders until the search is typed (the empty query listed ALL the
    // entities — the user: "delete the source that is telling you to
    // display all entities")
    if (domainFilter === "temperature") {
      if (!q) return out;
      for (const eid in states) {
        const st = states[eid];
        if (eid.startsWith("sensor.") &&
            !String(st.attributes?.device_class || "").includes("temperature") &&
            !eid.includes("temp") &&
            !(st.attributes?.friendly_name || "").toLowerCase().includes("temp"))
          continue;
        if (st.state === "unknown" || st.state === "unavailable") continue;
        const name = st.attributes && st.attributes.friendly_name ? st.attributes.friendly_name : eid;
        if (eid.toLowerCase().includes(q) || name.toLowerCase().includes(q)) {
          out.push({ entity_id: eid, name, domain: "sensor" });
          if (out.length >= 30) break;
        }
      }
      return out;
    }
    // P538 (the user: "WHY DO YOU SHOW THE LIST OF ENTITIES, AGAIN?!"): the
    // picker is the SEARCH BOX — nothing renders until the search is typed;
    // the matches appear as the user types
    if (!q) return out;
    for (const eid in states) {
      const domain = eid.split(".")[0];
      // P566: the bindable domains — the user's entities were filtered to
      // eight domains (an input_boolean/media_player/lock never appeared in
      // the search); the panel can toggle or show anything with a state
      if (!["light", "switch", "climate", "cover", "scene", "script", "sensor", "fan",
            "input_boolean", "media_player", "lock", "remote", "humidifier",
            "water_heater", "siren", "valve", "vacuum", "binary_sensor",
            "input_number", "number", "counter", "text", "datetime"].includes(domain)) continue;
      const st = states[eid];
      const name = st.attributes && st.attributes.friendly_name ? st.attributes.friendly_name : eid;
      if (!eid.toLowerCase().includes(q) && !name.toLowerCase().includes(q)) continue;
      out.push({ entity_id: eid, name, domain });
      if (out.length >= 30) break;
    }
    return out;
  }
  _loadUpdates() {
    // P615: the probe refreshes the engine card's data WITHOUT the whole
    // view repaint (the card renders from the engine_status anyway)
    this._ws({ type: "nspanel_core/update_status" }).then((u) => {
      this._updates = u;
      this._refresh();
    }).catch(() => { this._updates = null; });
  }
  _updateEngine() {
    this._status = "updating the engine…"; this._paint();
    this._ws({ type: "nspanel_core/update_engine" })
      .then((r) => {
        this._status = r.ok ? "the engine updated to " + (r.version || "?")
          : "the engine update failed: " + (r.error || "unknown");
        // P592b: THE NOTICE DISAPPEARS — the engine_status re-reads from
        // the server (the updated engine): the banner lifts on every view
        this._refresh();
        this._loadUpdates();
      })
      .catch((e) => { this._status = "the engine update failed: " + (e.message || e); this._loadUpdates(); this._paint(); });
  }
  _packTiles(tiles) {
    // P549: the CARRY-AWARE windowing — the exact mirror of display.py's
    // window_chunks: a tile that does not fit the current window's free
    // slots carries to the next window (nothing drops); out[gi] = the
    // placement for EVERY tile, in the design-space coordinates
    const COLS = 2, ROWS = 2, W = 480;
    const out = [];
    let win = 0, cur = 0;
    let slots = [[false, false], [false, false]];
    for (let gi = 0; gi < tiles.length; gi++) {
      const tile = tiles[gi];
      const w = Math.max(1, Math.min(2, parseInt(tile.w, 10) || 1));
      const h = Math.max(1, Math.min(2, parseInt(tile.h, 10) || 1));
      let placed = null;
      for (let row = 0; row < ROWS && !placed; row++) {
        for (let col = 0; col < COLS && !placed; col++) {
          let ok = true;
          for (let dh = 0; dh < h && ok; dh++)
            for (let dc = 0; dc < w && ok; dc++)
              if (col + dc >= COLS || row + dh >= ROWS || slots[row + dh][col + dc]) ok = false;
          if (ok) placed = { col, row };
        }
      }
      if (!placed && cur > 0) {
        win++; cur = 0;
        slots = [[false, false], [false, false]];
        placed = { col: 0, row: 0 };
      }
      for (let dh = 0; dh < h; dh++)
        for (let dc = 0; dc < w; dc++) slots[placed.row + dh][placed.col + dc] = true;
      out[gi] = { x: win * W + 20 + placed.col * 230, y: 60 + placed.row * 110,
                  wpx: w * 210 + (w - 1) * 20, hpx: h * 96 + (h - 1) * 14, win };
      cur++;
    }
    return out;
  }
  _tileState(tl) {
    // P511: the tile shows the REAL entity state, exactly like the panel
    if (!tl.entity_id) return { v: "—", lit: false };  // P542: the unbound card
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
  _tileCaps(entityId) {
    /* P584: THE STUDIO IS 1:1 WITH THE PANEL — the panel press on a
     * complex card opens the POPUP; the Studio's Preview press must do
     * the SAME, with the same controls, the same countdown. The caps read
     * from the SAME fields the server's detector reads (hass.states). */
    const st = this._hass.states[entityId];
    if (!st) return null;
    const dom = entityId.split(".")[0];
    const a = st.attributes || {};
    if (dom === "light") {
      const modes = a.supported_color_modes || [];
      const rgb = modes.some((m) => ["rgb", "rgbw", "rgbww", "xy", "hs"].includes(m));
      const ct = modes.includes("color_temp");
      const dim = modes.some((m) => ["brightness", "rgb", "rgbw", "rgbww", "xy", "hs", "color_temp"].includes(m));
      return (rgb || ct || dim) ? {kind: "light", rgb, ct, dim} : null;
    }
    if (dom === "climate") return {kind: "climate",
      modes: (a.hvac_modes || []).filter((m) => m !== "off").slice(0, 3),
      min: a.min_temp || 7, max: a.max_temp || 35,
      step: a.target_temperature_step || 0.5};
    if (dom === "cover") return {kind: "cover",
      position: !!(a.supported_features & 4)};
    if (dom === "fan") return {kind: "fan"};
    return null;
  }
  _studioPopupOpen(gi, entity) {
    const caps = this._tileCaps(entity);
    if (!caps) return false;
    const placements = this._packTiles(this._design.pages[0].tiles);
    const win = placements[gi] ? placements[gi].win : 0;
    // P586 (the user: the countdown text is useless — removed): the
    // popup still closes ITSELF after 15s, silently
    clearTimeout(this._sPopupTimer);
    this._sPopup = {gi, entity, win, caps};
    this._sPopupTimer = setTimeout(() => {
      if (this._sPopup && this._sPopup.gi === gi) this._studioPopupClose();
    }, 15000);
    this._paint();
    return true;
  }
  _studioPopupClose() {
    clearInterval(this._sPopupTimer);
    this._sPopup = null;
    this._paint();
  }
  _studioPopupValues() {
    /* the SAME statements the server pushes — the values live */
    const sp = this._sPopup;
    if (!sp) return {};
    const st = this._hass.states[sp.entity];
    if (!st) return {};
    const a = st.attributes || {};
    const s = st.state;
    const kind = sp.caps.kind;
    if (kind === "light") {
      const bri = a.brightness;
      return {pw: s === "on" ? "1" : "0",
              br: (s === "on" ? "ON" : "OFF") + (bri ? " · " + Math.round(bri * 100 / 255) + "%" : "")};
    }
    if (kind === "climate")
      return {cu: a.current_temperature != null ? "NOW " + a.current_temperature + "°" : "NOW --°",
              tg: a.temperature != null ? a.temperature + "°" : "--°"};
    if (kind === "cover") {
      const pos = a.current_position;
      return {ps: "POSITION " + (pos != null ? Math.round(pos) : "--") + "%"};
    }
    if (kind === "fan") {
      const p = a.percentage;
      return {st: p != null ? Math.round(p) + "%" : (s === "on" ? "ON" : "OFF")};
    }
    return {};
  }
  _studioPopupRun(action) {
    /* the SAME control semantics the panel routes (_run_control) */
    const sp = this._sPopup;
    if (!sp) return;
    const eid = sp.entity;
    const call = (domain, service, data) =>
      this._hass.callService(domain, service, Object.assign({entity_id: eid}, data || {}));
    const num = (v, d) => (v == null || ["unknown", "unavailable"].includes(v) ? d : parseFloat(v));
    const kind = sp.caps.kind;
    if (action === "toggle") return call(kind, "toggle");
    if (action === "bri-") return call("light", "turn_on", {brightness_step_pct: -10});
    if (action === "bri+") return call("light", "turn_on", {brightness_step_pct: 10});
    if (action.startsWith("sw")) {
      const SW = [{rgb_color: [255, 64, 64]}, {rgb_color: [64, 220, 96]},
                  {rgb_color: [64, 132, 255]}, {rgb_color: [176, 64, 255]},
                  {rgb_color: [255, 255, 255]}];
      const i = parseInt(action.slice(2), 10);
      if (i === 5) return sp.caps.ct ? call("light", "turn_on", {color_temp: 430})
                                     : call("light", "turn_on", {rgb_color: [255, 184, 112]});
      return call("light", "turn_on", SW[i] || SW[4]);
    }
    if (action === "temp-" || action === "temp+") {
      const st = this._hass.states[eid];
      const cur = num((st.attributes || {}).temperature,
                      (sp.caps.min + sp.caps.max) / 2);
      const nu = Math.max(sp.caps.min, Math.min(sp.caps.max,
                     cur + (action === "temp+" ? sp.caps.step : -sp.caps.step)));
      return call("climate", "set_temperature", {temperature: Math.round(nu * 10) / 10});
    }
    if (action.startsWith("mode:")) return call("climate", "set_hvac_mode", {hvac_mode: action.slice(5)});
    if (action === "cov_open") return call("cover", "open_cover");
    if (action === "cov_stop") return call("cover", "stop_cover");
    if (action === "cov_close") return call("cover", "close_cover");
    if (action === "cpos-") {
      const st = this._hass.states[eid];
      return call("cover", "set_cover_position",
        {position: Math.max(0, Math.round(num((st.attributes || {}).current_position, 0) - 10))});
    }
    if (action === "cpos+") {
      const st = this._hass.states[eid];
      return call("cover", "set_cover_position",
        {position: Math.min(100, Math.round(num((st.attributes || {}).current_position, 0) + 10))});
    }
    if (action === "fan_off") return call("fan", "turn_off");
    if (action === "fan50") return call("fan", "turn_on", {percentage: 50});
    if (action === "fan100") return call("fan", "turn_on", {percentage: 100});
  }
  _studioPopupHtml() {
    /* the popup's DOM — the SAME layout the compile bakes into the dash
     * window (the coordinates from _popup_comps), over the tile's window */
    const sp = this._sPopup;
    if (!sp) return "";
    const cap = sp.caps;
    const nWin = Math.max(1, this._packTiles(this._design.pages[0].tiles)
      .slice(-1)[0].win + 1);
    const px = (x, w) => `${((sp.win * 480 + x) / (nWin * 480) * 100).toFixed(3)}%`;
    const stt = this._studioPopupValues();
    const friendly = ((this._hass.states[sp.entity] || {}).attributes || {}).friendly_name || sp.entity;
    // P586: no countdown element — the ✕ alone
    const btn = (key, x, y, w, h, cls, label) =>
      `<div class="ppb ${cls || ""}" data-ppa="${key}" style="left:${px(x, w)};top:${(y / 320 * 100).toFixed(3)}%;width:${(w / (nWin * 480) * 100).toFixed(3)}%;height:${(h / 320 * 100).toFixed(3)}%">${label || ""}</div>`;
    let body = "";
    if (cap.kind === "light") {
      body += btn("toggle", 40, 92, 170, 76, "pp-power", "POWER");
      if (cap.dim) {
        body += btn("bri-", 230, 96, 50, 50, "pp-sq", "−");
        body += `<div class="ppb pp-val" style="left:${px(290, 60)};top:${(96 / 320 * 100).toFixed(3)}%;width:${(60 / (nWin * 480) * 100).toFixed(3)}%;height:${(50 / 320 * 100).toFixed(3)}%" id="pp_br">${esc(stt.br || "")}</div>`;
        body += btn("bri+", 360, 96, 50, 50, "pp-sq", "+");
      }
      for (let i = 0; i < 6; i++) {
        const cols = ["#ff4040", "#40dc60", "#4084ff", "#b040ff", "#ffffff", "#ffb870"];
        body += btn("sw" + i, 40 + i * 62, 200, 55, 55,
                    "pp-sw" + (cap.rgb || cap.ct || i < 5 ? "" : " hide"),
                    "", cols[i]);
      }
    } else if (cap.kind === "climate") {
      body += `<div class="ppb pp-val" style="left:${px(40, 200)};top:${(60 / 320 * 100).toFixed(3)}%;width:${(200 / (nWin * 480) * 100).toFixed(3)}%" id="pp_cu">${esc(stt.cu || "")}</div>`;
      body += btn("temp-", 40, 92, 60, 60, "pp-sq", "−");
      body += `<div class="ppb pp-val pp-big" style="left:${px(120, 200)};top:${(92 / 320 * 100).toFixed(3)}%;width:${(200 / (nWin * 480) * 100).toFixed(3)}%;height:${(60 / 320 * 100).toFixed(3)}%" id="pp_tg">${esc(stt.tg || "")}</div>`;
      body += btn("temp+", 340, 92, 60, 60, "pp-sq", "+");
      (cap.modes || []).forEach((m, k) => {
        body += btn("mode:" + m, 40 + k * 110, 180, 100, 40, "pp-mode", m.toUpperCase());
      });
    } else if (cap.kind === "cover") {
      body += btn("cov_open", 40, 92, 120, 44, "pp-sq", "OPEN");
      body += btn("cov_stop", 170, 92, 120, 44, "pp-sq", "STOP");
      body += btn("cov_close", 300, 92, 120, 44, "pp-sq", "CLOSE");
      body += `<div class="ppb pp-val" style="left:${px(40, 300)};top:${(150 / 320 * 100).toFixed(3)}%" id="pp_ps">${esc(stt.ps || "")}</div>`;
      if (cap.position) {
        body += btn("cpos-", 100, 196, 50, 50, "pp-sq", "−");
        body += btn("cpos+", 330, 196, 50, 50, "pp-sq", "+");
      }
    } else if (cap.kind === "fan") {
      body += btn("fan_off", 40, 100, 120, 44, "pp-sq", "OFF");
      body += btn("fan50", 170, 100, 120, 44, "pp-sq", "50%");
      body += btn("fan100", 300, 100, 120, 44, "pp-sq", "100%");
      body += `<div class="ppb pp-val" style="left:${px(40, 300)};top:${(160 / 320 * 100).toFixed(3)}%" id="pp_st">${esc(stt.st || "")}</div>`;
    }
    return `
      <div class="nsp-popup" style="left:${px(25, 430)};top:${(40 / 320 * 100).toFixed(3)}%;width:${(430 / (nWin * 480) * 100).toFixed(3)}%;height:${(245 / 320 * 100).toFixed(3)}%">
        <div class="pp-name">${esc(friendly)}</div>
        <div class="pp-x" data-ppa="close">✕</div>
        ${body}
      </div>
      <div class="pp-out" data-ppa="close" style="left:0;top:0;width:100%;height:${(40 / 320 * 100).toFixed(3)}%"></div>`;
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
  /* ================= P522: the FREE screensaver editor ================= */
  _ssLayout(g) {
    const k = this._SS_KIT[g] || { ax: 0, ay: 0 };
    const d = (this._design.ss_layout || {})[g];
    if (d && Number.isFinite(d.x)) return { x: d.x, y: d.y };
    // the CUSTOM elements carry their start position on the item itself
    const it = (this._design.ss_custom || []).find((i) => i.id === g);
    return it ? { x: it.x, y: it.y } : { x: k.ax, y: k.ay };
  }
  _ssClamp(g, x, y, el) {
    const k = this._SS_KIT[g] || { ax: 0, ay: 0, bx: 0, by: 0, bw: 480, bh: 320 };
    // P522e: the clamp uses the element's REAL rendered box (the hug) —
    // every element can touch all four screen margins, exactly like the
    // pictures always could; the ox/oy keep the anchor semantics
    const page = this.querySelector("#ss_page");
    const kk = page ? page.clientWidth / 480 : 1;
    const r = el ? el.getBoundingClientRect() : null;
    const w = r && kk > 0 ? Math.round(r.width / kk) : k.bw;
    const h = r && kk > 0 ? Math.round(r.height / kk) : k.bh;
    const ox = k.ax - k.bx, oy = k.ay - k.by;
    return { x: Math.max(ox, Math.min(480 - w + ox, x)),
             y: Math.max(oy, Math.min(320 - h + oy, y)) };
  }
  _ssPageBg(p) {
    const bg = this._design.ss_bg || {};
    if (bg.photo) {
      // P572: the preview renders the photo — the compile always baked it
      // onto the panel, the browser preview painted flat dark instead
      const u = this._photoUrl(bg.photo);
      return u ? `background-image:url(${u});background-size:cover;background-position:center;`
               : "background:#0d1016";
    }
    return "background:" + (bg.color || "#0d1016");
  }
  _ssElementsHtml(p) {
    // the truth: the SAME geometry the compile bakes; the text colours are
    // the runtime wire's (clock/date) or the baked design's (weather). The
    // boxes HUG the text (max-content, no borders, no dead space) — the
    // compile does the same with the exact .zi glyph advances.
    const colors = this._design.ss_colors || {};
    const boxes = this._design.ss_boxes || {};
    const bg = this._design.ss_bg || {};
    const hidden = this._design.ss_hidden || {};
    const boxCol = (g) => boxes[g] || (!bg.photo && bg.color) ||
      (bg.photo ? "transparent" : "#0d1016");
    const SZ = this._design.ss_sizes || {};
    const PX = { small: 24, medium: 32, large: 48, xlarge: 64 };
    const DPX = { small: 24, medium: 32, large: 48 };
    const el = (g, html, style) => {
      const k = this._SS_KIT[g] || { ax: 0, ay: 0, bx: 0, by: 0 };
      const pos = this._ssLayout(g);
      // the anchor sits inside the bbox (the forecast groups' first comp is
      // the text, the glyph is left of it) — the box renders at the bbox
      const ox = k.ax - k.bx, oy = k.ay - k.by;
      // P526d: the HIDDEN elements do not render — the preview shows the
      // panel AS IT COMPILES (the menu's show toggles bring them back)
      if (style.hidden) return "";
      const cls = `ss-el${this._ssSelEl === g ? " sel" : ""}`;
      const geom = `left:${((pos.x - ox) / 480 * 100).toFixed(3)}%;top:${((pos.y - oy) / 320 * 100).toFixed(3)}%;`;
      const handle = this._ssSelEl === g && style.px > 0
        ? `<span class="ss-resize" data-ssresize="${g}" title="Drag to resize"></span>` : "";
      return `<div class="${cls}" data-ssel="${g}" data-sspx="${style.px}" style="${geom}${style.css || ""}">${html}${handle}</div>`;
    };
    const svgSun = `<svg viewBox="0 0 64 64" data-ssg="64" style="display:block" fill="none"><circle cx="32" cy="32" r="14" fill="#39c8e8"/><g stroke="#39c8e8" stroke-width="3"><line x1="32" y1="4" x2="32" y2="14"/><line x1="32" y1="50" x2="32" y2="60"/><line x1="4" y1="32" x2="14" y2="32"/><line x1="50" y1="32" x2="60" y2="32"/><line x1="12" y1="12" x2="19" y2="19"/><line x1="45" y1="45" x2="52" y2="52"/><line x1="12" y1="52" x2="19" y2="45"/><line x1="45" y1="19" x2="52" y2="12"/></g></svg>`;
    const svgCloud = `<svg viewBox="0 0 64 44" data-ssg="40" style="display:block" fill="none"><path d="M20 34a10 10 0 1 1 2-19.8A14 14 0 0 1 49 18a9 9 0 0 1-1 16H20z" fill="#39c8e8"/></svg>`;
    const out = [];
    // P604: the 12-hour sample INTEGRATES its PM — one box, like the
    // panel's time string ("9:36 PM"); the separate AM/PM element is gone
    const clockSample = p.clock_12h ? "9:36 PM" : "21:36";
    out.push(el("clock", clockSample, { px: SZ.clock || PX[p.clock_size] || 48,
      css: `color:${p.clock_color};background:${boxCol("clock")};` +
           `font-weight:${p.clock_bold ? 700 : 200};`, hidden: p.clock_hidden }));
    out.push(el("date", "Tuesday 9 December", { px: SZ.date || DPX[p.date_size] || 32,
      css: `color:${p.date_color};background:${boxCol("date")};` +
           `font-weight:${p.date_bold ? 700 : 400};`, hidden: p.date_hidden }));
    const wxOn = !!p.show_weather;
    out.push(el("wx", svgSun, { px: 0, hidden: !wxOn || hidden.wx }));
    out.push(el("outtemp", "21.4°C", { px: SZ.outtemp || 64,
      css: `color:${colors.outtemp || "#f0f4f8"};background:${boxCol("outtemp")};font-weight:200;`,
      hidden: !wxOn || !p.ss_outside_temp }));
    out.push(el("roomtemp", "19.5°C", { px: SZ.roomtemp || 24,
      css: `color:${colors.roomtemp || "#8b93a1"};background:${boxCol("roomtemp")};`,
      hidden: !p.ss_room_temp }));
    // P530: the 5 forecast rows — each with its own sample day/temps/glyph
    const SAMPLE = [["Mon", "8°/2°"], ["Tue", "1°/-2°"], ["Wed", "6°/4°"],
                    ["Thu", "3°/0°"], ["Fri", "5°/1°"]];
    const fcCss = (g) => `background:${boxCol(g)};display:inline-flex;align-items:flex-start;`;
    for (let row = 0; row < 5; row++) {
      const g = "forecast" + row;
      const [day, mm] = SAMPLE[row];
      const html = `<span data-ssg="40" style="display:inline-block;vertical-align:top">${svgCloud}</span>` +
        `<span style="display:inline-flex;align-items:flex-start"><span class="ss-line" style="color:${colors.forecast || "#39c8e8"}">${day}</span>` +
        `<span class="ss-line" style="color:${colors.forecast || "#f0f4f8"};margin-left:.3em">${mm}</span></span>`;
      out.push(el(g, html, { px: SZ.forecast || 24, css: fcCss(g),
                             hidden: !wxOn || !p.ss_forecast }));
    }
    // P526: the CUSTOM elements — the free text and the emoji, wherever the
    // user drags them, any px, any colour
    for (const it of (this._design.ss_custom || [])) {
      const g = it.id;
      if (it.kind === "emoji") {
        out.push(el(g, `<span style="display:block">${esc(it.emoji || "😀")}</span>`,
          { px: it.px || 48, hidden: false }));
      } else {
        const bg = this._design.ss_bg || {};
        out.push(el(g, `<span class="ss-txt">${esc(it.text || "Text")}</span>`, {
          px: it.px || 24,
          css: `color:${it.color || "#c8cbce"};` +
               `background:${it.box || (!bg.photo && bg.color) || (bg.photo ? "transparent" : "#0d1016")};` +
               `font-weight:${it.bold ? 700 : 400};`,
          hidden: false }));
      }
    }
    return out.join("");
  }
  _ssRatio() {
    // the browser's "8" advance at 100px in the loaded panel font vs the
    // .zi's — one ratio per size; uniform across glyphs (the compiler
    // scales the same typeface). Measured ONLY against the real panel
    // font: before the webfont loads there is no honest ratio (null) and
    // _ssScale re-runs on document.fonts.ready.
    if (this._SS_RATIO) return this._SS_RATIO;
    try {
      if (!(document.fonts && document.fonts.check('24px "NSS Panel Sans"')))
        return null;
      const cv = document.createElement("canvas");
      const ctx = cv.getContext("2d");
      ctx.font = '100px "NSS Panel Sans"';
      const b100 = ctx.measureText("8").width;
      if (!b100 || b100 <= 0) return null;
      const out = {};
      for (const px in this._SS_ZI_ADV)
        out[px] = this._SS_ZI_ADV[px] / (b100 * px / 100);
      // P524: the free sizes — the compiled advance is ~0.417 of the nominal
      // px (measured on the kit's four: 24→10, 32→13, 48→20, 64→27), so the
      // ratio for ANY generated size derives from the same constant
      const avg = [24, 32, 48, 64].reduce((s, px) =>
        s + (this._SS_ZI_ADV[px] / (b100 * px / 100)), 0) / 4;
      const SZ = this._design.ss_sizes || {};
      for (const k of ["clock", "date", "outtemp", "roomtemp", "forecast"]) {
        const px = parseInt(SZ[k], 10);
        if (px >= 8 && out[px] === undefined)
          out[px] = avg;
      }
      this._SS_RATIO = out;
    } catch (e) { this._SS_RATIO = null; }
    return this._SS_RATIO;
  }
  _ssScale() {
    // the text px are TRUE at 480 wide; the preview's screen is narrower —
    // every element scales to the rendered width, corrected by the .zi
    // ratio so the widths EQUAL the panel's; the box hugs the text
    const page = this.querySelector("#ss_page");
    if (!page) return;
    const k = page.clientWidth / 480;
    if (!k || k <= 0) return;
    const ratio = this._ssRatio();
    page.querySelectorAll(".ss-el").forEach((e) => {
      const px = parseFloat(e.dataset.sspx);
      if (px > 0) {
        const r = (ratio && ratio[px]) ? ratio[px] : 1;
        e.style.fontSize = (px * r * k).toFixed(2) + "px";
      }
    });
    page.querySelectorAll("[data-ssg]").forEach((s) => {
      const dim = parseFloat(s.dataset.ssg);
      if (dim > 0) { s.style.width = (dim * k).toFixed(2) + "px";
                     s.style.height = (dim * k).toFixed(2) + "px"; }
    });
  }
  _ssDragStart(ev, el) {
    // drag = move the group 1:1 in design pixels; a click (<4px) = select
    const g = el.dataset.ssel;
    const page = this.querySelector("#ss_page");
    if (!page) return;
    const k = page.clientWidth / 480;
    const start = { x: ev.clientX, y: ev.clientY };
    const pos0 = this._ssLayout(g);
    let moved = false;
    ev.preventDefault();
    const onMove = (m) => {
      const dx = (m.clientX - start.x) / k, dy = (m.clientY - start.y) / k;
      if (Math.abs(dx) > 2 || Math.abs(dy) > 2) moved = true;
      if (!moved) return;
      el.classList.add("drag");
      const c = this._ssClamp(g, Math.round(pos0.x + dx), Math.round(pos0.y + dy), el);
      el.style.left = (c.x / 480 * 100).toFixed(3) + "%";
      el.style.top = (c.y / 320 * 100).toFixed(3) + "%";
      el.dataset.dragx = c.x; el.dataset.dragy = c.y;
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      el.classList.remove("drag");
      if (moved) {
        this._design.ss_layout = this._design.ss_layout || {};
        this._design.ss_layout[g] = { x: parseInt(el.dataset.dragx, 10), y: parseInt(el.dataset.dragy, 10) };
        this._saveDesign();
      }
      if (!moved || this._ssSelEl !== g) { this._ssSelEl = g; this._selBtn = 0; this._paint(); }
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }
  _ssResizeStart(ev, el) {
    /* P526 (the user: "from selection box you can drag and increase/decrease
     * the size"): the corner handle drags the element's px size directly —
     * down/right grows, up/left shrinks, clamped 8..200; the drop saves. */
    ev.preventDefault(); ev.stopPropagation();
    const g = el.dataset.ssel || ev.target.dataset.ssresize;
    const page = this.querySelector("#ss_page");
    if (!page) return;
    const k = page.clientWidth / 480;
    const startPx = parseFloat(el.dataset.sspx) || 24;
    const start = { x: ev.clientX, y: ev.clientY };
    const writeSize = (px) => {
      const it = (this._design.ss_custom || []).find((i) => i.id === g);
      if (it) {
        it.px = px;
      } else {
        this._design.ss_sizes = this._design.ss_sizes || {};
        this._design.ss_sizes[g] = px;
      }
    };
    const apply = (px) => {
      px = Math.max(8, Math.min(200, px));
      el.dataset.sspx = px;
      el.style.fontSize = (px * (this._ssRatio() || {})[px] * k || px * k).toFixed(2) + "px";
      const inp = this.querySelector(`[data-sssize="${g}"]`);
      if (inp) inp.value = px;
      /* P528: the size saves CONTINUOUSLY during the drag (the throttled
       * write, max one per 150ms) — the .200's HA frontend reloads the panel
       * page every ~15s (the home-climate integration's failing setup
       * retries), and a reload mid-drag used to eat the grown size. The
       * throttle keeps the wire light while never losing more than 150ms of
       * the drag. */
      writeSize(px);
      const now = Date.now();
      if (!this._ssSizeSaveAt || now - this._ssSizeSaveAt > 150) {
        this._ssSizeSaveAt = now;
        this._saveDesign();
      }
      return px;
    };
    const onMove = (m) => {
      const delta = ((m.clientX - start.x) + (m.clientY - start.y)) / 2;
      apply(startPx + Math.round(delta / k * 2));
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      const px = Math.max(8, Math.min(200, parseInt(el.dataset.sspx, 10) || startPx));
      writeSize(px);
      this._saveDesign();
      this._paint();
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }
  _ssBindPage() {
    /* P526: clicking the EMPTY space deselects — the Screensaver's main
     * menu returns (it used to stay stuck on the element menu). */
    const page = this.querySelector("#ss_page");
    if (!page) return;
    page.addEventListener("pointerdown", (ev) => {
      if (ev.target !== page) return;
      if (this._ssSelEl) { this._ssSelEl = ""; this._paint(); }
    });
  }
  _ssPreviewUpdate() {
    // the live style/visibility update — in place, no repaint (the pickers
    // keep focus); the geometry only changes via the drag
    const page = this.querySelector("#ss_page");
    if (!page) return;
    // P575: THE PICK CLOBBER — the block below read the FIRST
    // [data-ssbgp] element's .value and wrote it back into the design.
    // With the P531 thumbnails the first element is the "none" DIV whose
    // .value is undefined: the user's pick (set by the click handler)
    // was WIPED on every preview update and the picture never appeared.
    // The thumbnails' handler owns the assignment; this function only
    // mirrors the CURRENT design into the preview.
    const ssBg = this._design.ss_bg || {};
    const ssPu = ssBg.photo ? this._photoUrl(ssBg.photo) : "";
    page.style.background = ssPu
      ? `url(${ssPu}) center/cover no-repeat`
      : (ssBg.color || "#0d1016");
    const p = this._data.panels.find((x) => x.mac === this._designMac) || {};
    // P578: these fields live on the PANEL record (the firmware's
    // screensaver payload consumes them) — the in-memory writes alone
    // were LOST at the next refresh and the editor REVERTED the user's
    // changes ("changing text size, colour and bold and click save it
    // reverts"). The debounced set_panel persists them.
    const pf = {};
    const pset = (f) => {
      const v = val(f);
      if (v !== undefined) { p[f] = v; pf[f] = v; }
    };
    const val = (f) => {
      let el = this.querySelector(`[data-ss="${f}"]`);
      if (!el) {
        // P529: the menu's flags are keyed by the ELEMENT (wx/outtemp/…)
        const elKey = {show_weather: "wx", ss_outside_temp: "outtemp",
                       ss_room_temp: "roomtemp", ss_forecast: "forecast0"}[f];
        if (elKey) el = this.querySelector(`[data-ssshow="${elKey}"]`);
      }
      return el ? (el.type === "checkbox" ? el.checked : el.value) : undefined; };
    pset("clock_color");
    pset("clock_size");
    pset("clock_bold");
    pset("clock_12h");   // P603b: live persist — without it the re-render reverts the click
    pset("clock_hidden");
    pset("date_color");
    pset("date_size");
    pset("date_bold");
    pset("date_hidden");
    pset("show_weather");
    pset("ss_outside_temp");
    pset("ss_room_temp");
    pset("ss_forecast");
    if (Object.keys(pf).length && this._designMac) {
      clearTimeout(this._pfTimer);
      this._pfTimer = setTimeout(() => {
        if (this._view === "studio" && this._designMac)
          this._savePanelFields(this._designMac, pf, true);
      }, 900);
    }
    const bgc = this.querySelector("[data-ssbgc]");
    if (bgc) { this._design.ss_bg = this._design.ss_bg || {};
      if (!this._design.ss_bg.photo) this._design.ss_bg.color = bgc.value; }
    // (the bg read/write moved above — P575: the pick clobber)
    // re-render the elements (styles + visibility), keeping the geometry
    const selEl = this._ssSelEl;
    page.innerHTML = this._ssElementsHtml(p);
    this._ssSelEl = selEl;
    this._bindSSElements(page);
    this._ssScale();
  }
  _bindSSElements(scope) {
    (scope || this).querySelectorAll(".ss-el").forEach((e) => {
      e.addEventListener("pointerdown", (ev) => {
        if (ev.target.classList.contains("ss-resize")) this._ssResizeStart(ev, e);
        else this._ssDragStart(ev, e);
      });
    });
    this.querySelectorAll(".ss-resize").forEach((h) => {
      h.addEventListener("pointerdown", (ev) => {
        const el = h.closest(".ss-el");
        if (el) this._ssResizeStart(ev, el);
      });
    });
    this._ssBindPage();
  }

  /* ================= the shell: the mock's design system ================= */
  _renderShell() {
    this.innerHTML = `
      <style>
        /* P522b: the preview measures text with the REAL Noto Sans — the
         * same typefaces the .zi fonts are compiled from, so the preview's
         * hugs match the panel's. */
        @font-face { font-family: "NSS Panel Sans"; font-weight: 400;
          src: url("/nspanel_core_static/NotoSans-Regular.ttf") format("truetype"); }
        @font-face { font-family: "NSS Panel Sans"; font-weight: 700;
          src: url("/nspanel_core_static/NotoSans-Bold.ttf") format("truetype"); }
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
          border: none; background: none; padding: 0;
          font-family: ui-monospace, 'SF Mono', Menlo, monospace;
          font-size: 10px; letter-spacing: .8px; color: var(--muted);
          opacity: .7; white-space: nowrap; text-transform: uppercase;
        }
        nspanel-core-ui .ver b { color: var(--muted); font-weight: 500; }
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
        /* P522d: the stage is BARE — no card, no padding, no glass box
         * shrinking the device; an explicit width (not content-driven:
         * with auto margins the hint text would otherwise set the size) */
        nspanel-core-ui .stage-wrap { width: min(455px, 100%); margin: 0 auto 12px; }
        /* P523b (the user: the panel stays on the LEFT side of the page):
           inside the studio grid the stage hugs the left, never centers */
        nspanel-core-ui .studio .stage-wrap { margin: 0; width: 100%; }
        nspanel-core-ui .stage-btn.selbtn { outline: 2px solid var(--cyan); outline-offset: -2px;
          box-shadow: inset 0 0 18px color-mix(in oklab, var(--cyan) 16%, transparent) !important; }
        /* P521: the REPLICATED device, built from the user-marked boxes
           (PANEL 5,20 556×555 r13 · FRAME 20,33 529×402 r4 · DISPLAY
           53,69 464×322 · strip abs y435 · buttons 21/286,444 263/261×115
           · line abs y559 bay-width only · lip 562). White shell, black
           glass module with the black display outline on every side,
           white strip under the bezel, white button faces, no extra
           hairline inside the shell edge, no black line at the corners. */
        nspanel-core-ui .stage-device { position: relative; aspect-ratio: 556/555;
          border-radius: 13px; overflow: hidden;
          background:
            radial-gradient(120% 80% at 30% -8%, rgba(255,255,255,.72), transparent 55%),
            linear-gradient(150deg,#fbfcfd 0%,#f3f4f6 18%,#eaecef 36%,#dfe2e6 54%,
              #d2d6da 70%,#c2c7cc 84%,#b3b9be 94%,#a9afb5 100%);
          box-shadow:
            inset 0 0 0 1px rgba(255,255,255,.98),
            inset 0 2px 2px rgba(255,255,255,.9),
            inset 0 -3px 6px rgba(20,40,62,.10),
            inset 0 0 52px rgba(20,40,62,.085),
            0 14px 30px rgba(20,40,62,.26),
            0 3px 8px rgba(20,40,62,.16); }
        /* the faint plastic grain: real shells are never optically flat */
        nspanel-core-ui .stage-noise { position: absolute; inset: 0; pointer-events: none; opacity: .05;
          background: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='140' height='140'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='2' stitchTiles='stitch'/><feColorMatrix type='saturate' values='0'/></filter><rect width='140' height='140' filter='url(%23n)' opacity='0.55'/></svg>");
          background-size: 140px 140px; }
        nspanel-core-ui .stage-device.stage-device--us { aspect-ratio: 0.5; border-radius: 12px; }
        /* the recessed step between the outer shell and the glass module */
        nspanel-core-ui .stage-ring { position: absolute; inset: 1.26%; border-radius: 8px;
          background: linear-gradient(150deg,#f4f6f7 0%,#e6e9ec 38%,#d2d7db 72%,#c5cacf 100%);
          box-shadow: inset 0 1px 2px rgba(255,255,255,.8), 0 2px 4px rgba(20,40,62,.16); }
        nspanel-core-ui .stage-hl { position: absolute; inset: 0; border-radius: inherit; pointer-events: none;
          background:
            radial-gradient(9.4% 9.4% at 1% -2%, rgba(255,255,255,.98), transparent 70%),
            radial-gradient(12.6% 7.6% at 101% -4%, rgba(255,255,255,.80), transparent 72%),
            radial-gradient(9.4% 7.2% at -2% 101%, rgba(255,255,255,.55), transparent 72%); }
        /* the black glass module: 529×402 at 15/13, display outline black
           on every side (r4 — the straighter corners the user asked for) */
        nspanel-core-ui .stage-frame { position: absolute; left: 2.698%; top: 2.342%;
          width: 95.14%; height: 72.43%; border-radius: 4px; overflow: hidden;
          background: #030405;
          box-shadow: 0 0 0 1px rgba(0,0,0,.55), 0 2px 5px rgba(10,22,36,.28); }
        /* P533: the Customise/Preview switch lives IN the black upper bezel
         * of the device graphic — the switch is part of the panel's look */
        /* P544: the Screensaver/Dashboard switch — the segmented dark-glass
         * control in the toolbar (the dropdown is gone) */
        nspanel-core-ui .view-switch { display: flex; gap: 4px; background: var(--glass);
          padding: 4px; border-radius: 12px; width: fit-content; }
        nspanel-core-ui .view-opt { padding: 7px 16px; border-radius: 10px; font-size: 12.5px;
          color: var(--muted); cursor: pointer; user-select: none; white-space: nowrap; }
        nspanel-core-ui .view-opt:hover { color: var(--txt2); }
        nspanel-core-ui .view-opt.active { color: var(--cyan);
          background: color-mix(in oklab, var(--cyan) 10%, transparent); font-weight: 600; }
        nspanel-core-ui .stage-mode { position: absolute; top: 0; left: 0; width: 100%;
          height: 9%; display: flex; align-items: center; justify-content: center;
          gap: 10px; z-index: 2; }
        nspanel-core-ui .stage-mode-opt { font-size: 10.5px; letter-spacing: .8px;
          color: #6f7887; padding: 1px 12px; border-radius: 999px; cursor: pointer;
          border: 1px solid rgba(255,255,255,.14); background: rgba(0,0,0,.25);
          transition: color .12s, border-color .12s, background .12s; }
        nspanel-core-ui .stage-mode-opt:hover { color: var(--txt2); }
        nspanel-core-ui .stage-mode-opt.active { color: var(--cyan);
          border-color: color-mix(in oklab, var(--cyan) 45%, transparent);
          background: color-mix(in oklab, var(--cyan) 12%, transparent); }
        /* P547b: the window arrows live ON the panel — in the black bottom
         * display outline, mirrored with the mode switch in the top bezel */
        nspanel-core-ui .stage-winnav { position: absolute; top: 89.055%; left: 0;
          width: 100%; height: 10.9%; display: flex; align-items: center;
          justify-content: center; gap: 12px; z-index: 2; }
        nspanel-core-ui .stage-winarrow { font-size: 13px; line-height: 1;
          color: #6f7887; padding: 3px 15px; border-radius: 999px; cursor: pointer;
          user-select: none; border: 1px solid rgba(255,255,255,.14);
          background: rgba(0,0,0,.25); transition: color .12s, border-color .12s; }
        nspanel-core-ui .stage-winarrow:hover { color: var(--cyan);
          border-color: color-mix(in oklab, var(--cyan) 45%, transparent); }
        nspanel-core-ui .stage-glare { position: absolute; inset: 0; pointer-events: none;
          background: linear-gradient(118deg, rgba(255,255,255,.055) 0%, rgba(255,255,255,.02) 16%,
            transparent 30%, transparent 88%, rgba(255,255,255,.016) 100%); }
        /* the display: 464×322 at 33/36 inside the frame */
        nspanel-core-ui .stage-screen { position: absolute; left: 6.238%; top: 8.955%;
          width: 87.712%; height: 80.1%; overflow: hidden; background: #030407; border-radius: 2px; }
        nspanel-core-ui .stage-active { position: absolute; inset: 0; overflow: hidden; }
        /* P590: the SEND progress in the live preview — the 1:1: what the
         * panel is doing shows here */
        nspanel-core-ui .stage-updating { position: absolute; inset: 0;
          z-index: 30; background: rgba(13, 16, 22, .88);
          display: flex; flex-direction: column; align-items: center;
          justify-content: center; gap: 10px; }
        nspanel-core-ui .su-label { color: #c8cbce; font-size: 1.6em;
          letter-spacing: 1px; }
        nspanel-core-ui .su-bar { width: 62%; height: 12px; border-radius: 8px;
          background: #1a2230; overflow: hidden; }
        /* P597: the panel cards' update progress — the Your Panels cards */
        nspanel-core-ui .panel-updating { margin-top: 10px; }
        nspanel-core-ui .pu-row { display: flex; justify-content: space-between;
          margin-bottom: 4px; }
        nspanel-core-ui .pu-label { color: var(--cyan, #39c8e8); font-size: 1.2em; }
        nspanel-core-ui .pu-pct { color: var(--txt2, #8b93a1); font-size: 1.2em; }
        nspanel-core-ui .pu-bar { width: 100%; height: 10px; border-radius: 6px;
          background: #1a2230; overflow: hidden; }
        nspanel-core-ui .pu-fill { height: 100%; border-radius: 6px;
          background: var(--cyan, #39c8e8); transition: width .4s ease; }
        nspanel-core-ui .su-fill { height: 100%; border-radius: 8px;
          background: var(--cyan, #39c8e8); transition: width .4s ease; }
        nspanel-core-ui .su-pct { color: var(--cyan, #39c8e8); font-size: 1.4em; }
        /* P584: the STUDIO POPUP — the same look the compile bakes: the
         * cyan border, the dark fill, the controls in the baked places */
        nspanel-core-ui .nsp-popup { position: absolute; border-radius: 18px;
          background: #0f1520; border: 2px solid #39c8e8; z-index: 20;
          box-sizing: border-box; }
        nspanel-core-ui .pp-name { position: absolute; left: 6.9%; top: 4.5%;
          font-size: 2em; color: #e6e9ee; }
        nspanel-core-ui .pp-x { position: absolute; right: 2%; top: 3%;
          font-size: 2.4em; color: #e6e9ee; cursor: pointer; padding: 0 6px; }
        nspanel-core-ui .pp-x:hover { color: #fff; }
        nspanel-core-ui .pp-out { position: absolute; z-index: 19; cursor: pointer; }
        nspanel-core-ui .ppb { position: absolute; box-sizing: border-box;
          display: grid; place-items: center; cursor: pointer;
          border-radius: 10px; background: #1a2230; color: #c8cbce;
          font-size: 1.6em; text-align: center; }
        nspanel-core-ui .ppb:hover { background: #243044; }
        nspanel-core-ui .pp-power { background: #26303e; }
        nspanel-core-ui .pp-sw { border-radius: 50%; }
        nspanel-core-ui .pp-mode { font-size: 1.2em; letter-spacing: .5px; }
        nspanel-core-ui .pp-val { background: transparent; cursor: default; }
        nspanel-core-ui .pp-val:hover { background: transparent; }
        nspanel-core-ui .pp-big { font-size: 2.6em; color: #ffb870; }
        nspanel-core-ui .stage-pagebg { position: absolute; inset: 0; }
        nspanel-core-ui .stage-tiles { position: absolute; inset: 0; overflow-x: auto; overflow-y: hidden;
          scrollbar-width: none; }
        /* P542: the expanding canvas — one window (480 design px) per 4
         * cards; the sections snap, the dashed line marks the screen edge */
        nspanel-core-ui .stage-canvas { position: absolute; top: 0; bottom: 0; left: 0; }
        nspanel-core-ui .stage-winsec { position: absolute; top: 0; bottom: 0;
          pointer-events: none;  /* P543b: the guides NEVER block the card clicks */
          border-right: 1px dashed color-mix(in oklab, var(--cyan) 18%, transparent); }
        nspanel-core-ui .stage-tiles::-webkit-scrollbar { display: none; }
        nspanel-core-ui .stage-tiles .nsp-tile { position: absolute; border-radius: 6px; padding: 2% 2.5%;
          display: flex; flex-direction: column; justify-content: space-between; cursor: pointer;
          transition: filter .12s; }
        nspanel-core-ui .stage-tiles .nsp-tile:hover { filter: brightness(1.3); }
        nspanel-core-ui .stage-tiles .nsp-tile.sel { outline: 1px solid color-mix(in oklab, var(--cyan) 65%, transparent); }
        nspanel-core-ui .stage-editoverlay { position: absolute; inset: 0; pointer-events: none; }
        /* the button bay: black recess 14..544, the white strip under the
           bezel (same colour as the case, the user asked for), the white
           button faces with the seam, the line under the buttons running
           bay-width only — never into the shell corners */
        nspanel-core-ui .stage-bay { position: absolute; left: 2.518%; top: 74.77%;
          width: 95.32%; height: 22.34%; background: #08090a; }
        nspanel-core-ui .stage-strip { position: absolute; left: 2.518%; top: 74.77%;
          width: 95.32%; height: 1.26%;
          background: linear-gradient(180deg,#9aa1a9 0%,#d9dee3 26%,#f6f8f9 52%,
            #f2f4f6 74%,#dfe3e7 100%); }
        nspanel-core-ui .stage-btn { position: absolute; top: 76.58%; height: 20.54%;
          background: linear-gradient(180deg,#fbfcfd 0%,#f4f6f8 3%,#eef1f4 8%,
            #e9ecef 92%,#dfe3e7 100%);
          cursor: pointer; transition: filter .12s, box-shadow .12s;
          box-shadow: inset 1px 0 0 rgba(255,255,255,.95), inset 2px 0 0 rgba(255,255,255,.55),
                      inset -1px 0 0 rgba(0,0,0,.55); }
        nspanel-core-ui .stage-btn1 { left: 2.878%; width: 47.3%; border-radius: 3px 0 0 3px; }
        nspanel-core-ui .stage-btn2 { left: 50.54%; width: 46.94%; border-radius: 0 3px 3px 0;
          box-shadow: inset 1px 0 0 rgba(255,255,255,.85), inset -1px 0 0 rgba(0,0,0,.45); }
        nspanel-core-ui .stage-seam { position: absolute; left: 50.18%; top: 76.58%;
          width: 0.36%; height: 20.54%; pointer-events: none;
          background: linear-gradient(90deg,#050506 0%,#050506 55%,#8b8f94 100%); }
        nspanel-core-ui .stage-btn:hover { filter: brightness(.95);
          box-shadow: inset 1px 0 0 rgba(255,255,255,.95), inset -1px 0 0 rgba(0,0,0,.55),
                      inset 0 0 22px color-mix(in oklab, var(--cyan) 12%, transparent); }
        nspanel-core-ui .stage-linebot { position: absolute; left: 2.518%; top: 97.12%;
          width: 95.32%; height: 0.54%; background: #08090a; }
        nspanel-core-ui .stage-lip { position: absolute; left: 0; top: 97.66%; width: 100%; height: 2.34%;
          background: linear-gradient(180deg,#b9bec4 0%,#dde1e5 16%,#f2f4f6 46%,
            #fafbfc 72%,#eef1f4 100%); }
        /* the 120-type: the SAME real-panel design as the EU (the white
         * shell, the black glass with the black display outline, the white
         * strip under the bezel, the white button faces, the bay line that
         * never touches the corners) — portrait */
        nspanel-core-ui .stage-device--us .stage-frame { left: 2.7%; top: 2.3%; width: 94.6%; height: 78%; }
        nspanel-core-ui .stage-device--us .stage-screen { left: 6%; top: 6.5%; width: 88%; height: 87%; }
        nspanel-core-ui .stage-device--us .stage-bay { left: 2.518%; width: 95.32%; top: 80.3%; height: 16.8%; }
        nspanel-core-ui .stage-device--us .stage-strip { left: 2.518%; width: 95.32%; top: 80.3%; height: 0.9%; }
        nspanel-core-ui .stage-device--us .stage-btn { top: 81.5%; height: 13.5%; }
        nspanel-core-ui .stage-device--us .stage-btn1 { left: 2.878%; width: 47.3%; }
        nspanel-core-ui .stage-device--us .stage-btn2 { left: 50.54%; width: 46.94%; }
        nspanel-core-ui .stage-device--us .stage-seam { left: 50.18%; top: 81.5%; height: 13.5%; }
        nspanel-core-ui .stage-device--us .stage-linebot { left: 2.518%; width: 95.32%; top: 95.6%; }
        nspanel-core-ui .stage-device--us .stage-lip { top: 95.9%; height: 2.4%; }
        nspanel-core-ui .studio { display: grid; grid-template-columns: minmax(0, 455px) minmax(340px, 1fr);
          gap: 18px; align-items: start; }
        nspanel-core-ui .studio .entlist { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 10px;
          max-height: 300px; overflow: auto; }
        nspanel-core-ui .studio .entlist .ent { margin: 0; }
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
        /* P522/P522b: the screensaver preview IS the real 480x320 page —
         * the elements at their true coordinates (the compile bakes exactly
         * these) and every box HUGS ITS TEXT (max-content: the box is the
         * text, no dead space, no borders — the drag anchor = the text
         * corner). The font px scale with the preview. */
        nspanel-core-ui .ss-page { position: absolute; inset: 0; overflow: hidden;
          background: #0d1016; }
        nspanel-core-ui .ss-bgthumb { width: 74px; height: 50px; border-radius: 8px;
          border: 1px solid var(--line-2); overflow: hidden; cursor: pointer;
          display: grid; place-items: center; color: var(--muted); background: var(--bg-deep); }
        nspanel-core-ui .ss-bgthumb.picked { border: 2px solid var(--cyan); }
        nspanel-core-ui .ss-bgthumb img { width: 100%; height: 100%; object-fit: cover; }
        nspanel-core-ui .ss-el { position: absolute; cursor: move; user-select: none;
          width: max-content; height: max-content; box-sizing: content-box;
          overflow: visible; white-space: nowrap; line-height: 1;
          padding: 0; margin: 0; border: none; outline: none;
          font-family: "NSS Panel Sans", "Noto Sans", system-ui, sans-serif; }
        nspanel-core-ui .ss-el.sel { outline: 1px dashed color-mix(in oklab, var(--cyan) 55%, transparent);
          outline-offset: 2px; }
        nspanel-core-ui .ss-resize { position: absolute; right: -7px; bottom: -7px; width: 15px; height: 15px;
          background: color-mix(in oklab, var(--cyan) 85%, transparent); border-radius: 3px;
          cursor: nwse-resize; box-shadow: 0 0 8px color-mix(in oklab, var(--cyan) 45%, transparent);
          display: grid; place-items: center; font-size: 9px; color: #062030; z-index: 3; }
        nspanel-core-ui .ss-resize::after { content: "⤡"; }
        nspanel-core-ui .ss-el.drag { outline: 1px dashed color-mix(in oklab, var(--cyan) 50%, transparent); }
        nspanel-core-ui .ss-el.off { opacity: .28; outline: none; }
        nspanel-core-ui .ss-el.off .ss-resize { display: none; }
        /* P526b: the HIDDEN element is not part of the panel's look — the
         * preview shows the panel AS IT COMPILES (the user hides the sun,
         * the panel has no sun). The ghost render is the editor's choice
         * only while the element is selected. */
        nspanel-core-ui .ss-el.off:not(.sel) { display: none; }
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
        <span class="ver">v<b>?</b></span>
      </div>
      <div class="app-nav">
        <div class="app-nav-item" data-v="panels">Panels</div>
        <div class="app-nav-item" data-v="studio">Studio</div>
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
    // P540b: the focus survives the re-render — the search inputs keep the
    // caret while the user types (the paint re-renders the whole column).
    // The app lives inside HA's shadow roots: walk down to the real
    // active element, keep only what is OURS.
    let ae = document.activeElement;
    while (ae && ae.shadowRoot && ae.shadowRoot.activeElement) ae = ae.shadowRoot.activeElement;
    const ours = ae && this.contains(ae);
    const focusKey = ours && ae.id ? "id:" + ae.id :
      ours && ae.dataset && ae.dataset.tilesearch !== undefined ? "tilesearch" :
      ours && ae.dataset && ae.dataset.btnsearch !== undefined ? "btnsearch" : null;
    const focusSel = focusKey && ae.selectionStart !== undefined ?
      [ae.selectionStart, ae.selectionEnd] : null;
    if (!this._rendered) this._renderShell();
    // P554: the version renders from the backend (the manifest) — the
    // shell is static, so set it on every paint
    const verB = this.querySelector(".ver b");
    if (verB && this._data && this._data.app_version)
      verB.textContent = this._data.app_version;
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
    // the caret back where the user left it
    if (focusKey) {
      const el = focusKey.startsWith("id:")
        ? this.querySelector("#" + CSS.escape(focusKey.slice(3)))
        : this.querySelector(focusKey === "tilesearch" ? "[data-tilesearch]" : "[data-btnsearch]");
      if (el && el.focus) {
        el.focus();
        try { el.setSelectionRange(focusSel[0], focusSel[1]); } catch (e) {}
      }
    }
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
    // P616d: the ROOMS TAB's bindings — the assign, the delete, the add
    root.querySelectorAll("[data-roomassign]").forEach((b) => {
      b.addEventListener("click", () => {
        this._savePanelFields(this._detailMac, {room_id: parseInt(b.dataset.roomassign, 10)}, true);
      });
    });
    root.querySelectorAll("[data-roomdelete]").forEach((b) => {
      b.addEventListener("click", () => {
        const room = this._data.rooms.find((r) => r.id === parseInt(b.dataset.roomdelete, 10));
        if (!room) return;
        const panels = this._data.panels.filter((x) => x.room_id === room.id && !x.denied);
        const warn = panels.length
          ? `Delete the room "${room.name}"? The ${panels.length} panel(s) in it will be unassigned.`
          : `Delete the room "${room.name}"?`;
        if (confirm(warn)) this._delRoom(room.id);
      });
    });
    const roomAdd = root.querySelector("#room_add");
    if (roomAdd) roomAdd.addEventListener("click", () => this._addRoom());
    const roomName = root.querySelector("#room_name");
    if (roomName) roomName.addEventListener("keydown", (e) => { if (e.key === "Enter") this._addRoom(); });
    // P616d: the Rooms tab's assign / unassign — the panel's room_id moves
    root.querySelectorAll("[data-unassign]").forEach((a) => {
      a.addEventListener("click", (ev) => {
        ev.stopPropagation();
        this._savePanelFields(a.dataset.unassign, { room_id: 0 }, true);
      });
    });
    root.querySelectorAll("[data-assignroom]").forEach((b) => {
      b.addEventListener("click", () => {
        const sel = this.querySelector("#assign_" + b.dataset.assignroom);
        const mac = sel && sel.value;
        if (!mac) { this._status = "no panel to assign"; this._paint(); return; }
        this._savePanelFields(mac, { room_id: parseInt(b.dataset.assignroom, 10) }, true);
      });
    });
    // P551: the Delete panel button (the Panels/detail view) — it did
    // NOTHING before (the markup existed, the binding never did)
    root.querySelectorAll("[data-delpanel]").forEach((b) => {
      b.addEventListener("click", () => {
        const p = this._data.panels.find((x) => x.mac === b.dataset.delpanel);
        if (confirm(`Delete the panel "${p?.name || b.dataset.delpanel}"? Its design and config go with it.`))
          this._delPanel(b.dataset.delpanel);
      });
    });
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
      root.querySelectorAll("[data-ss],[data-f]").forEach((el) => {
        const f = el.dataset.ss || el.dataset.f;
        if (f === "ss_timeout" || f === "dim_after_min") {
          const n = parseInt(el.value, 10);
          if (!isNaN(n)) fields[f] = n;
        } else if (f === "screen_dim") {
          const n = parseInt(el.value, 10);
          fields[f] = isNaN(n) ? el.value : n;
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
    // P542: the ONE expanding page — the add-page/delete-page flows are
    // gone with the multi-page model (the legacy bindings tolerate absence)
    root.querySelectorAll("[data-deltile]").forEach((b) => {
      b.addEventListener("click", () => {
        this._design.pages[this._selPage].tiles.splice(parseInt(b.dataset.deltile, 10), 1);
        this._selTile = -1; this._paint();
      });
    });
    root.querySelectorAll("[data-seltile]").forEach((el) => {
      el.addEventListener("click", () => {
        this._selTile = parseInt(el.dataset.seltile, 10);
        this._selBtn = 0; this._tileSearchQ = "";
        // P579 (the user): the interaction is PREVIEW-ONLY — in Customise
        // the press must NOT control the entity (it did: P514's "both
        // modes"); the Customise press just opens the tile's editor
        if (this._studioMode === "preview" && el.dataset.tileentity) {
          // P584 (the user: THE STUDIO IS 1:1 WITH THE PANEL): the panel
          // press on a complex card opens the POPUP — the Studio's
          // Preview does the SAME, with the same controls and countdown
          if (!this._studioPopupOpen(this._selTile, el.dataset.tileentity))
            this._tilePress(el.dataset.tileentity);
        }
        this._paint();
      });
    });
    // P592: the engine notice's button -> the Updates page (the engine
    // update's button lives there)
    // the popup's controls + the ✕/the outside strip
    root.querySelectorAll("[data-ppa]").forEach((el) => {
      el.addEventListener("click", () => {
        const a = el.dataset.ppa;
        if (a === "close") return this._studioPopupClose();
        this._studioPopupRun(a);
      });
    });
    // the Customise / Preview modes
    root.querySelectorAll("[data-mode]").forEach((m) => {
      m.addEventListener("click", () => { this._studioMode = m.dataset.mode; this._paint(); });
    });
    // the simulated physical buttons: customise -> SELECT (the properties
    // column switches to the button/relay), preview -> the configured action
    root.querySelectorAll("[data-stagebtn]").forEach((b) => {
      b.addEventListener("click", () => {
        const n = parseInt(b.dataset.stagebtn, 10);
        if (this._studioMode === "preview") return this._stageButtonPress(n);
        this._selBtn = n; this._selTile = -1; this._ssSelEl = ""; this._btnSearchQ = ""; this._paint();
      });
    });
    // P540: the tile's entity = the SEARCH — the matches re-bind the card,
    // the type follows the entity's domain
    root.querySelectorAll("[data-tilesearch]").forEach((inp) => {
      inp.addEventListener("input", () => { this._tileSearchQ = inp.value; this._paint(); });
    });
    root.querySelectorAll("[data-tilebind]").forEach((b) => {
      b.addEventListener("click", () => {
        const tile = this._design.pages[this._selPage].tiles[this._selTile];
        if (!tile) return;
        tile.entity_id = b.dataset.tilebind;
        tile.kind = b.dataset.tilebind.split(".")[0];
        // the label follows the new entity (the same rule as addTile) — the
        // user can still override it in the Label field below
        const st = this._hass.states[tile.entity_id];
        tile.label = st && st.attributes && st.attributes.friendly_name
          ? st.attributes.friendly_name : tile.entity_id.split(".")[1];
        this._tileSearchQ = "";
        this._saveDesign(); this._paint();
      });
    });
    // the tile size
    root.querySelectorAll("[data-tilesize]").forEach((s) => {
      s.addEventListener("change", () => {
        const i = parseInt(s.dataset.tilesize, 10);
        const tile = this._design.pages[this._selPage].tiles[i];
        const parts = s.value.split("x");
        tile.w = parseInt(parts[0], 10); tile.h = parseInt(parts[1], 10);
        this._saveDesign(); this._paint();
      });
    });
    // the tile colours: the live preview + the design
    root.querySelectorAll("[data-tilebg]").forEach((c) => {
      c.addEventListener("input", () => {
        const i = parseInt(c.dataset.tilebg, 10);
        this._design.pages[this._selPage].tiles[i].bg = c.value;
        this._paint();
      });
      c.addEventListener("change", () => { this._saveDesign(); });
    });
    root.querySelectorAll("[data-tilefg]").forEach((c) => {
      c.addEventListener("input", () => {
        const i = parseInt(c.dataset.tilefg, 10);
        this._design.pages[this._selPage].tiles[i].fg = c.value;
        this._paint();
      });
      c.addEventListener("change", () => { this._saveDesign(); });
    });
    // the page bg colour
    root.querySelectorAll("[data-pagebg]").forEach((c) => {
      c.addEventListener("input", () => {
        this._design.pages[this._selPage].bg = c.value;
        this._paint();
      });
      c.addEventListener("change", () => { this._saveDesign(); });
    });
    const studioSel = root.querySelector("#studio_panel");
    if (studioSel) studioSel.addEventListener("change", () => {
      this._openStudio(studioSel.value);
    });
    // P544: the pages DROPDOWN is a SWITCH — ☾ Screensaver ↔ Dashboard
    // (the page title's own label is gone from the toolbar)
    root.querySelectorAll("[data-viewmode]").forEach((opt) => {
      opt.addEventListener("click", () => {
        const ss = opt.dataset.viewmode === "ss";
        if (ss === (this._ssSel === true)) return;
        this._ssSel = ss;
        this._selBtn = 0; this._selTile = -1; this._ssSelEl = ""; this._tileSearchQ = "";
        this._paint();
      });
    });
    // P543: the add flow is the "+ Add card" button — the entity search
    // lives at the top of the card editor only; no entity inventory anywhere
    root.querySelectorAll("[data-addcard]").forEach((b) => {
      b.addEventListener("click", () => {
        const pg = this._design.pages[this._selPage];
        if (!pg) return;
        if (!Array.isArray(pg.tiles)) pg.tiles = [];
        pg.tiles.push({ entity_id: "", label: "New card", kind: "light", w: 1, h: 1 });
        this._selTile = pg.tiles.length - 1;
        this._tileSearchQ = "";
        this._saveDesign(); this._paint();
        const inp = this.querySelector("[data-tilesearch]");
        if (inp) inp.focus();
      });
    });
    // P551: the DETACHED button's entity = the SEARCH (the dropdown list is
    // gone — the same picker the cards use); the click binds the button
    // P606b: the room-temp source picker (the search + the bind)
    root.querySelectorAll("[data-roomsrch]").forEach((inp) => {
      inp.addEventListener("input", () => {
        this._roomSearchQ = inp.value;
        // P610: the keystroke re-renders ONLY the list — no preview update
        // (it scheduled a panel save per key: "stuck on refresh, always
        // saving something"), no save, no loop
        const list = inp.parentElement.querySelector(".entlist");
        if (!list) return;
        const p = this._data.panels.find((x) => x.mac === this._designMac) || {};
        list.innerHTML = `${p.room_sensor_entity ? `
          <div class="ent" data-roombind="" title="Clear — back to the panel's probe">
            <span>✕ the panel's own probe (no sensor)</span><span class="d">clear</span>
          </div>` : ""}
          ${this._entities(this._roomSearchQ || "", "temperature").map((e) => `
            <div class="ent" data-roombind="${e.entity_id}" title="Use this for the room temperature">
              <span>${esc(e.name)}</span><span class="d">${esc(e.domain)}</span>
            </div>`).join("")}`;
        list.querySelectorAll("[data-roombind]").forEach((b) => {
          b.addEventListener("click", () => {
            this._savePanelFields(this._designMac, {room_sensor_entity: b.dataset.roombind}, true);
          });
        });
      });
    });
    root.querySelectorAll("[data-roombind]").forEach((b) => {
      b.addEventListener("click", () => {
        this._savePanelFields(this._designMac, {room_sensor_entity: b.dataset.roombind}, true);
      });
    });
    root.querySelectorAll("[data-btnsearch]").forEach((inp) => {
      inp.addEventListener("input", () => { this._btnSearchQ = inp.value; this._paint(); });
    });
    root.querySelectorAll("[data-btnbind]").forEach((b) => {
      b.addEventListener("click", () => {
        const n = this._selBtn;
        if (!n || !this._designMac) return;
        // P568: after the pick the BOX SHOWS the entity's name — clearing
        // it to empty read as "the selection didn't work"
        const st = this._hass.states[b.dataset.btnbind];
        this._btnSearchQ = (st?.attributes?.friendly_name) || b.dataset.btnbind;
        this._savePanelFields(this._designMac,
          {["button" + n + "_entity"]: b.dataset.btnbind}, true);
        this._paint();
      });
    });
    // P522: the free screensaver editor
    root.querySelectorAll("[data-ss]").forEach((el) => {
      el.addEventListener("input", () => this._ssPreviewUpdate());
      el.addEventListener("change", () => this._ssPreviewUpdate());
    });
    // P529: the flags and the element-level hide must AGREE — the check
    // clears the leftover ss_hidden (the element re-appears), the uncheck
    // sets it (the element stays gone when the flags re-enable)
    root.querySelectorAll("[data-ssshow]").forEach((el) => {
      el.addEventListener("change", () => {
        // P529: collect the user's intent FIRST (the _ssPreviewUpdate's
        // re-render resets the checkboxes to the stored state)
        const fields = {};
        for (const k of ["wx", "outtemp", "roomtemp", "forecast0"]) {
          const cb = this.querySelector(`[data-ssshow="${k}"]`);
          const f = {wx: "show_weather", outtemp: "ss_outside_temp",
                     roomtemp: "ss_room_temp", forecast0: "ss_forecast"}[k];
          if (cb && f) fields[f] = cb.checked;
        }
        this._ssPreviewUpdate();
        const key = el.dataset.ssshow;
        // the flag and the element-level hide must AGREE — the check clears
        // the leftover ss_hidden (the element re-appears), the uncheck sets it
        this._design.ss_hidden = this._design.ss_hidden || {};
        if (key) {
          if (el.checked) delete this._design.ss_hidden[key];
          else this._design.ss_hidden[key] = true;
        }
        // the flags are PANEL fields — they save + publish immediately
        // (otherwise the next refresh reverts them to the stored values)
        this._savePanelFields(this._designMac, fields, true);
        this._paint();
      });
    });
    // P526: the custom text + the emoji elements
    const customFind = (id) => (this._design.ss_custom || []).find((i) => i.id === id);
    root.querySelectorAll("[data-ssaddtext],[data-ssaddemoji]").forEach((b) => {
      b.addEventListener("click", () => {
        const n = (this._design.ss_custom || []).length;
        const id = "c" + Date.now().toString(36) + n;
        this._design.ss_custom = this._design.ss_custom || [];
        this._design.ss_custom.push(b.dataset.ssaddtext !== undefined
          ? { id, kind: "text", text: "Text", x: 190, y: 140, px: 24,
              color: "#c8cbce", bold: false, box: "" }
          : { id, kind: "emoji", emoji: "😀", x: 210, y: 160, px: 48 });
        // P562: the ADD PERSISTS — the added elements vanished on the
        // reload (the user: "add and remove, EVERYTHING")
        this._ssSelEl = id; this._saveDesign(); this._paint();
      });
    });
    root.querySelectorAll("[data-sstext]").forEach((inp) => {
      inp.addEventListener("input", () => {
        const it = customFind(this._ssSelEl); if (!it) return;
        it.text = String(inp.value).slice(0, 24);
        const node = this.querySelector(`.ss-el[data-ssel="${it.id}"] .ss-txt`);
        if (node) node.textContent = it.text;
      });
      inp.addEventListener("change", () => this._saveDesign());
    });
    root.querySelectorAll("[data-sscbold]").forEach((c) => {
      c.addEventListener("change", () => {
        const it = customFind(this._ssSelEl); if (!it) return;
        it.bold = c.checked; this._saveDesign(); this._paint();
      });
    });
    root.querySelectorAll("[data-sstcolor]").forEach((c) => {
      c.addEventListener("input", () => {
        const it = customFind(this._ssSelEl); if (!it) return;
        it.color = c.value;
        const node = this.querySelector(`.ss-el[data-ssel="${it.id}"]`);
        if (node) node.style.color = c.value;
      });
      c.addEventListener("change", () => this._saveDesign());
    });
    root.querySelectorAll("[data-ssboxc]").forEach((c) => {
      c.addEventListener("input", () => {
        const it = customFind(this._ssSelEl); if (!it) return;
        it.box = c.value;
        const node = this.querySelector(`.ss-el[data-ssel="${it.id}"]`);
        if (node) node.style.background = c.value;
      });
      c.addEventListener("change", () => this._saveDesign());
    });
    root.querySelectorAll("[data-ssemoji]").forEach((b) => {
      b.addEventListener("click", () => {
        const it = customFind(this._ssSelEl); if (!it) return;
        it.emoji = b.dataset.ssemoji; this._saveDesign(); this._paint();
      });
    });
    root.querySelectorAll("[data-ssemojiin]").forEach((inp) => {
      inp.addEventListener("change", () => {
        const it = customFind(this._ssSelEl); if (!it || !inp.value) return;
        it.emoji = [...inp.value.trim()][0] || "😀";
        this._saveDesign(); this._paint();
      });
    });
    root.querySelectorAll("[data-ssdel]").forEach((b) => {
      b.addEventListener("click", () => {
        const id = b.dataset.ssdel;
        this._design.ss_custom = (this._design.ss_custom || []).filter((i) => i.id !== id);
        this._ssSelEl = ""; this._saveDesign(); this._paint();
      });
    });
    // P526b: the per-element FONT STYLE (sans/display/serif) — the built-ins
    // on the design, the custom items on the item
    root.querySelectorAll("[data-ssfont]").forEach((sel) => {
      sel.addEventListener("change", () => {
        this._design.ss_fonts = this._design.ss_fonts || {};
        if (sel.value === "sans") delete this._design.ss_fonts[sel.dataset.ssfont];
        else this._design.ss_fonts[sel.dataset.ssfont] = sel.value;
        this._SS_RATIO = null;
        this._saveDesign(); this._paint();
      });
    });
    root.querySelectorAll("[data-sscfont]").forEach((sel) => {
      sel.addEventListener("change", () => {
        const it = customFind(sel.dataset.sscfont); if (!it) return;
        it.family = sel.value;
        this._SS_RATIO = null;
        this._saveDesign(); this._paint();
      });
    });
    // P526b: the per-element SHOW/HIDE (the clock/date ride the panel's
    // hidden fields; the wx is the design's ss_hidden — the compile removes
    // the icon comps so the sun stays gone for good)
    root.querySelectorAll("[data-ssvis]").forEach((c) => {
      c.addEventListener("change", () => {
        const key = c.dataset.ssvis;
        if (key === "clock" || key === "date") {
          this._savePanelFields(this._designMac,
            { [key + "_hidden"]: !c.checked }, true);
          const pp = this._data.panels.find(x => x.mac === this._designMac);
        if (pp) pp[key + "_hidden"] = !c.checked;
        } else {
          this._design.ss_hidden = this._design.ss_hidden || {};
          if (c.checked) delete this._design.ss_hidden[key];
          else this._design.ss_hidden[key] = true;
          this._saveDesign();
        }
        this._paint();
      });
    });
    root.querySelectorAll("[data-sssize]").forEach((el) => {
      const apply = () => {
        const v = parseInt(el.value, 10);
        if (isNaN(v)) return;
        const px = Math.max(8, Math.min(200, v));
        const key = el.dataset.sssize;
        const it = customFind(key);   // the custom ids ONLY (never "clock"!)
        if (it) {
          it.px = px;
        } else {
          this._design.ss_sizes = this._design.ss_sizes || {};
          this._design.ss_sizes[key] = px;
        }
        const node = this.querySelector(`.ss-el[data-ssel="${key}"]`);
        if (node) node.dataset.sspx = px;
        this._SS_RATIO = null; // the new size's ratio re-derives
        this._ssScale();
      };
      el.addEventListener("input", apply);
      el.addEventListener("change", () => { apply(); this._saveDesign(); });
    });
    root.querySelectorAll("[data-sscolor],[data-ssbox]").forEach((el) => {
      el.addEventListener("input", () => {
        const f = el.dataset.sscolor ? "ss_colors" : "ss_boxes";
        this._design[f] = this._design[f] || {};
        this._design[f][el.dataset.sscolor || el.dataset.ssbox] = el.value;
        this._ssPreviewUpdate();
      });
      el.addEventListener("change", () => this._saveDesign());
    });
    // P526: the background PHOTO selects (the page + the screensaver) and
    // the uploads — the gallery is the Studio's own
    root.querySelectorAll("[data-pagephoto]").forEach((el) => {
      el.addEventListener("click", () => {
        const idx = parseInt(el.dataset.pagephotoidx, 10);
        const pg = this._design.pages[idx];
        if (!pg) return;
        pg.photo = el.dataset.pagephoto || "";
        if (pg.photo) pg.bg = "";
        this._saveDesign();
        this._paint();
      });
    });
    root.querySelectorAll("[data-ssbgp]").forEach((sel) => {
      if (sel.dataset.bound) return; sel.dataset.bound = "1";
      sel.addEventListener("change", () => { this._ssPreviewUpdate(); this._saveDesign(); });
    });
    root.querySelectorAll("[data-photoup]").forEach((inp) => {
      inp.addEventListener("change", async () => {
        const file = inp.files && inp.files[0];
        if (!file || !this._hass || !this._hass.fetchWithAuth) return;
        const fd = new FormData();
        fd.append("name", inp.dataset.photoup);
        fd.append("file", file);
        try {
          const res = await this._hass.fetchWithAuth("/api/nspanel_core/photo",
            {method: "POST", body: fd});
          const d = await res.json();
          if (d.ok) {
            this._photoNames = null; this._photoNamesLoading = false; this._loadPhotoNames();
            this._status = "the photo uploaded: " + d.name;
            if (inp.dataset.photoup) {
              // the page upload assigns immediately; the ss upload too
              if (this._ssSel) {
                this._design.ss_bg = this._design.ss_bg || {};
                this._design.ss_bg.photo = d.name; this._design.ss_bg.color = "";
              } else {
                const pg = this._design.pages[this._selPage];
                if (pg) { pg.photo = d.name; pg.bg = ""; }
              }
            }
            this._saveDesign();
          } else this._status = "the upload failed: " + (d.error || "?");
        } catch (e) { this._status = "the upload failed: " + e; }
        inp.value = "";
      });
    });
    const ssBgc = root.querySelector("[data-ssbgc]");
    if (ssBgc) {
      ssBgc.addEventListener("input", () => this._ssPreviewUpdate());
      ssBgc.addEventListener("change", () => this._saveDesign());
    }
    root.querySelectorAll("[data-ssbgp]").forEach((el) => {
      el.addEventListener("click", () => {
        this._design.ss_bg = this._design.ss_bg || {};
        this._design.ss_bg.photo = el.dataset.ssbgp;
        if (el.dataset.ssbgp) this._design.ss_bg.color = "";
        this._ssPreviewUpdate();
        this._saveDesign();
        this._paint(); // the colour input's disabled state follows the photo
      });
    });
    root.querySelectorAll("[data-ssreset]").forEach((b) => {
      b.addEventListener("click", () => {
        this._design.ss_layout = {};
        this._saveDesign();
        this._paint();
      });
    });
    const ssSave2 = root.querySelector("#ss_save");
    if (ssSave2) ssSave2.addEventListener("click", () => {
      const fields = {};
      const showMap = { wx: "show_weather", outtemp: "ss_outside_temp",
                        roomtemp: "ss_room_temp", forecast0: "ss_forecast" };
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
      root.querySelectorAll("[data-ssshow]").forEach((el) => {
        const f = showMap[el.dataset.ssshow];
        if (!f) return;
        if (f.endsWith("_hidden")) fields[f] = !el.checked;
        else fields[f] = el.checked;
      });
      this._savePanelFields(this._designMac, fields, true);
      this._saveDesign();
    });
    this._bindSSElements(root);
    this._ssScale();
    // P537: the EMPTY-space click on the panel = the GENERAL customisation —
    // the tile/element selection clears, the column shows the page's own
    // background (the colour + the PHOTO picker) + the delete
    root.querySelectorAll(".stage-active").forEach((a) => {
      a.addEventListener("click", (ev) => {
        if (ev.target.closest(".nsp-tile") || ev.target.closest(".ss-el")) return;
        if (this._selTile >= 0 || this._ssSelEl || this._selBtn) {
          this._selTile = -1; this._selBtn = 0; this._ssSelEl = ""; this._paint();
        }
      });
    });
    // P547: the 5th+ cards are REACHABLE — the expanded stage pans by the
    // DRAG (grab anywhere), the WHEEL flips the windows, and the ‹ › arrows
    // on the bezel do the same; a drag never turns into a click
    // P548: a swipe always TRANSITS to a page — the release snaps smoothly
    // to the nearest window (a flick advances), the wheel flips one window
    // per gesture; nothing hangs mid-way
    root.querySelectorAll(".stage-tiles").forEach((st) => {
      const canvas = st.querySelector(".stage-canvas");
      if (!canvas || canvas.clientWidth <= st.clientWidth) return;
      const snapTo = (target) => {
        const w = st.clientWidth;
        const maxWin = Math.max(0, Math.round((st.scrollWidth - st.clientWidth) / w));
        st.scrollTo({ left: Math.max(0, Math.min(target, maxWin)) * w, behavior: "smooth" });
      };
      let wheelLock = 0;
      st.addEventListener("wheel", (ev) => {
        const d = Math.abs(ev.deltaY) > Math.abs(ev.deltaX) ? ev.deltaY : ev.deltaX;
        if (!d) return;
        ev.preventDefault();
        const now = Date.now();
        if (now - wheelLock < 350) return;  // one window per gesture
        wheelLock = now;
        snapTo(Math.round(st.scrollLeft / st.clientWidth) + (d > 0 ? 1 : -1));
      }, { passive: false });
      st.addEventListener("pointerdown", (ev) => {
        const down = { x: ev.clientX, sl: st.scrollLeft };
        let panned = false;
        const onMove = (mv) => {
          const dx = mv.clientX - down.x;
          if (Math.abs(dx) > 6) panned = true;
          if (panned) st.scrollLeft = down.sl - dx;
        };
        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          // P548: the release transits to the nearest page; a flick past
          // 15% of a window advances to the next one
          const w = st.clientWidth;
          let target = Math.round(st.scrollLeft / w);
          if (target === Math.round(down.sl / w) &&
              Math.abs(st.scrollLeft - down.sl) > w * 0.15)
            target += st.scrollLeft > down.sl ? 1 : -1;
          if (panned) snapTo(target);
          // the click fires after the pointerup — kill exactly that one
          if (panned) {
            const kill = (e2) => { e2.stopPropagation(); e2.preventDefault(); st.removeEventListener("click", kill, true); };
            st.addEventListener("click", kill, true);
            setTimeout(() => st.removeEventListener("click", kill, true), 350);
          }
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      });
    });
    root.querySelectorAll("[data-winprev],[data-winnext]").forEach((b) => {
      b.addEventListener("click", () => {
        const st = root.querySelector(".stage-tiles");
        if (!st) return;
        st.scrollBy({ left: b.dataset.winnext !== undefined ? st.clientWidth : -st.clientWidth,
                      behavior: "smooth" });
      });
    });
    // the ratio is only honest once the panel font is loaded — re-scale
    if (!this._ssFontsBound && document.fonts && document.fonts.ready) {
      this._ssFontsBound = true;
      document.fonts.ready.then(() => {
        this._SS_RATIO = null;
        if (this.isConnected) this._ssScale();
      });
    }
    if (!this._ssResizeBound) {
      this._ssResizeBound = true;
      window.addEventListener("resize", () => this._ssScale());
    }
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
      // P555: a button back in FOLLOW releases its forced relay position —
      // the stale "on" would hold the relay up with no UI to reset it
      for (const n of [1, 2]) {
        if (fields["button" + n + "_mode"] === "follow" && fields["relay" + n + "_pos"] === undefined) {
          const cur = this._data.panels.find((x) => x.mac === this._designMac);
          if (cur && cur["relay" + n + "_pos"]) fields["relay" + n + "_pos"] = "off";
        }
      }
      this._savePanelFields(this._designMac, fields, true);
    });
  }
  _bindUpdates(root) {
    const btn = root.querySelector("[data-updengine]");
    if (btn) btn.addEventListener("click", () => this._updateEngine());
  }

  /* ================= the views ================= */
  _top(title, sub, ver) {
    /* P525: the page name + the description are gone from the header —
     * the tab the user clicked already names the page; the header keeps
     * only the right-side pills (the model, the mode, the online state). */
    return ver ? `<div class="top"><div></div><span class="ver">${ver}</span></div>` : "";
  }
  _view_panels() {
    const accepted = this._data.panels.filter((p) => !p.denied);
    return `
      ${this._top("Panels", "The detail, the settings, the hardware — per panel.",
        `${accepted.filter((p) => p.online).length} / ${accepted.length} online`)}
      ${this._engineNotice()}
      <div class="stats" style="grid-template-columns:repeat(2, 1fr)">
        <div class="stat"><div class="v c-green">${accepted.filter((p) => p.online).length} / ${accepted.length}</div><div class="k">panels online</div></div>
        <div class="stat"><div class="v">${this._data.rooms.length}</div><div class="k">rooms</div></div>
      </div>
      ${this._data.discovered.length === 0 ? "" : `
      <h2 class="sec">New on the network</h2>
      <div class="card">
        ${this._data.discovered.map((d) => `
          <div class="row">
            <div><div class="name">${esc(d.node)} <span class="pill new">new</span></div>
            <div class="meta">${esc(d.project || "")} ${d.version ? "· v" + esc(d.version) : ""} · via mDNS</div></div>
            <div class="btns">
              <button class="btn primary" data-accept="${esc(d.node)}">Accept</button>
              <button class="btn danger" data-deny="${esc(d.node)}">Ignore</button>
            </div>
          </div><hr class="thin">`).join("")}
        <div class="meta">Accepted panels never appear here again — the discovery forgets them the moment you accept.</div>
      </div>`}
      <h2 class="sec">Your panels</h2>
      ${accepted.length === 0 ? `<div class="card"><div class="empty">No panels yet — new panels appear here the moment they join the network.</div></div>`
        : accepted.map((p) => {
          // P597: the update state computed before the template — the
          // nested ternary inside the nested template broke the parser
          const upd = p.state && p.state.startsWith("updating");
          const updLabel = upd
            ? (p.state === "updating_fw" ? "Updating firmware"
               : p.state === "updating_fs" ? "Updating display" : "Updating")
            : "";
          return `
          <div class="card">
            <div class="row">
              <div><div class="name">${esc(p.name)} <span class="pill ${p.online ? "on" : "off"}">${p.online ? "online" : "offline"}</span>
                ${p.auto_update ? `<span class="pill amber">auto</span>` : ""}</div>
              <div class="meta">${esc(p.mac)} · ${esc(p.family)} · ${p.version ? "v" + esc(p.version) : "no version"} · ${esc(p.ip || "no ip")}</div></div>
              <div class="btns">
                <button class="btn" data-open="${esc(p.mac)}">Open</button>
                <button class="btn" data-studio="${esc(p.mac)}">Studio</button>
              </div>
            </div>
            ${upd ? `
            <div class="panel-updating" data-panelupdating="${esc(p.mac)}">
              <div class="pu-row"><span class="pu-label">${esc(updLabel)}</span><span class="pu-pct">${Math.round(p.progress || 0)}%</span></div>
              <div class="pu-bar"><div class="pu-fill" data-panelfill="${esc(p.mac)}" style="width:${Math.round(p.progress || 0)}%"></div></div>
            </div>` : ""}
          </div>`;
        }).join("")}`;
  }
  _view_detail() {
    if (!this._detail) return `<div class="card"><div class="empty">Loading…</div></div>`;
    const p = this._detail.panel;
    const t = this._detail.telemetry || {};
    const logs = this._detail.logs || [];
    const roomOpts = [`<option value="0">— none —</option>`].concat(
      this._data.rooms.map((r) => `<option value="${r.id}" ${p.room_id === r.id ? "selected" : ""}>${esc(r.name)}</option>`));
    const tabs = ["settings", "rooms", "display", "hardware", "logs"];
    const tabTitles = { settings: "Settings", rooms: "Rooms", display: "Display",
                        hardware: "Hardware", logs: "Logs" };
    const panes = {
      rooms: `
        <div class="name" style="font-size:13px;margin-bottom:8px">The rooms — SHARED between every panel</div>
        <div class="meta" style="margin-bottom:10px">A room created here appears on every panel. Assign THIS panel (${esc(p.name)}) with the buttons below.</div>
        ${this._data.rooms.length === 0 ? `<div class="empty" style="padding:10px 0">No rooms yet — create the first one below.</div>`
          : this._data.rooms.map((r) => {
              const mine = p.room_id === r.id;
              const count = this._data.panels.filter((x) => x.room_id === r.id && !x.denied).length;
              return `
                <div class="row" style="margin-top:8px">
                  <div><div class="name" style="font-size:13.5px">${esc(r.name)}
                    <span class="pill" style="margin-left:6px">${count} panel${count === 1 ? "" : "s"}</span>
                    ${mine ? `<span class="pill on" style="margin-left:6px">this panel</span>` : ""}</div></div>
                  <div class="btns">
                    ${mine ? `<span class="pill on">assigned</span>`
                           : `<button class="btn" data-roomassign="${r.id}">Assign this panel</button>`}
                    <button class="btn danger" data-roomdelete="${r.id}">Delete</button>
                  </div>
                </div><hr class="thin">`;
            }).join("")}
        <div class="row" style="margin-top:14px;gap:8px">
          <input type="text" id="room_name" placeholder="New room name" style="flex:1 1 auto;min-width:0">
          <button class="btn primary" id="room_add" style="flex:0 0 auto">Add room</button>
        </div>`,
      settings: `
        <div class="grid2">
          <div><label>Display name</label><input type="text" data-f="name" value="${esc(p.name)}"></div>
          <div><label>Room</label><select data-f="room_id">${roomOpts.join("")}</select>
            <div class="meta" style="margin-top:6px">Create and assign rooms on the <b>Rooms</b> tab.</div></div>
        </div>
        <div class="grid2" style="margin-top:14px">
          <div><div class="meta" style="margin-top:0">Hostname: <b style="color:var(--txt2)">${p.hostname || p.mac}</b></div>
               <div class="meta">MAC: <b style="color:var(--txt2)">${esc(p.mac)}</b></div></div>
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
        <div class="row" style="margin-top:16px">
          <div><div class="name" style="font-size:13.5px">Auto-update</div>
          <div class="meta">Flash new firmware when the app updates it</div></div>
          <div class="switch ${p.auto_update ? "on" : ""}" data-autotoggle="${p.mac}"
               style="position:relative;width:42px;height:24px;border-radius:999px;background:var(--glass);border:1px solid var(--line-2);cursor:pointer"></div>
        </div>
        <div class="btns" style="margin-top:16px">
          <button class="btn primary" id="panel_save">Save</button>
          <button class="btn ghost" data-cmd="${esc(p.mac)}" data-command="reboot"
                  data-confirm="Reboot this panel?">Reboot</button>
          <button class="btn danger" data-delpanel="${esc(p.mac)}">Delete panel</button>
        </div>`,
      display: `
        <div class="grid2">
          <div><label>Screen dim level — <b id="dimv" style="color:var(--cyan)">${p.screen_dim}%</b></label>
            <input type="range" min="5" max="100" value="${p.screen_dim}" data-f="screen_dim"></div>
          <div><label>Dim after (minutes)</label>
            <input type="number" data-f="dim_after_min" value="${p.dim_after_min}" min="1" max="120" style="max-width:140px"></div>
        </div>
        <div class="meta" style="margin-top:12px">The screensaver — the mode, the clock, the date, the weather row, the overrides and the awake time — is customised in the Studio, together with the pages, the tiles and the physical buttons. There is one editor, not two.</div>
        <div class="btns" style="margin-top:16px"><button class="btn primary" id="display_save">Save display</button></div>`,
      hardware: `
        <div class="meta" style="line-height:1.9">
          Temperature <b style="color:var(--txt2)">${t.temperature != null ? t.temperature + "°C" : "—"}</b><br>
          Wi-Fi <b style="color:var(--txt2)">${t.rssi != null ? t.rssi + " dBm" : "—"}</b> ·
          RAM <b style="color:var(--txt2)">${t.ram_usage != null ? t.ram_usage + "%" : "—"}</b><br>
          IP <b style="color:var(--txt2)">${esc(t.ip || p.ip || "—")}</b> ·
          firmware <b style="color:var(--txt2)">${esc(p.version || "not reported")}</b>
        </div>`,
      logs: logs.length ? `<div class="logbox">${logs.map((l) => `<div>${esc(l)}</div>`).join("")}</div>`
                         : `<div class="empty">No log lines yet — the panel's own log lands here as it reports.</div>`,
    };
    return `
      ${this._top(esc(p.name), `${esc(p.mac)} · ${esc(p.hostname || "no hostname")}`,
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
  _loadPhotoNames() {
    /* P526: the Studio's photo gallery — the uploaded backgrounds. Fetched
     * once per open (the upload path refreshes it). P555: the in-flight
     * guard — the null cache refetched on every paint during the load. */
    if (Array.isArray(this._photoNames)) return this._photoNames;
    if (this._photoNamesLoading) return null;
    this._photoNamesLoading = true;
    if (this._hass && this._hass.fetchWithAuth) {
      this._hass.fetchWithAuth("/api/nspanel_core/photos")
        .then((r) => r.json())
        .then((d) => { this._photoNames = d.names || []; this._photoNamesLoading = false; this._paint(); })
        .catch(() => { this._photoNames = []; this._photoNamesLoading = false; });
    } else this._photoNames = [];
    return null;
  }
  _photoUrl(name) {
    /* P572: EVERY photo load goes through the AUTHED API route — the
     * cookie-carrying static path (/nspanel_core_photos_local) 404s on
     * some installs (the registration failed at boot), so the
     * thumbnails and the previews never rendered there. fetchWithAuth ->
     * blob -> object URL, cached per name; the repaint lands when the
     * blob resolves. Zero static-path dependency. */
    if (!name || !this._hass || !this._hass.fetchWithAuth) return "";
    this._photoUrls = this._photoUrls || {};
    if (this._photoUrls[name]) return this._photoUrls[name];
    this._photoPending = this._photoPending || {};
    if (this._photoPending[name]) return "";
    this._photoPending[name] = true;
    this._hass.fetchWithAuth(`/api/nspanel_core/photos/${encodeURIComponent(name)}`)
      .then((r) => r.ok ? r.blob() : Promise.reject(new Error("http " + r.status)))
      .then((b) => {
        this._photoUrls[name] = URL.createObjectURL(b);
        delete this._photoPending[name];
        this._paintSafe();
      })
      .catch(() => { delete this._photoPending[name]; });
    return "";
  }
  _engineNotice() {
    /* P572: THE ENGINE IS INDEPENDENT — the persistent notice: the
     * REQUIRED banner (the installed engine is older than the app's
     * minimum — the app breaks without it) or the AVAILABLE banner
     * (a newer engine is published). The update itself stays an
     * explicit action on the Updates page. */
    const es = this._data && this._data.engine_status;
    if (!es) return "";
    /* P615: THE UPDATES PAGE IS GONE — the notice's button IS the
     * update action, in place (the user: move the update engine card to
     * the Studio and delete the Updates page) */
    const goBtn = `<button class="btn primary" data-updengine style="white-space:nowrap">Update engine</button>`;
    if (es.required) return `
      <div class="card" style="border:1px solid #e5484d;background:#2a1416;margin-bottom:14px">
        <div class="row"><div>
          <div class="name">The engine update is required</div>
          <div class="meta">The installed engine ${esc(es.disk || "is missing")} is older than what this app build needs (${esc(es.min)}). The compile will fail until it is updated.</div>
        </div>${goBtn}</div>
      </div>`;
    if (es.available) return `
      <div class="card" style="border:1px solid var(--cyan);background:#101a20;margin-bottom:14px">
        <div class="row"><div>
          <div class="name">A new engine version is available</div>
          <div class="meta">Installed: ${esc(es.disk)} · Published: ${esc(es.latest)}. The app works as is — the update is your choice.</div>
        </div>${goBtn}</div>
      </div>`;
    return "";
  }
  _view_studio() {
    if (!this._design) return `<div class="card"><div class="empty">Loading the design…</div></div>`;
    this._loadPhotoNames();
    const engineNote = this._engineNotice();
    // P615: THE ENGINE CARD LIVES HERE — the Studio's top (the user's
    // order; the Updates page is deleted). The state from the engine
    // status the app reads with every get_state.
    const es = this._data && this._data.engine_status;
    const engineCard = es ? `
      <div class="card" style="margin-bottom:14px">
        <div class="row"><div>
          <div class="name">The panel engine</div>
          <div class="meta">The compiler, the HMI kit, the stock graphics.<br>installed: ${esc(es.disk || "—")}${es.latest ? " · available: " + esc(es.latest) : ""}</div>
        </div>${es.required || es.available
          ? `<button class="btn primary" data-updengine>Update engine</button>`
          : `<span class="pill on">current</span>`}</div>
      </div>` : "";
    const pages = this._design.pages || [];
    const ssSel = this._ssSel === true;
    const page = ssSel ? null : pages[this._selPage];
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
    const panelOpts = this._data.panels.filter((x) => !x.denied)
      .map((x) => `<option value="${x.mac}" ${x.mac === this._designMac ? "selected" : ""}>${esc(x.name)}</option>`).join("");
    const selTile = page && page.tiles[this._selTile];
    // the stage: the EXACT generator geometry (480x320, the 2x2 slots)
    let pageBg;
    if (page && page.photo) {
      // P574: url() REQUIRED — the bare blob URL is invalid CSS and the
      // stage rendered nothing ("the image still not showing in the
      // panel"); the colour underneath shows until the blob lands.
      const pu = this._photoUrl(page.photo);
      pageBg = pu ? `url(${pu}) center/cover no-repeat` : (page.bg || "#0f1921");
    } else {
      pageBg = page && page.bg ? page.bg : "#0f1921";
    }
    const placements = page ? this._packTiles(page.tiles) : [];
    // P542: the expanded canvas — one 480-wide window per 4 cards
    const nWin = page && placements.length
      ? placements[placements.length - 1].win + 1 : 1;
    const canvasW = nWin * 480;
    const mode = this._studioMode || "customise";
    const tileHtml = (interactive) => {
      if (!page) return "";
      let out = "";
      for (let ti = 0; ti < page.tiles.length && ti < placements.length; ti++) {
        const tl = page.tiles[ti], pl = placements[ti];
        const stt = this._tileState(tl);
        const bg = tl.bg || "#141c26";
        const fg = tl.fg || "#c8cbce";
        // P605: the default card lights up too — the compile generates the
        // same lighten on-art for the colour-less tiles
        const litBg = this._lightenHex(bg);
        const style = `left:${(pl.x / canvasW * 100).toFixed(2)}%;top:${(pl.y / 320 * 100).toFixed(2)}%;` +
                      `width:${(pl.wpx / canvasW * 100).toFixed(2)}%;height:${(pl.hpx / 320 * 100).toFixed(2)}%;` +
                      `background:${stt.lit && litBg ? litBg : bg};color:${fg};`;
        out += `<div class="nsp-tile ${stt.lit ? "lit" : ""} ${ti === this._selTile && mode === "customise" ? "sel" : ""}"
                  style="${style}" data-seltile="${ti}" data-tileentity="${tl.entity_id}" data-tilekind="${tl.kind}"
                  title="${tl.entity_id || "not bound yet — pick an entity in the search"}${interactive ? " — press to toggle" : ""}">
                  <div class="t">${esc((tl.label || "").toUpperCase().slice(0, 16))}</div>
                  <div class="v">${stt.v}</div>
                </div>`;
      }
      return out;
    };

    const stage = `
      <div class="stage-wrap">
        <div class="stage-device ${p.model === "us" ? "stage-device--us" : ""}">
          <div class="stage-ring"></div>
          <div class="stage-hl"></div>
          <div class="stage-noise"></div>
          <div class="stage-frame">
            <div class="stage-mode">
              <div class="stage-mode-opt ${mode === "customise" ? "active" : ""}" data-mode="customise">Customise</div>
              <div class="stage-mode-opt ${mode === "preview" ? "active" : ""}" data-mode="preview">Preview</div>
            </div>
            <div class="stage-glare"></div>
            ${ssSel ? `
            <div class="stage-screen" id="stage_screen">
              <div class="ss-page" id="ss_page" style="${this._ssPageBg(p)}">${this._ssElementsHtml(p)}</div>
            </div>` : page ? `
            <div class="stage-screen" id="stage_screen">
              <div class="stage-active" id="stage_active">
                <div class="stage-pagebg" style="background:${pageBg}"></div>
                ${this._sendOverlay && this._sendOverlay.mac === this._designMac ? `
                <div class="stage-updating">
                  <div class="su-label">${this._sendOverlay.stage === "compile" ? "Compiling…" : "Updating the panel"}</div>
                  <div class="su-bar"><div class="su-fill" style="width:${this._sendOverlay.progress || 0}%"></div></div>
                  <div class="su-pct">${Math.round(this._sendOverlay.progress || 0)}%</div>
                </div>` : ""}
                <div class="stage-tiles">
                  <div class="stage-canvas" style="width:${(canvasW / 480 * 100).toFixed(2)}%">
                    ${tileHtml(mode === "preview")}
                    ${Array.from({ length: nWin }, (_, k) =>
                      `<div class="stage-winsec" style="left:${(k * 100 / nWin).toFixed(3)}%;width:${(100 / nWin).toFixed(3)}%"></div>`).join("")}
                    ${mode === "preview" ? this._studioPopupHtml() : ""}
                  </div>
                </div>
                ${mode === "customise" ? `<div class="stage-editoverlay"></div>` : ""}
              </div>
            </div>` : ""}
            ${!ssSel && page && nWin > 1 ? `
            <div class="stage-winnav">
              <div class="stage-winarrow" data-winprev title="The previous cards">‹</div>
              <div class="stage-winarrow" data-winnext title="The next cards">›</div>
            </div>` : ""}
          </div>
          <div class="stage-bay"></div>
          <div class="stage-strip"></div>
          <div class="stage-btn stage-btn1 ${this._selBtn === 1 && mode === "customise" ? "selbtn" : ""}" data-stagebtn="1" title="The physical button 1: ${p.button1_mode === "detached" ? ("detached → " + (p.button1_entity || "no entity")) : "follow relay 1"}"></div>
          <div class="stage-seam"></div>
          <div class="stage-btn stage-btn2 ${this._selBtn === 2 && mode === "customise" ? "selbtn" : ""}" data-stagebtn="2" title="The physical button 2: ${p.button2_mode === "detached" ? ("detached → " + (p.button2_entity || "no entity")) : "follow relay 2"}"></div>
          <div class="stage-linebot"></div>
          <div class="stage-lip"></div>
        </div>
        ${ssSel ? `<div class="meta" style="text-align:center;margin-top:6px">Drag any element — the drop saves. Click one to style it. Send to panel compiles exactly this.</div>` :
          page && mode === "customise" ? `<div class="meta" style="text-align:center;margin-top:6px">${nWin > 1
            ? `The cards ${nWin * 4 - 3}–${Math.min(nWin * 4, page.tiles.length)} sit in window ${nWin} — drag the screen, scroll it, or swipe left on the panel.`
            : "This is the page exactly as it compiles — the background, the tiles, the colours."} Click a tile to customise it.</div>` :
          page && mode === "preview" ? `<div class="meta" style="text-align:center;margin-top:6px">The press works exactly as after Send — the tiles toggle, the buttons work their configured function.</div>` : ""}
      </div>`;

    const ssProps = () => {
      const sel = this._ssSelEl && (this._SS_KIT[this._ssSelEl] ||
        (this._design.ss_custom || []).some((i) => i.id === this._ssSelEl))
        ? this._ssSelEl : "";
      const pos = sel ? this._ssLayout(sel) : null;
      const hidden = this._design.ss_hidden || {};
      const photoOpts = [...new Set([
        ...(this._design.pages || []).map((pg) => String(pg.photo || "")).filter(Boolean),
        ...(this._photoNames || [])])];
      const head = `<div class="name" style="font-size:13px;margin-bottom:2px">Screensaver</div>
        <div class="meta" style="margin-bottom:8px">It takes over the panel when it idles. Everything here is yours: drag any element on the panel, then style the selected one below.</div>`;
      const addRow = `
            <hr class="thin">
            <div class="grid2">
              <button class="btn" data-ssaddtext>+ Custom text</button>
              <button class="btn" data-ssaddemoji>+ Emoji</button>
            </div>
            <div class="meta">Both land in the middle of the panel — drag them, resize with the corner handle, style them here. The emoji compiles as a colour picture.</div>`;
      const customItem = (this._design.ss_custom || []).find((i) => i.id === sel);
      if (sel && customItem) {
        const it = customItem;
        const isEmoji = it.kind === "emoji";
        const EMOJIS = ["😀","😃","😄","😁","🙂","😉","😍","🤩","😎","🥳",
                        "👍","👏","🙌","🔥","⭐","✨","❤️","💚","💙","💜",
                        "🏠","🚗","💧","☀️","🌙","⚡","🍀","🎉","☕","🍕"];
        let body = isEmoji ? `
            <label>Emoji — tap one</label>
            <div style="display:grid;grid-template-columns:repeat(6,1fr);gap:4px">
              ${EMOJIS.map((e) => `<button class="btn ${e === it.emoji ? "primary" : ""}" data-ssemoji="${e}" style="font-size:16px;padding:4px 0">${e}</button>`).join("")}
            </div>
            <label>Paste any other</label>
            <input type="text" data-ssemojiin value="${it.emoji || "😀"}" maxlength="8">` : `
            <label>Text (max 24 characters on the panel)</label>
            <input type="text" data-sstext value="${esc(it.text || "Text")}" maxlength="24">
            <label class="inline"><input type="checkbox" data-sscbold ${it.bold ? "checked" : ""}> bold</label>`;
        const fontRowCustom = (it) => `
            <label>Font style</label>
            <select data-sscfont="${it.id}">
              ${[["sans", "Sans"], ["display", "Display (tight)"], ["serif", "Serif"]]
                .map(([v, n]) => `<option value="${v}" ${(it.family || "sans") === v ? "selected" : ""}>${n}</option>`).join("")}
            </select>`;
        body += `
            <label>Size (px — any value 8..200, the font generates at Send)</label>
            ${isEmoji ? "" : fontRowCustom(it)}
            <input type="number" data-sssize="${it.id}" value="${it.px || 24}" min="8" max="200" step="1">
            ${isEmoji ? "" : `<label>Colour</label>
            <input type="color" data-sstcolor value="${it.color || "#c8cbce"}">
            <label class="inline"><input type="checkbox" data-sscbold ${it.bold ? "checked" : ""}> bold</label>
            <label>Text box colour</label>
            <input type="color" data-ssboxc value="${it.box || "#0d1016"}">`}
            <button class="btn danger" style="width:100%;margin-top:12px" data-ssdel="${it.id}">Remove</button>`;
        return head + body;
      }
      if (!sel) return head + `
            <div class="grid2">
              <div>
                <label>Mode</label>
                <select data-ss="screensaver_mode">
                  <option value="clock" ${p.screensaver_mode !== "blank" ? "selected" : ""}>On — clock + weather</option>
                  <option value="blank" ${p.screensaver_mode === "blank" ? "selected" : ""}>Off — the screen goes dark</option>
                </select>
                <label>Awake time (seconds, 0 = never)</label>
                <input type="number" data-ss="ss_timeout" value="${p.ss_timeout}" min="0" max="3600">
                <label>Background colour</label>
                <input type="color" data-ssbgc value="${(this._design.ss_bg && this._design.ss_bg.color) || "#0d1016"}" ${this._design.ss_bg && this._design.ss_bg.photo ? "disabled" : ""}>
                <label>Background photo — tap to pick</label>
                <div class="ss-bgp" style="display:flex;gap:8px;flex-wrap:wrap">
                  <div class="ss-bgthumb ${!(this._design.ss_bg && this._design.ss_bg.photo) ? "picked" : ""}" data-ssbgp="" title="The colour above">
                    <span style="font-size:10px">none</span>
                  </div>
                  ${photoOpts.map((n) => `<div class="ss-bgthumb ${(this._design.ss_bg && this._design.ss_bg.photo) === n ? "picked" : ""}" data-ssbgp="${esc(n)}" title="${esc(n)}">
                    <img src="${this._photoUrl(n)}" alt="" draggable="false">
                  </div>`).join("")}
                </div>
                <hr class="thin">
                ${addRow}
              </div>
              <div>
                <label>The elements</label>
                <label class="inline"><input type="checkbox" data-ssvis="clock" ${p.clock_hidden ? "" : "checked"}> the clock</label>
                <label class="inline"><input type="checkbox" data-ssvis="date" ${p.date_hidden ? "" : "checked"}> the date</label>
                <label>The weather on the screensaver</label>
                <label class="inline"><input type="checkbox" data-ssshow="wx" ${(p.show_weather && !hidden.wx) ? "checked" : ""}> the weather row</label>
                <label class="inline"><input type="checkbox" data-ssshow="outtemp" ${(p.ss_outside_temp && !hidden.outtemp) ? "checked" : ""}> outside temperature</label>
                <label class="inline"><input type="checkbox" data-ssshow="roomtemp" ${(p.ss_room_temp && !hidden.roomtemp) ? "checked" : ""}> room temperature</label>
                <label class="inline"><input type="checkbox" data-ssshow="forecast0" ${(p.ss_forecast && !hidden.forecast0) ? "checked" : ""}> 5-day forecast</label>
                <label class="inline"><input type="checkbox" data-ss="ss_wind" ${p.ss_wind ? "checked" : ""}> wind detail</label>
                <label class="inline"><input type="checkbox" data-ss="ss_rain" ${p.ss_rain ? "checked" : ""}> rain detail</label>
                <label class="inline"><input type="checkbox" data-ss="ss_sunrise_sunset" ${p.ss_sunrise_sunset ? "checked" : ""}> sunrise / sunset detail</label>
                <label>Outside temp override (max 24)</label>
                <input type="text" data-ss="outside_override" value="${p.outside_override || ""}" maxlength="24">
                <label>Room temperature source — search a temperature sensor</label>
                <input type="text" data-roomsrch placeholder="Search a temperature sensor (empty = the panel's probe)">
                <div class="entlist" style="margin-top:8px;max-height:180px">
                  ${(p.room_sensor_entity ? `
                    <div class="ent" data-roombind="" title="Clear — back to the panel's probe">
                      <span>✕ the panel's own probe (no sensor)</span><span class="d">clear</span>
                    </div>` : "")}
                  ${this._entities(this._roomSearchQ || "", "temperature").map((e) => `
                    <div class="ent" data-roombind="${e.entity_id}" title="Use this for the room temperature">
                      <span>${esc(e.name)}</span><span class="d">${esc(e.domain)}</span>
                    </div>`).join("")}
                </div>
                <label>Room temp override (max 24 — beats the sensor)</label>
                <input type="text" data-ss="room_override" value="${esc(p.room_override || "")}" maxlength="24">
              </div>
            </div>
            <div class="btns" style="margin-top:14px">
              <button class="btn" data-ssreset>Reset layout</button>
              <button class="btn primary" id="ss_save">Save screensaver</button>
            </div>`;
      const k = this._SS_KIT[sel];
      const showRow = (key, label, checked) =>
        `<label class="inline"><input type="checkbox" data-ssshow="${key}" ${checked ? "checked" : ""}> ${label}</label>`;
      let body = `<div class="meta" style="margin:8px 0">x ${pos.x} · y ${pos.y} — drag it on the panel; the drop saves.</div>`;
      const sizeRow = (key, val) =>
        `<label>Size (px — any value 8..200, the font generates at Send)</label>
         <input type="number" data-sssize="${key}" value="${val}" min="8" max="200" step="1">`;
      const fontRow = (key) => `
            <label>Font style</label>
            <select data-ssfont="${key}">
              ${[["sans", "Sans"], ["display", "Display (tight)"], ["serif", "Serif"]]
                .map(([v, n]) => `<option value="${v}" ${(this._design.ss_fonts || {})[key] === v ? "selected" : ""}>${n}</option>`).join("")}
            </select>`;
      const showHideRow = (key, checked) =>
        `<label class="inline"><input type="checkbox" data-ssvis="${key}" ${checked ? "checked" : ""}> show this element</label>`;
      if (sel === "clock" || sel === "date") {
        const pre = sel === "clock" ? "clock" : "date";
        const cur = (this._design.ss_sizes || {})[pre];
        const defPx = pre === "clock" ? 64 : 24;
        const clockRow = pre === "clock" ? `
            <label class="inline"><input type="checkbox" data-ss="clock_12h" ${p.clock_12h ? "checked" : ""}> 12-hour clock (shows AM/PM)</label>` : "";
        body += sizeRow(pre, cur || defPx) + fontRow(pre) + `
            <label>Colour</label>
            <input type="color" data-ss="${pre}_color" value="${p[pre + "_color"]}">
            <label class="inline"><input type="checkbox" data-ss="${pre}_bold" ${p[pre + "_bold"] ? "checked" : ""}> bold</label>
            ${clockRow}
            ${showHideRow(pre, !(pre === "clock" ? p.clock_hidden : p.date_hidden))}`;
      } else if (sel === "wx") {
        const hid = this._design.ss_hidden || {};
        body += fontRow("wx") + showHideRow("wx", !hid.wx);
      } else if (sel === "outtemp" || sel === "roomtemp") {
        const cur = (this._design.ss_sizes || {})[sel];
        body += showRow(sel, "show", sel === "outtemp" ? !!p.ss_outside_temp : !!p.ss_room_temp) +
            sizeRow(sel, cur || (sel === "outtemp" ? 64 : 24)) + fontRow(sel) + `
            <label>Text colour</label>
            <input type="color" data-sscolor="${sel}" value="${(this._design.ss_colors || {})[sel] || (sel === "outtemp" ? "#f0f4f8" : "#8b93a1")}">`;
      } else {
        const cur = (this._design.ss_sizes || {}).forecast;
        body += showRow("forecast0", "show (the forecast rows)", !!p.ss_forecast) +
            sizeRow("forecast", cur || 24) + fontRow("forecast") + `
            <label>Text colour (both rows)</label>
            <input type="color" data-sscolor="forecast" value="${(this._design.ss_colors || {}).forecast || "#39c8e8"}">`;
      }
      if (sel !== "wx") body += `
            <label>Text box colour</label>
            <input type="color" data-ssbox="${sel}" value="${(this._design.ss_boxes || {})[sel] || "#0d1016"}">
            <div class="meta">Over a colour background, match the box to it for seamless text; over a photo, tune it.</div>`;
      return head + body + `
            <div class="btns" style="margin-top:14px">
              <button class="btn" data-ssreset>Reset layout</button>
              <button class="btn primary" id="ss_save">Save screensaver</button>
            </div>`;
    };

    const photoOpts = (sel) => (this._photoNames || []).map((n) =>
      `<option value="${esc(n)}" ${sel === n ? "selected" : ""}>${esc(n)}</option>`).join("");
    const uploadRow = (name) => `
            <label class="inline" style="margin-top:8px;display:inline-flex;align-items:center;gap:8px">
              <input type="file" accept="image/*" data-photoup="${esc(name)}" style="max-width:230px">
            </label>
            <div class="meta">The upload crops to the panel's display (480×320).</div>`;
    // P543: ADDING A CARD IS A BUTTON — the "+ Add card" button adds an
    // unbound card to the page and selects it; the editor's ONE search
    // (the top of the card editor) binds it. The page EXPANDS sideways:
    // every 4 cards add a window the panel's swipe walks.
    const addCardBtn = `
            <button class="btn primary" style="width:100%;margin-top:14px" data-addcard>+ Add card</button>`;
    // P537: the TWO views of the column —
    // the TILE selected  -> the card customisation (the search on top)
    // the EMPTY space   -> the GENERAL customisation: the page background
    //                      (the colour + the PHOTO picker)
    const generalProps = () => `
            <div class="name" style="font-size:13px;margin-bottom:8px">Page background</div>
            <label>Colour</label>
            <input type="color" value="${page && page.bg ? page.bg : "#0f1921"}" data-pagebg="${this._selPage}">
            <label style="margin-top:10px">Photo — tap to pick</label>
            <div class="ss-bgp" style="display:flex;gap:8px;flex-wrap:wrap">
              <div class="ss-bgthumb ${page.photo ? "" : "picked"}" data-pagephoto="" data-pagephotoidx="${this._selPage}" title="The colour above">
                <span style="font-size:10px">none</span>
              </div>
              ${(this._photoNames || []).map((n) => `<div class="ss-bgthumb ${page.photo === n ? "picked" : ""}" data-pagephoto="${esc(n)}" data-pagephotoidx="${this._selPage}" title="${esc(n)}">
                <img src="${this._photoUrl(n)}" alt="" draggable="false">
              </div>`).join("")}
            </div>
            ${uploadRow((page.title || page.name || "page").toLowerCase())}
            ${addCardBtn}`;
    const tileProps = () => `
            <div class="name" style="font-size:13px;margin-bottom:2px">Tile — ${esc(selTile.label || selTile.entity_id)}</div>
            <div class="meta" style="margin-bottom:8px">${selTile.entity_id} · ${selTile.kind}</div>
            <label>Search for entities — the card's type follows it</label>
            <input type="text" data-tilesearch placeholder="Search for entities" value="${esc(this._tileSearchQ || "")}">
            <div class="entlist" style="margin-top:8px">
              ${this._entities(this._tileSearchQ || "").map((e) => `
                <div class="ent" data-tilebind="${e.entity_id}" title="Use this for the card">
                  <span>${esc(e.name)}</span><span class="d">${esc(e.domain)}</span>
                </div>`).join("")}
              ${(this._tileSearchQ || "").trim() && this._entities(this._tileSearchQ).length === 0 ? `<div class="empty">No matching entities.</div>` : ""}
            </div>
            <label>Label on the panel</label>
            <input type="text" value="${esc(selTile.label)}" data-tilelabel="${this._selTile}"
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
            <div class="grid2" style="margin-top:12px;gap:8px">
              <button class="btn primary" style="width:100%;margin:0" data-addcard>+ Add card</button>
              <button class="btn danger" style="width:100%;margin:0" data-deltile="${this._selTile}">Remove card</button>
            </div>`;

    // P523c: the properties column adapts to the selection — the screensaver
    // element, the page, the tile, or the physical button/relay picked on
    // the panel itself
    const btnProps = () => {
      const n = this._selBtn;
      const f = "button" + n;
      const slug = String(p.name || p.mac).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
      const relayId = "switch." + slug + "_relay_" + n;
      const relay = this._hass.states[relayId] || this._hass.states["light." + slug + "_relay_" + n];
      const relayTxt = relay ? `${relayId} · ${relay.state === "on" ? "on" : "off"}` : `${relayId} · not available yet`;
      return `
            <div class="name" style="font-size:13px;margin-bottom:2px">Button ${n} — the relay behind it</div>
            <div class="meta" style="margin-bottom:8px">The physical button ${n === 1 ? "on the left" : "on the right"}, under the screen.</div>
            <label>What the button does</label>
            <select data-f="${f}_mode">
              <option value="follow" ${p[f + "_mode"] === "follow" ? "selected" : ""}>Follow relay ${n} (the default)</option>
              <option value="detached" ${p[f + "_mode"] === "detached" ? "selected" : ""}>Detached — control a Home Assistant entity instead</option>
            </select>
            ${p[f + "_mode"] === "detached" ? `
              ${p[f + "_entity"] ? `<div class="meta" style="margin-bottom:6px;color:var(--txt2)">Bound: ${esc((this._hass.states[p[f + "_entity"]] || {}).attributes?.friendly_name || p[f + "_entity"])}</div>` : ""}
              <label>Button ${n} toggles — search for entities</label>
              <input type="text" data-btnsearch placeholder="Search for entities" value="${esc(this._btnSearchQ || (this._hass.states[p[f + "_entity"]] || {}).attributes?.friendly_name || p[f + "_entity"] || "")}">
              <div class="entlist" style="margin-top:8px">
                ${this._entities(this._btnSearchQ || "").map((e) => `
                  <div class="ent" data-btnbind="${e.entity_id}" title="Use this for the button">
                    <span>${esc(e.name)}</span><span class="d">${esc(e.domain)}</span>
                  </div>`).join("")}
                ${(this._btnSearchQ || "").trim() && this._entities(this._btnSearchQ).length === 0 ? `<div class="empty">No matching entities.</div>` : ""}
              </div>
              <label>Relay ${n} position</label>
              <select data-f="relay${n}_pos">
                <option value="off" ${p["relay" + n + "_pos"] !== "on" ? "selected" : ""}>OFF — the relay stays off</option>
                <option value="on" ${p["relay" + n + "_pos"] === "on" ? "selected" : ""}>ON — the relay stays on</option>
              </select>
              <div class="meta">The detached button never touches relay ${n}; the position you pick holds (at the boot too).</div>` : `
              <div class="meta" style="margin-top:2px">relay ${n}: ${relayTxt}</div>`}
            <div class="meta" style="margin-top:10px">Follow = the button works its own relay, like the hardware default. Detached = the button does NOT touch the relay; it toggles the entity you pick. The panel's own relay switches live in Home Assistant already — the app never binds a panel's relay to itself.</div>
            <div class="btns" style="margin-top:14px">
              <button class="btn primary" id="hw_save">Save button</button>
            </div>`;
    };

    const column = `
          <div style="padding:4px 2px">
          ${this._selBtn ? btnProps()
            : ssSel ? ssProps()
            : selTile ? tileProps()
            : generalProps()}
          </div>`;

    return `
      ${this._top("Studio", "", "")}
      ${engineCard}
      ${engineNote}
      <div class="card">
        <div class="row">
          <select id="studio_panel" style="width:auto;min-width:190px">${panelOpts}</select>
          <div class="view-switch" style="margin:0 auto">
            <div class="view-opt ${ssSel ? "active" : ""}" data-viewmode="ss">☾ Screensaver</div>
            <div class="view-opt ${!ssSel ? "active" : ""}" data-viewmode="dash">Dashboard</div>
          </div>
          <div class="btns">
            <button class="btn" id="design_save">Save design</button>
            <button class="btn primary" id="studio_send">Send to panel</button>
          </div>
        </div>
      </div>
      ${mode === "customise" ? `
      <div class="studio" style="margin-top:12px;align-items:start">
        ${stage}
        ${column}
      </div>` : `
      ${stage}
      <div class="meta" style="text-align:center;margin-top:4px">This is what the panel will show after Send — the pages, the screensaver, the tiles, the colours and the presses, exactly as compiled. Switch to Customise to edit.</div>`}`;
  }
  _lightenHex(hex, amount = 0.22) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ""));
    if (!m) return hex;
    const n = parseInt(m[1], 16);
    const f = (c) => Math.min(255, Math.round(c + (255 - c) * amount));
    const r = f((n >> 16) & 255), g = f((n >> 8) & 255), b = f(n & 255);
    return "#" + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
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
// the element created BEFORE the define ran (HA creates the panel element
// when the frontend boots, the module loads after): render + boot it now.
// P522c: the define is GUARDED — the module can be loaded twice in one page
// (the panel's module URL changes with every app update; HA's scoped
// registry re-runs it), and a plain define threw "already been used",
// killing the reload and leaving the tab on the OLD build.
if (!customElements.get("nspanel-core-ui"))
  customElements.define("nspanel-core-ui", NSPanelCoreApp);
