import { accountPoolClient } from "../../api/account-pool-client.js";

/**
 * @param {{ client?: typeof accountPoolClient }} [dependencies]
 */
export function createAccountsFeature(dependencies = {}) {
  const client = dependencies.client || accountPoolClient;
  return {
    get isRemote() {
      return Boolean(client.isRemote);
    },
    verifyAdmin: () => client.verifyAdmin(),
    list: () => client.list(),
    create: (input) => client.create(input),
    refresh: (ids) => client.refresh(ids),
    remove: (ids) => client.remove(ids),
    update: (id, updates) => client.update(id, updates),
  };
}

export { accountPoolClient } from "../../api/account-pool-client.js";
export {
  escapeHtml,
  formatLastUsed,
  formatQuota,
  formatRelativeTime,
  maskToken,
  normalizeApiEndpoint,
  statusClass,
} from "./presentation.js";
export {
  filterAccounts,
  paginateAccounts,
  summarizeAccounts,
} from "./query.js";
