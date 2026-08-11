/**
 * Shared browser request primitives.
 *
 * The API clients keep their domain-specific response normalization, while
 * this module owns transport concerns: auth headers, parsing, retries,
 * cancellation, timeout handling, and a stable error shape.
 */

const RETRYABLE_STATUSES = new Set([408, 425, 429, 500, 502, 503, 504]);
const IDEMPOTENT_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

/** @typedef {Record<string, string>} RequestHeaders */

/**
 * @typedef {Object} RequestOptions
 * @property {string} [baseUrl]
 * @property {() => (string|Promise<string>)} [getAccessToken]
 * @property {RequestHeaders} [defaultHeaders]
 * @property {typeof fetch} [fetchImpl]
 * @property {AbortSignal} [signal]
 * @property {number} [timeoutMs]
 * @property {number} [retries]
 * @property {number} [retryDelayMs]
 * @property {number} [retryBackoff]
 * @property {boolean} [retryUnsafe]
 * @property {(event: { attempt: number, delayMs: number, error: Error }) => void} [onRetry]
 * @property {string} [errorCode]
 * @property {string} [errorMessage]
 * @property {"json"|"text"|"response"|"auto"} [responseType]
 * @property {RequestHeaders} [headers]
 * @property {string} [method]
 * @property {BodyInit|null} [body]
 */

export class ApiRequestError extends Error {
  /**
   * @param {string} message
   * @param {{ code?: string, status?: number, details?: unknown, retryable?: boolean }} [options]
   */
  constructor(message, options = {}) {
    super(message);
    this.name = "ApiRequestError";
    this.code = String(options.code || "api_request_failed");
    this.status = Number(options.status) || 0;
    this.details = options.details ?? null;
    this.retryable = Boolean(options.retryable);
  }
}

export class ApiNetworkError extends ApiRequestError {
  /** @param {string} [message] */
  constructor(message = "Network request failed") {
    super(message, { code: "network_error", retryable: true });
    this.name = "ApiNetworkError";
  }
}

export class ApiAbortError extends ApiRequestError {
  /** @param {string} [message] */
  constructor(message = "Request was cancelled") {
    super(message, { code: "request_aborted", retryable: false });
    this.name = "ApiAbortError";
  }
}

export function isAbortError(error) {
  return Boolean(error && (error.name === "AbortError" || error.code === "request_aborted"));
}

function trimBaseUrl(value) {
  return String(value || "").replace(/\/$/, "");
}

function resolveUrl(path, baseUrl) {
  const value = String(path || "");
  if (/^https?:\/\//i.test(value)) return value;
  return `${trimBaseUrl(baseUrl)}${value.startsWith("/") ? value : `/${value}`}`;
}

function hasHeader(headers, name) {
  const needle = name.toLowerCase();
  return Object.keys(headers).some((key) => key.toLowerCase() === needle);
}

function bodyFromResponse(response, responseType) {
  if (responseType === "response") return response;
  if (responseType === "text") return response.text().catch(() => "");
  if (responseType === "auto") {
    const contentType = response.headers?.get?.("content-type") || "";
    return contentType.includes("json") ? response.json().catch(() => ({})) : response.text().catch(() => "");
  }
  return response.json().catch(() => ({}));
}

function errorDetails(body) {
  if (!body || typeof body !== "object") return { code: "", message: "" };
  const detail = body.detail;
  const code = typeof detail === "object" ? detail?.code : "";
  const messageCandidates = [
    typeof detail === "string" ? detail : detail?.error,
    typeof detail === "string" ? "" : detail?.message,
    body.error,
    body.message,
  ];
  const message = messageCandidates.find((item) => typeof item === "string" && item.trim());
  return { code: String(code || body.code || ""), message: message ? message.trim() : "" };
}

function retryDelay(attempt, base, backoff) {
  return Math.max(0, Math.round(Math.max(0, Number(base) || 0) * (Math.max(1, Number(backoff) || 1) ** Math.max(0, attempt - 1))));
}

function wait(milliseconds, signal) {
  if (milliseconds <= 0) return Promise.resolve();
  if (signal?.aborted) return Promise.reject(new ApiAbortError());
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, milliseconds);
    const cancel = () => {
      clearTimeout(timer);
      reject(new ApiAbortError());
    };
    signal?.addEventListener("abort", cancel, { once: true });
  });
}

function createAttemptSignal(parentSignal, timeoutMs) {
  if (typeof AbortController === "undefined") return { signal: parentSignal, cleanup: () => {} };
  const controller = new AbortController();
  let timeout = null;
  const abort = () => controller.abort();
  if (parentSignal) {
    if (parentSignal.aborted) controller.abort();
    else parentSignal.addEventListener("abort", abort, { once: true });
  }
  if (Number(timeoutMs) > 0) timeout = setTimeout(() => controller.abort(), Number(timeoutMs));
  return {
    signal: controller.signal,
    cleanup: () => {
      if (timeout) clearTimeout(timeout);
      parentSignal?.removeEventListener?.("abort", abort);
    },
  };
}

