import { createConfiguredRequest } from "./client-request.js";

let localAccounts = null;

const sleep = (milliseconds) => new Promise((resolve) => window.setTimeout(resolve, milliseconds));

function createDemoAccounts() {
  const now = Date.now();
  return [
    { id: "acc_demo_01", access_token: "demo_access_token_01f7c2", type: "Pro", status: "正常", quota: 18, email: "studio-pro-01@example.test", restoreAt: null, success: 42, fail: 1, lastUsedAt: new Date(now - 1000 * 60 * 8).toISOString() },
    { id: "acc_demo_02", access_token: "demo_access_token_02a9d8", type: "Plus", status: "正常", quota: 12, email: "studio-plus-02@example.test", restoreAt: null, success: 29, fail: 0, lastUsedAt: new Date(now - 1000 * 60 * 23).toISOString() },
    { id: "acc_demo_03", access_token: "demo_access_token_03e4b1", type: "Free", status: "限流", quota: 0, email: "studio-free-03@example.test", restoreAt: new Date(now + 1000 * 60 * 45).toISOString(), success: 14, fail: 3, lastUsedAt: new Date(now - 1000 * 60 * 71).toISOString() },
    { id: "acc_demo_04", access_token: "demo_access_token_04c6fa", type: "Team", status: "正常", quota: 36, email: "studio-team-04@example.test", restoreAt: null, success: 67, fail: 2, lastUsedAt: new Date(now - 1000 * 60 * 4).toISOString() },
    { id: "acc_demo_05", access_token: "demo_access_token_05d2b5", type: "Free", status: "异常", quota: 0, email: "studio-free-05@example.test", restoreAt: null, success: 6, fail: 11, lastUsedAt: new Date(now - 1000 * 60 * 122).toISOString() },
    { id: "acc_demo_06", access_token: "demo_access_token_06c8ee", type: "ProLite", status: "正常", quota: 24, email: "studio-pro-06@example.test", restoreAt: null, success: 55, fail: 0, lastUsedAt: new Date(now - 1000 * 60 * 52).toISOString() },
    { id: "acc_demo_07", access_token: "demo_access_token_07b3dd", type: "Plus", status: "禁用", quota: 0, email: "studio-plus-07@example.test", restoreAt: null, success: 9, fail: 4, lastUsedAt: new Date(now - 1000 * 60 * 318).toISOString() },
    { id: "acc_demo_08", access_token: "demo_access_token_08f1ac", type: "Free", status: "正常", quota: 4, email: "studio-free-08@example.test", restoreAt: null, success: 11, fail: 1, lastUsedAt: new Date(now - 1000 * 60 * 37).toISOString() },
  ];
}

function normalizeAccount(input) {
  const value = input && typeof input === "object" ? input : {};
  return {
    id: String(value.id || crypto.randomUUID()),
    access_token: String(value.access_token || ""),
    type: ["Free", "Plus", "ProLite", "Pro", "Team"].includes(value.type) ? value.type : "Free",
    status: ["正常", "限流", "异常", "禁用"].includes(value.status) ? value.status : "正常",
    quota: Math.max(0, Number(value.quota) || 0),
    imageQuotaUnknown: Boolean(value.imageQuotaUnknown ?? value.image_quota_unknown),
    email: value.email ? String(value.email) : null,
    restoreAt: value.restoreAt || value.restore_at || null,
    success: Math.max(0, Number(value.success) || 0),
    fail: Math.max(0, Number(value.fail) || 0),
    lastUsedAt: value.lastUsedAt || value.last_used_at || null,
  };
}

function readLocalAccounts() {
  if (!localAccounts) {
    localAccounts = createDemoAccounts().map(normalizeAccount);
  }
  return localAccounts.map(normalizeAccount);
}

function writeLocalAccounts(accounts) {
  // Demo mode deliberately stays in memory: imported Token values never persist in browser storage.
  localAccounts = accounts.map(normalizeAccount);
}

function getConfig() {
  const config = {
    ...(window.IMAGE2_STUDIO_CONFIG || {}),
    ...(window.IMAGE2_STUDIO_RUNTIME_CONFIG || {}),
  };
  const baseUrl = String(config.accountPoolBaseUrl || "").replace(/\/$/, "");
  return {
    baseUrl,
    getAccessToken: typeof config.getAccessToken === "function" ? config.getAccessToken : () => window.image2Auth?.getAccessToken?.() || window.__image2AccessToken || "",
  };
}

const remoteRequest = createConfiguredRequest({
  getConfiguration: getConfig,
  onMissing: () => null,
  errorCode: "account_pool_request_failed",
  errorMessage: "账号池请求失败",
});

