// Wire values and write choices keep their original units. Convert only for display.
export function temperatureNumber(fahrenheit, unit) {
  return unit === "C" ? (fahrenheit - 32) / 1.8 : fahrenheit;
}
export function temperatureText(fahrenheit, unit, compact = false) {
  if (!Number.isFinite(fahrenheit)) return "—";
  return temperatureNumber(fahrenheit, unit).toFixed(1) + (compact ? "°" : " °") + (unit === "C" ? "C" : "F");
}
export function settingTemperature(celsius, unit) {
  const f = celsius * 1.8 + 32;
  return unit ? temperatureText(f, unit) : celsius + " °C / " + temperatureText(f, "F");
}
