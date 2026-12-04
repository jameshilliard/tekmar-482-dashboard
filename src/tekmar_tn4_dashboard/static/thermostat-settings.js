import { fieldDiagram, scalar, supportedCapabilities } from "./parameters.js";
import { gatewayReadings, readingKeys } from "./gateway-readings.js";
import { temperatureText } from "./temperature.js";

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

function readings(control, value, raw, unit) {
  const dl = el("dl", "setting-values");
  function add(label, v, code) {
    const pair = el("div", ""), dd = el("dd", "");
    const text = v?.name ? pretty(v.name) : typeof v === "number" ? v + "%" : scalar(v, unit);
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

function facts(parent, title, values, raw = false) {
  if (Object.keys(values || {}).length) parent.append(el("h3", "", title), fieldDiagram(values, raw));
}

export class ThermostatSettings {
  constructor(device, bindings, controls, lcd) {
    this.device = device;
    this.bindings = bindings;
    this.controls = controls;
    this.lcd = lcd;
    this.groups = new Map();
    this.slots = new Map();
    this.root = el("section", "thermostat-gateway");
    this.fallback = el("div", "unassigned-settings");
    this.fallbackTitle = el("h3", "", "Gateway settings");
    this.instruments = el("div", "thermostat-instruments");
    this.details = el("div", "thermostat-details");
    this.extra = el("div", "");
    const info = el("div", "gateway-attributes");
    const caps = supportedCapabilities(device.capabilities), metadata = el("section", "");
    if (caps) info.append(caps);
    facts(metadata, "Metadata", device.metadata);
    if (metadata.childElementCount) info.append(metadata);
    this.root.append(this.fallbackTitle, this.fallback);
    this.details.append(info, this.extra);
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

  update(runtime, unit = runtime.display_unit) {
    if (this.last === runtime && this.unit === unit) return;
    this.last = runtime;
    this.unit = unit;
    const d = {...this.device, ...runtime, display_unit: unit};
    const settings = d.settings || {}, raw = d.raw_settings || {}, controls = d.controls || [];
    this.controls.update(d);
    const f = "current_temperature" in settings ? settings.current_temperature?.fahrenheit : d.temperature_f;
    this.lcd.textContent = temperatureText(f, unit, true);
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
      const signature = JSON.stringify([settings[key], raw[key], unit]);
      if (group.dataset.reading !== signature) {
        group.children[2].replaceWith(readings(control, settings[key], raw[key], unit));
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
        b.onclick = () => this.controls.focus(control);
        group.append(b);
      } else if (!adjustable && toggle) {
        toggle.remove();
      }
    }
    this.place();
    const signature = JSON.stringify([settings, raw, d.setback_events, unit]);
    if (signature !== this.readingSignature) {
      this.instruments.replaceChildren(gatewayReadings(settings, raw, d.setback_events, unit));
      this.extra.replaceChildren();
      facts(this.extra, "Other gateway settings", Object.fromEntries(Object.entries(settings)
        .filter(([k]) => !readingKeys.has(k) && !(k in this.bindings))));
      facts(this.extra, "Raw gateway values", raw, true);
      this.readingSignature = signature;
    }
  }
}
