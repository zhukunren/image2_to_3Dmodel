import {
  createAccountsFeature,
  escapeHtml,
  formatLastUsed,
  formatQuota,
  formatRelativeTime,
  maskToken,
  normalizeApiEndpoint,
  statusClass,
} from "./features/accounts/index.js";
import { createSub2APIImportController } from "./sub2api-import.js";

const accountsFeature = createAccountsFeature();

const tableBody = document.querySelector("#accountTableBody");
const emptyState = document.querySelector("#emptyAccountState");
const sourceTitle = document.querySelector("#accountSourceTitle");
const sourceCopy = document.querySelector("#accountSourceCopy");
const accountCount = document.querySelector("#accountCount");
const toast = document.querySelector("#accountToast");
const importDialog = document.querySelector("#importAccountsDialog");
const editDialog = document.querySelector("#editAccountDialog");
const contractDialog = document.querySelector("#accountContractDialog");
const connectionDialog = document.querySelector("#accountConnectionDialog");

let runtimeAccessToken = "";

const state = {
  accounts: [],
  source: "local",
  selectedIds: new Set(),
  search: "",
  type: "all",
  status: "all",
  page: 1,
  pageSize: 10,
  editingId: null,
  busy: false,
  toastTimer: null,
};

function filteredAccounts() {
  const search = state.search.trim().toLowerCase();
  return state.accounts.filter((account) => {
    if (state.type !== "all" && account.type !== state.type) return false;
    if (state.status !== "all" && account.status !== state.status) return false;
    if (!search) return true;
    return [account.email, account.access_token, account.type, account.status]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(search));
  });
}

function visibleRows() {
  const rows = filteredAccounts();
  const pageCount = Math.max(1, Math.ceil(rows.length / state.pageSize));
  state.page = Math.min(state.page, pageCount);
  const start = (state.page - 1) * state.pageSize;
  return { rows, current: rows.slice(start, start + state.pageSize), pageCount, start };
}

function accountById(id) {
  return state.accounts.find((account) => account.id === id) || null;
}

function selectedAccounts() {
  return state.accounts.filter((account) => state.selectedIds.has(account.id));
}

function showToast(message) {
  window.clearTimeout(state.toastTimer);
  toast.textContent = message;
  toast.classList.add("is-visible");
  state.toastTimer = window.setTimeout(() => toast.classList.remove("is-visible"), 3600);
}

function getStudioConfig() {
  return {
    ...(window.IMAGE2_STUDIO_CONFIG || {}),
    ...(window.IMAGE2_STUDIO_RUNTIME_CONFIG || {}),
  };
}

function setConnectionStatus(message, tone = "") {
  const status = document.querySelector("#accountConnectionStatus");
  status.textContent = message;
  status.classList.toggle("is-success", tone === "success");
  status.classList.toggle("is-error", tone === "error");
}

function setConnectionDialogBusy(value) {
  document.querySelector("#saveAccountConnectionButton").disabled = value;
  document.querySelector("#clearAccountConnectionButton").disabled = value;
  connectionDialog.querySelector(".close-dialog").disabled = value;
}

function openConnectionDialog() {
  const config = getStudioConfig();
  const isTemporary = Boolean(window.IMAGE2_STUDIO_RUNTIME_CONFIG?.accountPoolBaseUrl);
  document.querySelector("#accountPoolEndpoint").value = String(config.accountPoolBaseUrl || "");
  document.querySelector("#sub2apiAdapterEndpoint").value = String(config.sub2apiAdapterBaseUrl || "");
  document.querySelector("#accountAdminToken").value = "";
  setConnectionStatus(
    isTemporary ? "当前页面正在使用临时管理员连接。" : config.accountPoolBaseUrl ? "检测到页面预配置的管理员接口。" : "尚未连接管理员接口。",
    config.accountPoolBaseUrl ? "success" : "",
  );
  connectionDialog.showModal();
}

