"""
NSPanel Core — the glasshouse UI (the rewrite). A Home Assistant panel_custom web
component: HA hands it the live hass object; every byte of data rides
HA's own websocket. No auth code exists in this file — there is none.

The style is the user's Home Climate language: the layered glass
surfaces, the cyan/green/amber accents, the system-ui stack.
"""
import { LitElement, html, css } from "https://esm.run/lit";

class NSPanelCockpit extends LitElement {
  static properties = {
    hass: { state: true },
    narrow: { state: true },
    panel: { state: true },
    data: { state: true },
    error: { state: true },
  };

  static styles = css`
    :host {
      display: block;
      height: 100%;
      background:
        radial-gradient(1200px 600px at 70% -10%, rgba(103,225,247,.07), transparent 60%),
        linear-gradient(180deg, var(--primary-background-color, #0d1016), #0a0d12);
      color: #e8ecf1;
      font-family: system-ui, -apple-system, 'Segoe UI', sans-serif;
      overflow-y: auto;
    }
    .wrap { max-width: 1100px; margin: 0 auto; padding: 20px 16px 60px; }
    h1 { font-size: 22px; font-weight: 600; margin: 4px 0 2px; letter-spacing: .2px; }
    .sub { color: #9aa7b5; font-size: 13px; margin-bottom: 18px; }
    .card {
      background: linear-gradient(160deg, rgba(255,255,255,.05), rgba(255,255,255,.02) 55%, rgba(0,0,0,.12));
      border: 1px solid rgba(255,255,255,.06);
      border-radius: 14px;
      padding: 14px 16px;
      margin-bottom: 14px;
    }
    .row { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .pill {
      border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;
      background: rgba(255,255,255,.06); color: #9aa7b5;
    }
    .pill.on { background: rgba(62,207,142,.15); color: #3ecf8e; }
    .pill.off { background: rgba(239,83,80,.15); color: #ef5350; }
    .pill.new { background: rgba(103,225,247,.12); color: #67e1f7; }
    .name { font-size: 16px; font-weight: 600; }
    .meta { color: #8b98a5; font-size: 12px; margin-top: 2px; }
    .act {
      border: 1px solid rgba(255,255,255,.12); background: rgba(255,255,255,.05);
      color: #e8ecf1; border-radius: 12px; padding: 6px 12px; font-size: 12px;
      cursor: pointer; font-family: inherit;
    }
    .act:hover { background: rgba(255,255,255,.1); }
    .act.primary { border-color: rgba(103,225,247,.4); color: #67e1f7; }
    .act.danger { border-color: rgba(239,83,80,.4); color: #ef5350; }
    input[type=text] {
      background: rgba(255,255,255,.06); border: 1px solid rgba(255,255,255,.12);
      color: #e8ecf1; border-radius: 12px; padding: 8px 12px; font-size: 14px;
      font-family: inherit; outline: none; min-width: 0; flex: 1;
    }
    input[type=text]:focus { border-color: rgba(103,225,247,.5); }
    h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 1.2px;
         color: #9aa7b5; margin: 22px 0 10px; font-weight: 600; }
    .err {
      background: rgba(239,83,80,.12); color: #ef5350; border-radius: 12px;
      padding: 10px 14px; margin-bottom: 14px; font-size: 13px;
    }
    .empty { color: #6b7784; font-size: 13px; padding: 10px 0; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
    @media (max-width: 700px) { .two { grid-template-columns: 1fr; } }
  `;

  constructor() {
    super();
    this.data = { panels: [], discovered: [], rooms: [] };
    this._unsub = null;
  }

  connectedCallback() {
    super.connectedCallback();
    if (this.hass) this._connect();
  }

