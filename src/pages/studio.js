import installErrorBoundary from "../shared/error-boundary.js";
import { createPageController } from "./page-controller.js";

async function loadStudioModules() {
  // Keep the existing auth and studio modules as the source of truth while
  // making their startup explicit at the page boundary.
  const [auth, studio] = await Promise.all([
    import("../auth.js"),
    import("../app.js"),
  ]);
  return { auth, studio };
}

/**
 * @param {{ load?: () => unknown, installBoundary?: () => unknown }} [options]
 */
export function createStudioPageController(options = {}) {
  return createPageController({
    id: "studio",
    load: options.load || loadStudioModules,
    installBoundary: options.installBoundary || installErrorBoundary,
  });
}

let defaultController;

/**
 * Mount the production Studio page. Repeated calls share one promise and do
 * not duplicate event listeners in the legacy renderer.
 *
 * @param {{ load?: () => unknown, installBoundary?: () => unknown }} [options]
 */
export function mountStudioPage(options = {}) {
  if (!defaultController) defaultController = createStudioPageController(options);
  return defaultController.mount();
}

