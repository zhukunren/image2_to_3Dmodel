import { request } from "./request.js";

function accessToken() {
  return typeof window !== "undefined"
    ? window.image2Auth?.getAccessToken?.() || window.__image2AccessToken || ""
    : "";
}

/**
 * Same-origin studio API transport. Feature modules can add typed methods
 * here without coupling page renderers to request retry/auth mechanics.
 */
export const studioClient = {
  request(path, options = {}) {
    return request(path, {
      ...options,
      getAccessToken: accessToken,
    });
  },

  listWorks(options = {}) {
    return this.request(`/api/works?limit=${encodeURIComponent(options.limit || 200)}`);
  },

  usage() {
    return this.request("/api/usage");
  },
};

export { accessToken };
