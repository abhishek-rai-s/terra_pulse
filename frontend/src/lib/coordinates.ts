type CoordinateSearch = { lat: number; lon: number } | { error: string } | null;

const number = "(?:\\d+(?:\\.\\d*)?|\\.\\d+)";
const component = (directions: string) =>
  `(?:[${directions}]\\s*)?[+-]?${number}(?:\\s*°(?:\\s*${number}\\s*['′](?:\\s*${number}\\s*["″]?)?)?)?\\s*[${directions}]?`;
const pairPattern = new RegExp(`^(${component("NS")})\\s*(?:,\\s*|\\s+)(${component("EW")})$`, "i");
const componentPattern = new RegExp(
  `^\\s*([NSEW])?\\s*([+-]?)(${number})(?:\\s*°(?:\\s*(${number})\\s*['′](?:\\s*(${number})\\s*["″]?)?)?)?\\s*([NSEW])?\\s*$`, "i",
);
const formatError = "Enter coordinates as latitude, longitude in decimal degrees or degrees, minutes and seconds.";
const rangeError = "Enter latitude between -85.05112878 and 85.05112878 and longitude between -180 and 180.";

function parseComponent(input: string): number | null {
  const match = input.match(componentPattern);
  if (!match) return null;
  const [, prefix, sign, degreesText, minutesText, secondsText, suffix] = match;
  const direction = (prefix || suffix || "").toUpperCase();
  if (prefix && suffix) return null;
  const degrees = Number(degreesText), minutes = Number(minutesText ?? 0), seconds = Number(secondsText ?? 0);
  if (minutes >= 60 || seconds >= 60 ||
      (minutesText != null && !Number.isInteger(degrees)) ||
      (secondsText != null && !Number.isInteger(minutes))) return null;
  const negativeDirection = direction === "S" || direction === "W";
  if ((sign === "-" && direction && !negativeDirection) || (sign === "+" && negativeDirection)) return null;
  const magnitude = degrees + minutes / 60 + seconds / 3600;
  return sign === "-" || negativeDirection ? -magnitude : magnitude;
}

export function parseCoordinateSearch(query: string): CoordinateSearch {
  const normalized = query.trim().replace(/[‘’]/g, "'").replace(/[“”]/g, "\"").replace(/º/g, "°");
  const match = normalized.match(pairPattern);
  if (!match) {
    const coordinateCharacters = /^[\d+\-.,\s°'"′″NSEW]+$/i.test(normalized);
    return (/\d/.test(normalized) && (/[°′″]/.test(normalized) ||
      (coordinateCharacters && (/[,NSEW]/i.test(normalized) || /\d\s+[+-]?\d/.test(normalized))))) ? { error: formatError } : null;
  }
  const lat = parseComponent(match[1]), lon = parseComponent(match[2]);
  if (lat == null || lon == null) return { error: formatError };
  if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 85.05112878 || Math.abs(lon) > 180) {
    return { error: rangeError };
  }
  return { lat, lon };
}
