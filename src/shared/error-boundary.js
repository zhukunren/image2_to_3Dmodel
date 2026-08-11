/**
 * Install one browser-level error boundary for both Studio entry points.
 * The callback receives a bounded, credential-free error object; callers can
 * render their own toast/empty state without coupling transport to the DOM.
 * @param {{ onError?: (error: { message: string, source: string, error?: unknown }) => void, target?: Window }} [options]
 * @returns {() => void} cleanup function
 */
export function installErrorBoundary(options = {}) {
  const target = options.target || globalThis.window;
  if (!target?.addEventListener) return () => {};
  const notify = (source, value) => {
    const message = String(value?.message || value || "Unexpected client error").slice(0, 240);
    const event = { message, source, error: value };
    try {
      options.onError?.(event);
      target.dispatchEvent(new CustomEvent("image2:frontend-error", { detail: { message, source } }));
    } catch {
      // Error reporting must never create a second unhandled exception.
    }
  };
  const onError = (event) => notify("error", event?.error || event?.message);
  const onRejection = (event) => notify("unhandledrejection", event?.reason);
  target.addEventListener("error", onError);
  target.addEventListener("unhandledrejection", onRejection);
  return () => {
    target.removeEventListener("error", onError);
    target.removeEventListener("unhandledrejection", onRejection);
  };
}

export default installErrorBoundary;