async function connectAdministratorApi() {
  const accountPoolBaseUrl = normalizeApiEndpoint(document.querySelector("#accountPoolEndpoint").value);
  const adapterInput = document.querySelector("#sub2apiAdapterEndpoint").value;
  const sub2apiAdapterBaseUrl = adapterInput.trim() ? normalizeApiEndpoint(adapterInput) : accountPoolBaseUrl;
  const typedToken = document.querySelector("#accountAdminToken").value.trim();
  const previousRuntimeConfig = window.IMAGE2_STUDIO_RUNTIME_CONFIG;
  const previousRuntimeToken = runtimeAccessToken;
  const currentConfig = getStudioConfig();
  const existingTokenProvider = typeof currentConfig.getAccessToken === "function";

  if (!accountPoolBaseUrl || !sub2apiAdapterBaseUrl) {
    setConnectionStatus("请输入有效的 http:// 或 https:// 管理员 API 地址。", "error");
    return;
  }
  if (!typedToken && !existingTokenProvider) {
    setConnectionStatus("请输入管理员访问令牌。", "error");
    return;
  }

  const nextRuntimeConfig = { accountPoolBaseUrl, sub2apiAdapterBaseUrl };
  if (typedToken) {
    runtimeAccessToken = typedToken;
    nextRuntimeConfig.getAccessToken = async () => runtimeAccessToken;
  } else if (typeof previousRuntimeConfig?.getAccessToken === "function") {
    nextRuntimeConfig.getAccessToken = previousRuntimeConfig.getAccessToken;
  }

  setConnectionDialogBusy(true);
  setConnectionStatus("正在验证管理员权限...", "");
  window.IMAGE2_STUDIO_RUNTIME_CONFIG = nextRuntimeConfig;
  try {
    const result = await accountsFeature.verifyAdmin();
    await loadAccounts();
    void sub2apiController.loadServers({ silent: true });
    connectionDialog.close();
    showToast(`已连接管理员接口${result.item?.name ? `：${result.item.name}` : ""}。`);
  } catch {
    runtimeAccessToken = previousRuntimeToken;
    if (previousRuntimeConfig) window.IMAGE2_STUDIO_RUNTIME_CONFIG = previousRuntimeConfig;
    else delete window.IMAGE2_STUDIO_RUNTIME_CONFIG;
    setConnectionStatus("连接未验证，请检查地址、管理员令牌和网络。", "error");
  } finally {
    document.querySelector("#accountAdminToken").value = "";
    setConnectionDialogBusy(false);
  }
}

function clearTemporaryConnection() {
  if (!window.IMAGE2_STUDIO_RUNTIME_CONFIG) {
    setConnectionStatus("当前页面没有可清除的临时连接。", "error");
    return;
  }
  runtimeAccessToken = "";
  delete window.IMAGE2_STUDIO_RUNTIME_CONFIG;
  connectionDialog.close();
  void loadAccounts();
  void sub2apiController.loadServers({ silent: true });
  showToast("已清除本页临时连接。 ");
}

const sub2apiController = createSub2APIImportController({
  onImportCompleted: () => loadAccounts({ silent: true }),
  showToast,
});

function showOperationError() {
  // Do not surface upstream bodies here because legacy errors can include raw access tokens.
  showToast("操作未完成，请检查管理员权限、网络连接或服务端日志。 ");
}

function setBusy(value) {
  state.busy = value;
  document.querySelectorAll("#refreshAllButton, #exportAccountsButton, #openImportDialog, #refreshSelectedButton, #deleteAbnormalButton, #deleteSelectedButton").forEach((button) => {
    button.disabled = value || (button.id !== "refreshAllButton" && button.id !== "exportAccountsButton" && button.id !== "openImportDialog" && button.disabled);
  });
  render();
}

function renderMetrics() {
  const summary = state.accounts.reduce((result, account) => {
    result.total += 1;
    if (account.status === "正常") result.normal += 1;
    if (account.status === "限流") result.limited += 1;
    if (account.status === "异常") result.abnormal += 1;
    if (account.status === "禁用") result.disabled += 1;
    if (account.status === "正常" && !account.imageQuotaUnknown) {
      if (account.type === "Pro" || account.type === "ProLite") result.unlimited = true;
      else result.quota += Math.max(0, Number(account.quota) || 0);
    }
    return result;
  }, { total: 0, normal: 0, limited: 0, abnormal: 0, disabled: 0, quota: 0, unlimited: false });

  document.querySelector("#metricTotal").textContent = String(summary.total);
  document.querySelector("#metricNormal").textContent = String(summary.normal);
  document.querySelector("#metricLimited").textContent = String(summary.limited);
  document.querySelector("#metricAbnormal").textContent = String(summary.abnormal);
  document.querySelector("#metricDisabled").textContent = String(summary.disabled);
  document.querySelector("#metricQuota").textContent = summary.unlimited ? "无限" : String(summary.quota);
}

