// Distance on the ground, the same haversine as the server (server/areas.py distance_m), so the
// app's "within 100 m" check agrees with the server's. No React here.
const R_EARTH_M = 6371000;
const rad = (deg) => (deg * Math.PI) / 180;

// Metres between two points given in degrees.
export function distanceM(lat1, lng1, lat2, lng2) {
  const p1 = rad(lat1), p2 = rad(lat2);
  const dp = p2 - p1;
  const dl = rad(lng2 - lng1);
  const a = Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
  return 2 * R_EARTH_M * Math.asin(Math.sqrt(Math.min(1, a))); // rounding can push a past 1 at the antipode
}