  updated(changed) {
    if (changed.has("hass") && this.hass && !this._unsub) this._connect();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._unsub) { this._unsub(); this._unsub = null; }
  }

  async _connect() {
    try {
      const state = await this.hass.callWS({ type: "nspanel_cockpit/get_state" });
      this.data = state;
      this._unsub = await this.hass.connection.subscribeMessage(
        (m) => this._onPush(m), { type: "nspanel_cockpit/subscribe" });
    } catch (e) {
      this.error = String(e?.message || e);
    }
  }

  _onPush(m) {
    if (m.kind === "status") {
      const p = this.data.panels.find((x) => x.mac === m.mac);
      if (p) {
        p.online = true;
        p.version = m.data.version || p.version;
        this.data = { ...this.data };
      }
    } else if (m.kind === "discovered") {
      this.data.discovered = [...this.data.discovered, m.panel];
    } else if (m.kind === "panels_changed" || m.kind === "rooms_changed") {
      this._connect();
    }
  }

  _cmd(msg) { return this.hass.callWS(msg).then(() => this._connect()); }

  _accept(mac) {
    const name = prompt("Panel name", mac);
    if (name === null) return;
    this._cmd({ type: "nspanel_cockpit/accept_panel", mac, name: name || mac });
  }
  _deny(mac) { this._cmd({ type: "nspanel_cockpit/deny_panel", mac }); }
  _updateFw(mac) {
    if (!confirm("Flash the current firmware to this panel?")) return;
    this._cmd({ type: "nspanel_cockpit/send_command", mac, command: "firmware_update" });
  }
  _updateGui(mac) {
    if (!confirm("Push the graphics (TFT) to this panel?")) return;
    this._cmd({ type: "nspanel_cockpit/send_command", mac, command: "gui_update" });
  }
  _reboot(mac) {
    if (!confirm("Reboot this panel?")) return;
    this._cmd({ type: "nspanel_cockpit/send_command", mac, command: "reboot" });
  }
  _addRoom() {
    const input = this.renderRoot.querySelector("#room_name");
    const name = (input?.value || "").trim();
    if (!name) return;
    this._cmd({ type: "nspanel_cockpit/add_room", name }).then(() => { input.value = ""; });
  }
  _toggleAuto(p) {
    this._cmd({ type: "nspanel_cockpit/set_panel", mac: p.mac,
                fields: { auto_update: !p.auto_update } });
  }

  render() {
    return html`
      <div class="wrap">
        <h1>NSPanel Core</h1>
        <div class="sub">The panels, the discovery, the updates — inside Home Assistant.</div>
        ${this.error ? html`<div class="err">${this.error}</div>` : ""}

        <h2>Discovered panels</h2>
        <div class="card">
          ${this.data.discovered.length === 0
            ? html`<div class="empty">Nothing new on the network. New panels appear here automatically.</div>`
            : this.data.discovered.map((d) => html`
              <div class="row">
                <div>
                  <div class="name">${d.node}</div>
                  <div class="meta">${d.project} ${d.version ? "· v" + d.version : ""}</div>
                </div>
                <div class="row" style="gap:6px">
                  <button class="act primary" @click=${() => this._accept(d.node)}>Accept</button>
                  <button class="act danger" @click=${() => this._deny(d.node)}>Ignore</button>
                </div>
              </div>
              <hr style="border:none;border-top:1px solid rgba(255,255,255,.05);margin:10px 0" />
            `)}
        </div>

        <h2>Your panels</h2>
        ${this.data.panels.filter((p) => !p.denied).length === 0
          ? html`<div class="card"><div class="empty">No panels yet — accept one from the discovery above.</div></div>`
          : this.data.panels.filter((p) => !p.denied).map((p) => html`
            <div class="card">
              <div class="row">
                <div>
                  <div class="name">${p.name}
                    <span class="pill ${p.online ? "on" : "off"}">${p.online ? "online" : "offline"}</span>
                    ${p.auto_update ? html`<span class="pill">auto</span>` : ""}
                  </div>
                  <div class="meta">${p.mac} · ${p.family} · ${p.version ? "v" + p.version : "no version"} · ${p.ip || "no ip"}</div>
                </div>
              </div>
              <div class="row" style="margin-top:10px;gap:6px;flex-wrap:wrap">
                <button class="act" @click=${() => this._updateFw(p.mac)}>Update firmware</button>
                <button class="act" @click=${() => this._updateGui(p.mac)}>Update graphics</button>
                <button class="act" @click=${() => this._reboot(p.mac)}>Reboot</button>
                <button class="act" @click=${() => this._toggleAuto(p)}>${p.auto_update ? "Auto: on" : "Auto: off"}</button>
              </div>
            </div>
          `)}

        <h2>Rooms</h2>
        <div class="card">
          ${this.data.rooms.length === 0
            ? html`<div class="empty">No rooms yet.</div>`
            : html`<div class="row" style="flex-wrap:wrap;gap:6px">
                ${this.data.rooms.map((r) => html`<span class="pill">${r.name}</span>`)}
              </div>`}
          <div class="row" style="margin-top:12px">
            <input type="text" id="room_name" placeholder="New room name" maxlength="64"
                   @keydown=${(e) => { if (e.key === "Enter") this._addRoom(); }} />
            <button class="act primary" @click=${() => this._addRoom()}>Add room</button>
          </div>
        </div>
      </div>
    `;
  }
}

customElements.define("nspanel-cockpit-ui", NSPanelCockpit);

window.customPanels.push({
  name: "nspanel-cockpit-ui",
  frontendUrl: "/nspanel_cockpit_static/cockpit.js",
});
