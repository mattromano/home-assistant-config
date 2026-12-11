// Bear Den Cloud: HA sidebar page for the bear_den_cloud share (custom integration bear_den_files).
// Drag files or whole folders anywhere on the page to upload into the folder you're looking at.
const API = "/api/bear_den_files";

const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const size = (n) => n == null ? "" : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MB` : `${(n / 1073741824).toFixed(2)} GB`;
const when = (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
const join = (a, b) => (a ? a + "/" : "") + b;
const icon = (e) => {
  if (e.dir) return "📁";
  const x = e.name.split(".").pop().toLowerCase();
  if (["jpg", "jpeg", "png", "gif", "heic", "webp", "bmp"].includes(x)) return "🖼️";
  if (["mp4", "mov", "mkv", "avi", "webm", "m4v"].includes(x)) return "🎬";
  if (["mp3", "m4a", "wav", "flac", "aac", "ogg"].includes(x)) return "🎵";
  if (["pdf"].includes(x)) return "📕";
  if (["zip", "7z", "rar", "gz", "tar"].includes(x)) return "🗜️";
  if (["doc", "docx", "txt", "md", "rtf", "xls", "xlsx", "csv", "ppt", "pptx"].includes(x)) return "📄";
  return "📄";
};

class BearDenFilesPanel extends HTMLElement {
  constructor() {
    super();
    this.path = "";
    this.entries = [];
    this.uploads = [];   // {name, done, total, state: "up"|"ok"|"err", msg}
    this.attachShadow({ mode: "open" });
  }

  set hass(h) {
    const first = !this._hass;
    this._hass = h;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.hass = h;
    if (first) { this.render(); this.load(""); }
  }
  set narrow(n) { this._narrow = n; const mb = this.shadowRoot.querySelector("ha-menu-button"); if (mb) mb.narrow = n; }
  set panel(p) { this._panel = p; }

  async token() {
    const a = this._hass.auth;
    if (a.expired) await a.refreshAccessToken();
    return a.accessToken;
  }

  async call(method, url) {
    const r = await this._hass.fetchWithAuth(url, { method });
    let j = {};
    try { j = await r.json(); } catch (e) { /* empty */ }
    if (!r.ok) throw new Error(j.error || j.message || `HTTP ${r.status}`);
    return j;
  }

  async load(path) {
    this.err("");
    this.$("#list").innerHTML = `<div class="empty">Loading…</div>`;
    try {
      const j = await this.call("GET", `${API}/list?path=${encodeURIComponent(path)}`);
      this.path = j.path; this.entries = j.entries; this.disk = j.disk;
      this.drawList();
    } catch (e) { this.err(e.message); this.$("#list").innerHTML = ""; }
  }

  $(s) { return this.shadowRoot.querySelector(s); }
  err(m) { const el = this.$("#err"); el.textContent = m; el.hidden = !m; }

  render() {
    this.shadowRoot.innerHTML = `
