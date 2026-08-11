import { createConfiguredRequest } from "./client-request.js";

const defaultCapabilities = {
  enabled: false,
  operations: ["image_to_3d"],
  providers: [],
  supportedFormats: ["glb", "obj", "fbx", "stl"],
};

export class ThreeDProviderNotConfiguredError extends Error {
  constructor() {
    super("3D generation is not enabled");
    this.name = "ThreeDProviderNotConfiguredError";
    this.code = "three_d_not_configured";
  }
}

function getConfiguration() {
  const config = window.IMAGE2_STUDIO_CONFIG || {};
  return {
    baseUrl: String(config.threeDBaseUrl || "").replace(/\/$/, ""),
    getAccessToken: typeof config.getAccessToken === "function" ? config.getAccessToken : () => window.image2Auth?.getAccessToken?.() || window.__image2AccessToken || "",
  };
}

const request = createConfiguredRequest({
  getConfiguration,
  unavailableError: ThreeDProviderNotConfiguredError,
  errorCode: "three_d_request_failed",
  errorMessage: "3D request failed",
});

export const threeDClient = {
  async getCapabilities() {
    try {
      const response = await request("/api/three-d/capabilities");
      return {
        ...defaultCapabilities,
        ...response,
        supportedFormats: response.supported_formats || response.supportedFormats || defaultCapabilities.supportedFormats,
      };
    } catch (error) {
      if (error instanceof ThreeDProviderNotConfiguredError) {
        return defaultCapabilities;
      }
      throw error;
    }
  },

  async createJob({ sourceAssetId, sourceAsset, prompt, precision, formats }) {
    const idempotencyKey = crypto.randomUUID();
    return request("/api/three-d/jobs", {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({
        operation: "image_to_3d",
        source_asset_id: sourceAssetId,
        ...(sourceAsset ? { source_asset: sourceAsset } : {}),
        prompt,
        provider: "auto",
        options: {
          quality: precision,
          formats,
        },
      }),
    });
  },

  getJob(jobId) {
    return request(`/api/three-d/jobs/${encodeURIComponent(jobId)}`);
  },

  cancelJob(jobId) {
    return request(`/api/three-d/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
  },

  retryJob(jobId) {
    return request(`/api/three-d/jobs/${encodeURIComponent(jobId)}/retry`, { method: "POST" });
  },
};
