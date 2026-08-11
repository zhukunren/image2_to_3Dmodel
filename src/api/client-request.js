import { request as defaultRequest } from "./request.js";

/**
 * Build a domain client request function around the shared transport.
 *
 * Domain clients still own configuration selection and response normalization;
 * this boundary only applies the selected base URL, token provider, and
 * stable error metadata. `onMissing` is used by optional local/demo clients,
 * while provider-backed clients pass their domain-specific error class.
 *
 * @param {{
 *   getConfiguration: () => { baseUrl?: string, getAccessToken?: () => (string|Promise<string>) },
 *   unavailableError?: new () => Error,
 *   onMissing?: (path: string, options: object) => unknown,
 *   errorCode?: string,
 *   errorMessage?: string,
 *   requestImpl?: typeof defaultRequest,
 * }} options
 */
export function createConfiguredRequest({
  getConfiguration,
  unavailableError,
  onMissing,
  errorCode,
  errorMessage,
  requestImpl = defaultRequest,
} = {}) {
  if (typeof getConfiguration !== "function") throw new TypeError("getConfiguration is required");
  if (typeof requestImpl !== "function") throw new TypeError("requestImpl must be a function");
  return async function configuredRequest(path, options = {}) {
    const configuration = getConfiguration() || {};
    const baseUrl = String(configuration.baseUrl || "").replace(/\/$/, "");
    if (!baseUrl) {
      if (typeof onMissing === "function") return onMissing(path, options);
      if (typeof unavailableError === "function") throw new unavailableError();
      throw new Error("API endpoint is not configured");
    }
    return requestImpl(path, {
      ...options,
      baseUrl,
      getAccessToken: configuration.getAccessToken,
      errorCode,
      errorMessage,
    });
  };
}

