import { temperatureText } from "./temperature.js";
// Preserve nested protocol structure while keeping every value in one column.
const slots = ["Wake", "Unoccupied", "Occupied", "Sleep", "Away"];
const title = (key) =>
  String(key)
    .replaceAll("_", " ")
    .replace(/^./, (c) => c.toUpperCase());
export function supportedCapabilities(flags) {
  const supported = Object.keys(flags || {}).filter(key => flags[key] === true);
  if (!supported.length) return null;
  const section = document.createElement("section"), heading = document.createElement("h3"),
    list = document.createElement("ul");
  section.setAttribute("aria-label", "Capabilities");
  heading.textContent = "Capabilities";
  list.className = "capability-list";
  for (const key of supported) {
    const item = document.createElement("li");
    const icon = document.createElement("img");
    const symbol = {heat_setpoint: "flame", cool_setpoint: "snowflake", slab_setpoint: "layers",
      slab_setpoint_alt: "layers", fan_percent: "fan", humidity_set_max: "droplets",
      humidity_set_min: "droplets", relative_humidity: "droplets"}[key] ?? "sliders-horizontal";
    icon.className = "icon-image"; icon.alt = ""; icon.src = "/static/icons/" + symbol + ".svg";
    item.append(icon, document.createTextNode(title(key)));
    list.append(item);
  }
  section.append(heading, list);
  return section;
}
export function scalar(value, unit) {
  if (value == null) return "Not reported";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value !== "object") return String(value).replaceAll("_", " ");
  if (value.fahrenheit != null && value.celsius != null)
    return (
      (unit ? temperatureText(value.fahrenheit, unit) : temperatureText(value.fahrenheit, "F") +
        " / " + temperatureText(value.fahrenheit, "C")) +
      (value.raw != null ? " (raw " + value.raw + ")" : "")
    );
  return null;
}

// Technical fields stay grouped by source. Numeric register values retain both
// radix representations without implying an encoding width or byte order.
export function fieldDiagram(values, raw = false) {
  const root = document.createElement("div");
  root.className = "tech-diagram";
  function draw(obj, parent) {
    const cells = document.createElement("div");
    cells.className = "tech-fields";
    const groups = [];
    for (const [key, v] of Object.entries(obj)) {
      const text = scalar(v);
      if (text == null && Object.keys(v).length) {
        groups.push([key, v]);
        continue;
      }
      const field = document.createElement("div"), label = document.createElement("small"),
        result = document.createElement("strong");
      field.className = "tech-field"; label.textContent = title(key);
      result.textContent = raw && Number.isSafeInteger(v) && v >= 0 ? "0x" + v.toString(16).toUpperCase() : text ?? "Not reported";
      field.append(label, result);
      if (raw && Number.isSafeInteger(v) && v >= 0) {
        const dec = document.createElement("small"); dec.textContent = v + " dec"; field.append(dec);
      }
      cells.append(field);
    }
    if (cells.childElementCount) parent.append(cells);
    for (const [key, child] of groups) {
      const group = document.createElement("section"), heading = document.createElement("h4");
      group.className = "tech-group"; heading.textContent = title(key); group.append(heading);
      draw(child, group); parent.append(group);
    }
  }
  draw(values, root);
  return root;
}
export function parameters(values) {
  const table = document.createElement("table");
  table.className = "parameters";
  const columns = document.createElement("colgroup");
  columns.append(document.createElement("col"), document.createElement("col"));
  table.append(columns);
  function visit(obj, path = [], parent = "", owner = null) {
    const body = table.createTBody(),
      groups = [];
    const entries = Object.entries(obj);
    for (const [key, value] of entries) {
      const name = Array.isArray(obj)
        ? parent === "slots" && Number(key) < slots.length
          ? slots[key]
          : value?.target
            ? title(value.target)
            : "Item " + (Number(key) + 1)
        : title(key);
      let printed = scalar(value);
      if (
        parent === "slots" &&
        typeof value === "number" &&
        ["heat", "cool", "floor"].includes(owner?.target)
      ) {
        printed =
          value > 0 && value < 255
            ? ((value / 2) * 1.8 + 32).toFixed(1) +
              " °F / " +
              (value / 2).toFixed(1) +
              " °C (raw " +
              value +
              ")"
            : "Unavailable (raw " + value + ")";
      }
      if (printed === null && Object.keys(value).length) {
        groups.push([value, [...path, name], key]);
        continue;
      }
      const row = body.insertRow(),
        label = document.createElement("th");
      label.scope = "row";
      label.textContent = name;
      const cell = document.createElement("td");
      cell.textContent = printed ?? "Not reported";
      row.append(label, cell);
    }
    if (body.rows.length && path.length) {
      const row = body.insertRow(0),
        heading = document.createElement("th");
      heading.colSpan = 2;
      heading.scope = "rowgroup";
      row.className = "parameter-group";
      heading.textContent = path.join(" › ");
      row.append(heading);
    }
    if (!body.rows.length) body.remove();
    for (const [child, trail, name] of groups) visit(child, trail, name, obj);
  }
  visit(values);
  return table;
}

export function thermostatSummary(settings = {}, peer = {}) {
  const summary = [];
  const mode = settings.mode_setting?.name?.toLowerCase();
  if (mode) summary.push(title(mode));
  const targets = [
    ["heat", "Heat"],
    ["cool", "Cool"],
    ["slab", "Floor"],
  ];
  for (const [key, name] of targets) {
    const reading = settings[key + "_setpoints"]?.current?.fahrenheit;
    if (
      reading != null &&
      (mode == null ||
        !["heat", "cool", "off"].includes(mode) ||
        mode === key ||
        (key === "slab" && mode === "heat"))
    )
      summary.push(name + " target " + temperatureText(reading, peer?.display_unit));
  }
  const demand = settings.active_demand?.name;
  if (demand) summary.push(title(demand));
  else if (peer.calling != null)
    summary.push(peer.calling ? "Calling" : "Idle");
  return summary;
}
