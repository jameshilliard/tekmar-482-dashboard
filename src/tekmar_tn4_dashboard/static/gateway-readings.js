import { temperatureNumber } from "./temperature.js";
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const present = Number.isFinite;
const climates = {heat: "Heating", cool: "Cooling", idle: "Idle"};
const periods = {wake_4: "Wake", unocc_4: "Unoccupied", occ_4: "Occupied", sleep_4: "Sleep",
  occ_2: "Occupied", unocc_2: "Unoccupied", away: "Away", current: "Current"};
const cycles = {2: ["occ_2", "unocc_2"], 4: ["wake_4", "unocc_4", "occ_4", "sleep_4"]};
export const readingKeys = new Set(["current_temperature", "current_floor_temperature",
  "relative_humidity", "active_demand", "setback_state"]);
export const periodName = key => periods[key] ?? key;

function tile(label, icon) {
  const section = el("section", "gateway-metric"), heading = el("h4", "", label);
  const img = el("img", "icon-image");
  img.src = "/static/icons/" + icon + ".svg";
  img.alt = "";
  heading.prepend(img);
  section.setAttribute("aria-label", label);
  section.append(heading);
  return section;
}
function valueLine(tile, value, unit, other) {
  const line = el("div", "metric-line");
  line.append(el("strong", value == null ? "metric-missing" : "metric-value", value ?? "Not reported"));
  if (unit) line.append(el("span", "metric-unit", unit));
  if (other) line.append(el("small", "metric-alternate", other));
  tile.append(line);
}
function strip(section, choices, current, labels) {
  const track = el("div", "reading-states");
  for (const key of choices) {
    const part = el("span", "", labels[key]);
    if (key === current) part.setAttribute("aria-current", "true");
    track.append(part);
  }
  section.append(track);
}
function temperature(label, icon, reading, target, targetName, unit) {
  const t = tile(label, icon), scaleUnit = unit === "C" ? "°C" : "°F";
  const value = present(reading?.fahrenheit) ? temperatureNumber(reading.fahrenheit, unit) : null;
  valueLine(t, present(value) ? value.toFixed(1) : null, present(value) ? scaleUnit : "",
    !unit && present(reading?.celsius) ? reading.celsius.toFixed(1) + " °C" : "");
  const set = present(target?.fahrenheit) ? temperatureNumber(target.fahrenheit, unit) : null;
  if (present(value) && present(set)) {
    const scale = el("div", "temperature-scale");
    scale.setAttribute("aria-hidden", "true");
    // Fit the two observations. The drawn scale is not a device operating limit.
    const lo = Math.floor((Math.min(value, set) - 1) / 5) * 5, hi = Math.ceil((Math.max(value, set) + 1) / 5) * 5;
    for (const [kind, n] of [["target-mark", set], ["measured-mark", value]]) {
      const mark = el("i", kind);
      mark.style.left = (100 * (n - lo) / (hi - lo)) + "%";
      scale.append(mark);
    }
    const caption = el("small", "target-caption", targetName + " target " + set.toFixed(1) + " " + scaleUnit);
    caption.title = "Dot: measured temperature. Tick: target. Scale: " + lo + " to " + hi + " " + scaleUnit + ".";
    t.append(scale, caption);
  }
  return t;
}
function named(v, known) {
  return known[v?.name] ?? (v == null ? null : "Unknown" + (v.raw == null ? "" : " (" + v.raw + ")"));
}

export function gatewayReadings(settings, raw, events, unit) {
  const band = el("section", "gateway-readings"), grid = el("div", "gateway-instruments");
  band.setAttribute("aria-label", "Gateway readings");
  band.append(el("h3", "", "Gateway readings"), grid);
  const has = key => key in settings || key in raw;
  const demand = settings.active_demand?.name, mode = settings.mode_setting?.name;
  const side = [demand, mode].find(key => key === "heat" || key === "cool");
  if (has("current_temperature"))
    grid.append(temperature("Room temperature", "thermometer", settings.current_temperature,
      side ? settings[side + "_setpoints"]?.current : null, side === "heat" ? "Heat" : "Cool", unit));
  if (has("current_floor_temperature"))
    grid.append(temperature("Floor temperature", "layers", settings.current_floor_temperature, settings.slab_setpoints?.current, "Floor", unit));
  if (has("relative_humidity")) {
    const t = tile("Relative humidity", "droplets"), rh = settings.relative_humidity;
    valueLine(t, present(rh) ? rh : null, present(rh) ? "%" : "");
    if (present(rh) && rh >= 0 && rh <= 100) {
      const meter = el("meter", "humidity-meter");
      meter.min = 0; meter.max = 100; meter.value = rh;
      meter.setAttribute("aria-label", "Relative humidity");
      meter.setAttribute("aria-valuetext", rh + "%");
      t.append(meter);
    }
    grid.append(t);
  }
  if (has("active_demand")) {
    const t = tile("Active demand", demand === "heat" ? "flame" : demand === "cool" ? "snowflake" : "audio-waveform");
    t.dataset.demand = Object.hasOwn(climates, demand) ? demand : "unknown";
    valueLine(t, named(settings.active_demand, climates));
    strip(t, ["idle", "heat", "cool"], demand, {idle: "Idle", heat: "Heat", cool: "Cool"});
    grid.append(t);
  }
  if (has("setback_state") || events != null) {
    const t = tile("Setback period", "calendar-clock");
    valueLine(t, named(settings.setback_state, periods));
    if (cycles[events]) strip(t, cycles[events], settings.setback_state?.name, periods);
    if (events != null)
      t.append(el("small", "metric-note", events === 0 ? "No scheduled events reported" : events + " scheduled events reported"));
    grid.append(t);
  }
  if (!grid.childElementCount) band.append(el("p", "meta", "No gateway readings reported."));
  return band;
}
