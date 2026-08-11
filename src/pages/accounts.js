import installErrorBoundary from "../shared/error-boundary.js";
import { createPageController } from "./page-controller.js";

async function loadAccountsModule() {
  // The account pool page retains its existing DOM renderer and API feature
  // facade; this module only owns page-level startup and lifecycle.
  const accounts = await import("../accounts.js");
  return { accounts };
}

/**
 * @param {{ load?: () => unknown, installBoundary?: () => unknown }} [options]
 */
export function createAccountsPageController(options = {}) {
  return createPageController({
    id: "accounts",
    load: options.load || loadAccountsModule,
    installBoundary: options.installBoundary || installErrorBoundary,
  });
}

let defaultController;

/**
 * Mount the production account-pool page. Repeated calls are idempotent.
 *
 * @param {{ load?: () => unknown, installBoundary?: () => unknown }} [options]
 */
export function mountAccountsPage(options = {}) {
  if (!defaultController) defaultController = createAccountsPageController(options);
  return defaultController.mount();
}

