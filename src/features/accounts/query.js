/**
 * Pure account collection helpers used by the account page.
 * Keeping filtering, paging, and metrics independent from the DOM makes the
 * account workflow easier to test and gives future views the same semantics.
 */

/**
 * @param {Array<Record<string, unknown>>} accounts
 * @param {{ search?: string, type?: string, status?: string }} [filters]
 */
export function filterAccounts(accounts, filters = {}) {
  const search = String(filters.search || "").trim().toLowerCase();
  const type = filters.type || "all";
  const status = filters.status || "all";
  return (Array.isArray(accounts) ? accounts : []).filter((account) => {
    if (type !== "all" && account.type !== type) return false;
    if (status !== "all" && account.status !== status) return false;
    if (!search) return true;
    return [account.email, account.access_token, account.type, account.status]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(search));
  });
}

/**
 * @param {Array<unknown>} rows
 * @param {number} page
 * @param {number} pageSize
 */
export function paginateAccounts(rows, page = 1, pageSize = 10) {
  const values = Array.isArray(rows) ? rows : [];
  const safePageSize = Math.max(1, Number(pageSize) || 10);
  const pageCount = Math.max(1, Math.ceil(values.length / safePageSize));
  const currentPage = Math.min(page, pageCount);
  const start = (currentPage - 1) * safePageSize;
  return {
    rows: values,
    current: values.slice(start, start + safePageSize),
    pageCount,
    page: currentPage,
    pageSize: safePageSize,
    start,
  };
}

/**
 * @param {Array<Record<string, unknown>>} accounts
 */
export function summarizeAccounts(accounts) {
  return (Array.isArray(accounts) ? accounts : []).reduce((result, account) => {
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
}