function renderSource() {
  const isRemote = state.source === "remote";
  const isUnavailable = state.source === "unavailable";
  sourceTitle.textContent = isRemote ? "已连接管理员账号池接口" : isUnavailable ? "管理员接口暂不可用" : "本地演示模式";
  sourceCopy.textContent = isRemote
    ? "账号状态来自服务端。Token 在浏览器内存中仅用于当前管理操作。"
    : isUnavailable
      ? "保留上次成功读取的数据；请重新连接或检查管理员 API 配置。"
      : "演示数据仅保留在当前页面内存；导入的 Token 不会写入浏览器存储。";
  document.querySelector("#accountSourceBanner").classList.toggle("is-remote", isRemote);
  document.querySelector("#accountSourceBanner").classList.toggle("is-unavailable", isUnavailable);
  document.querySelector("#sourceRetryButton").hidden = !isUnavailable;
}

function renderBulkActions(currentRows) {
  const selectedCount = state.selectedIds.size;
  const abnormalCount = state.accounts.filter((account) => account.status === "异常").length;
  document.querySelector("#selectedSummary").textContent = selectedCount > 0 ? `已选择 ${selectedCount} 个账户` : "未选择账户";
  document.querySelector("#refreshSelectedButton").disabled = state.busy || selectedCount === 0;
  document.querySelector("#deleteSelectedButton").disabled = state.busy || selectedCount === 0;
  document.querySelector("#deleteAbnormalButton").disabled = state.busy || abnormalCount === 0;
  const selectAll = document.querySelector("#selectAll");
  selectAll.checked = currentRows.length > 0 && currentRows.every((account) => state.selectedIds.has(account.id));
  selectAll.indeterminate = currentRows.some((account) => state.selectedIds.has(account.id)) && !selectAll.checked;
}

function renderTable() {
  const { rows, current, pageCount, start } = visibleRows();
  accountCount.textContent = String(rows.length);
  tableBody.innerHTML = current.map((account) => {
    const id = escapeHtml(account.id);
    const selected = state.selectedIds.has(account.id) ? "checked" : "";
    const quota = formatQuota(account);
    const restore = account.status === "限流" ? formatRelativeTime(account.restoreAt) : "--";
    return `<tr>
      <td class="check-column"><input type="checkbox" data-select-account="${id}" ${selected} aria-label="选择 ${escapeHtml(account.email || "账号")}" /></td>
      <td><div class="token-cell"><code>${escapeHtml(maskToken(account.access_token))}</code><button type="button" class="row-icon-button" data-account-action="copy" data-account-id="${id}" title="复制 Token" aria-label="复制掩码账号对应的 Token">⧉</button></div></td>
      <td><span class="type-badge">${escapeHtml(account.type)}</span></td>
      <td><span class="account-status ${statusClass(account.status)}"><i></i>${escapeHtml(account.status)}</span></td>
      <td><div class="account-email"><strong>${escapeHtml(account.email || "未识别邮箱")}</strong><small>最近使用 ${escapeHtml(formatLastUsed(account.lastUsedAt))}</small></div></td>
      <td><span class="quota-badge ${quota === "无限" ? "is-unlimited" : quota === "未知" ? "is-unknown" : ""}">${escapeHtml(quota)}</span></td>
      <td><span class="restore-time">${escapeHtml(restore)}</span></td>
      <td>${Number(account.success) || 0}</td>
      <td>${Number(account.fail) || 0}</td>
      <td><div class="row-actions"><button type="button" class="row-icon-button" data-account-action="edit" data-account-id="${id}" title="编辑账号" aria-label="编辑账号">✎</button><button type="button" class="row-icon-button" data-account-action="refresh" data-account-id="${id}" title="刷新账号" aria-label="刷新账号">↻</button><button type="button" class="row-icon-button is-danger" data-account-action="delete" data-account-id="${id}" title="删除账号" aria-label="删除账号">x</button></div></td>
    </tr>`;
  }).join("");
  emptyState.hidden = current.length > 0;
  document.querySelector("#paginationCopy").textContent = rows.length === 0 ? "没有可显示的账户" : `显示 ${start + 1}-${Math.min(start + state.pageSize, rows.length)} 条，共 ${rows.length} 条`;
  document.querySelector("#pageIndicator").textContent = `${state.page} / ${pageCount}`;
  document.querySelector("#previousPage").disabled = state.page <= 1;
  document.querySelector("#nextPage").disabled = state.page >= pageCount;
  renderBulkActions(current);
}

function render() {
  renderMetrics();
  renderSource();
  renderTable();
  document.querySelector("#refreshAllButton").disabled = state.busy || state.accounts.length === 0;
  document.querySelector("#openImportDialog").disabled = state.busy;
  document.querySelector("#exportAccountsButton").disabled = state.busy || state.accounts.length === 0;
}

