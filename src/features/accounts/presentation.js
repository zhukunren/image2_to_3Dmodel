/**
 * Escape untrusted account metadata before it is interpolated into the
 * account table markup. Keep this helper independent from the DOM so it can
 * be exercised by contract tests and reused by future account views.
 */
export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

export function maskToken(token) {
  const value = String(token || "");
  if (value.length <= 10) return "••••••••";
  return `${value.slice(0, 6)}••••••${value.slice(-4)}`;
}

export function formatQuota(account = {}) {
  if (account.imageQuotaUnknown) return "未知";
  if (account.type === "Pro" || account.type === "ProLite") return "无限";
  return String(Math.max(0, Number(account.quota) || 0));
}

export function formatRelativeTime(isoTime, now = Date.now()) {
  if (!isoTime) return "--";
  const date = new Date(isoTime);
  const value = date.getTime();
  if (!Number.isFinite(value)) return "--";
  const delta = value - now;
  if (delta <= 0) return "可用";
  const minutes = Math.ceil(delta / 60000);
  if (minutes < 60) return `${minutes} 分钟后`;
  const hours = Math.ceil(minutes / 60);
  if (hours < 24) return `${hours} 小时后`;
  return `${Math.ceil(hours / 24)} 天后`;
}

export function formatLastUsed(isoTime) {
  if (!isoTime) return "--";
  const date = new Date(isoTime);
  if (!Number.isFinite(date.getTime())) return "--";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

export function statusClass(status) {
  return {
    "正常": "status-ok",
    "限流": "status-limited",
    "异常": "status-error",
    "禁用": "status-disabled",
  }[status] || "status-disabled";
}

export function normalizeApiEndpoint(value) {
  try {
    const url = new URL(String(value || "").trim());
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return "";
    return url.toString().replace(/\/$/, "");
  } catch {
    return "";
  }
}

