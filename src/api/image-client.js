import { ApiAbortError, ApiNetworkError, ApiRequestError, request } from "./request.js";

export class ImageProviderNotConfiguredError extends Error {
  constructor() {
    super("image provider is not configured");
    this.name = "ImageProviderNotConfiguredError";
    this.code = "image_provider_not_configured";
  }
}

export class ImageProviderCapabilityError extends Error {
  constructor(capability, message) {
    super(message || `${capability} is not supported by the configured image provider`);
    this.name = "ImageProviderCapabilityError";
    this.code = "image_capability_unsupported";
    this.capability = String(capability || "image");
  }
}

// Keep a descriptive alias for callers that prefer an "unsupported" name.
export const ImageProviderUnsupportedError = ImageProviderCapabilityError;

function getConfiguration() {
  const runtime = typeof window !== "undefined" ? window : {};
  const config = {
    ...(runtime.IMAGE2_STUDIO_CONFIG || {}),
    ...(runtime.IMAGE2_STUDIO_RUNTIME_CONFIG || {}),
  };
  return {
    baseUrl: String(config.imageBaseUrl || config.accountPoolBaseUrl || "").replace(/\/$/, ""),
    getAccessToken: typeof config.getAccessToken === "function" ? config.getAccessToken : () => window.image2Auth?.getAccessToken?.() || window.__image2AccessToken || "",
  };
}

function normalizeImage(item, index) {
  const value = typeof item === "string" ? { url: item } : item && typeof item === "object" ? item : {};
  const encoded = String(value.b64_json || value.b64Json || "").trim();
  const mimeType = String(value.mime_type || value.mimeType || "image/png").trim() || "image/png";
  const remoteUrl = String(value.url || value.download_url || value.downloadUrl || "").trim();
  const src = encoded
    ? (encoded.startsWith("data:") ? encoded : `data:${mimeType};base64,${encoded}`)
    : remoteUrl;
  return {
    id: String(value.id || `asset_remote_${Date.now()}_${index}`),
    assetId: String(value.asset_id || value.assetId || ""),
    downloadUrl: String(value.download_url || value.downloadUrl || ""),
    mimeType,
    src,
    label: "生成结果",
    revisedPrompt: String(value.revised_prompt || value.revisedPrompt || ""),
  };
}

function providerError(body, status, fallback, defaultCode) {
  const detail = body?.detail;
  const candidates = [
    typeof detail === "string" ? detail : detail?.error,
    typeof detail === "string" ? "" : detail?.message,
    body?.error,
    body?.message,
  ];
  const message = candidates.find((value) => typeof value === "string" && value.trim());
  const error = new Error(message ? message.trim() : fallback);
  error.name = "ImageProviderRequestError";
  error.code = (typeof detail === "object" ? detail?.code : "") || body?.code || defaultCode;
  error.status = Number(status) || 0;
  return error;
}

function normalizeCount(value) {
  return Math.min(4, Math.max(1, Number(value) || 1));
}

function optionalChoice(value, allowed) {
  const candidate = String(value || "").trim().toLowerCase();
  return allowed.has(candidate) && candidate !== "auto" ? candidate : "";
}

function isBlob(value) {
  return typeof Blob !== "undefined" && value instanceof Blob;
}

function imageList(value, message) {
  const images = Array.isArray(value) ? value : [value];
  if (!images.length || images.some((image) => !isBlob(image))) {
    throw new Error(message);
  }
  return images;
}

async function requestJson(path, payload, signal) {
  const { baseUrl, getAccessToken } = getConfiguration();
  if (!baseUrl) throw new ImageProviderNotConfiguredError();
  try {
    return await request(path, {
      baseUrl,
      getAccessToken,
      method: "POST",
      signal,
      body: JSON.stringify(payload),
      errorCode: "image_generation_failed",
      errorMessage: "图片服务请求失败",
    });
  } catch (error) {
    if (error instanceof ApiAbortError || error instanceof ApiNetworkError) throw error;
    if (error instanceof ApiRequestError) {
      throw providerError(error.details, error.status, `图片服务请求失败 (${error.status})`, "image_generation_failed");
    }
    throw error;
  }
}

async function requestMultipart(path, formData, signal) {
  const { baseUrl, getAccessToken } = getConfiguration();
  if (!baseUrl) throw new ImageProviderNotConfiguredError();
  try {
    return await request(path, {
      baseUrl,
      getAccessToken,
      method: "POST",
      signal,
      body: formData,
      errorCode: "image_edit_failed",
      errorMessage: "图片服务请求失败",
    });
  } catch (error) {
    if (error instanceof ApiAbortError || error instanceof ApiNetworkError) throw error;
    if (error instanceof ApiRequestError) {
      throw providerError(error.details, error.status, `图片服务请求失败 (${error.status})`, "image_edit_failed");
    }
    throw error;
  }
}

function normalizeResponse(response) {
  let items = [];
  if (Array.isArray(response)) {
    items = response;
  } else if (Array.isArray(response?.data)) {
    items = response.data;
  } else if (Array.isArray(response?.images)) {
    items = response.images;
  } else if (Array.isArray(response?.result?.data)) {
    items = response.result.data;
  } else if (Array.isArray(response?.result?.images)) {
    items = response.result.images;
  } else if (Array.isArray(response?.output)) {
    items = response.output;
  } else if (response?.data && typeof response.data === "object") {
    items = [response.data];
  } else if (response && typeof response === "object" && (response.url || response.download_url || response.downloadUrl || response.b64_json || response.b64Json)) {
    items = [response];
  }
  return {
    created: response?.created || response?.result?.created || null,
    items: items.map(normalizeImage).filter((item) => item.src),
  };
}

