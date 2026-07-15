// Simple sliding-window rate limiter (in-memory, resets on restart)
const uploads = new Map(); // ip -> array of timestamps
const WINDOW_MS = 60 * 60 * 1000; // 1 hour
const MAX_UPLOADS = 10;

function canUpload(ip) {
  const now = Date.now();
  const history = uploads.get(ip) || [];
  const recent = history.filter(t => now - t < WINDOW_MS);
  if (recent.length >= MAX_UPLOADS) return false;
  recent.push(now);
  uploads.set(ip, recent);
  return true;
}

function remaining(ip) {
  const now = Date.now();
  const history = uploads.get(ip) || [];
  const recent = history.filter(t => now - t < WINDOW_MS);
  return Math.max(0, MAX_UPLOADS - recent.length);
}

module.exports = { canUpload, remaining };
