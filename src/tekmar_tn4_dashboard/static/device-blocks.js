const make = (tag, cls, text) => {
  const el = document.createElement(tag);
  el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};
const hex = (n) => "0x" + n.toString(16).padStart(2, "0").toUpperCase();
const label = (row) => hex(row.block) + (row.selector == null ? "" : " / " + row.selector);
const metadata = new Set(["block_id", "block_layout", "support_mask"]);
function namedFields(fields) {
  return Object.entries(fields).filter(([k]) =>
    !metadata.has(k) && !/^byte\d+_/.test(k) &&
    !((k + "_name") in fields) &&
    !(k.endsWith("_raw") && (k.slice(0, -4) in fields || (k.slice(0, -4) + "_f") in fields)));
}
const fieldName = (key) => key.replace(/_name$/, "").replace(/_f$/, " (°F)").replaceAll("_", " ");
function summary(fields) {
  if (!Number(fields.support_mask)) return "No supported fields";
  return namedFields(fields).slice(0, 2).map(([k, v]) =>
    fieldName(k) + ": " + v
  ).join(" · ") || "Unmapped data";
}
async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw Error(response.status === 404 ? "No current report on this route." : "Block data unavailable.");
  return response.json();
}

function payloadDetail(id, view) {
  const bytes = view.payload_hex.toUpperCase().match(/../g) || [];
  const head = make("div", "block-head");
  const quality = {good: "Decoded", partial: "Partially decoded", error: "Invalid"}[view.quality];
  const status = make("small", "payload-status " + view.quality, bytes.length + " B · " + quality);
  status.title = view.reason;
  head.append(make("h4", "", "Block " + id), status);
  const table = make("table", "payload-table");
  table.setAttribute("aria-label", "Block " + id + " payload");
  const header = table.createTHead().insertRow();
  for (const text of ["Payload (hex)", "Decode"]) {
    const th = make("th", "", text);
    th.scope = "col";
    header.append(th);
  }
  const body = table.createTBody();
  let start = 0;
  for (const field of view.fields) {
    const row = body.insertRow();
    row.className = field.coverage;
    row.insertCell().append(make("code", "", bytes.slice(start, field.end).join(" ")));
    const decode = row.insertCell();
    decode.append(field.label);
    if (field.coverage === "unknown") decode.append(make("small", "payload-flag", "Unmapped"));
    start = field.end;
  }
  const detail = [head, table];
  if (view.quality === "error") detail.push(make("p", "block-error", view.reason));
  const notes = make("dl", "payload-notes");
  for (const [key, value] of Object.entries(view.notes)) {
    const pair = make("div", view.unknown_notes.includes(key) ? "unknown" : "");
    pair.append(make("dt", "", fieldName(key)), make("dd", "", String(value).replaceAll("_", " ")));
    notes.append(pair);
  }
  if (notes.childElementCount) detail.push(notes);
  return detail;
}

export class DeviceBlocks {
  constructor(peer, refresh) {
    this.key = peer.key;
    this.url = "/api/peers/" + encodeURIComponent(peer.key) + "/blocks";
    this.root = make("section", "block-inspector");
    const head = make("div", "block-head");
    this.count = make("small", "meta");
    const title = make("div", "block-heading");
    title.append(make("h3", "", "Native blocks"), this.count);
    this.button = make("button", "block-refresh", "Refresh blocks");
    this.button.type = "button";
    this.button.title = "Read configuration blocks from this device";
    const icon = make("img", "icon-image");
    icon.src = "/static/icons/refresh-cw.svg";
    icon.alt = "";
    this.button.prepend(icon);
    this.button.onclick = () => refresh(this.key, (out, err) => {
      this.problem.textContent = err || "";
      if (out) this.progress(out);
    });
    head.append(title, this.button);
    this.bar = make("progress", "block-progress");
    this.bar.setAttribute("aria-label", "Configuration block refresh");
    this.bar.hidden = true;
    this.status = make("div", "block-status");
    this.status.setAttribute("role", "status");
    this.problem = make("div", "block-error");
    this.problem.setAttribute("role", "alert");
    const split = make("div", "block-split");
    this.list = make("div", "block-list");
    this.list.setAttribute("role", "group");
    this.list.setAttribute("aria-label", "Reported blocks");
    this.detail = make("div", "block-decode");
    split.append(this.list, this.detail);
    this.root.append(head, this.bar, this.status, this.problem, split);
    this.index = new Map();
    this.buttons = new Map();
    this.version = undefined;
    this.loadNumber = 0;
    this.detailNumber = 0;
  }

