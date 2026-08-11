/**
 * Create a small, framework-free page lifecycle boundary.
 *
 * The legacy page modules still own their DOM wiring.  A controller keeps
 * bootstrapping idempotent and makes the page entry testable without a
 * browser DOM or a bundler.
 *
 * @param {{ id: string, load: () => unknown, installBoundary?: () => unknown }} options
 */
export function createPageController({ id, load, installBoundary } = {}) {
  if (!id || typeof id !== "string") throw new TypeError("page controller id is required");
  if (typeof load !== "function") throw new TypeError("page controller loader is required");

  let mountPromise = null;
  let mounted = false;
  let boundaryCleanup = null;

  return {
    id,
    get mounted() {
      return mounted;
    },
    mount() {
      if (mountPromise) return mountPromise;

      mountPromise = Promise.resolve().then(() => {
        if (typeof installBoundary === "function") {
          boundaryCleanup = installBoundary() || null;
        }
        return load();
      }).then((result) => {
        mounted = true;
        return { id, result };
      });
      return mountPromise;
    },
    /**
     * Page modules are normally mounted for the lifetime of the document.
     * This hook exists for tests and embedded consumers; it only removes the
     * boundary listener and never attempts to undo legacy DOM event wiring.
     */
    dispose() {
      if (typeof boundaryCleanup === "function") boundaryCleanup();
      boundaryCleanup = null;
      mounted = false;
      mountPromise = null;
    },
  };
}