<style>
  :host { display: block; height: 100%; background: var(--primary-background-color); color: var(--primary-text-color); font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
  .top { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px); padding: 0 12px 0 4px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); border-bottom: var(--app-header-border-bottom, none); }
  .top h1 { font-size: 20px; font-weight: 400; margin: 0 0 0 8px; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .wrap { max-width: 1000px; margin: 0 auto; padding: 16px; box-sizing: border-box; }
  .card { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px); border: 1px solid var(--divider-color); overflow: hidden; }
  .bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 12px 16px; border-bottom: 1px solid var(--divider-color); }
  .crumbs { flex: 1; min-width: 0; font-size: 15px; }
  .crumbs a { color: var(--primary-color); cursor: pointer; text-decoration: none; }
  .crumbs span.sep { color: var(--secondary-text-color); margin: 0 4px; }
  button { font: inherit; font-size: 14px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); border-radius: 8px; padding: 6px 12px; cursor: pointer; }
  button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  button.small { padding: 3px 8px; font-size: 13px; }
  .drop { margin: 12px 16px; padding: 18px; border: 2px dashed var(--divider-color); border-radius: 10px; text-align: center; color: var(--secondary-text-color); font-size: 14px; }
  :host(.dragging) .drop { border-color: var(--primary-color); color: var(--primary-color); background: rgba(3,169,244,.06); }
  .row { display: flex; align-items: center; gap: 10px; padding: 10px 16px; border-top: 1px solid var(--divider-color); }
  .row:first-child { border-top: none; }
  .row .ic { font-size: 20px; width: 26px; text-align: center; flex: none; }
  .row .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .row .nm a { color: var(--primary-text-color); cursor: pointer; text-decoration: none; }
  .row .nm a:hover { color: var(--primary-color); }
  .row .meta { color: var(--secondary-text-color); font-size: 13px; white-space: nowrap; }
  .row .acts { display: flex; gap: 4px; flex: none; }
  .empty { padding: 24px 16px; color: var(--secondary-text-color); text-align: center; }
  #err { margin: 0 16px 12px; padding: 10px 12px; border-radius: 8px; background: rgba(219,68,55,.12); color: var(--error-color, #db4437); }
  .ups { padding: 4px 16px 12px; }
  .up { font-size: 13px; margin-top: 8px; }
  .up .t { display: flex; justify-content: space-between; gap: 8px; }
  .up .t span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .up .b { height: 4px; background: var(--divider-color); border-radius: 2px; margin-top: 4px; overflow: hidden; }
  .up .b i { display: block; height: 100%; background: var(--primary-color); }
  .up.err .b i { background: var(--error-color, #db4437); }
  .up.ok .b i { background: var(--success-color, #43a047); }
  .foot { color: var(--secondary-text-color); font-size: 12px; padding: 10px 16px 14px; }
  @media (max-width: 600px) { .row .meta.date { display: none; } .wrap { padding: 8px; } }
</style>
<div class="top"><ha-menu-button></ha-menu-button><h1>Bear Den Cloud</h1></div>
<div class="wrap">
  <div class="card">
    <div class="bar">
      <div class="crumbs" id="crumbs"></div>
      <button id="mk">New folder</button>
      <button class="primary" id="pick">Upload</button>
      <input type="file" id="file" multiple hidden>
    </div>
    <div class="drop" id="drop">Drop files or folders here (or anywhere on this page) to upload them to this folder</div>
    <div id="err" hidden></div>
    <div class="ups" id="ups" hidden></div>
    <div id="list"></div>
    <div class="foot" id="foot"></div>
  </div>
</div>`;
    const mb = this.$("ha-menu-button");
    mb.hass = this._hass; mb.narrow = this._narrow;
    this.$("#pick").onclick = () => this.$("#file").click();
    this.$("#file").onchange = (e) => { this.uploadAll([...e.target.files].map((f) => ({ file: f, rel: f.name }))); e.target.value = ""; };
    this.$("#mk").onclick = () => this.mkdir();
    let depth = 0;
    this.addEventListener("dragenter", (e) => { if (this.isFiles(e)) { e.preventDefault(); depth++; this.classList.add("dragging"); } });
    this.addEventListener("dragover", (e) => { if (this.isFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
    this.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; this.classList.remove("dragging"); } });
    this.addEventListener("drop", async (e) => {
      if (!this.isFiles(e)) return;
      e.preventDefault(); depth = 0; this.classList.remove("dragging");
      this.uploadAll(await this.dropped(e.dataTransfer));
    });
  }

  isFiles(e) { return e.dataTransfer && [...e.dataTransfer.types].includes("Files"); }

  // Files from a drop, walking into dropped folders (keeps their structure).
  async dropped(dt) {
    const items = [...dt.items].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (!items.length) return [...dt.files].map((f) => ({ file: f, rel: f.name }));
    const out = [];
    const walk = async (entry, prefix) => {
      if (entry.isFile) {
        const f = await new Promise((ok, no) => entry.file(ok, no));
        out.push({ file: f, rel: prefix + f.name });
      } else if (entry.isDirectory) {
        const rd = entry.createReader();
        let batch;
        do {
          batch = await new Promise((ok, no) => rd.readEntries(ok, no));
          for (const c of batch) await walk(c, prefix + entry.name + "/");
        } while (batch.length);
      }
    };
    for (const it of items) await walk(it, "");
    return out;
  }

  drawCrumbs() {
    const parts = this.path ? this.path.split("/") : [];
    let html = `<a data-p="">bear_den_cloud</a>`;
    parts.forEach((p, i) => { html += `<span class="sep">›</span><a data-p="${esc(parts.slice(0, i + 1).join("/"))}">${esc(p)}</a>`; });
    const c = this.$("#crumbs");
    c.innerHTML = html;
    c.querySelectorAll("a").forEach((a) => (a.onclick = () => this.load(a.dataset.p)));
  }

  drawList() {
    this.drawCrumbs();
    const L = this.$("#list");
    if (!this.entries.length) { L.innerHTML = `<div class="empty">This folder is empty.</div>`; }
    else {
      L.innerHTML = this.entries.map((e, i) => `
        <div class="row">
          <div class="ic">${icon(e)}</div>
          <div class="nm"><a data-i="${i}" title="${esc(e.name)}">${esc(e.name)}</a></div>
          <div class="meta">${e.dir ? "" : size(e.size)}</div>
          <div class="meta date">${when(e.mtime)}</div>
          <div class="acts">
            ${e.dir ? "" : `<button class="small" data-dl="${i}" title="Download">⬇</button>`}
            <button class="small" data-rn="${i}" title="Rename">✎</button>
            <button class="small" data-rm="${i}" title="Delete">🗑</button>
          </div>
        </div>`).join("");
      L.querySelectorAll("a[data-i]").forEach((a) => (a.onclick = () => {
        const e = this.entries[a.dataset.i];
        e.dir ? this.load(join(this.path, e.name)) : this.download(e);
      }));
      L.querySelectorAll("[data-dl]").forEach((b) => (b.onclick = () => this.download(this.entries[b.dataset.dl])));
      L.querySelectorAll("[data-rn]").forEach((b) => (b.onclick = () => this.rename(this.entries[b.dataset.rn])));
      L.querySelectorAll("[data-rm]").forEach((b) => (b.onclick = () => this.remove(this.entries[b.dataset.rm])));
    }
    const files = this.entries.filter((e) => !e.dir);
    this.$("#foot").textContent = `${this.entries.length - files.length} folders, ${files.length} files (${size(files.reduce((s, e) => s + e.size, 0))})` +
      (this.disk ? ` · ${size(this.disk.free)} free on the drive` : "") + " · Deleted items go to .bear-den-trash on the share.";
  }

  async download(e) {
    try {
      const path = `${API}/file?path=${encodeURIComponent(join(this.path, e.name))}`;
      const s = await this._hass.callWS({ type: "auth/sign_path", path, expires: 300 });
      const a = document.createElement("a");
      a.href = s.path; a.download = e.name; a.rel = "noopener";
      document.body.appendChild(a); a.click(); a.remove();
    } catch (err) { this.err(`Download failed: ${err.message}`); }
  }

  async mkdir() {
    const name = (prompt("New folder name:") || "").trim();
    if (!name) return;
    try { await this.call("POST", `${API}/mkdir?path=${encodeURIComponent(join(this.path, name))}`); this.load(this.path); }
    catch (e) { this.err(`Couldn't make the folder: ${e.message}`); }
  }

  async rename(e) {
    const to = (prompt(`Rename "${e.name}" to:`, e.name) || "").trim();
    if (!to || to === e.name) return;
    try { await this.call("POST", `${API}/rename?path=${encodeURIComponent(join(this.path, e.name))}&to=${encodeURIComponent(to)}`); this.load(this.path); }
    catch (err) { this.err(`Couldn't rename: ${err.message}`); }
  }

  async remove(e) {
    if (!confirm(`Delete "${e.name}"${e.dir ? " and everything in it" : ""}?\n\nIt moves to .bear-den-trash on the share, so it can be recovered.`)) return;
    try { await this.call("POST", `${API}/delete?path=${encodeURIComponent(join(this.path, e.name))}`); this.load(this.path); }
    catch (err) { this.err(`Couldn't delete: ${err.message}`); }
  }

  drawUploads() {
    const U = this.$("#ups");
    U.hidden = !this.uploads.length;
    U.innerHTML = this.uploads.map((u) => `
      <div class="up ${u.state}">
        <div class="t"><span>${esc(u.name)}</span><span>${u.state === "err" ? esc(u.msg) : u.state === "ok" ? "Done" : `${size(u.done)} / ${size(u.total)}`}</span></div>
        <div class="b"><i style="width:${u.total ? (100 * u.done / u.total).toFixed(1) : u.state === "ok" ? 100 : 0}%"></i></div>
      </div>`).join("");
  }

  async uploadAll(list) {
    if (!list.length) return;
    this.err("");
    const base = this.path;
    const jobs = list.map((x) => ({ ...x, u: { name: x.rel, done: 0, total: x.file.size, state: "up" } }));
    this.uploads = this.uploads.filter((u) => u.state === "up").concat(jobs.map((j) => j.u));
    this.drawUploads();
    let i = 0;
    const worker = async () => {
      while (i < jobs.length) {
        const j = jobs[i++];
        try { await this.uploadOne(j.file, join(base, j.rel), j.u); j.u.state = "ok"; j.u.done = j.u.total; }
        catch (e) { j.u.state = "err"; j.u.msg = e.message; }
        this.drawUploads();
      }
    };
    await Promise.all([worker(), worker()]);   // two at a time
    if (this.path === base) this.load(base);
    setTimeout(() => { this.uploads = this.uploads.filter((u) => u.state !== "ok"); this.drawUploads(); }, 4000);
  }

  async uploadOne(file, path, u) {
    const tok = await this.token();
    await new Promise((ok, no) => {
      const x = new XMLHttpRequest();
      x.open("PUT", `${API}/file?path=${encodeURIComponent(path)}`);
      x.setRequestHeader("Authorization", `Bearer ${tok}`);
      x.setRequestHeader("Content-Type", "application/octet-stream");
      x.upload.onprogress = (e) => { u.done = e.loaded; u.total = e.total || u.total; this.drawUploads(); };
      x.onload = () => {
        if (x.status >= 200 && x.status < 300) return ok();
        let m = `HTTP ${x.status}`;
        try { const j = JSON.parse(x.responseText); m = j.error || j.message || m; } catch (e) { /* not json */ }
        no(new Error(m));
      };
      x.onerror = () => no(new Error("connection lost"));
      x.send(file);
    });
  }
}

customElements.define("bear-den-files-panel", BearDenFilesPanel);
