import { wireDiagram } from "./wire.js";

const make = (tag, cls, text) => {
  const el = document.createElement(tag);
  el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};
const label = ({block, selector}) => "0x" + block.toString(16).padStart(2, "0").toUpperCase() +
  (selector == null ? "" : " / " + selector);

function drawReport(section, id, block) {
  const head = make("div", "block-label");
  head.append(make("h4", "", id));
  if (block.title) head.append(make("span", "block-title", block.title));
  if (block.quality !== "good") {
    const status = make("small", "block-grade " + block.quality,
      block.quality === "error" ? block.reason : "Partial decode");
    status.title = block.reason;
    head.append(status);
  }
  head.append(make("small", "read-outcome"));
  const view = wireDiagram({
    wire_hex: block.payload_hex, wire_format: "Block " + id + " payload", layout: block.layout,
  });
  section.replaceChildren(head, view);
  section.dataset.payloadHex = block.payload_hex;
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
    const icon = make("img", "icon-image");
    icon.src = "/static/icons/refresh-cw.svg";
    icon.alt = "";
    this.button.prepend(icon);
    this.button.onclick = () => {
      this.problem.textContent = "";
      refresh(this.key, (out, err) => {
        if (err) this.problem.textContent = err;
        if (out) this.progress(out);
      });
    };
    head.append(title, this.button);
    this.bar = make("progress", "block-progress");
    this.bar.setAttribute("aria-label", "Configuration block refresh");
    this.bar.hidden = true;
    this.status = make("div", "block-status");
    this.status.setAttribute("role", "status");
    this.problem = make("div", "block-error");
    this.problem.setAttribute("role", "alert");
    this.empty = make("p", "meta", "Loading block reports…");
    this.list = make("div", "block-list");
    this.root.append(head, this.bar, this.status, this.problem, this.empty, this.list);
    this.rows = new Map();
    this.generation = 0;
  }

  update(peer, status, job, connected) {
    const available = connected && peer?.node && status.connection === "online" &&
      status.mode === "normal" && status.features?.includes("block_transfers");
    this.canRefresh = available && job?.phase !== "reading";
    this.button.title = available ? "Read configuration blocks from this device" :
      "Requires a connected Normal-mode gateway and an observed native route";
    this.progress(job?.key === this.key ? job : null);
    if (!peer) {
      if (this.version !== undefined) this.generation++;
      this.version = undefined;
      this.rows.clear();
      this.list.replaceChildren();
      this.count.textContent = this.key;
      this.empty.hidden = false;
      this.empty.textContent = "Route no longer observed on this connection.";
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
    for (const [id, row] of this.rows) this.mark(row, id);
  }

  mark(row, id) {
    row.querySelector(".read-outcome").textContent =
      this.missing.has(id.toUpperCase()) ? "No reply · last report" : "";
  }

  show(blocks) {
    this.count.textContent = this.key + " · " + blocks.length + " reported";
    this.empty.hidden = blocks.length !== 0;
    this.empty.textContent = "No block reports received.";
    const current = new Map();
    let next = this.list.firstElementChild;
    for (const block of blocks) {
      const id = label(block), row = this.rows.get(id) || make("section", "block-entry");
      if (row.dataset.payloadHex !== block.payload_hex) {
        row.setAttribute("aria-label", "Block " + id);
        drawReport(row, id, block);
        this.mark(row, id);
      }
      current.set(id, row);
      if (row !== next) this.list.insertBefore(row, next);
      next = row.nextElementSibling;
    }
    for (const [id, row] of this.rows) if (!current.has(id)) row.remove();
    this.rows = current;
  }

  async load() {
    if (this.loading) return;
    this.loading = true;
    const generation = this.generation, version = this.version;
    try {
      const response = await fetch(this.url);
      if (!response.ok) throw Error("Block reports unavailable.");
      const {blocks} = await response.json();
      if (generation === this.generation && this.root.isConnected) this.show(blocks);
    } catch (err) {
      if (generation === this.generation) {
        this.empty.hidden = false;
        this.empty.textContent = err.message;
      }
    } finally {
      this.loading = false;
      if ((generation !== this.generation || version !== this.version) &&
        this.version !== undefined && this.root.isConnected) this.load();
    }
  }
}
