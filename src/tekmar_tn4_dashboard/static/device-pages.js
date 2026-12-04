import { settingTemperature } from "./temperature.js";
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const blockId = n => "0x" + n.toString(16).toUpperCase().padStart(2, "0");
function tool(title, icon, click) {
  const button = el("button", "screen-tool"), img = el("img");
  button.type = "button";
  button.title = button.ariaLabel = title;
  img.src = "/static/icons/" + icon + ".svg";
  img.alt = "";
  button.append(img);
  button.onclick = click;
  return button;
}
function physical(control, value, unit) {
  return control.labels[value] ?? (control.unit === "°C" ?
    settingTemperature(value, unit) : value + "%");
}

// Keep each menu and its navigation mounted as new reports arrive.
export class DevicePages {
  constructor(guide, peer, review) {
    this.template = guide;
    this.peer = peer;
    this.review = review;
    this.rows = [];
    this.root = el("section", "screen-guide");
    this.root.setAttribute("aria-label", "Device pages for tekmar " + guide.model);
    const head = el("header", "screen-guide-head"), nav = el("nav", "screen-index");
    nav.ariaLabel = "Device menus";
    head.append(el("h3", "", "tekmar " + guide.model),
      el("small", "meta", peer ? "Port " + peer.port + " · Subnet " + peer.subnet + " · Node " + peer.node :
        "Manual reference · No confirmed tN4 source"));
    this.feedback = el("p", "screen-feedback");
    this.feedback.setAttribute("role", "status");
    this.root.append(head, nav, this.feedback);
    for (const menu of guide.menus) {
      const section = el("section", "screen-menu"), title = el("div", "screen-menu-title");
      const heading = el("h4", "", menu.name);
      heading.tabIndex = -1;
      const jump = el("button", "", menu.name);
      jump.type = "button";
      jump.onclick = () => {
        heading.focus({preventScroll: true});
        heading.scrollIntoView({block: "start"});
      };
      nav.append(jump);
      const link = el("a", "", "Manual p. " + menu.page);
      link.href = guide.manual + "#page=" + menu.page;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(heading, link);
      section.append(title);
      for (const item of menu.items) {
        const row = el("article", "screen-item"), lcd = el("div", "screen-lcd"),
          values = el("dl", "screen-values"), notes = el("div", "screen-notes"),
          status = el("span", "screen-status"), source = el("button", "screen-source", blockId(item.block));
        row.ariaLabel = item.label;
        lcd.append(el("h5", "", item.label), values);
        source.type = "button";
        source.ariaLabel = "View tN4 block " + blockId(item.block) + " for " + item.label;
        source.onclick = () => {
          const dest = this.blocks?.rows.get(blockId(item.block));
          if (!dest) return;
          dest.dispatchEvent(new Event("reveal-device-section", {bubbles: true}));
          const h = dest.querySelector("h4");
          h.tabIndex = -1;
          h.focus({preventScroll: true});
          h.scrollIntoView({block: "start"});
        };
        const origin = el("div", "screen-origin");
        origin.append(el("span", "", "tN4 block"), source, status);
        notes.append(el("p", "", item.meaning), origin);
        row.append(lcd, notes);
        section.append(row);
        this.rows.push({values, status, source, row});
      }
      this.root.append(section);
    }
    this.show(null);
  }
  setAvailable(available) {
    if (available === this.available) return;
    this.available = available;
    this.show(this.report);
  }
  show(report) {
    this.report = report;
    const guide = report?.model === this.template.model ? report : this.template;
    let i = 0;
    for (const menu of guide.menus) for (const item of menu.items) {
      const row = this.rows[i++], entries = Object.entries(item.values);
      row.source.disabled = !this.blocks?.rows.has(blockId(item.block));
      const control = this.available && guide.owner ? item.control : null;
      const stamp = JSON.stringify([entries, item.state, control, guide.owner, guide.display_unit]);
      if (row.stamp === stamp) continue;
      if (this.draft?.row === row) {
        this.dismiss();
        this.feedback.textContent = "The reported setting changed or is no longer editable. Review the latest value.";
      }
      row.stamp = stamp;
      row.row.dataset.observed = String(entries.length !== 0);
      row.status.textContent = item.state;
      row.values.replaceChildren();
      for (const [phase, value] of entries.length ? entries : [["", "—"]]) {
        const pair = el("div");
        const reading = el("dd", "", value);
        if (control && Object.hasOwn(control.current, phase)) {
          const name = [item.label, phase].filter(Boolean).join(" · ");
          const edit = tool("Edit " + name, "sliders-horizontal", () =>
            this.edit(row, control, phase, name, guide.owner, edit));
          reading.append(edit);
        }
        pair.append(el("dt", phase ? "" : "sr-only", phase || item.label), reading);
        row.values.append(pair);
      }
    }
  }
  dismiss() {
    this.draft?.form.remove();
    this.draft = null;
  }
  edit(row, control, period, name, owner, opener) {
    this.dismiss();
    this.feedback.textContent = "";
    delete this.feedback.dataset.error;
    const base = control.current[period], choices = control.choices;
    const format = v => physical(control, v, this.report?.display_unit);
    let value = base;
    const form = el("form", "screen-editor"), submit = el("button", "primary", "Review change");
    form.ariaLabel = "Edit " + name;
    submit.type = "submit";
    submit.disabled = true;
    form.append(el("strong", "screen-edit-title", name));
    let input;
    if (control.unit) {
      const stepper = el("div", "screen-stepper"), out = el("output");
      const step = dir => {
        value = choices[choices.indexOf(value) + dir];
        update();
      };
      const down = tool("Decrease " + name, "chevron-left", () => step(-1));
      const up = tool("Increase " + name, "chevron-right", () => step(1));
      function update() {
        out.textContent = format(value);
        down.disabled = value === choices[0];
        up.disabled = value === choices.at(-1);
        submit.disabled = value === base;
      }
      out.ariaLive = "polite";
      update();
      stepper.append(down, out, up);
      form.append(stepper);
      input = up.disabled ? down : up;
    } else {
      input = el("select");
      input.ariaLabel = name;
      for (const v of new Set([base, ...choices])) {
        const option = new Option(format(v), v);
        option.disabled = !choices.includes(v);
        input.add(option);
      }
      input.value = base;
      input.onchange = () => { value = Number(input.value); submit.disabled = value === base; };
      form.append(input);
    }
    const cancel = tool("Cancel edit", "x", () => { this.dismiss(); opener.focus(); });
    form.append(submit, cancel);
    form.onsubmit = event => {
      event.preventDefault();
      if (submit.disabled) return;
      const peer = this.peer, change = {peer: peer.key, owner, setting: control.setting,
        period, baseline: control.baseline, value};
      this.review(change, name, format(base), format(value), peer,
        () => this.draft?.form === form && form.isConnected && Boolean(form.closest("dialog[open]")),
        (result, error) => {
          if (this.draft && this.draft.form !== form) return;
          if (this.draft?.form === form) this.dismiss();
          this.feedback.textContent = error || (result === "confirmed" ? "Device confirmed: " : "Already set: ") +
            name + " · " + format(value);
          this.feedback.dataset.error = String(Boolean(error));
        });
    };
    row.row.append(form, this.feedback);
    this.draft = {row, form};
    input.focus();
  }
}