  update(peer, status, job, connected) {
    const available = connected && peer?.node && status.connection === "online" &&
      status.mode === "normal" && status.features?.includes("block_transfers");
    this.button.disabled = !available || job?.phase === "reading";
    this.button.title = available ? "Read configuration blocks from this device" :
      "Requires a connected Normal-mode gateway and an observed native route";
    this.progress(job?.key === this.key ? job : null);
    if (!peer) {
      this.version = undefined;
      this.loadNumber++;
      this.detailNumber++;
      this.index.clear();
      this.buttons.clear();
      this.selected = null;
      this.list.replaceChildren();
      this.count.textContent = this.key;
      this.detail.textContent = "Route no longer observed on this connection.";
    } else if (this.version !== (peer.block_version ?? 0)) {
      this.version = peer.block_version ?? 0;
      this.load();
    }
  }

  progress(job) {
    const signature = JSON.stringify(job);
    if (this.progressSignature === signature) return;
    this.progressSignature = signature;
    this.bar.hidden = !job;
    this.missing = new Set((job?.missing || []).map((s) => s.toUpperCase()));
    if (!job) this.status.textContent = "";
    else {
      this.bar.max = job.total;
      this.bar.value = job.completed;
      const where = job.phase === "reading" ? "Reading " + label(job) :
        job.phase === "complete" ? "Finished" : "Stopped";
      this.status.textContent = [where, job.completed + " / " + job.total + " reads",
        job.empty ? job.empty + " empty" : "", job.missing.length ? "No reply: " + job.missing.join(", ") : "",
        job.error || ""].filter(Boolean).join(" · ");
    }
    for (const [id, button] of this.buttons) this.mark(button, id);
  }

  mark(button, id) {
    const stale = this.missing?.has(id.toUpperCase());
    button.classList.toggle("not-fresh", Boolean(stale));
    button.querySelector(".read-outcome").textContent = stale ? "No reply · last report" : "";
  }

  async load() {
    const token = ++this.loadNumber;
    try {
      const { blocks } = await get(this.url);
      if (token !== this.loadNumber || !this.root.isConnected) return;
      this.problem.textContent = "";
      const previous = this.index;
      this.index = new Map(blocks.map((b) => [label(b), b]));
      this.count.textContent = this.key + " · " + blocks.length + " reported";
      for (const [id, b] of this.buttons) {
        if (!this.index.has(id)) { b.remove(); this.buttons.delete(id); }
      }
      let before = null;
      for (const [id, row] of [...this.index].reverse()) {
        let b = this.buttons.get(id);
        if (!b) {
          b = make("button", "block-choice");
          b.type = "button";
          b.append(make("code", "", id), make("span", "block-summary"), make("small", "read-outcome"));
          b.onclick = () => this.select(id);
          this.buttons.set(id, b);
        }
        b.querySelector(".block-summary").textContent = summary(row.fields);
        this.mark(b, id);
        if (b.parentNode !== this.list || b.nextSibling !== before) this.list.insertBefore(b, before);
        before = b;
      }
      const selected = this.index.has(this.selected) ? this.selected : this.index.keys().next().value;
      if (!selected) {
        this.detailNumber++;
        this.selected = null;
        this.detail.textContent = "No block reports received.";
      } else if (this.selected !== selected ||
        JSON.stringify(previous.get(selected)) !== JSON.stringify(this.index.get(selected))) {
        this.select(selected);
      }
    } catch (e) {
      if (token === this.loadNumber) this.problem.textContent = e.message;
    }
  }

  async select(id) {
    const row = this.index.get(id), token = ++this.detailNumber;
    if (id !== this.selected) this.detail.textContent = "Loading payload…";
    this.selected = id;
    for (const [key, b] of this.buttons) b.setAttribute("aria-pressed", String(key === id));
    try {
      const view = await get(this.url + "/" + row.block + (row.selector == null ? "" : "?selector=" + row.selector));
      if (token !== this.detailNumber || !this.root.isConnected) return;
      this.detail.replaceChildren(...payloadDetail(id, view));
    } catch (e) {
      if (token === this.detailNumber) this.detail.textContent = e.message;
    }
  }
}
