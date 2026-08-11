import { createConfiguredRequest } from "./client-request.js";

export class Sub2APIUnavailableError extends Error {
  constructor() {
    super("Sub2API service is not configured");
    this.name = "Sub2APIUnavailableError";
    this.code = "sub2api_not_configured";
  }
}

function getConfiguration() {
  const config = {
    ...(window.IMAGE2_STUDIO_CONFIG || {}),
    ...(window.IMAGE2_STUDIO_RUNTIME_CONFIG || {}),
  };
  // This URL must resolve to the trusted IMAGE2 API adapter, never to a remote Sub2API server.
  const baseUrl = String(config.sub2apiAdapterBaseUrl || config.accountPoolBaseUrl || "").replace(/\/$/, "");
  return {
    baseUrl,
    getAccessToken: typeof config.getAccessToken === "function" ? config.getAccessToken : () => window.image2Auth?.getAccessToken?.() || window.__image2AccessToken || "",
  };
}

const request = createConfiguredRequest({
  getConfiguration,
  unavailableError: Sub2APIUnavailableError,
  errorCode: "sub2api_request_failed",
  errorMessage: "Sub2API 请求失败",
});

function normalizeImportJob(value) {
  if (!value || typeof value !== "object") return null;
  return {
    job_id: String(value.job_id || ""),
    status: ["pending", "running", "completed", "failed"].includes(value.status) ? value.status : "pending",
    created_at: String(value.created_at || ""),
    updated_at: String(value.updated_at || ""),
    total: Math.max(0, Number(value.total) || 0),
    completed: Math.max(0, Number(value.completed) || 0),
    added: Math.max(0, Number(value.added) || 0),
    skipped: Math.max(0, Number(value.skipped) || 0),
    refreshed: Math.max(0, Number(value.refreshed) || 0),
    failed: Math.max(0, Number(value.failed) || 0),
    errors: Array.isArray(value.errors) ? value.errors.map((item) => ({ name: String(item?.name || ""), error: String(item?.error || "") })) : [],
  };
}

function normalizeText(value) {
  return String(value ?? "").trim();
}

function normalizeServer(value) {
  return {
    id: normalizeText(value?.id),
    name: normalizeText(value?.name),
    base_url: normalizeText(value?.base_url),
    email: normalizeText(value?.email),
    has_api_key: Boolean(value?.has_api_key),
    group_id: normalizeText(value?.group_id),
    import_job: normalizeImportJob(value?.import_job),
  };
}

function normalizeRemoteAccount(value) {
  return {
    id: normalizeText(value?.id),
    name: normalizeText(value?.name),
    email: normalizeText(value?.email),
    plan_type: normalizeText(value?.plan_type),
    status: normalizeText(value?.status),
    expires_at: normalizeText(value?.expires_at),
    has_refresh_token: Boolean(value?.has_refresh_token),
  };
}

export const sub2apiClient = {
  get isAvailable() {
    return Boolean(getConfiguration().baseUrl);
  },

  async listServers() {
    const response = await request("/api/sub2api/servers");
    return { servers: (response.servers || []).map(normalizeServer) };
  },

  async createServer(payload) {
    const response = await request("/api/sub2api/servers", { method: "POST", body: JSON.stringify(payload) });
    return { server: normalizeServer(response.server), servers: (response.servers || []).map(normalizeServer) };
  },

  async updateServer(serverId, updates) {
    const response = await request(`/api/sub2api/servers/${encodeURIComponent(serverId)}`, { method: "POST", body: JSON.stringify(updates) });
    return { server: normalizeServer(response.server), servers: (response.servers || []).map(normalizeServer) };
  },

  async deleteServer(serverId) {
    const response = await request(`/api/sub2api/servers/${encodeURIComponent(serverId)}`, { method: "DELETE" });
    return { servers: (response.servers || []).map(normalizeServer) };
  },

  async listGroups(serverId) {
    const response = await request(`/api/sub2api/servers/${encodeURIComponent(serverId)}/groups`);
    return {
      groups: (response.groups || []).map((group) => ({
        id: normalizeText(group?.id),
        name: normalizeText(group?.name),
        description: normalizeText(group?.description),
        platform: normalizeText(group?.platform),
        status: normalizeText(group?.status),
        account_count: Math.max(0, Number(group?.account_count) || 0),
        active_account_count: Math.max(0, Number(group?.active_account_count) || 0),
      })),
    };
  },

  async listAccounts(serverId) {
    const response = await request(`/api/sub2api/servers/${encodeURIComponent(serverId)}/accounts`);
    return { accounts: (response.accounts || []).map(normalizeRemoteAccount) };
  },

  async startImport(serverId, accountIds) {
    const response = await request(`/api/sub2api/servers/${encodeURIComponent(serverId)}/import`, {
      method: "POST",
      body: JSON.stringify({ account_ids: accountIds }),
    });
    return { import_job: normalizeImportJob(response.import_job) };
  },

  async getImportJob(serverId) {
    const response = await request(`/api/sub2api/servers/${encodeURIComponent(serverId)}/import`);
    return { import_job: normalizeImportJob(response.import_job) };
  },
};