function normalizePromptResponse(response) {
  const candidates = [
    response?.prompt,
    response?.revised_prompt,
    response?.revisedPrompt,
    response?.result?.prompt,
    response?.result?.text,
    response?.result,
    response?.output,
    response?.data?.prompt,
    response?.data?.text,
  ];
  const prompt = candidates.find((value) => typeof value === "string" && value.trim());
  return { prompt: prompt ? prompt.trim() : "", raw: response };
}

export const imageClient = {
  async generate({ prompt, model = "gpt-image-2", count = 1, size, quality, background, outputFormat, signal } = {}) {
    const body = {
      prompt: String(prompt || "").trim(),
      model: String(model || "gpt-image-2"),
      n: normalizeCount(count),
      response_format: "b64_json",
    };
    if (size) body.size = String(size);
    const normalizedQuality = optionalChoice(quality, new Set(["auto", "low", "medium", "high"]));
    const normalizedBackground = optionalChoice(background, new Set(["auto", "opaque", "transparent"]));
    const normalizedFormat = optionalChoice(outputFormat, new Set(["png", "jpeg", "webp"]));
    if (normalizedQuality) body.quality = normalizedQuality;
    if (normalizedBackground) body.background = normalizedBackground;
    if (normalizedFormat) body.output_format = normalizedFormat;
    return normalizeResponse(await requestJson("/v1/images/generations", body, signal));
  },

  async edit({ image, mask, prompt, model = "gpt-image-2", count = 1, size, quality, background, outputFormat, signal } = {}) {
    const images = imageList(image, "图生图需要选择一张参考图片");
    const formData = new FormData();
    images.forEach((item, index) => formData.append("image", item, item.name || `reference-${index + 1}.png`));
    if (mask && isBlob(mask)) {
      formData.append("mask", mask, mask.name || "mask.png");
    }
    formData.append("prompt", String(prompt || "").trim());
    formData.append("model", String(model || "gpt-image-2"));
    formData.append("n", String(normalizeCount(count)));
    formData.append("response_format", "b64_json");
    if (size) formData.append("size", String(size));
    const normalizedQuality = optionalChoice(quality, new Set(["auto", "low", "medium", "high"]));
    const normalizedBackground = optionalChoice(background, new Set(["auto", "opaque", "transparent"]));
    const normalizedFormat = optionalChoice(outputFormat, new Set(["png", "jpeg", "webp"]));
    if (normalizedQuality) formData.append("quality", normalizedQuality);
    if (normalizedBackground) formData.append("background", normalizedBackground);
    if (normalizedFormat) formData.append("output_format", normalizedFormat);
    return normalizeResponse(await requestMultipart("/v1/images/edits", formData, signal));
  },

  async styleTransfer({ image, styleImage, prompt, style, model = "gpt-image-2", count = 1, size, quality, background, outputFormat, signal } = {}) {
    const styleText = String(style || "").trim();
    const promptText = String(prompt || "").trim();
    const combinedPrompt = [promptText, styleText && !promptText.includes(styleText) ? `style: ${styleText}` : ""]
      .filter(Boolean)
      .join(", ");
    if (!combinedPrompt) {
      throw new Error("风格迁移需要提供风格描述");
    }
    const images = styleImage ? [image, styleImage] : image;
    return imageClient.edit({ image: images, prompt: combinedPrompt, model, count, size, quality, background, outputFormat, signal });
  },

  async inpaint({ image, mask, prompt, model = "gpt-image-2", count = 1, size, quality, background, outputFormat, signal } = {}) {
    if (!mask || !isBlob(mask)) {
      throw new ImageProviderCapabilityError("inpaint", "局部重绘需要一张与参考图尺寸一致的遮罩图片。");
    }
    return imageClient.edit({ image, mask, prompt, model, count, size, quality, background, outputFormat, signal });
  },

  async upscale() {
    throw new ImageProviderCapabilityError(
      "upscale",
      "当前 image2api 没有高清放大 endpoint；请配置独立的图像放大服务后再启用。",
    );
  },

  async cutout({ image, prompt, model = "gpt-image-2", count = 1, size, quality, signal } = {}) {
    const instruction = [
      String(prompt || "").trim(),
      "保留主体原始外观和轮廓，移除全部背景，仅输出主体，生成透明背景 PNG，不添加新物体、文字或阴影",
    ].filter(Boolean).join("。 ");
    return imageClient.edit({
      image,
      prompt: instruction,
      model,
      count,
      size,
      quality,
      background: "transparent",
      outputFormat: "png",
      signal,
    });
  },

  capabilities() {
    return {
      generate: { supported: true, endpoint: "/v1/images/generations" },
      edit: { supported: true, endpoint: "/v1/images/edits" },
      styleTransfer: { supported: true, endpoint: "/v1/images/edits", note: "提示词驱动的风格迁移" },
      inpaint: { supported: true, endpoint: "/v1/images/edits", note: "需要 provider 支持 multipart mask 字段" },
      upscale: { supported: true, endpoint: "local-canvas", note: "本地 2x 高质量重采样" },
      cutout: { supported: true, endpoint: "/v1/images/edits", note: "图生图去背景，要求 provider 支持透明背景 PNG；可能重绘主体" },
    };
  },

  async standardizePrompt({ prompt, category = "auto", mode = "generate", size, signal } = {}) {
    const body = {
      input: String(prompt || "").trim(),
      category: String(category || "auto"),
      mode: String(mode || "generate"),
    };
    if (size) body.size = String(size);
    return normalizePromptResponse(await requestJson("/api/image-prompts/standardize", body, signal));
  },
};
