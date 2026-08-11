import { mountStudioPage } from "../pages/studio.js";

// Stable browser/bundler entry. The page controller keeps startup idempotent
// while the existing renderer remains responsible for DOM and API behavior.
void mountStudioPage().catch(() => {
  // The error boundary reports the bounded, credential-free failure event.
});
