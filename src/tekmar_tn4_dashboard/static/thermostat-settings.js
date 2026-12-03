import { parameters, scalar } from "./parameters.js";

const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const names = {
  mode: "Mode", heat: "Heat setpoints", cool: "Cool setpoints", floor: "Floor setpoints",
  fan: "Fan percentage", humidity_min: "Minimum humidity", humidity_max: "Maximum humidity",
};
const indexed = new Set(["heat", "cool", "floor", "fan"]);
const pretty = key => key.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());

function readings(control, value, raw) {
  const dl = el("dl", "setting-values");
  function add(label, v, code) {
    const pair = el("div", ""), dd = el("dd", "");
    const text = v?.name ? pretty(v.name) : typeof v === "number" ? v + "%" : scalar(v);
    dd.textContent = text ?? "Not reported";
    // Temperatures already include their raw value in the shared formatter.
    const wire = v?.raw ?? code;
    if (wire != null && !(v?.fahrenheit != null && v.raw != null))
      dd.append(el("small", "setting-raw", "raw " + wire));
    if (v?.description) dd.title = v.description;
    pair.append(el("dt", "", label), dd);
    dl.append(pair);
  }
  if (indexed.has(control)) {
    for (const k of new Set([...Object.keys(value || {}), ...Object.keys(raw || {})]))
      add(k === "current" ? "Current" : pretty(k), value?.[k], raw?.[k]);
  } else add("Value", value, raw);
  if (!dl.children.length) dl.append(el("dd", "", "Not reported"));
  return dl;
}

function facts(parent, title, values) {
  if (Object.keys(values || {}).length) parent.append(el("h3", "", title), parameters(values));
}

export class ThermostatSettings {
  constructor(device, bindings, editor) {
    this.device = device;
    this.bindings = bindings;
    this.editor = editor;
    this.groups = new Map();
    this.slots = new Map();
    this.root = el("section", "thermostat-gateway");
    this.fallback = el("div", "unassigned-settings");
    this.fallbackTitle = el("h3", "", "Gateway settings");
    this.remaining = el("div", "gateway-readings");
    this.otherEditor = el("div", "");
    const info = el("div", "gateway-attributes");
    for (const [title, values] of [["Capabilities", device.capabilities], ["Metadata", device.metadata]]) {
      const section = el("section", "");
      facts(section, title, values);
      if (section.childElementCount) info.append(section);
    }
    this.root.append(this.fallbackTitle, this.fallback, this.otherEditor, this.remaining, info);
    this.update(device);
  }

  // Move, don't copy: one gateway setting has at most one unambiguous destination.
  place(slots = this.slots) {
    this.slots = slots;
    for (const [key, group] of this.groups) {
      const dest = slots.get(this.bindings[key].block) ?? this.fallback;
      if (group.parentNode !== dest) dest.append(group);
    }
    this.fallbackTitle.hidden = !this.fallback.childElementCount;
  }

  update(runtime) {
    if (this.last === runtime) return;
    this.last = runtime;
    const d = {...this.device, ...runtime};
    const settings = d.settings || {}, raw = d.raw_settings || {}, controls = d.controls || [];
    for (const [key, {control}] of Object.entries(this.bindings)) {
      const adjustable = controls.includes(control);
      let group = this.groups.get(key);
      if (!adjustable && !(key in settings) && !(key in raw)) {
        group?.remove();
        this.groups.delete(key);
        continue;
      }
      if (!group) {
        group = el("section", "block-setting");
        group.setAttribute("aria-label", "Gateway: " + names[control]);
        group.append(el("span", "setting-source", "Gateway"), el("strong", "", names[control]), el("dl", ""));
        this.groups.set(key, group);
      }
      const signature = JSON.stringify([settings[key], raw[key]]);
      if (group.dataset.reading !== signature) {
        group.children[2].replaceWith(readings(control, settings[key], raw[key]));
        group.dataset.reading = signature;
      }
      const toggle = group.querySelector("button.adjust-setting");
      if (adjustable && !toggle) {
        const b = el("button", "adjust-setting");
        b.type = "button";
        b.title = b.ariaLabel = "Adjust " + names[control].toLowerCase();
        const icon = el("img", "icon-image");
        icon.src = "/static/icons/sliders-horizontal.svg";
        icon.alt = "";
        b.append(icon);
        b.setAttribute("aria-expanded", "false");
        b.onclick = () => {
          const form = group.querySelector("form");
          if (form) form.remove();
          else group.append(this.editor({...this.device, ...this.last}, control));
          b.setAttribute("aria-expanded", String(!form));
        };
        group.append(b);
      } else if (!adjustable && toggle) {
        toggle.remove();
        group.querySelector("form")?.remove();
      }
    }
    this.place();
    const other = controls.filter(c => !Object.values(this.bindings).some(b => b.control === c));
    if (this.otherEditor.dataset.controls !== other.join(",")) {
      this.otherEditor.replaceChildren(...(other.length ? [this.editor({...d, controls: other})] : []));
      this.otherEditor.dataset.controls = other.join(",");
    }
    const rest = Object.fromEntries(Object.entries(settings).filter(([k]) => !(k in this.bindings)));
    if (d.setback_events != null) rest.setback_events = d.setback_events;
    const codes = Object.fromEntries(Object.entries(raw).filter(([k, v]) =>
      !(k in this.bindings) && v !== rest[k]?.raw && v !== rest[k]));
    const signature = JSON.stringify([rest, codes]);
    if (signature !== this.remaining.dataset.readings) {
      this.remaining.replaceChildren();
      facts(this.remaining, "Gateway readings", rest);
      facts(this.remaining, "Raw gateway values", codes);
      this.remaining.dataset.readings = signature;
    }
  }
}