async function loadAccounts({ silent = false } = {}) {
  if (!silent) {
    sourceTitle.textContent = "正在同步账号池";
    sourceCopy.textContent = "请勿关闭当前页面。";
  }
  try {
    const response = await accountsFeature.list();
    state.accounts = response.items;
    state.source = response.source;
    const currentIds = new Set(state.accounts.map((account) => account.id));
    state.selectedIds = new Set([...state.selectedIds].filter((id) => currentIds.has(id)));
    render();
  } catch {
    state.source = accountsFeature.isRemote ? "unavailable" : "local";
    if (!silent) showOperationError();
    render();
  }
}

async function refreshAccounts(accounts) {
  if (!accounts.length || state.busy) return;
  setBusy(true);
  try {
    const response = await accountsFeature.refresh(accounts.map((account) => account.id));
    state.accounts = response.items;
    const currentIds = new Set(state.accounts.map((account) => account.id));
    state.selectedIds = new Set([...state.selectedIds].filter((id) => currentIds.has(id)));
    const errors = Array.isArray(response.errors) ? response.errors.length : 0;
    showToast(errors > 0 ? `刷新完成，其中 ${errors} 个账号未成功同步。` : `已刷新 ${response.refreshed ?? accounts.length} 个账号。`);
  } catch {
    showOperationError();
  } finally {
    setBusy(false);
  }
}

async function deleteAccounts(accounts) {
  if (!accounts.length || state.busy) return;
  const message = accounts.length === 1 ? "确定删除这个账号吗？此操作会移除账号池中的凭据。" : `确定删除选中的 ${accounts.length} 个账号吗？此操作不可撤销。`;
  if (!window.confirm(message)) return;
  setBusy(true);
  try {
    const response = await accountsFeature.remove(accounts.map((account) => account.id));
    state.accounts = response.items;
    const currentIds = new Set(state.accounts.map((account) => account.id));
    state.selectedIds = new Set([...state.selectedIds].filter((id) => currentIds.has(id)));
    showToast(`已移除 ${response.removed ?? accounts.length} 个账号。`);
  } catch {
    showOperationError();
  } finally {
    setBusy(false);
  }
}

async function importAccounts() {
  if (state.busy) return;
  const input = document.querySelector("#tokenInput");
  const raw = input.value;
  if (!raw.trim()) {
    showToast("请粘贴至少一个 Token。 ");
    return;
  }
  const button = document.querySelector("#importAccountsButton");
  button.disabled = true;
  button.textContent = "导入中...";
  try {
    const response = await accountsFeature.create(raw);
    state.accounts = response.items;
    input.value = "";
    importDialog.close();
    showToast(`导入完成：新增 ${response.added || 0} 个，跳过 ${response.skipped || 0} 个。`);
  } catch {
    showOperationError();
  } finally {
    button.disabled = false;
    button.textContent = "导入账号";
    render();
  }
}

function openEditDialog(id) {
  const account = accountById(id);
  if (!account) return;
  state.editingId = id;
  document.querySelector("#editAccountToken").textContent = maskToken(account.access_token);
  document.querySelector("#editType").value = account.type;
  document.querySelector("#editStatus").value = account.status;
  document.querySelector("#editQuota").value = String(Math.max(0, Number(account.quota) || 0));
  editDialog.showModal();
}

async function saveAccount() {
  const account = accountById(state.editingId);
  if (!account || state.busy) return;
  const updates = {
    type: document.querySelector("#editType").value,
    status: document.querySelector("#editStatus").value,
    quota: Math.max(0, Number(document.querySelector("#editQuota").value) || 0),
  };
  const button = document.querySelector("#saveAccountButton");
  button.disabled = true;
  button.textContent = "保存中...";
  try {
    const response = await accountsFeature.update(account.id, updates);
    state.accounts = response.items;
    editDialog.close();
    showToast("账号设置已保存。 ");
  } catch {
    showOperationError();
  } finally {
    button.disabled = false;
    button.textContent = "保存修改";
    render();
  }
}

async function copyToken(id) {
  const account = accountById(id);
  if (!account) return;
  if (!account.access_token) {
    showToast("Token 由服务端安全托管，当前页面不提供复制。 ");
    return;
  }
  if (!window.confirm("即将复制完整 Token 到剪贴板。请确认当前环境安全。")) return;
  try {
    await navigator.clipboard.writeText(account.access_token);
    showToast("Token 已复制到剪贴板。 ");
  } catch {
    showToast("浏览器拒绝访问剪贴板，未复制 Token。 ");
  }
}

