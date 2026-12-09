/* NSPanel Core — the app UI (the rewrite, v1.0.0).
 * A panel_custom web component INSIDE Home Assistant: HA hands it the live
 * hass object; every byte of data rides HA's own websocket. No auth code —
 * there is none.
 *
 * P501: the full app — the panels, the studio (the design editor with the
 * entity picker and the live preview), the rooms, the updates (the real
 * channels), the logs. The settings are VALIDATED server-side. */
class NSPanelCoreApp extends HTMLElement {
  constructor() {
    super();
    this._hass = null;
    this._unsub = null;
    this._view = "panels";
    this._data = { panels: [], discovered: [], rooms: [], events: [] };
    this._detail = null;
    this._detailMac = null;
    this._design = null;
    this._designMac = null;
    this._selPage = 0;
    this._selTile = -1;
    this._entityQuery = "";
    this._status = "";
    this._updates = null;
  }
  get hass() { return this._hass; }  /* P502: the getter was MISSING —
    every internal read of this.hass returned undefined and the first
    callWS crashed ("Cannot read properties of undefined"). */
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
      if (this._view === "updates") this._loadUpdates();
      this._paint();
    } catch (e) { this._status = "error: " + (e.message || e); this._paint(); }
  }
  _onPush(m) {
    if (m.kind === "status") {
      const p = this._data.panels.find((x) => x.mac === m.mac);
      if (p) { p.online = true; p.version = m.data.version || p.version; }
      if (this._detailMac === m.mac && this._detail) this._detail.telemetry = m.data;
      // P506: the status push NEVER repaints — the panels report every 30s
      // and a repaint mid-typing wiped the user's edits (the fields the save
      // button read were the stale detached-DOM values).
      return;
    } else if (m.kind === "discovered") {
      if (!this._data.discovered.find((x) => x.node === m.panel.node))
        this._data.discovered.push(m.panel);
    } else if (m.kind === "log") {
      if (this._detailMac && this._detail && this._detail.panel.mac === m.ident)
        this._detail.logs.push(m.line);
    } else if (m.kind === "panels_changed" || m.kind === "rooms_changed") {
      // P507: a settings/rooms change re-fetches the snapshot — the views
      // (the rooms' chips, the panels' cards) never show the stale data
      this._refresh();
      return;
    }
    this._paintSafe();
  }
  _paintSafe() {
    // P506: the repaint skipped while the user is editing (the focused
    // input/select keeps its value; the list refresh lands on the next nav).
    try {
      const f = this.querySelector(":focus");
      if (f && (f.tagName === "INPUT" || f.tagName === "SELECT" || f.tagName === "TEXTAREA")) return;
    } catch (e) {}
    this._paint();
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
    this._view = "detail"; this._detailMac = mac;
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
  _savePanelFields(mac, fields, stay) {
    this._ws({ type: "nspanel_core/set_panel", mac, fields })
      .then((r) => {
        this._status = "saved (" + Object.keys(r.applied || {}).length + " fields)";
        this._refresh();
        if (stay) { this._paint(); } else { this._openDetail(mac); }
      })
      .catch((e) => { this._status = String(e.message || e); this._paint(); });
  }

  /* ---- the studio's design operations (the client-side, then the save) ---- */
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
      renamePage(i, title) {
        self._design.pages[i].title = title.trim().slice(0, 24) || title;
        self._paint();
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
      save() { self._saveDesign(); },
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
  _bindUpdates(root) {
    const btn = root.querySelector("[data-updengine]");
    if (btn) btn.addEventListener("click", () => this._updateEngine());
  }

  _renderShell() {
    this.innerHTML = `
      <style>
        :host { display: block; min-height: 100%; color: #e8ecf1;
                font-family: system-ui, -apple-system, 'Segoe UI', sans-serif; font-size: 14px; }
        #content, .status { max-width: 1080px; margin: 0 auto; }
        .app-head { max-width: 1080px; margin: 0 auto 4px; padding: 18px 0 0;
                    display: flex; align-items: flex-end; justify-content: space-between;
                    gap: 16px; flex-wrap: wrap; border-bottom: 1px solid rgba(255,255,255,.07); }
        .app-brand { display: flex; align-items: center; gap: 13px; padding-bottom: 14px; }
        .app-logo { width: 44px; height: 44px; flex: 0 0 auto;
                    filter: drop-shadow(0 0 14px rgba(103,225,247,.25)); }
        .app-title { font-size: 19px; font-weight: 750; letter-spacing: .3px; }
        .app-sub { color: #8b98a5; font-size: 11.5px; margin-top: 1px; }
        .app-nav { display: flex; gap: 2px; padding-bottom: 0; }
        .app-nav-item { padding: 10px 16px 13px; font-size: 13.5px; color: #9aa7b5; cursor: pointer;
                        border-bottom: 2px solid transparent; font-weight: 600; margin-bottom: -1px; }
        .app-nav-item.active { color: #67e1f7; border-bottom-color: #67e1f7; }
        .app-nav-item:hover { color: #dfe7ee; }
        .card { background: linear-gradient(160deg, rgba(255,255,255,.055), rgba(255,255,255,.02) 55%, rgba(0,0,0,.14));
                border: 1px solid rgba(255,255,255,.06); border-radius: 16px; padding: 16px 18px; margin-bottom: 12px; }
        .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
        .row > div:first-child { min-width: 0; }
        .row .name { overflow-wrap: anywhere; }
        .row .btns { flex: 0 0 auto; }
        .chip { border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 600;
                background: rgba(103,225,247,.08); color: #9fdcec; display: inline-block;
                margin: 2px 4px 2px 0; }
        .disc-card { border: 1px dashed rgba(103,225,247,.25); background: rgba(103,225,247,.03); }
        .name { font-size: 15px; font-weight: 600; }
        .meta { color: #8b98a5; font-size: 12px; margin-top: 3px; line-height: 1.55; }
        .meta .sep { color: #6b7784; margin: 0 5px; }
        .pill { border-radius: 999px; padding: 3px 10px; font-size: 11px; font-weight: 650;
                background: rgba(255,255,255,.07); color: #9aa7b5; display: inline-block; }
        .pill.on { background: rgba(62,207,142,.16); color: #3ecf8e; }
        .pill.off { background: rgba(239,83,80,.16); color: #ef5350; }
        .pill.new { background: rgba(103,225,247,.13); color: #67e1f7; }
        .pill.amber { background: rgba(255,180,105,.15); color: #ffb469; }
        .btns { display: flex; gap: 8px; flex-wrap: wrap; }
        .btn { border: 1px solid rgba(255,255,255,.13); background: rgba(255,255,255,.055);
               color: #e8ecf1; border-radius: 12px; padding: 7px 14px; font-size: 12.5px;
               cursor: pointer; font-family: inherit; transition: all .12s; white-space: nowrap; }
        .btn:hover { background: rgba(255,255,255,.1); }
        .btn.primary { border-color: rgba(103,225,247,.45); color: #67e1f7; }
        .btn.primary:hover { background: rgba(103,225,247,.09); box-shadow: 0 0 20px rgba(103,225,247,.1); }
        .btn.danger { border-color: rgba(239,83,80,.4); color: #ef5350; }
        .btn.ghost { border-color: transparent; color: #8b98a5; }
        .btn.ghost:hover { color: #e8ecf1; }
        input[type=text], select { background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.13);
               color: #e8ecf1; border-radius: 12px; padding: 9px 13px; font-size: 13.5px;
               font-family: inherit; outline: none; width: 100%; }
        input:focus, select:focus { border-color: rgba(103,225,247,.55); }
        label { display: block; color: #8b98a5; font-size: 11.5px; margin: 12px 0 5px;
                text-transform: uppercase; letter-spacing: .8px; }
        h2.sec { font-size: 11.5px; text-transform: uppercase; letter-spacing: 1.4px;
                 color: #8b98a5; margin: 22px 0 10px; font-weight: 650; }
        hr.thin { border: none; border-top: 1px solid rgba(255,255,255,.05); margin: 13px 0; }
        .empty { color: #6b7784; font-size: 13px; padding: 8px 0; }
        .status { min-height: 18px; color: #67e1f7; font-size: 12px; margin: 8px 0; }
        .stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 20px; }
        .stat { border-radius: 16px; padding: 14px 16px;
                background: linear-gradient(160deg, rgba(255,255,255,.055), rgba(255,255,255,.02) 55%, rgba(0,0,0,.14));
                border: 1px solid rgba(255,255,255,.06); }
        .stat .v { font-size: 23px; font-weight: 700; }
        .stat .k { color: #8b98a5; font-size: 10.5px; text-transform: uppercase; letter-spacing: 1.1px; margin-top: 3px; }
        .c-cyan { color: #67e1f7; } .c-green { color: #3ecf8e; }
        .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
        .ssbar { max-width: 1080px; margin: 0 auto 12px; display: flex; align-items: center;
                 justify-content: space-between; gap: 14px; flex-wrap: wrap;
                 border: 1px solid rgba(103,225,247,.18); background: rgba(103,225,247,.045);
                 border-radius: 16px; padding: 12px 18px; }
        .ss-controls { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
        .ss-controls label { display: flex; align-items: center; gap: 5px; margin: 0;
                             color: #9aa7b5; font-size: 11.5px; text-transform: none;
                             letter-spacing: 0; }
        .ss-controls input[type=checkbox] { accent-color: #67e1f7; }
        .studio { max-width: 1080px; margin: 0 auto; display: grid; grid-template-columns: 240px 1fr 290px; gap: 12px; }
        .pages-list .pg { display: flex; align-items: center; gap: 9px; padding: 9px 12px; border-radius: 12px;
                          cursor: pointer; border: 1px solid transparent; font-size: 13px; }
        .pages-list .pg:hover { background: rgba(255,255,255,.05); }
        .pages-list .pg.active { border-color: rgba(103,225,247,.35); background: rgba(103,225,247,.07); color: #67e1f7; }
        .pg .n { width: 22px; height: 22px; border-radius: 8px; background: rgba(255,255,255,.08);
                 display: grid; place-items: center; font-size: 11px; font-weight: 700; }
        .nsp-screen { aspect-ratio: 1.5/1; width: 100%; border-radius: 18px; border: 1px solid rgba(255,255,255,.1);
                      background: linear-gradient(180deg, #05070a, #0a0e14); padding: 14px;
                      display: flex; flex-direction: column; gap: 10px;
                      box-shadow: inset 0 0 40px rgba(0,0,0,.5), 0 0 30px rgba(0,0,0,.4); }
        .nsp-time { text-align: center; font-size: 30px; font-weight: 200; color: #dfe7ee; letter-spacing: 2px; }
        .nsp-date { text-align: center; color: #7d8a97; font-size: 11px; margin-top: -6px; }
        .nsp-tiles { display: grid; grid-template-columns: repeat(4, 1fr); gap: 9px; flex: 1; }
        .nsp-tile { border-radius: 12px; background: linear-gradient(160deg, rgba(255,255,255,.05), rgba(0,0,0,.25));
                    border: 1px solid rgba(255,255,255,.06); padding: 9px;
                    display: flex; flex-direction: column; justify-content: space-between; }
        .nsp-tile .t { color: #9aa7b5; font-size: 10px; }
        .nsp-tile .v { color: #e8ecf1; font-size: 14px; font-weight: 600; }
        .nsp-tile.lit .v { color: #ffb469; }
        .logbox { font-family: ui-monospace, 'SF Mono', Menlo, monospace; font-size: 11.5px;
                  background: #0a0d12; border: 1px solid rgba(255,255,255,.06); border-radius: 12px;
                  padding: 12px 14px; color: #c7d0d9; line-height: 1.75; max-height: 300px; overflow-y: auto; }
        .upd { display: flex; align-items: center; gap: 14px; }
        .ring { width: 52px; height: 52px; border-radius: 999px; flex: 0 0 auto; display: grid; place-items: center;
                font-size: 10.5px; font-weight: 700; border: 2px solid rgba(255,255,255,.13); color: #8b98a5; }
        .ring.ok { border-color: rgba(62,207,142,.5); color: #3ecf8e; }
        .ring.behind { border-color: rgba(255,180,105,.55); color: #ffb469; }
        .entlist { max-height: 240px; overflow-y: auto; }
        .ent { display: flex; justify-content: space-between; gap: 8px; padding: 7px 10px;
               border-radius: 10px; cursor: pointer; font-size: 12.5px; }
        .ent:hover { background: rgba(255,255,255,.06); }
        .ent .d { color: #8b98a5; font-size: 11px; }
        .view { display: none; } .view.active { display: block; }
      </style>
      <div class="app-head">
        <div class="app-brand">
          <svg class="app-logo" viewBox="0 0 48 48" aria-hidden="true">
            <defs>
              <linearGradient id="lg1" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0" stop-color="#67e1f7"/><stop offset="1" stop-color="#3ecf8e"/>
              </linearGradient>
            </defs>
            <rect x="4" y="4" width="40" height="40" rx="10" fill="none" stroke="url(#lg1)" stroke-width="2.5"/>
            <rect x="10" y="9" width="28" height="24" rx="5" fill="rgba(103,225,247,.12)" stroke="rgba(103,225,247,.4)" stroke-width="1"/>
            <circle cx="17" cy="39" r="2.1" fill="#67e1f7"/>
            <circle cx="24" cy="39" r="2.1" fill="rgba(255,255,255,.35)"/>
            <circle cx="31" cy="39" r="2.1" fill="rgba(255,255,255,.35)"/>
          </svg>
          <div>
            <div class="app-title">NSPanel Core</div>
            <div class="app-sub">the wall panels, the studio, the hardware</div>
          </div>
        </div>
        <div class="app-nav">
          <div class="app-nav-item" data-v="panels">Panels</div>
          <div class="app-nav-item" data-v="studio">Studio</div>
          <div class="app-nav-item" data-v="rooms">Rooms</div>
          <div class="app-nav-item" data-v="updates">Updates</div>
          <div class="app-nav-item" data-v="logs">Logs</div>
        </div>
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
      x.classList.toggle("active", x.dataset.v === this._view);
    });
    const st = this.querySelector(".status");
    if (st) st.textContent = this._status || "";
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
    root.querySelectorAll("[data-ssmode]").forEach((b) => {
      b.addEventListener("click", () => {
        this._savePanelFields(this._detailMac, { screensaver_mode: b.dataset.ssmode });
      });
    });
    root.querySelectorAll("[data-delroom]").forEach((b) => {
      b.addEventListener("click", () => {
        if (confirm("Delete this room?")) this._delRoom(parseInt(b.dataset.delroom, 10));
      });
    });
    const roomAdd = root.querySelector("#room_add");
    if (roomAdd) roomAdd.addEventListener("click", () => this._addRoom());
    const roomName = root.querySelector("#room_name");
    if (roomName) roomName.addEventListener("keydown", (e) => { if (e.key === "Enter") this._addRoom(); });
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
    const saveD = root.querySelector("#design_save");
    if (saveD) saveD.addEventListener("click", () => this._saveDesign());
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
        this._paint();
      });
    });
    root.querySelectorAll("[data-selpage]").forEach((el) => {
      el.addEventListener("click", () => { this._selPage = parseInt(el.dataset.selpage, 10); this._paint(); });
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
    const ssSave = root.querySelector("#ss_save");
    if (ssSave) ssSave.addEventListener("click", () => {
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
    root.querySelectorAll("[data-deltile2]").forEach((b) => {
      b.addEventListener("click", () => {
        this._design.pages[this._selPage].tiles.splice(parseInt(b.dataset.deltile2, 10), 1);
        this._paint();
      });
    });
  }

  _view_panels() {
    const accepted = this._data.panels.filter((p) => !p.denied);
    return `
      <div class="stats">
        <div class="stat"><div class="v c-green">${accepted.filter((p) => p.online).length} / ${accepted.length}</div><div class="k">panels online</div></div>
        <div class="stat"><div class="v">${this._data.rooms.length}</div><div class="k">rooms</div></div>
        <div class="stat"><div class="v c-cyan">${this._data.discovered.length}</div><div class="k">new on the network</div></div>
      </div>
      ${this._data.discovered.length === 0 ? `
        <div class="card meta" style="text-align:center">New panels appear here automatically the moment they join the network.</div>`
      : `
      <h2 class="sec">New on the network (${this._data.discovered.length})</h2>
      <div class="card disc-card">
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
      ${accepted.length === 0 ? `<div class="card"><div class="empty">No panels yet — accept one from the discovery above.</div></div>`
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
    return `
      <div class="card" id="detail_card">
        <div class="row" style="margin-bottom:6px">
          <div class="name">${p.name} <span class="pill ${p.online ? "on" : "off"}">${p.online ? "online" : "offline"}</span></div>
          <button class="btn ghost" data-studio="${p.mac}">Studio</button>
        </div>
        <div class="grid2">
          <div><label>Display name</label><input type="text" data-f="name" value="${p.name}"></div>
          <div><label>Room</label><select data-f="room_id">${roomOpts.join("")}</select></div>
        </div>
        <div class="grid2">
          <div><label>Screensaver</label>
            <select data-f="screensaver_mode">
              ${["clock", "photo", "blank"].map((m) => `<option value="${m}" ${p.screensaver_mode === m ? "selected" : ""}>${m}</option>`).join("")}
            </select></div>
          <div><label>Temperature unit</label>
            <select data-f="temp_unit">
              <option value="c" ${p.temp_unit === "c" ? "selected" : ""}>Celsius</option>
              <option value="f" ${p.temp_unit === "f" ? "selected" : ""}>Fahrenheit</option>
            </select></div>
        </div>
        <div class="grid2">
          <div><label>Screen dim — ${p.screen_dim}%</label>
            <input type="text" data-f="screen_dim" value="${p.screen_dim}"></div>
          <div><label>Dim after (minutes)</label>
            <input type="text" data-f="dim_after_min" value="${p.dim_after_min}"></div>
        </div>
        <div class="row" style="margin-top:16px">
          <div><div class="name" style="font-size:13.5px">Auto-update</div>
          <div class="meta">Flash new firmware when you update the app</div></div>
          <div class="switch ${p.auto_update ? "on" : ""}" data-autotoggle="${p.mac}"
               style="position:relative;width:42px;height:24px;border-radius:999px;background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.13);cursor:pointer"></div>
        </div>
        <h2 class="sec">Physical hardware</h2>
        <div class="grid2">
          <div><label>Relay 1 follows</label>
            <select data-f="r1_entity">${this._entityOptions(p.r1_entity, ["switch", "light", "fan"])}</select>
            <div class="meta">The Home Assistant entity this physical relay drives. The panel's relay state also syncs back here.</div></div>
          <div><label>Relay 2 follows</label>
            <select data-f="r2_entity">${this._entityOptions(p.r2_entity, ["switch", "light", "fan"])}</select></div>
        </div>
        <div class="grid2" style="margin-top:4px">
          <div><label>Physical button 1</label>
            <select data-f="button1_mode">
              <option value="follow" ${p.button1_mode === "follow" ? "selected" : ""}>Follow relay 1</option>
              <option value="detached" ${p.button1_mode === "detached" ? "selected" : ""}>Detached — control an entity</option>
            </select>
            ${p.button1_mode === "detached" ? `<div style="margin-top:6px"><label>Button 1 toggles</label>
              <select data-f="button1_entity">${this._entityOptions(p.button1_entity, ["switch", "light", "fan", "scene", "script", "cover"])}</select></div>` : ""}</div>
          <div><label>Physical button 2</label>
            <select data-f="button2_mode">
              <option value="follow" ${p.button2_mode === "follow" ? "selected" : ""}>Follow relay 2</option>
              <option value="detached" ${p.button2_mode === "detached" ? "selected" : ""}>Detached — control an entity</option>
            </select>
            ${p.button2_mode === "detached" ? `<div style="margin-top:6px"><label>Button 2 toggles</label>
              <select data-f="button2_entity">${this._entityOptions(p.button2_entity, ["switch", "light", "fan", "scene", "script", "cover"])}</select></div>` : ""}</div>
        </div>
        <div class="btns" style="margin-top:16px">
          <button class="btn primary" id="panel_save">Save settings</button>
          <button class="btn" data-cmd="${p.mac}" data-command="firmware_update"
                  data-confirm="Flash the current firmware to this panel?">Update firmware</button>
          <button class="btn ghost" data-cmd="${p.mac}" data-command="reboot"
                  data-confirm="Reboot this panel?">Reboot</button>
          <button class="btn danger" data-delpanel="${p.mac}">Delete</button>
        </div>
      </div>
      <div class="card">
        <div class="name" style="font-size:13.5px;margin-bottom:6px">Hardware</div>
        <div class="meta">${t.temperature != null ? `Temperature ${t.temperature}°C · ` : ""}${t.rssi != null ? `Wi-Fi ${t.rssi} dBm · ` : ""}${t.ram_usage != null ? `RAM ${t.ram_usage}% · ` : ""}IP ${t.ip || p.ip || "—"}</div>
      </div>
      <div class="card">
        <div class="name" style="font-size:13.5px;margin-bottom:8px">Logs</div>
        ${logs.length ? `<div class="logbox">${logs.map((l) => `<div>${l}</div>`).join("")}</div>`
                      : `<div class="empty">No log lines yet.</div>`}
      </div>`;
  }
  _view_studio() {
    if (!this._design) return `<div class="card"><div class="empty">Loading the design…</div></div>`;
    const pages = this._design.pages || [];
    const page = pages[this._selPage];
    const entities = this._entities();
    const p = this._data.panels.find((x) => x.mac === this._designMac) ||
              { screensaver_mode: "clock", show_weather: true, ss_outside_temp: true,
                ss_room_temp: true, ss_forecast: false, ss_wind: false,
                ss_rain: false, ss_sunrise_sunset: false, ss_timeout: 15 };
    return `
      <div class="card">
        <div class="row">
          <div><div class="name">The dashboard design — ${this._designMac}</div>
          <div class="meta">The pages become the panel's screens. The tiles bind to your Home Assistant entities.</div></div>
          <div class="btns">
            <button class="btn" id="design_save">Save design</button>
            <button class="btn primary" id="studio_send">Send to panel</button>
          </div>
        </div>
      </div>
      <div class="ssbar">
        <div class="ss-left">
          <div class="name" style="font-size:13.5px">Screensaver for this panel</div>
          <div class="meta">The mode, the weather elements, and how long the screen stays awake.</div>
        </div>
        <div class="ss-controls">
          <select data-ss="screensaver_mode" style="width:auto;min-width:110px">
            ${["clock", "photo", "blank"].map((m) => `<option value="${m}" ${p.screensaver_mode === m ? "selected" : ""}>${m}</option>`).join("")}
          </select>
          <label style="margin:0">weather
            <input type="checkbox" data-ss="show_weather" ${p.show_weather ? "checked" : ""}></label>
          <label style="margin:0">outside
            <input type="checkbox" data-ss="ss_outside_temp" ${p.ss_outside_temp ? "checked" : ""}></label>
          <label style="margin:0">room
            <input type="checkbox" data-ss="ss_room_temp" ${p.ss_room_temp ? "checked" : ""}></label>
          <label style="margin:0">forecast
            <input type="checkbox" data-ss="ss_forecast" ${p.ss_forecast ? "checked" : ""}></label>
          <label style="margin:0">wind
            <input type="checkbox" data-ss="ss_wind" ${p.ss_wind ? "checked" : ""}></label>
          <label style="margin:0">rain
            <input type="checkbox" data-ss="ss_rain" ${p.ss_rain ? "checked" : ""}></label>
          <label style="margin:0">sun
            <input type="checkbox" data-ss="ss_sunrise_sunset" ${p.ss_sunrise_sunset ? "checked" : ""}></label>
          <input type="text" data-ss="ss_timeout" value="${p.ss_timeout}" style="width:64px" title="seconds awake; 0 = never sleep">
          <button class="btn primary" id="ss_save">Save screensaver</button>
        </div>
      </div>
      <div class="studio">
        <div class="card" style="padding:12px">
          <div class="name" style="font-size:13px;margin-bottom:8px">Pages</div>
          ${pages.map((pg, i) => `
            <div class="pg ${i === this._selPage ? "active" : ""}" data-selpage="${i}">
              <span class="n">${i + 1}</span> ${pg.title || pg.name}
              <button class="btn ghost" style="margin-left:auto;padding:2px 6px" data-delpage="${i}">✕</button>
            </div>`).join("")}
          <div class="row" style="margin-top:10px">
            <input type="text" id="page_title" placeholder="New page name">
            <button class="btn primary" id="page_add" style="flex:0 0 auto">Add</button>
          </div>
        </div>
        <div class="card">
          ${page ? `
            <div class="row" style="margin-bottom:10px">
              <div class="name" style="font-size:13.5px">The tiles on "${page.title}"</div>
            </div>
            ${page.tiles.length === 0 ? `<div class="empty">No tiles yet — add from the entity picker.</div>`
              : page.tiles.map((tl, i) => `
                <div class="row">
                  <div><input type="text" value="${tl.label}" data-tilelabel="${i}"
                       style="max-width:200px" onchange="this.dispatchEvent(new CustomEvent('tilelabel', {bubbles: true, detail: {i: ${i}, value: this.value}}))">
                  <div class="meta">${tl.entity_id} · ${tl.kind}</div></div>
                  <button class="btn ghost" data-deltile="${i}">✕</button>
                </div>`).join("")}
            <div class="nsp-screen" style="margin-top:14px">
              <div class="nsp-time">${new Date().toTimeString().slice(0, 5)}</div>
              <div class="nsp-date">${page.title}</div>
              <div class="nsp-tiles">
                ${page.tiles.slice(0, 8).map((tl, i) => `
                  <div class="nsp-tile ${tl.kind === "light" ? "lit" : ""}">
                    <div class="t">${(tl.label || "").toUpperCase().slice(0, 12)}</div>
                    <div class="v">${tl.kind === "climate" ? "21.5°C" : tl.kind === "sensor" ? "—" : "OFF"}</div>
                  </div>`).join("")}
              </div>
            </div>`
            : `<div class="empty">Add a page first.</div>`}
        </div>
        <div class="card" style="padding:12px">
          <div class="name" style="font-size:13px;margin-bottom:8px">Entity picker</div>
          <input type="text" id="entity_search" placeholder="Search your entities…" value="${this._entityQuery}">
          <div class="entlist" style="margin-top:8px">
            ${entities.map((e) => `
              <div class="ent" data-addentity="${e.entity_id}" data-name="${e.name}" data-domain="${e.domain}">
                <span>${e.name}</span><span class="d">${e.domain}</span>
              </div>`).join("")}
            ${entities.length === 0 ? `<div class="empty">No matching entities.</div>` : ""}
          </div>
        </div>
      </div>`;
  }
  _view_rooms() {
    // P507: the rooms are the organisation center — each room card shows
    // the panels that live there, with the delete for the empty rooms
    const byRoom = {};
    for (const p of this._data.panels) {
      if (p.denied) continue;
      byRoom[p.room_id] = byRoom[p.room_id] || [];
      byRoom[p.room_id].push(p);
    }
    return `
      <div class="card">
        <div class="row" style="margin-bottom:2px">
          <div><div class="name">Rooms</div>
          <div class="meta">The rooms organise the panels and the studio pages.</div></div>
        </div>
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
                    ${panels.length === 0 ? `<button class="btn danger" data-delroom="${r.id}">Delete</button>` : ""}
                  </div>
                </div><hr class="thin">`;
            }).join("")}
        <div class="row" style="margin-top:14px">
          <input type="text" id="room_name" placeholder="New room name — type and press Enter or Add room">
          <button class="btn primary" id="room_add" style="flex:0 0 auto">Add room</button>
        </div>
      </div>`;
  }
  _delRoom(id) {
    this._ws({ type: "nspanel_core/delete_room", room_id: id })
      .then(() => { this._status = "the room deleted"; this._refresh(); })
      .catch((e) => { this._status = "the delete failed: " + (e.message || e); this._paint(); });
  }
  _updateEngine() {
    this._ws({ type: "nspanel_core/update_engine" })
      .then((r) => { this._status = "the engine updated to " + (r.version || "?"); this._loadUpdates(); })
      .catch((e) => { this._status = "the engine update failed: " + (e.message || e); this._loadUpdates(); });
  }
  _view_updates() {
    const u = this._updates;
    const ch = (title, meta, disk, latest, available) => `
      <div class="card">
        <div class="row">
          <div class="upd">
            <div class="ring ${available ? "behind" : "ok"}">${available ? "↑" : (disk || "?").slice(-3)}</div>
            <div><div class="name">${title}</div>
            <div class="meta">${meta}<br>installed: ${disk || "—"} ${latest ? "· available: " + latest : ""}</div></div>
          </div>
          ${available
            ? (title.includes("engine")
                ? `<button class="btn primary" data-updengine>Update engine</button>`
                : `<span class="pill amber">update via the Marketplace</span>`)
            : `<span class="pill on">current</span>`}
        </div>
      </div>`;
    return `
      ${u ? `
        ${ch("NSPanel Core (this integration)", "Updated through the Marketplace — the update entity. The button does not exist by design.", u.app.disk, u.app.latest, u.app.update_available)}
        ${ch("The panel engine", "The compiler, the HMI kit, the stock graphics — updated by this integration in one atomic swap. No restart.", u.engine.disk, u.engine.latest, u.engine.update_available)}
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
            </div>`).join("")}`
      : `<div class="card"><div class="empty">Checking the update channels…</div></div>`}`;
  }
  _view_logs() {
    // P507: the app's own event ring + the per-panel pointers
    const evs = (this._data.events || []).slice().reverse();
    const fmt = (e) => {
      const when = new Date().toTimeString().slice(0, 8);
      if (e.kind === "status") return `${when} · status · ${e.mac} online`;
      if (e.kind === "log") return `${when} · log · ${e.ident}: ${e.line}`;
      if (e.kind === "discovered") return `${when} · discovery · ${e.panel.node} appeared`;
      return `${when} · ${e.kind || "event"}`;
    };
    return `
      <div class="card">
        <div class="name" style="font-size:13.5px;margin-bottom:8px">What the app did, most recent first</div>
        ${evs.length ? `<div class="logbox">${evs.map((e) => `<div>${fmt(e)}</div>`).join("")}</div>`
                     : `<div class="empty">Nothing yet — the events appear as the panels connect and the settings change.</div>`}
      </div>
      <div class="card">
        <div class="meta">The per-panel logs live on each panel's page (Panels → Open → Logs).</div>
      </div>`;
  }
}
customElements.define("nspanel-core-ui", NSPanelCoreApp);
// P505: the element created BEFORE the define ran (HA creates the panel
// element when the frontend boots, the module loads after): the upgrade
// does not re-fire the connectedCallback — render + boot it now. The hass:
// HA assigns it via the property (the setter fires on the upgrade too).
document.querySelectorAll("nspanel-core-ui").forEach((el) => {
  el._renderShell();
  el._rendered = true;
  if (el._hass && !el._unsub) el._boot();
  el._paint();
});
