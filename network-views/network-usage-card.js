// network-usage-card: weekly download/upload per device from the eero integration's
// sensor.<device>_data_usage_week entities (attributes: download, upload in bytes).
// Config: names: {base: "Nice name"}, min_mb: 10, total_entity: sensor.home_network_data_usage_week
class NetworkUsageCard extends HTMLElement {
  setConfig(config) {
    this._config = { min_mb: 10, total_entity: "sensor.home_network_data_usage_week", names: {}, ...config };
    this._showSmall = false;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
  }
  set hass(hass) {
    this._hass = hass;
    const sig = Object.keys(hass.states).filter(e => e.endsWith("_data_usage_week"))
      .map(e => hass.states[e].last_updated).join();
    if (sig === this._sig) return;
    this._sig = sig;
    this._render();
  }
  getCardSize() { return 12; }
  getGridOptions() { return { columns: "full", min_columns: 6 }; }
  _fmt(b) {
    if (b >= 1e12) return (b / 1e12).toFixed(2) + " TB";
    if (b >= 1e11) return Math.round(b / 1e9) + " GB";
    if (b >= 1e9) return (b / 1e9).toFixed(1) + " GB";
    if (b >= 1e6) return Math.round(b / 1e6) + " MB";
    return Math.round(b / 1e3) + " KB";
  }
  _esc(s) { return String(s).replace(/[&<>"']/g, c => "&#" + c.charCodeAt(0) + ";"); }
  _rows() {
    const h = this._hass, skip = new Set([this._config.total_entity]);
    const rows = [];
    for (const id of Object.keys(h.states)) {
      if (!id.startsWith("sensor.") || !id.endsWith("_data_usage_week") || skip.has(id) || id.startsWith("sensor.eero_")) continue;
      const st = h.states[id], d = Number(st.attributes.download) || 0, u = Number(st.attributes.upload) || 0;
      const base = id.slice(7, -16);
      const conn = h.states["binary_sensor." + base + "_connected"];
      const fallback = (st.attributes.friendly_name || base).split(" (")[0];
      rows.push({ id, base, d, u, t: d + u, name: this._config.names[base] || fallback,
        wired: base.endsWith("_wired"), on: conn ? conn.state === "on" : null });
    }
    return rows.sort((a, b) => b.t - a.t);
  }
  _render() {
    const rows = this._rows(), min = this._config.min_mb * 1e6;
    const big = rows.filter(r => r.t >= min), small = rows.filter(r => r.t < min);
    const shown = this._showSmall ? rows : big;
    const max = Math.max(1, ...rows.map(r => Math.max(r.d, r.u)));
    const td = rows.reduce((s, r) => s + r.d, 0), tu = rows.reduce((s, r) => s + r.u, 0);
    const tot = this._hass.states[this._config.total_entity];
    const net = tot ? Number(tot.state) : NaN;
    const now = new Date(), sun = new Date(now); sun.setDate(now.getDate() - now.getDay());
    const since = sun.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
    const top = rows[0];
    const share = top && td + tu ? Math.round(top.t / (td + tu) * 100) : 0;
    this.shadowRoot.innerHTML = `
<style>
ha-card{padding:16px 18px 12px}
.hd{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:8px 24px;margin-bottom:12px}
h2{margin:0;font-size:20px;font-weight:500;color:var(--primary-text-color)}
.sub{color:var(--secondary-text-color);font-size:13px;margin-top:2px}
.kpis{display:flex;gap:22px;flex-wrap:wrap}
.k b{display:block;font-size:24px;font-weight:400;line-height:1.15;white-space:nowrap}
.k span{font-size:12px;color:var(--secondary-text-color)}
.dl{color:#3d9be0}.ul{color:#E69F00}
.lg{display:flex;gap:16px;font-size:13px;color:var(--secondary-text-color);margin:4px 0 6px}
.sw{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}
.row{display:grid;grid-template-columns:minmax(0,190px) minmax(0,1fr) 92px;gap:2px 14px;align-items:center;padding:7px 4px;border-top:1px solid var(--divider-color);cursor:pointer;border-radius:6px}
.row:hover{background:var(--secondary-background-color)}
.nm{font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:flex;align-items:center;gap:7px}
.dot{width:8px;height:8px;border-radius:50%;flex:none;background:var(--disabled-text-color)}
.dot.on{background:var(--success-color,#43a047)}
.w{font-size:11px;color:var(--secondary-text-color)}
.bars{display:grid;gap:3px}
.bar{height:10px;border-radius:2px;min-width:2px}
.v{text-align:right;font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap;line-height:1.35}
.more{background:none;border:0;color:var(--primary-color);font:inherit;font-size:13px;padding:10px 4px 2px;cursor:pointer}
.note{font-size:12px;color:var(--secondary-text-color);margin-top:6px}
@media(max-width:520px){.row{grid-template-columns:minmax(0,1fr) 84px}.bars{grid-column:1/-1;grid-row:2}}
</style>
<ha-card>
  <div class="hd">
    <div><h2>Data used this week, by device</h2><div class="sub">Since ${this._esc(since)} · eero · updates every 2 min</div></div>
    <div class="kpis">
      <div class="k"><b>${isNaN(net) ? this._fmt(td + tu) : this._fmt(net)}</b><span>Whole network</span></div>
      <div class="k"><b class="dl">${this._fmt(td)}</b><span>Downloaded</span></div>
      <div class="k"><b class="ul">${this._fmt(tu)}</b><span>Uploaded</span></div>
      ${top ? `<div class="k"><b>${share}%</b><span>${this._esc(top.name)}</span></div>` : ""}
    </div>
  </div>
  <div class="lg"><span><i class="sw" style="background:#3d9be0"></i>Download</span><span><i class="sw" style="background:#E69F00"></i>Upload</span><span>● online</span></div>
  ${shown.map(r => `<div class="row" data-id="${this._esc(r.id)}">
    <div class="nm"><i class="dot ${r.on ? "on" : ""}"></i>${this._esc(r.name)}${r.wired ? ' <span class="w">wired</span>' : ""}</div>
    <div class="bars"><div class="bar" style="width:${r.d / max * 100}%;background:#3d9be0"></div><div class="bar" style="width:${r.u / max * 100}%;background:#E69F00"></div></div>
    <div class="v"><span class="dl">↓ ${this._fmt(r.d)}</span><br><span class="ul">↑ ${this._fmt(r.u)}</span></div></div>`).join("")}
  ${small.length ? `<button class="more">${this._showSmall ? "Hide" : "Show"} ${small.length} devices under ${this._config.min_mb} MB</button>` : ""}
  ${rows.length ? "" : '<div class="note">No per-device sensors found (sensor.*_data_usage_week).</div>'}
</ha-card>`;
    this.shadowRoot.querySelectorAll(".row").forEach(el => el.addEventListener("click", () => {
      const ev = new Event("hass-more-info", { bubbles: true, composed: true });
      ev.detail = { entityId: el.dataset.id }; this.dispatchEvent(ev);
    }));
    const m = this.shadowRoot.querySelector(".more");
    if (m) m.addEventListener("click", () => { this._showSmall = !this._showSmall; this._render(); });
  }
}
customElements.define("network-usage-card", NetworkUsageCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "network-usage-card", name: "Network usage by device", description: "Weekly download/upload per eero device" });
