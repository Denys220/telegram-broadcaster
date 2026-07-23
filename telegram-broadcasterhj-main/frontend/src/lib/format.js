/**
 * Pure helpers used across UI components.
 */

/** Discard phone segments — keep only Name + DOB. Accept | , tab , or 2+ spaces. */
export function stripPhones(line) {
  let parts;
  if (line.includes("|")) parts = line.split("|");
  else if (line.includes("\t")) parts = line.split("\t");
  else if (line.includes(",")) parts = line.split(",");
  else parts = line.split(/\s{2,}/);
  return parts.slice(0, 2).map((s) => s.trim()).filter(Boolean).join(" | ");
}

/** Two-character initials or first letter for the account avatar. */
export function accountInitials(a) {
  if (!a) return "•";
  if (a.me?.first_name) return (a.me.first_name[0] || "").toUpperCase();
  return (a.phone || "?").replace("+", "").slice(-2);
}

/** Human label for an account (name if available, phone otherwise). */
export function accountDisplayName(a) {
  if (!a) return "";
  if (a.me) {
    const full = `${a.me.first_name || ""} ${a.me.last_name || ""}`.trim();
    return full || a.phone;
  }
  return a.phone;
}

/** Sub-label for an account (username / phone / hint). */
export function accountDisplayHint(a) {
  if (!a) return "";
  if (!a.authorized) return "требуется вход";
  return a.me?.username ? "@" + a.me.username : a.phone;
}

/** Map a log level to its Tailwind-ish class. */
export function logLevelClass(level) {
  if (level === "ok") return "log-ok";
  if (level === "error") return "log-err";
  if (level === "warn") return "log-warn";
  return "log-info";
}

/** Stable-enough key for a log entry (timestamp + message + index tie-breaker). */
export function logKey(entry, index) {
  return `${entry.t}-${entry.level}-${index}`;
}
