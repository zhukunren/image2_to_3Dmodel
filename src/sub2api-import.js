import { sub2apiClient, Sub2APIUnavailableError } from "./api/sub2api-client.js";

const POLL_BASE_DELAY_MS = 1500;
const POLL_MAX_DELAY_MS = 12000;
const LARGE_IMPORT_THRESHOLD = 25;

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatTime(value) {
  if (!value) return "--";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "--";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function isRunningJob(job) {
  return job?.status === "pending" || job?.status === "running";
}

function isTerminalJob(job) {
  return job?.status === "completed" || job?.status === "failed";
}

function isRunningStatus(status) {
  return status === "pending" || status === "running";
}

function getJobKey(server, job) {
  return String(job?.job_id || `${server.id}:${job?.created_at || job?.updated_at || "unknown"}`);
}

function jobStatusLabel(status) {
  return {
    pending: "等待开始",
    running: "正在导入",
    completed: "导入完成",
    failed: "导入失败",
  }[status] || "状态未知";
}

function isSupportedBaseUrl(value) {
  try {
    const url = new URL(value);
    return (url.protocol === "http:" || url.protocol === "https:") && !url.username && !url.password;
  } catch {
    return false;
  }
}

function accountHealth(account) {
  if (!account.has_refresh_token) {
    return { state: "attention", label: "缺少刷新令牌" };
  }

  const expiry = account.expires_at ? new Date(account.expires_at) : null;
  if (expiry && Number.isFinite(expiry.getTime()) && expiry.getTime() <= Date.now()) {
    return { state: "attention", label: "凭据已过期" };
  }

  const status = String(account.status || "").trim().toLowerCase();
  const unavailableMarkers = ["disabled", "inactive", "error", "invalid", "expired", "banned", "禁用", "异常", "失效"];
  if (status && unavailableMarkers.some((marker) => status.includes(marker))) {
    return { state: "attention", label: "远端状态需核验" };
  }

  return { state: "ready", label: "可优先导入" };
}

function safeErrorCategory(value) {
  const message = String(value || "").toLowerCase();
  if (message.includes("remote_authorization_failed")) return "远端授权失败";
  if (message.includes("remote_request_timed_out")) return "远端请求超时";
  if (message.includes("remote_account_missing_credentials")) return "远端账号缺少可用凭据";
  if (message.includes("remote_account_not_found")) return "远端账号已不存在";
  if (message.includes("401") || message.includes("403") || message.includes("auth") || message.includes("login")) return "远端授权失败";
  if (message.includes("timeout") || message.includes("timed out")) return "远端请求超时";
  if (message.includes("access_token") || message.includes("access token") || message.includes("credential")) return "远端账号缺少可用凭据";
  if (message.includes("404")) return "远端账号已不存在";
  return "远端账号未能导入";
}

export function createSub2APIImportController({ onImportCompleted, showToast }) {
  const importDialog = document.querySelector("#importAccountsDialog");
  const tokenPanel = document.querySelector("#tokenImportPanel");
  const sub2apiPanel = document.querySelector("#sub2apiImportPanel");
  const unavailable = document.querySelector("#sub2apiUnavailable");
  const serverList = document.querySelector("#sub2apiServerList");
  const connectionDialog = document.querySelector("#sub2apiConnectionDialog");
  const accountDialog = document.querySelector("#sub2apiAccountsDialog");
  const groupList = document.querySelector("#sub2apiGroups");
  const rows = document.querySelector("#sub2apiAccountRows");

  const state = {
    mode: "token",
    servers: [],
    isLoadingServers: false,
    editingServerId: null,
    originalAuthMode: "password",
    authMode: "password",
    groups: [],
    browserServerId: null,
    remoteAccounts: [],
    remoteAccountsLoaded: false,
    remoteAccountLoadError: false,
    selectedAccountIds: new Set(),
    accountQuery: "",
    accountHealthFilter: "ready",
    accountPage: 1,
    accountPageSize: 50,
    loadingAccountsServerId: null,
    isLoadingRemoteAccounts: false,
    isStartingImport: false,
    browserRequestId: 0,
    returnToImport: false,
    hasHydratedServers: false,
    jobStatusById: new Map(),
    startedJobIds: new Set(),
    handledTerminalJobIds: new Set(),
    pollTimer: null,
    pollFailures: 0,
    pollError: false,
  };

  function getServer(id) {
    return state.servers.find((server) => server.id === id) || null;
  }

  function clearPolling() {
    if (!state.pollTimer) return;
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  function pollingDelay() {
    return Math.min(POLL_MAX_DELAY_MS, POLL_BASE_DELAY_MS * (2 ** Math.min(state.pollFailures, 3)));
  }

  function schedulePolling({ delay } = {}) {
    if (!state.servers.some((server) => isRunningJob(server.import_job))) {
      clearPolling();
      return;
    }
    if (state.pollTimer) return;
    state.pollTimer = window.setTimeout(() => {
      state.pollTimer = null;
      void loadServers({ silent: true, fromPoll: true });
    }, delay ?? pollingDelay());
  }

  function setImportMode(mode) {
    state.mode = mode;
    tokenPanel.hidden = mode !== "token";
    sub2apiPanel.hidden = mode !== "sub2api";
    document.querySelectorAll("[data-import-mode]").forEach((button) => {
      const isActive = button.dataset.importMode === mode;
      button.classList.toggle("is-active", isActive);
      button.setAttribute("aria-selected", String(isActive));
      button.tabIndex = isActive ? 0 : -1;
    });
    if (mode === "sub2api") void loadServers();
  }

  function showUnavailable() {
    clearPolling();
    unavailable.hidden = false;
    serverList.innerHTML = "";
  }

  function clearUnavailable() {
    unavailable.hidden = true;
  }

  function renderJob(server, job) {
    const progress = job.total ? Math.round((job.completed / job.total) * 100) : 0;
    const terminal = isTerminalJob(job);
    const details = terminal
      ? `<details class="sub2api-job-result" ${job.failed > 0 ? "open" : ""}><summary>任务结果</summary><dl><div><dt>已处理</dt><dd>${job.completed}/${job.total}</dd></div><div><dt>新增</dt><dd>${job.added}</dd></div><div><dt>已存在</dt><dd>${job.skipped}</dd></div><div><dt>刷新</dt><dd>${job.refreshed}</dd></div><div><dt>未完成</dt><dd>${job.failed}</dd></div></dl>${job.failed > 0 ? `<ul>${job.errors.slice(-3).map((error) => `<li>${escapeHtml(error.name || "远端账号")}：${safeErrorCategory(error.error)}</li>`).join("")}</ul>` : ""}</details>`
      : "";
    const pollingNotice = state.pollError && isRunningJob(job)
      ? '<small class="sub2api-poll-notice">状态暂时不可达，正在自动重试。</small>'
      : "";
    return `<div class="sub2api-job is-${escapeHtml(job.status)}"><div class="sub2api-job-heading"><strong>${jobStatusLabel(job.status)}</strong><span>更新于 ${formatTime(job.updated_at)}</span></div><span class="sub2api-job-summary">已处理 ${job.completed}/${job.total} · 新增 ${job.added} · 已存在 ${job.skipped} · 刷新 ${job.refreshed} · 未完成 ${job.failed}</span><span class="sub2api-job-progress"><i style="width:${Math.min(100, Math.max(0, progress))}%"></i></span>${pollingNotice}${details}</div>`;
  }

  function renderServers() {
    const openButton = document.querySelector("#openSub2apiConnection");
    const refreshButton = document.querySelector("#refreshSub2apiServers");
    openButton.disabled = !sub2apiClient.isAvailable || state.isLoadingServers;
    refreshButton.disabled = !sub2apiClient.isAvailable || state.isLoadingServers;
    if (!sub2apiClient.isAvailable) {
      showUnavailable();
      return;
    }
    clearUnavailable();
    if (state.isLoadingServers && state.servers.length === 0) {
      serverList.innerHTML = '<div class="sub2api-loading">正在读取 Sub2API 连接...</div>';
      return;
    }
    if (state.servers.length === 0) {
      serverList.innerHTML = '<div class="sub2api-empty"><span class="mini-icon icon-plug" aria-hidden="true"></span><strong>尚未添加连接</strong><small>添加后可同步远端 OpenAI OAuth 账号。</small></div>';
      return;
    }
    serverList.innerHTML = state.servers.map((server) => {
      const job = server.import_job;
      const isLoadingAccounts = state.loadingAccountsServerId === server.id;
      const isConnectionLocked = isRunningJob(job) || Boolean(state.loadingAccountsServerId);
      const jobMarkup = job ? renderJob(server, job) : "";
      return `<article class="sub2api-server" data-sub2api-server-id="${escapeHtml(server.id)}"><div class="sub2api-server-main"><div><strong>${escapeHtml(server.name || server.base_url)}</strong><span>${escapeHtml(server.base_url)}${server.group_id ? ` · 分组 ${escapeHtml(server.group_id)}` : " · 全部分组"}</span></div><em>${server.has_api_key ? "API Key" : "密码"}</em></div><div class="sub2api-server-actions"><button type="button" class="table-action" data-sub2api-action="browse" data-sub2api-server-id="${escapeHtml(server.id)}" ${isConnectionLocked ? "disabled" : ""}>${isLoadingAccounts ? "读取中..." : "同步账号"}</button><button type="button" class="row-icon-button" data-sub2api-action="edit" data-sub2api-server-id="${escapeHtml(server.id)}" aria-label="编辑连接" title="编辑连接" ${isConnectionLocked ? "disabled" : ""}>✎</button><button type="button" class="row-icon-button is-danger" data-sub2api-action="delete" data-sub2api-server-id="${escapeHtml(server.id)}" aria-label="删除连接" title="删除连接" ${isConnectionLocked ? "disabled" : ""}>x</button></div>${jobMarkup}</article>`;
    }).join("");
  }

  function reportTerminalJobs(events) {
    const completed = events.filter(({ job }) => job.status === "completed");
    const failed = events.filter(({ job }) => job.status === "failed");
    const added = completed.reduce((total, { job }) => total + job.added, 0);
    const unfinished = completed.reduce((total, { job }) => total + job.failed, 0) + failed.reduce((total, { job }) => total + job.failed, 0);
    let message = "";
    if (completed.length && failed.length) {
      message = `Sub2API 导入任务已结束：新增 ${added} 个，${unfinished} 个账号未完成，正在同步号池。`;
    } else if (completed.length) {
      message = unfinished > 0
        ? `Sub2API 导入已完成：新增 ${added} 个，${unfinished} 个账号未完成，正在同步号池。`
        : `Sub2API 导入已完成：新增 ${added} 个，正在同步号池。`;
    } else {
      message = "Sub2API 导入未取得可用账号，请检查连接和远端账号状态。";
    }
    showToast(message);
    void Promise.resolve(onImportCompleted()).catch(() => {});
  }

  function reconcileJobs(nextServers) {
    const isFirstHydration = !state.hasHydratedServers;
    const terminalEvents = [];
    const nextJobStatusById = new Map();
    nextServers.forEach((server) => {
      const job = server.import_job;
      if (!job) return;
      const key = getJobKey(server, job);
      const previousStatus = state.jobStatusById.get(key);
      nextJobStatusById.set(key, job.status);
      const transitionedToTerminal = isRunningStatus(previousStatus) && isTerminalJob(job);
      const startedOnThisPage = state.startedJobIds.has(key);
      if (isTerminalJob(job) && !state.handledTerminalJobIds.has(key) && (startedOnThisPage || (!isFirstHydration && transitionedToTerminal))) {
        state.handledTerminalJobIds.add(key);
        state.startedJobIds.delete(key);
        terminalEvents.push({ server, job });
      }
    });
    state.jobStatusById = nextJobStatusById;
    state.hasHydratedServers = true;
    state.servers = nextServers;
    if (terminalEvents.length > 0) reportTerminalJobs(terminalEvents);
    schedulePolling();
  }

  async function loadServers({ silent = false, fromPoll = false } = {}) {
    if (!sub2apiClient.isAvailable) {
      renderServers();
      return;
    }
    if (state.isLoadingServers) {
      if (fromPoll) schedulePolling({ delay: pollingDelay() });
      return;
    }
    if (!fromPoll) clearPolling();
    state.isLoadingServers = true;
    renderServers();
    try {
      const response = await sub2apiClient.listServers();
      state.pollFailures = 0;
      state.pollError = false;
      reconcileJobs(response.servers);
    } catch (error) {
      if (state.servers.some((server) => isRunningJob(server.import_job))) {
        state.pollFailures += 1;
        state.pollError = true;
        schedulePolling({ delay: pollingDelay() });
      }
      if (!(error instanceof Sub2APIUnavailableError) && !silent) {
        showToast("无法读取 Sub2API 连接，请检查管理员 API 配置。 ");
      }
    } finally {
      state.isLoadingServers = false;
      renderServers();
    }
  }

  function resetConnectionForm() {
    state.editingServerId = null;
    state.originalAuthMode = "password";
    state.authMode = "password";
    state.groups = [];
    document.querySelector("#sub2apiConnectionTitle").textContent = "添加 Sub2API 连接";
    document.querySelector("#sub2apiName").value = "";
    document.querySelector("#sub2apiBaseUrl").value = "";
    document.querySelector("#sub2apiEmail").value = "";
    document.querySelector("#sub2apiPassword").value = "";
    document.querySelector("#sub2apiApiKey").value = "";
    document.querySelector("#sub2apiGroupId").value = "";
    document.querySelector("#fetchSub2apiGroups").disabled = true;
    groupList.hidden = true;
    groupList.innerHTML = "";
    setAuthMode("password");
  }

  function setAuthMode(mode) {
    state.authMode = mode;
    document.querySelectorAll("[data-sub2api-auth]").forEach((button) => {
      const isActive = button.dataset.sub2apiAuth === mode;
      button.classList.toggle("is-active", isActive);
      button.setAttribute("aria-selected", String(isActive));
      button.tabIndex = isActive ? 0 : -1;
    });
    document.querySelector("#sub2apiPasswordFields").hidden = mode !== "password";
    document.querySelector("#sub2apiApiKeyFields").hidden = mode !== "api-key";
  }

  function openConnectionDialog(server = null) {
    state.returnToImport = true;
    if (importDialog.open) importDialog.close();
    resetConnectionForm();
    if (server) {
      state.editingServerId = server.id;
      state.originalAuthMode = server.has_api_key ? "api-key" : "password";
      document.querySelector("#sub2apiConnectionTitle").textContent = "编辑 Sub2API 连接";
      document.querySelector("#sub2apiName").value = server.name;
      document.querySelector("#sub2apiBaseUrl").value = server.base_url;
      document.querySelector("#sub2apiEmail").value = server.email;
      document.querySelector("#sub2apiGroupId").value = server.group_id;
      document.querySelector("#fetchSub2apiGroups").disabled = false;
      setAuthMode(state.originalAuthMode);
    }
    if (!connectionDialog.open) connectionDialog.showModal();
  }

  function clearConnectionSecrets() {
    document.querySelector("#sub2apiPassword").value = "";
    document.querySelector("#sub2apiApiKey").value = "";
  }

  async function saveConnection() {
    const server = state.editingServerId ? getServer(state.editingServerId) : null;
    const name = document.querySelector("#sub2apiName").value.trim();
    const baseUrl = document.querySelector("#sub2apiBaseUrl").value.trim();
    const email = document.querySelector("#sub2apiEmail").value.trim();
    const password = document.querySelector("#sub2apiPassword").value;
    const apiKey = document.querySelector("#sub2apiApiKey").value;
    const groupId = document.querySelector("#sub2apiGroupId").value.trim();
    if (!isSupportedBaseUrl(baseUrl)) {
      showToast("请输入有效的 http:// 或 https:// Sub2API 服务地址。 ");
      return;
    }
    if (!server && state.authMode === "password" && (!email || !password)) {
      showToast("新建密码连接时必须填写管理员邮箱和密码。 ");
      return;
    }
    if (server && state.authMode === "password" && !email) {
      showToast("密码认证连接必须保留管理员邮箱。 ");
      return;
    }
    if (!server && state.authMode === "api-key" && !apiKey) {
      showToast("新建 API Key 连接时必须填写 Admin API Key。 ");
      return;
    }
    if (server && state.authMode !== state.originalAuthMode) {
      if (state.authMode === "password" && (!email || !password)) {
        showToast("切换到密码认证时必须填写管理员邮箱和密码。 ");
        return;
      }
      if (state.authMode === "api-key" && !apiKey) {
        showToast("切换到 API Key 认证时必须填写 Admin API Key。 ");
        return;
      }
    }
    const saveButton = document.querySelector("#saveSub2apiConnection");
    saveButton.disabled = true;
    saveButton.textContent = "保存中...";
    try {
      if (!server) {
        const response = await sub2apiClient.createServer({
          name: name || baseUrl,
          base_url: baseUrl,
          email: state.authMode === "password" ? email : "",
          password: state.authMode === "password" ? password : "",
          api_key: state.authMode === "api-key" ? apiKey : "",
          group_id: groupId,
        });
        reconcileJobs(response.servers);
        showToast("Sub2API 连接已添加。 ");
      } else {
        const updates = { name: name || baseUrl, base_url: baseUrl, group_id: groupId };
        if (state.authMode === "password") {
          updates.email = email;
          updates.api_key = "";
          if (password) updates.password = password;
        }
        if (state.authMode === "api-key" && (apiKey || state.authMode !== state.originalAuthMode)) {
          updates.email = "";
          updates.password = "";
          updates.api_key = apiKey;
        }
        const response = await sub2apiClient.updateServer(server.id, updates);
        reconcileJobs(response.servers);
        showToast("Sub2API 连接已更新。 ");
      }
      connectionDialog.close();
    } catch {
      showToast("连接未保存，请检查地址、管理员凭据和服务端配置。 ");
    } finally {
      clearConnectionSecrets();
      saveButton.disabled = false;
      saveButton.textContent = "保存连接";
      renderServers();
    }
  }

  async function fetchGroups() {
    const server = state.editingServerId ? getServer(state.editingServerId) : null;
    if (!server) {
      showToast("请先保存连接，再读取远端分组。 ");
      return;
    }
    const button = document.querySelector("#fetchSub2apiGroups");
    button.disabled = true;
    button.textContent = "读取中...";
    try {
      const response = await sub2apiClient.listGroups(server.id);
      state.groups = response.groups;
      groupList.hidden = false;
      const selectedGroupId = document.querySelector("#sub2apiGroupId").value.trim();
      groupList.innerHTML = response.groups.length
        ? response.groups.map((group) => `<button type="button" data-sub2api-group-id="${escapeHtml(group.id)}" ${selectedGroupId === group.id ? "class=\"is-selected\"" : ""}><strong>${escapeHtml(group.name || group.id)}</strong><span>${group.active_account_count}/${group.account_count} 可用</span></button>`).join("")
        : "<span>远端没有可用分组。</span>";
      showToast(response.groups.length ? `已读取 ${response.groups.length} 个分组。` : "远端没有可用分组。 ");
    } catch {
      showToast("读取分组失败，请检查 Sub2API 连接。 ");
    } finally {
      button.disabled = false;
      button.textContent = "读取分组";
    }
  }

  function filteredRemoteAccounts() {
    const query = state.accountQuery.trim().toLowerCase();
    return state.remoteAccounts.filter((account) => {
      const health = accountHealth(account);
      if (state.accountHealthFilter === "ready" && health.state !== "ready") return false;
      if (state.accountHealthFilter === "with-refresh" && !account.has_refresh_token) return false;
      if (state.accountHealthFilter === "attention" && health.state !== "attention") return false;
      return !query || [account.email, account.name, account.plan_type, account.status, account.id]
        .some((value) => String(value || "").toLowerCase().includes(query));
    });
  }

  function normalizeRemoteAccounts(accounts) {
    const ids = new Set();
    return accounts.filter((account) => {
      if (!account.id || ids.has(account.id)) return false;
      ids.add(account.id);
      return true;
    });
  }

  function replaceRemoteAccounts(accounts, { resetSelection }) {
    state.remoteAccounts = normalizeRemoteAccounts(accounts);
    const availableIds = new Set(state.remoteAccounts.map((account) => account.id));
    state.selectedAccountIds = resetSelection
      ? new Set()
      : new Set([...state.selectedAccountIds].filter((id) => availableIds.has(id)));
    state.accountPage = 1;
  }

  function renderRemoteAccounts() {
    const selectAll = document.querySelector("#selectAllSub2apiAccounts");
    const startButton = document.querySelector("#startSub2apiImport");
    const refreshButton = document.querySelector("#refreshSub2apiAccounts");
    const visibleRange = document.querySelector("#sub2apiVisibleRange");

    if (state.isLoadingRemoteAccounts) {
      selectAll.checked = false;
      selectAll.indeterminate = false;
      selectAll.disabled = true;
      refreshButton.disabled = true;
      startButton.disabled = true;
      document.querySelector("#sub2apiSelectedCount").textContent = `已选 ${state.selectedAccountIds.size} 个`;
      visibleRange.textContent = "正在读取远端账号...";
      rows.innerHTML = '<div class="sub2api-loading">正在读取远端 OpenAI OAuth 账号...</div>';
      document.querySelector("#sub2apiBrowserPagination").hidden = true;
      return;
    }

    const filtered = filteredRemoteAccounts();
    const pageCount = Math.max(1, Math.ceil(filtered.length / state.accountPageSize));
    state.accountPage = Math.min(state.accountPage, pageCount);
    const start = (state.accountPage - 1) * state.accountPageSize;
    const current = filtered.slice(start, start + state.accountPageSize);
    const allSelected = filtered.length > 0 && filtered.every((account) => state.selectedAccountIds.has(account.id));
    selectAll.checked = allSelected;
    selectAll.indeterminate = !allSelected && filtered.some((account) => state.selectedAccountIds.has(account.id));
    selectAll.disabled = filtered.length === 0;
    refreshButton.disabled = !state.browserServerId;
    startButton.disabled = state.selectedAccountIds.size === 0 || state.isStartingImport;
    document.querySelector("#sub2apiSelectedCount").textContent = `已选 ${state.selectedAccountIds.size} 个`;
    visibleRange.textContent = filtered.length ? `显示 ${start + 1}-${Math.min(start + state.accountPageSize, filtered.length)} / ${filtered.length}` : "没有匹配账号";
    rows.innerHTML = current.length
      ? current.map((account) => {
        const health = accountHealth(account);
        return `<label class="sub2api-account-row ${health.state === "attention" ? "needs-attention" : ""}"><input type="checkbox" data-sub2api-account-id="${escapeHtml(account.id)}" ${state.selectedAccountIds.has(account.id) ? "checked" : ""} /><span class="remote-account-identity"><strong>${escapeHtml(account.email || account.name || account.id)}</strong><small>${escapeHtml(account.name || account.id)} · 到期 ${escapeHtml(formatTime(account.expires_at))} · ${escapeHtml(health.label)}</small></span><em class="remote-account-plan">${escapeHtml(account.plan_type || "--")}</em><em class="remote-account-status">${escapeHtml(account.status || "未标注")}</em><em class="remote-account-refresh ${account.has_refresh_token ? "is-available" : "is-missing"}">${account.has_refresh_token ? "可用" : "缺失"}</em></label>`;
      }).join("")
      : `<div class="sub2api-empty">${state.remoteAccountLoadError ? "远端账号暂时无法读取，请刷新后重试。" : "没有匹配的远端账号。"}</div>`;
    document.querySelector("#sub2apiBrowserPagination").hidden = filtered.length <= state.accountPageSize;
    document.querySelector("#sub2apiBrowserPaginationText").textContent = `${state.accountPage} / ${pageCount}`;
    document.querySelector("#previousSub2apiPage").disabled = state.accountPage <= 1;
    document.querySelector("#nextSub2apiPage").disabled = state.accountPage >= pageCount;
  }

  async function loadRemoteAccounts({ resetSelection = false } = {}) {
    const server = getServer(state.browserServerId);
    if (!server || state.isLoadingRemoteAccounts) return;
    const requestId = state.browserRequestId + 1;
    state.browserRequestId = requestId;
    state.loadingAccountsServerId = server.id;
    state.isLoadingRemoteAccounts = true;
    state.remoteAccountLoadError = false;
    renderServers();
    renderRemoteAccounts();
    try {
      const response = await sub2apiClient.listAccounts(server.id);
      if (requestId !== state.browserRequestId || state.browserServerId !== server.id || !accountDialog.open) return;
      replaceRemoteAccounts(response.accounts, { resetSelection });
      state.remoteAccountsLoaded = true;
      document.querySelector("#sub2apiBrowserServer").textContent = `${server.name || server.base_url} · 共 ${state.remoteAccounts.length} 个 OpenAI OAuth 账号`;
    } catch {
      if (requestId !== state.browserRequestId) return;
      state.remoteAccountLoadError = true;
      showToast("远端账号读取失败，请检查连接与管理员权限。 ");
    } finally {
      if (requestId === state.browserRequestId) {
        state.loadingAccountsServerId = null;
        state.isLoadingRemoteAccounts = false;
        renderServers();
        if (accountDialog.open) renderRemoteAccounts();
      }
    }
  }

  async function browseAccounts(server) {
    if (state.loadingAccountsServerId || isRunningJob(server.import_job)) return;
    state.returnToImport = true;
    state.browserServerId = server.id;
    state.remoteAccounts = [];
    state.remoteAccountsLoaded = false;
    state.remoteAccountLoadError = false;
    state.selectedAccountIds = new Set();
    state.accountQuery = "";
    state.accountHealthFilter = "ready";
    state.accountPage = 1;
    document.querySelector("#sub2apiAccountSearch").value = "";
    document.querySelector("#sub2apiAccountHealthFilter").value = "ready";
    document.querySelector("#sub2apiBrowserServer").textContent = `${server.name || server.base_url} · 正在读取远端账号`;
    if (importDialog.open) importDialog.close();
    if (!accountDialog.open) accountDialog.showModal();
    await loadRemoteAccounts({ resetSelection: true });
  }

  async function refreshRemoteAccounts() {
    if (!state.browserServerId || state.isLoadingRemoteAccounts) return;
    await loadRemoteAccounts({ resetSelection: false });
  }

  async function startImport() {
    const server = getServer(state.browserServerId);
    const selectedAccounts = state.remoteAccounts.filter((account) => state.selectedAccountIds.has(account.id));
    state.selectedAccountIds = new Set(selectedAccounts.map((account) => account.id));
    if (!server || selectedAccounts.length === 0) {
      showToast("请先选择至少一个远端账号。 ");
      renderRemoteAccounts();
      return;
    }
    const attentionCount = selectedAccounts.filter((account) => accountHealth(account).state === "attention").length;
    if (selectedAccounts.length >= LARGE_IMPORT_THRESHOLD || attentionCount > 0) {
      const warning = attentionCount > 0 ? `其中 ${attentionCount} 个账号需要核验，` : "";
      if (!window.confirm(`${warning}即将提交 ${selectedAccounts.length} 个远端账号进行异步导入。确认继续吗？`)) return;
    }
    const button = document.querySelector("#startSub2apiImport");
    state.isStartingImport = true;
    button.disabled = true;
    button.textContent = "正在启动...";
    try {
      const response = await sub2apiClient.startImport(server.id, selectedAccounts.map((account) => account.id));
      const job = response.import_job;
      state.pollFailures = 0;
      state.pollError = false;
      if (job) state.startedJobIds.add(getJobKey(server, job));
      reconcileJobs(state.servers.map((item) => item.id === server.id ? { ...item, import_job: job } : item));
      state.returnToImport = false;
      if (accountDialog.open) accountDialog.close();
      if (!isTerminalJob(job)) showToast("Sub2API 导入任务已启动，可在导入方式中查看进度。 ");
    } catch {
      showToast("导入任务未启动，请检查远端账号状态和服务端日志。 ");
    } finally {
      state.isStartingImport = false;
      button.disabled = false;
      button.textContent = "开始导入";
      renderServers();
    }
  }

  function deleteServer(server) {
    if (isRunningJob(server.import_job) || state.loadingAccountsServerId) {
      showToast("导入或读取远端账号时不能修改连接。 ");
      return;
    }
    if (!window.confirm(`确定删除连接“${server.name || server.base_url}”吗？不会删除已经导入到本地号池的账号。`)) return;
    void sub2apiClient.deleteServer(server.id)
      .then((response) => {
        reconcileJobs(response.servers);
        renderServers();
        showToast("Sub2API 连接已删除。 ");
      })
      .catch(() => showToast("连接删除失败，请检查管理员权限。 "));
  }

  function activateNeighboringTab(event, selector, callback) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const tabs = [...document.querySelectorAll(selector)];
    const current = tabs.indexOf(event.currentTarget);
    if (current < 0) return;
    event.preventDefault();
    const nextIndex = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (current + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    tabs[nextIndex].focus();
    callback(tabs[nextIndex].dataset.importMode || tabs[nextIndex].dataset.sub2apiAuth);
  }

  function bindEvents() {
    document.querySelectorAll("[data-import-mode]").forEach((button) => {
      button.addEventListener("click", () => setImportMode(button.dataset.importMode));
      button.addEventListener("keydown", (event) => activateNeighboringTab(event, "[data-import-mode]", setImportMode));
    });
    document.querySelector("#openSub2apiConnection").addEventListener("click", () => openConnectionDialog());
    document.querySelector("#refreshSub2apiServers").addEventListener("click", () => void loadServers());
    document.querySelectorAll("[data-sub2api-auth]").forEach((button) => {
      button.addEventListener("click", () => setAuthMode(button.dataset.sub2apiAuth));
      button.addEventListener("keydown", (event) => activateNeighboringTab(event, "[data-sub2api-auth]", setAuthMode));
    });
    document.querySelector("#saveSub2apiConnection").addEventListener("click", saveConnection);
    document.querySelector("#fetchSub2apiGroups").addEventListener("click", fetchGroups);
    document.querySelector("#sub2apiAccountSearch").addEventListener("input", (event) => {
      state.accountQuery = event.target.value;
      state.accountPage = 1;
      renderRemoteAccounts();
    });
    document.querySelector("#sub2apiAccountHealthFilter").addEventListener("change", (event) => {
      state.accountHealthFilter = event.target.value;
      state.accountPage = 1;
      renderRemoteAccounts();
    });
    document.querySelector("#refreshSub2apiAccounts").addEventListener("click", () => void refreshRemoteAccounts());
    document.querySelector("#selectAllSub2apiAccounts").addEventListener("change", (event) => {
      filteredRemoteAccounts().forEach((account) => {
        if (event.target.checked) state.selectedAccountIds.add(account.id);
        else state.selectedAccountIds.delete(account.id);
      });
      renderRemoteAccounts();
    });
    document.querySelector("#startSub2apiImport").addEventListener("click", startImport);
    document.querySelector("#previousSub2apiPage").addEventListener("click", () => {
      state.accountPage = Math.max(1, state.accountPage - 1);
      renderRemoteAccounts();
    });
    document.querySelector("#nextSub2apiPage").addEventListener("click", () => {
      const pageCount = Math.max(1, Math.ceil(filteredRemoteAccounts().length / state.accountPageSize));
      state.accountPage = Math.min(pageCount, state.accountPage + 1);
      renderRemoteAccounts();
    });
    serverList.addEventListener("click", (event) => {
      const action = event.target.closest("[data-sub2api-action]");
      if (!action) return;
      const server = getServer(action.dataset.sub2apiServerId);
      if (!server) return;
      if (isRunningJob(server.import_job) || state.loadingAccountsServerId) {
        showToast("导入或读取远端账号时不能修改连接。 ");
        return;
      }
      if (action.dataset.sub2apiAction === "browse") void browseAccounts(server);
      if (action.dataset.sub2apiAction === "edit") openConnectionDialog(server);
      if (action.dataset.sub2apiAction === "delete") deleteServer(server);
    });
    groupList.addEventListener("click", (event) => {
      const group = event.target.closest("[data-sub2api-group-id]");
      if (!group) return;
      document.querySelector("#sub2apiGroupId").value = group.dataset.sub2apiGroupId;
      groupList.querySelectorAll("button").forEach((button) => button.classList.toggle("is-selected", button === group));
    });
    rows.addEventListener("change", (event) => {
      const checkbox = event.target.closest("[data-sub2api-account-id]");
      if (!checkbox) return;
      if (checkbox.checked) state.selectedAccountIds.add(checkbox.dataset.sub2apiAccountId);
      else state.selectedAccountIds.delete(checkbox.dataset.sub2apiAccountId);
      renderRemoteAccounts();
    });
    connectionDialog.addEventListener("close", () => {
      clearConnectionSecrets();
      if (state.returnToImport) {
        if (!importDialog.open) importDialog.showModal();
        setImportMode("sub2api");
      }
    });
    accountDialog.addEventListener("close", () => {
      state.browserRequestId += 1;
      state.loadingAccountsServerId = null;
      state.isLoadingRemoteAccounts = false;
      renderServers();
      if (state.returnToImport) {
        if (!importDialog.open) importDialog.showModal();
        setImportMode("sub2api");
      }
    });
    window.addEventListener("beforeunload", clearPolling);
  }

  bindEvents();
  renderServers();

  return {
    setImportMode,
    loadServers,
  };
}