/**
 * Create a configured request function for one API boundary.
 * @param {{ baseUrl?: string, getAccessToken?: () => (string|Promise<string>), defaultHeaders?: RequestHeaders, fetchImpl?: typeof fetch }} [configuration]
 */
export function createApiRequest(configuration = {}) {
  const fetchImpl = configuration.fetchImpl || globalThis.fetch;
  if (typeof fetchImpl !== "function") throw new Error("fetch is not available in this runtime");

  /**
   * @param {string} path
   * @param {RequestOptions} [options]
   */
  return async function request(path, options = {}) {
    const method = String(options.method || "GET").toUpperCase();
    const retriesExplicit = Number.isFinite(Number(options.retries));
    const retries = retriesExplicit
      ? Math.max(0, Number(options.retries))
      : (IDEMPOTENT_METHODS.has(method) ? 1 : 0);
    const retryUnsafe = Boolean(options.retryUnsafe);
    const canRetryMethod = IDEMPOTENT_METHODS.has(method) || retryUnsafe;
    const baseUrl = options.baseUrl ?? configuration.baseUrl ?? "";
    const tokenProvider = options.getAccessToken ?? configuration.getAccessToken;
    const defaultHeaders = { ...(configuration.defaultHeaders || {}), ...(options.defaultHeaders || {}) };
    const responseType = options.responseType || "json";

    for (let attempt = 0; ; attempt += 1) {
      if (options.signal?.aborted) throw new ApiAbortError();
      const attemptSignal = createAttemptSignal(options.signal, options.timeoutMs);
      const headers = { ...defaultHeaders, ...(options.headers || {}) };
      let token = "";
      try {
        token = tokenProvider ? String((await tokenProvider()) || "") : "";
      } catch (error) {
        attemptSignal.cleanup();
        throw error;
      }
      if (token && !hasHeader(headers, "authorization")) headers.Authorization = `Bearer ${token}`;
      if (options.body != null && !(typeof FormData !== "undefined" && options.body instanceof FormData) && !hasHeader(headers, "content-type")) {
        headers["Content-Type"] = "application/json";
      }
      if (!hasHeader(headers, "accept")) headers.Accept = "application/json";

      try {
        const response = await fetchImpl(resolveUrl(path, baseUrl), {
          method,
          headers,
          ...(options.body != null ? { body: options.body } : {}),
          ...(attemptSignal.signal ? { signal: attemptSignal.signal } : {}),
        });
        const body = await bodyFromResponse(response, responseType);
        attemptSignal.cleanup();
        if (response.ok) return body;

        const parsed = errorDetails(body);
        const error = new ApiRequestError(
          parsed.message || (options.errorMessage ? `${options.errorMessage} (${response.status})` : `Request failed (${response.status})`),
          {
            code: parsed.code || options.errorCode || "api_request_failed",
            status: response.status,
            details: body,
            retryable: RETRYABLE_STATUSES.has(Number(response.status)),
          },
        );
        if (canRetryMethod && error.retryable && attempt < retries) {
          const delayMs = retryDelay(attempt + 1, options.retryDelayMs ?? 250, options.retryBackoff ?? 2);
          options.onRetry?.({ attempt: attempt + 1, delayMs, error });
          await wait(delayMs, options.signal);
          continue;
        }
        throw error;
      } catch (error) {
        attemptSignal.cleanup();
        if (error instanceof ApiRequestError) {
          if (error instanceof ApiAbortError) throw error;
          if (canRetryMethod && error instanceof ApiNetworkError && attempt < retries) {
            const delayMs = retryDelay(attempt + 1, options.retryDelayMs ?? 250, options.retryBackoff ?? 2);
            options.onRetry?.({ attempt: attempt + 1, delayMs, error });
            await wait(delayMs, options.signal);
            continue;
          }
          throw error;
        }
        if (options.signal?.aborted || error?.name === "AbortError") throw new ApiAbortError();
        const networkError = new ApiNetworkError(error?.message || "Network request failed");
        if (canRetryMethod && attempt < retries) {
          const delayMs = retryDelay(attempt + 1, options.retryDelayMs ?? 250, options.retryBackoff ?? 2);
          options.onRetry?.({ attempt: attempt + 1, delayMs, error: networkError });
          await wait(delayMs, options.signal);
          continue;
        }
        throw networkError;
      }
    }
  };
}

/**
 * Convenience wrapper for callers that only have a one-off endpoint config.
 * @param {string} path
 * @param {RequestOptions} [options]
 */
export function request(path, options = {}) {
  const client = createApiRequest(options);
  return client(path, options);
}

export const requestJson = request;
export const requestFormData = request;
