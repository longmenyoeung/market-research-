// Pure helpers for the economic-calendar countdown. Mirrors backend status windows.
export const BLACKOUT_BEFORE_SECONDS = 30 * 60;
export const BLACKOUT_AFTER_SECONDS = 15 * 60;

export function secondsUntil(timestampMs, nowMs = Date.now()) {
  return Math.floor((Number(timestampMs) - nowMs) / 1000);
}

export function eventStatus(timestampMs, nowMs = Date.now()) {
  const s = secondsUntil(timestampMs, nowMs);
  if (s > BLACKOUT_BEFORE_SECONDS) return 'UPCOMING';
  if (s >= -BLACKOUT_AFTER_SECONDS) return 'BLACKOUT';
  return 'RELEASED';
}

export function formatCountdown(seconds) {
  if (!Number.isFinite(seconds)) return '—';
  const sign = seconds < 0 ? '+' : '';
  let rest = Math.abs(Math.trunc(seconds));
  const days = Math.floor(rest / 86400); rest %= 86400;
  const hours = Math.floor(rest / 3600); rest %= 3600;
  const minutes = Math.floor(rest / 60);
  const secs = rest % 60;
  const pad = v => String(v).padStart(2, '0');
  const clock = `${pad(hours)}:${pad(minutes)}:${pad(secs)}`;
  return `${sign}${days ? `${days}d ` : ''}${clock}`;
}

export function statusTone(status) {
  return status === 'BLACKOUT' ? 'negative' : status === 'RELEASED' ? 'positive' : '';
}

export function requirementsSummary(checklist) {
  const items = Array.isArray(checklist) ? checklist : [];
  return `${items.filter(c => c.passed).length}/${items.length || 5}`;
}
