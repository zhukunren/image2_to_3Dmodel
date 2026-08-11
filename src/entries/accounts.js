import { mountAccountsPage } from "../pages/accounts.js";

// Stable browser/bundler entry for the administrator account-pool page.
void mountAccountsPage().catch(() => {
  // The error boundary reports the bounded, credential-free failure event.
});