function parseTokens(rawInput) {
  const raw = String(rawInput || "").trim();
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    const tokens = [];
    const seen = new Set();
    const addToken = (candidate) => {
      if (typeof candidate !== "string" || !candidate.trim() || seen.has(candidate.trim())) return;
      seen.add(candidate.trim());
      tokens.push(candidate.trim());
    };
    const collect = (value) => {
      if (!value || typeof value !== "object") return;
      if (Array.isArray(value)) {
        value.forEach((child) => typeof child === "string" ? addToken(child) : collect(child));
        return;
      }
      for (const key of ["access_token", "accessToken", "token"]) {
        addToken(value[key]);
      }
      Object.values(value).forEach((child) => {
        if (child && typeof child === "object") collect(child);
      });
    };
    if (typeof parsed === "string") {
      addToken(parsed);
    } else {
      collect(parsed);
    }
    if (tokens.length > 0) return tokens;
  } catch {
    // Plain text input is the normal import path.
  }
  return raw
    .split(/[\r\n,]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function localCreateAccounts(tokens) {
  const accounts = readLocalAccounts();
  const knownTokens = new Set(accounts.map((account) => account.access_token));
  const uniqueTokens = tokens.filter((token) => !knownTokens.has(token));
  const created = uniqueTokens.map((token, index) => normalizeAccount({
    id: crypto.randomUUID(),
    access_token: token,
    type: "Free",
    status: "正常",
    quota: 0,
    email: `imported-${String(accounts.length + index + 1).padStart(3, "0")}@local.test`,
    restoreAt: null,
    success: 0,
    fail: 0,
    lastUsedAt: null,
  }));
  const next = [...created, ...accounts];
  writeLocalAccounts(next);
  return { items: next, added: created.length, skipped: tokens.length - created.length };
}

function localDeleteAccounts(tokens) {
  const tokenSet = new Set(tokens);
  const before = readLocalAccounts();
  const items = before.filter((account) => !tokenSet.has(account.access_token) && !tokenSet.has(account.id));
  writeLocalAccounts(items);
  return { items, removed: before.length - items.length };
}

function localRefreshAccounts(tokens) {
  const tokenSet = new Set(tokens);
  const now = Date.now();
  const items = readLocalAccounts().map((account) => {
    if (!tokenSet.has(account.access_token) && !tokenSet.has(account.id)) return account;
    const isRateLimited = account.status === "限流" && account.restoreAt && new Date(account.restoreAt).getTime() > now;
    return {
      ...account,
      status: isRateLimited ? "限流" : account.status === "异常" ? "异常" : "正常",
      quota: isRateLimited || account.status === "异常" || account.status === "禁用" ? 0 : Math.max(account.quota, Math.floor(Math.random() * 25) + 1),
      lastUsedAt: new Date(now).toISOString(),
    };
  });
  writeLocalAccounts(items);
  return { items, refreshed: tokens.length, errors: [] };
}

function localUpdateAccount(accessToken, updates) {
  const items = readLocalAccounts().map((account) => account.access_token === accessToken || account.id === accessToken ? normalizeAccount({ ...account, ...updates }) : account);
  const item = items.find((account) => account.access_token === accessToken || account.id === accessToken);
  if (!item) throw new Error("未找到待更新账号");
  writeLocalAccounts(items);
  return { item, items };
}

export const accountPoolClient = {
  get isRemote() {
    return Boolean(getConfig().baseUrl);
  },

  async list() {
    const remote = await remoteRequest("/api/accounts");
    if (remote) return { items: (remote.items || []).map(normalizeAccount), source: "remote" };
    await sleep(180);
    return { items: readLocalAccounts(), source: "local" };
  },

  async verifyAdmin() {
    const remote = await remoteRequest("/api/me");
    if (!remote) return { item: null, source: "local" };
    const item = remote.item && typeof remote.item === "object" ? remote.item : {};
    if (item.role !== "admin") {
      const error = new Error("当前凭据没有管理员权限");
      error.code = "admin_required";
      throw error;
    }
    return { item, source: "remote" };
  },

  async create(rawInput) {
    const tokens = parseTokens(rawInput);
    if (tokens.length === 0) throw new Error("请至少输入一个 Token");
    const remote = await remoteRequest("/api/accounts", { method: "POST", body: JSON.stringify({ tokens }) });
    if (remote) return { ...remote, items: (remote.items || []).map(normalizeAccount), source: "remote" };
    await sleep(250);
    return { ...localCreateAccounts(tokens), source: "local" };
  },

  async remove(tokens) {
    if (!tokens.length) return { items: readLocalAccounts(), removed: 0, source: "local" };
    const remote = await remoteRequest("/api/accounts", { method: "DELETE", body: JSON.stringify({ account_ids: tokens, ids: tokens, tokens }) });
    if (remote) return { ...remote, items: (remote.items || []).map(normalizeAccount), source: "remote" };
    await sleep(200);
    return { ...localDeleteAccounts(tokens), source: "local" };
  },

  async refresh(tokens) {
    if (!tokens.length) return { items: readLocalAccounts(), refreshed: 0, errors: [], source: "local" };
    const remote = await remoteRequest("/api/accounts/refresh", { method: "POST", body: JSON.stringify({ account_ids: tokens, ids: tokens, access_tokens: tokens }) });
    if (remote) return { ...remote, items: (remote.items || []).map(normalizeAccount), source: "remote" };
    await sleep(420);
    return { ...localRefreshAccounts(tokens), source: "local" };
  },

  async update(accessToken, updates) {
    const remote = await remoteRequest("/api/accounts/update", {
      method: "POST",
      body: JSON.stringify({ account_id: accessToken, id: accessToken, access_token: accessToken, ...updates }),
    });
    if (remote) return { ...remote, item: normalizeAccount(remote.item), items: (remote.items || []).map(normalizeAccount), source: "remote" };
    await sleep(180);
    return { ...localUpdateAccount(accessToken, updates), source: "local" };
  },
};