function exportMaskedReport() {
  if (!state.accounts.length) return;
  const report = state.accounts.map((account) => ({
    token_masked: maskToken(account.access_token),
    type: account.type,
    status: account.status,
    quota: formatQuota(account),
    email: account.email,
    restore_at: account.restoreAt,
    success: account.success,
    fail: account.fail,
    last_used_at: account.lastUsedAt,
  }));
  const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `image2-account-pool-report-${new Date().toISOString().slice(0, 10)}.json`;
  anchor.click();
  URL.revokeObjectURL(url);
  showToast("已导出掩码账号报告，不包含原始 Token。 ");
}

function bindEvents() {
  document.querySelector("#accountSearch").addEventListener("input", (event) => {
    state.search = event.target.value;
    state.page = 1;
    renderTable();
  });
  document.querySelector("#typeFilter").addEventListener("change", (event) => {
    state.type = event.target.value;
    state.page = 1;
    renderTable();
  });
  document.querySelector("#statusFilter").addEventListener("change", (event) => {
    state.status = event.target.value;
    state.page = 1;
    renderTable();
  });
  document.querySelector("#selectAll").addEventListener("change", (event) => {
    const { current } = visibleRows();
    current.forEach((account) => event.target.checked ? state.selectedIds.add(account.id) : state.selectedIds.delete(account.id));
    renderTable();
  });
  document.querySelector("#refreshAllButton").addEventListener("click", () => refreshAccounts(state.accounts));
  document.querySelector("#connectionSettingsButton").addEventListener("click", openConnectionDialog);
  document.querySelector("#saveAccountConnectionButton").addEventListener("click", () => void connectAdministratorApi());
  document.querySelector("#clearAccountConnectionButton").addEventListener("click", clearTemporaryConnection);
  document.querySelector("#sourceRetryButton").addEventListener("click", () => void loadAccounts());
  document.querySelector("#refreshSelectedButton").addEventListener("click", () => refreshAccounts(selectedAccounts()));
  document.querySelector("#deleteSelectedButton").addEventListener("click", () => deleteAccounts(selectedAccounts()));
  document.querySelector("#deleteAbnormalButton").addEventListener("click", () => deleteAccounts(state.accounts.filter((account) => account.status === "异常")));
  document.querySelector("#openImportDialog").addEventListener("click", () => {
    sub2apiController.setImportMode("token");
    importDialog.showModal();
  });
  document.querySelector("#importAccountsButton").addEventListener("click", importAccounts);
  document.querySelector("#accountImportFile").addEventListener("change", async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      document.querySelector("#tokenInput").value = await file.text();
      showToast(`已载入 ${file.name}，确认后才会提交导入。`);
    } catch {
      showToast("文件读取失败，未导入任何账号。 ");
    } finally {
      event.target.value = "";
    }
  });
  document.querySelector("#saveAccountButton").addEventListener("click", saveAccount);
  document.querySelector("#exportAccountsButton").addEventListener("click", exportMaskedReport);
  document.querySelector("#sourceHelpButton").addEventListener("click", () => contractDialog.showModal());
  document.querySelector("#previousPage").addEventListener("click", () => {
    state.page = Math.max(1, state.page - 1);
    renderTable();
  });
  document.querySelector("#nextPage").addEventListener("click", () => {
    const { pageCount } = visibleRows();
    state.page = Math.min(pageCount, state.page + 1);
    renderTable();
  });
  document.querySelectorAll("[data-dialog-close]").forEach((button) => button.addEventListener("click", () => document.querySelector(`#${button.dataset.dialogClose}`).close()));
  importDialog.addEventListener("close", () => {
    document.querySelector("#tokenInput").value = "";
    document.querySelector("#accountImportFile").value = "";
  });
  editDialog.addEventListener("close", () => { state.editingId = null; });
  connectionDialog.addEventListener("close", () => {
    document.querySelector("#accountAdminToken").value = "";
  });

  document.addEventListener("click", (event) => {
    const selector = event.target.closest("[data-select-account]");
    if (selector) {
      if (selector.checked) state.selectedIds.add(selector.dataset.selectAccount);
      else state.selectedIds.delete(selector.dataset.selectAccount);
      renderTable();
      return;
    }
    const action = event.target.closest("[data-account-action]");
    if (!action) return;
    const id = action.dataset.accountId;
    if (action.dataset.accountAction === "copy") copyToken(id);
    if (action.dataset.accountAction === "edit") openEditDialog(id);
    if (action.dataset.accountAction === "refresh") {
      const account = accountById(id);
      if (account) refreshAccounts([account]);
    }
    if (action.dataset.accountAction === "delete") {
      const account = accountById(id);
      if (account) deleteAccounts([account]);
    }
  });
}

async function initialize() {
  bindEvents();
  await loadAccounts();
}

initialize();
