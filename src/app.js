import { ThreeDProviderNotConfiguredError } from "./api/three-d-client.js";
import { ImageProviderCapabilityError, ImageProviderNotConfiguredError } from "./api/image-client.js";
import { ApiRequestError } from "./api/request.js";
import { accessToken, studioClient } from "./api/studio-client.js";
import {
  artworkTypeForPrompt,
  createCreateFeature,
  createThreeDFeature,
  escapeMarkup,
  imageSizeForRatio,
  threeDStatusLabel,
} from "./features/index.js";
import { inspirationItems, sceneProfiles } from "./workspace-catalog.js";
import { createWorkspaceState } from "./state/workspace.js";
import {
  forgetRememberedThreeDJob,
  readRememberedThreeDJob,
  rememberThreeDJob as persistThreeDJob,
} from "./state/three-d-job.js";
import {
  filterLibraryItems,
  isLibraryItemOwnedBy,
  libraryOwnerKey,
  mergeLibraryItems,
  normalizeRemoteWork,
} from "./library.js";

const promptInput = document.querySelector("#promptInput");
const promptLength = document.querySelector("#promptLength");
const toast = document.querySelector("#toast");
const contractDialog = document.querySelector("#contractDialog");
const libraryDialog = document.querySelector("#libraryDialog");
const libraryTitle = document.querySelector("#libraryTitle");
const libraryCount = document.querySelector("#libraryCount");
const libraryList = document.querySelector("#libraryList");
const libraryEmpty = document.querySelector("#libraryEmpty");
const threeDSourcePreview = document.querySelector("#threeDSourcePreview");
const modelPreview = document.querySelector("#modelPreview");
const providerState = document.querySelector("#providerState");
const create3dJobButton = document.querySelector("#create3dJob");
const generateImageButton = document.querySelector("#generateImageButton");
const jobPlaceholder = document.querySelector("#jobPlaceholder");
const candidateThumbnails = document.querySelector("#candidateThumbnails");
const inspirationGrid = document.querySelector("#inspirationGrid");
const regenerateButton = document.querySelector("[data-action='regenerate']");
const generationStatus = document.querySelector("#generationStatus");
const referenceUpload = document.querySelector("#referenceUpload");
const referenceImageInput = document.querySelector("#referenceImageInput");
const referencePreview = document.querySelector("#referencePreview");
const referencePreviewImage = document.querySelector("#referencePreviewImage");
const referenceFileName = document.querySelector("#referenceFileName");
const referenceRequirement = document.querySelector("#referenceRequirement");
const maskUpload = document.querySelector("#maskUpload");
const maskImageInput = document.querySelector("#maskImageInput");
const maskPreview = document.querySelector("#maskPreview");
const maskFileName = document.querySelector("#maskFileName");
const cancel3dJobButton = document.querySelector("#cancel3dJob");
const retry3dJobButton = document.querySelector("#retry3dJob");
const optimizeButton = document.querySelector("[data-action='optimize']");
const pointBalance = document.querySelector("#pointBalance");
const usageUsed = document.querySelector("#usageUsed");
const usageLimit = document.querySelector("#usageLimit");
const usageTrackFill = document.querySelector("#usageTrackFill");
const batchToggle = document.querySelector("#batchToggle");
const countSelect = document.querySelector("#countSelect");
const advancedDialog = document.querySelector("#advancedDialog");
const advancedForm = document.querySelector("#advancedForm");
const resetAdvancedButton = document.querySelector("#resetAdvanced");
const upscaleButtons = document.querySelectorAll("[data-action='upscale'], [data-tool='upscale']");
let threeDViewer = null;
let threeDViewerModulePromise = null;
let threeDViewerLoadToken = 0;

const state = createWorkspaceState();
const createFeature = createCreateFeature();
const threeDFeature = createThreeDFeature();

function seededRandom(seed) {
  let value = seed >>> 0;
  return () => {
    value += 0x6d2b79f5;
    let result = value;
    result = Math.imul(result ^ (result >>> 15), result | 1);
    result ^= result + Math.imul(result ^ (result >>> 7), result | 61);
    return ((result ^ (result >>> 14)) >>> 0) / 4294967296;
  };
}

function hsl(hue, saturation, lightness, alpha = 1) {
  return `hsla(${hue}, ${saturation}%, ${lightness}%, ${alpha})`;
}

function drawSpark(ctx, x, y, size, color, alpha = 1) {
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = color;
  ctx.lineWidth = Math.max(1, size * 0.13);
  ctx.beginPath();
  ctx.moveTo(x - size, y);
  ctx.lineTo(x + size, y);
  ctx.moveTo(x, y - size);
  ctx.lineTo(x, y + size);
  ctx.stroke();
  ctx.restore();
}

function drawBackground(ctx, width, height, profile, random) {
  const base = ctx.createLinearGradient(0, 0, width, height);
  base.addColorStop(0, hsl(profile.hue, 48, 13));
  base.addColorStop(0.52, hsl((profile.hue + 32) % 360, 56, 19));
  base.addColorStop(1, hsl((profile.hue + 68) % 360, 42, 9));
  ctx.fillStyle = base;
  ctx.fillRect(0, 0, width, height);

  for (let index = 0; index < 64; index += 1) {
    const x = random() * width;
    const y = random() * height * 0.62;
    const size = 0.6 + random() * 2.2;
    drawSpark(ctx, x, y, size, random() > 0.6 ? profile.accent : "#e8f2ff", 0.22 + random() * 0.5);
  }

  const glow = ctx.createRadialGradient(width * 0.68, height * 0.42, 0, width * 0.68, height * 0.42, width * 0.54);
  glow.addColorStop(0, `${profile.accent}4f`);
  glow.addColorStop(1, "transparent");
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, width, height);
}

function drawCity(ctx, width, height, profile, random) {
  const horizon = height * 0.57;
  ctx.fillStyle = hsl(profile.hue, 32, 14, 0.74);
  ctx.fillRect(0, horizon, width, height - horizon);
  let x = -15;
  while (x < width) {
    const buildingWidth = 26 + random() * 60;
    const buildingHeight = 70 + random() * 245;
    const y = horizon - buildingHeight;
    ctx.fillStyle = hsl(profile.hue + random() * 34, 33 + random() * 26, 15 + random() * 12, 0.96);
    ctx.fillRect(x, y, buildingWidth, buildingHeight);
    ctx.strokeStyle = hsl(profile.hue + 20, 45, 44, 0.32);
    ctx.lineWidth = 1;
    ctx.strokeRect(x, y, buildingWidth, buildingHeight);
    for (let windowY = y + 12; windowY < horizon - 8; windowY += 14) {
      for (let windowX = x + 8; windowX < x + buildingWidth - 5; windowX += 12) {
        if (random() > 0.35) {
          ctx.fillStyle = random() > 0.45 ? profile.accent : hsl(profile.hue + 45, 94, 74);
          ctx.globalAlpha = 0.24 + random() * 0.45;
          ctx.fillRect(windowX, windowY, 3, 5);
          ctx.globalAlpha = 1;
        }
      }
    }
    if (random() > 0.55) {
      ctx.strokeStyle = profile.accent;
      ctx.globalAlpha = 0.5;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(x + buildingWidth * 0.5, y);
      ctx.lineTo(x + buildingWidth * 0.5, y - 18 - random() * 40);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    x += buildingWidth + 7 + random() * 14;
  }
  ctx.fillStyle = "rgba(9, 17, 33, 0.52)";
  ctx.beginPath();
  ctx.moveTo(width * 0.34, height);
  ctx.lineTo(width * 0.57, horizon + 4);
  ctx.lineTo(width * 0.77, height);
  ctx.closePath();
  ctx.fill();
  for (let lane = 0; lane < 5; lane += 1) {
    const y = horizon + 24 + lane * 45;
    ctx.strokeStyle = lane % 2 ? profile.accent : "rgba(244, 246, 255, 0.55)";
    ctx.lineWidth = 1.5;
    ctx.globalAlpha = 0.36;
    ctx.beginPath();
    ctx.moveTo(width * 0.57, horizon + 12);
    ctx.lineTo(width * (0.1 + lane * 0.2), y + 70);
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
}

function drawVehicle(ctx, width, height, profile) {
  const scale = Math.min(width, height) / 620;
  const x = width * 0.52;
  const y = height * 0.69;
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(scale, scale);
  ctx.shadowColor = profile.accent;
  ctx.shadowBlur = 26;
  ctx.fillStyle = "rgba(9, 18, 35, 0.58)";
  ctx.beginPath();
  ctx.ellipse(0, 57, 202, 25, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.shadowBlur = 0;
  const body = ctx.createLinearGradient(-180, -95, 190, 100);
  body.addColorStop(0, "#edf4fd");
  body.addColorStop(0.38, "#8db5d2");
  body.addColorStop(0.74, "#394f6d");
  body.addColorStop(1, "#101b30");
  ctx.fillStyle = body;
  ctx.beginPath();
  ctx.moveTo(-190, 23);
  ctx.quadraticCurveTo(-145, -28, -75, -47);
  ctx.quadraticCurveTo(-22, -108, 77, -101);
  ctx.quadraticCurveTo(147, -87, 189, -23);
  ctx.lineTo(207, 28);
  ctx.quadraticCurveTo(170, 70, 89, 77);
  ctx.lineTo(-140, 74);
  ctx.quadraticCurveTo(-184, 59, -190, 23);
  ctx.closePath();
  ctx.fill();
  ctx.strokeStyle = "rgba(240, 249, 255, 0.76)";
  ctx.lineWidth = 3;
  ctx.stroke();
  ctx.fillStyle = "#12273e";
  ctx.beginPath();
  ctx.moveTo(-74, -42);
  ctx.quadraticCurveTo(-10, -91, 72, -77);
  ctx.quadraticCurveTo(112, -62, 137, -24);
  ctx.lineTo(-95, -18);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = "rgba(177, 232, 255, 0.65)";
  ctx.fillRect(-42, -55, 82, 10);
  for (const wheelX of [-117, 128]) {
    ctx.fillStyle = "#101826";
    ctx.beginPath();
    ctx.arc(wheelX, 53, 33, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = profile.accent;
    ctx.lineWidth = 4;
    ctx.globalAlpha = 0.82;
    ctx.beginPath();
    ctx.arc(wheelX, 53, 21, 0, Math.PI * 2);
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
  ctx.fillStyle = profile.accent;
  ctx.shadowColor = profile.accent;
  ctx.shadowBlur = 15;
  ctx.fillRect(-174, 10, 52, 5);
  ctx.fillRect(129, 4, 53, 5);
  ctx.restore();
}

function drawArchitecture(ctx, width, height, profile, random) {
  const horizon = height * 0.73;
  ctx.fillStyle = hsl(profile.hue, 20, 16, 0.95);
  ctx.fillRect(0, horizon, width, height - horizon);
  ctx.save();
  ctx.translate(width * 0.51, height * 0.57);
  ctx.scale(0.95, 0.95);
  ctx.fillStyle = "rgba(235, 248, 243, 0.86)";
  ctx.strokeStyle = profile.accent;
  ctx.lineWidth = 3;
  for (let layer = 0; layer < 5; layer += 1) {
    ctx.beginPath();
    ctx.roundRect(-220 + layer * 20, -55 - layer * 38, 440 - layer * 40, 84, 18);
    ctx.fill();
    ctx.globalAlpha = 0.4;
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
  ctx.fillStyle = "rgba(38, 67, 82, 0.76)";
  ctx.fillRect(-130, -125, 260, 140);
  for (let index = 0; index < 8; index += 1) {
    const bx = -112 + index * 32;
    ctx.fillStyle = random() > 0.5 ? "rgba(186, 255, 228, 0.42)" : "rgba(239, 253, 255, 0.34)";
    ctx.fillRect(bx, -110, 18, 100);
  }
  ctx.restore();
  ctx.strokeStyle = profile.accent;
  ctx.globalAlpha = 0.35;
  for (let line = 0; line < 7; line += 1) {
    ctx.beginPath();
    ctx.moveTo(0, horizon + line * 26);
    ctx.lineTo(width, horizon + line * 26);
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

function drawProduct(ctx, width, height, profile) {
  const x = width * 0.5;
  const y = height * 0.55;
  const radius = Math.min(width, height) * 0.19;
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(-0.12);
  ctx.shadowColor = profile.accent;
  ctx.shadowBlur = 48;
  const productFill = ctx.createLinearGradient(-radius, -radius, radius, radius);
  productFill.addColorStop(0, "#eff5ff");
  productFill.addColorStop(0.28, "#8296b9");
  productFill.addColorStop(0.7, "#243952");
  productFill.addColorStop(1, "#0f1d30");
  ctx.fillStyle = productFill;
  ctx.beginPath();
  ctx.roundRect(-radius * 0.9, -radius * 0.58, radius * 1.8, radius * 1.15, radius * 0.23);
  ctx.fill();
  ctx.shadowBlur = 0;
  ctx.strokeStyle = "rgba(255,255,255,0.75)";
  ctx.lineWidth = 3;
  ctx.stroke();
  ctx.fillStyle = "rgba(205, 242, 255, 0.7)";
  ctx.beginPath();
  ctx.ellipse(0, -radius * 0.16, radius * 0.43, radius * 0.27, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.strokeStyle = profile.accent;
  ctx.globalAlpha = 0.85;
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.arc(0, -radius * 0.16, radius * 0.23, 0, Math.PI * 2);
  ctx.stroke();
  ctx.globalAlpha = 1;
  ctx.restore();
  ctx.fillStyle = "rgba(7, 15, 30, 0.48)";
  ctx.beginPath();
  ctx.ellipse(x, y + radius * 0.8, radius * 1.2, radius * 0.18, 0, 0, Math.PI * 2);
  ctx.fill();
}

function drawLandscape(ctx, width, height, profile, random) {
  const ridge = (baseY, amplitude, color) => {
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(0, height);
    ctx.lineTo(0, baseY);
    for (let x = 0; x <= width; x += 35) {
      const y = baseY - random() * amplitude - Math.sin(x / 95) * amplitude * 0.32;
      ctx.lineTo(x, y);
    }
    ctx.lineTo(width, height);
    ctx.closePath();
    ctx.fill();
  };
  ridge(height * 0.62, 110, hsl(profile.hue, 30, 27, 0.7));
  ridge(height * 0.73, 70, hsl(profile.hue + 18, 35, 18, 0.92));
  ctx.fillStyle = "rgba(210, 246, 224, 0.15)";
  ctx.fillRect(0, height * 0.63, width, 34);
  ctx.strokeStyle = profile.accent;
  ctx.globalAlpha = 0.42;
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(width * 0.2, height);
  ctx.quadraticCurveTo(width * 0.5, height * 0.67, width * 0.82, height);
  ctx.stroke();
  ctx.globalAlpha = 1;
}

function drawMechanical(ctx, width, height, profile, random) {
  const x = width * 0.52;
  const y = height * 0.57;
  const size = Math.min(width, height) * 0.22;
  ctx.save();
  ctx.translate(x, y);
  ctx.shadowColor = profile.accent;
  ctx.shadowBlur = 22;
  ctx.fillStyle = "#dce8f3";
  ctx.beginPath();
  ctx.roundRect(-size * 0.45, -size * 0.78, size * 0.9, size * 0.82, size * 0.13);
  ctx.fill();
  ctx.fillStyle = "#364a61";
  ctx.fillRect(-size * 0.35, -size * 0.48, size * 0.7, size * 0.22);
  ctx.fillStyle = profile.accent;
  ctx.fillRect(-size * 0.19, -size * 0.4, size * 0.38, size * 0.06);
  ctx.shadowBlur = 0;
  for (const direction of [-1, 1]) {
    ctx.save();
    ctx.scale(direction, 1);
    ctx.fillStyle = "#9caec3";
    ctx.beginPath();
    ctx.moveTo(size * 0.34, -size * 0.56);
    ctx.lineTo(size * 0.92, -size * 0.18);
    ctx.lineTo(size * 0.65, size * 0.05);
    ctx.lineTo(size * 0.23, -size * 0.27);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }
  ctx.fillStyle = "#25384e";
  ctx.fillRect(-size * 0.27, size * 0.08, size * 0.54, size * 0.64);
  for (let leg = 0; leg < 2; leg += 1) {
    ctx.fillStyle = "#b7c6d8";
    ctx.fillRect(-size * 0.29 + leg * size * 0.36, size * 0.63, size * 0.22, size * 0.24);
  }
  ctx.restore();
  for (let index = 0; index < 12; index += 1) {
    const px = random() * width;
    const py = random() * height;
    ctx.fillStyle = profile.accent;
    ctx.globalAlpha = 0.15 + random() * 0.32;
    ctx.fillRect(px, py, 2 + random() * 4, 2 + random() * 4);
  }
  ctx.globalAlpha = 1;
}

function drawPortrait(ctx, width, height, profile) {
  const x = width * 0.52;
  const y = height * 0.5;
  const size = Math.min(width, height) * 0.2;
  ctx.save();
  ctx.translate(x, y);
  ctx.shadowColor = profile.accent;
  ctx.shadowBlur = 24;
  ctx.fillStyle = "#d9b4a5";
  ctx.beginPath();
  ctx.ellipse(0, -size * 0.25, size * 0.54, size * 0.67, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = "#1f2941";
  ctx.beginPath();
  ctx.arc(0, -size * 0.35, size * 0.7, Math.PI * 0.84, Math.PI * 2.14);
  ctx.fill();
  ctx.shadowBlur = 0;
  ctx.fillStyle = "#eaf4ff";
  ctx.beginPath();
  ctx.moveTo(-size * 0.78, size * 0.68);
  ctx.quadraticCurveTo(0, size * 0.1, size * 0.78, size * 0.68);
  ctx.lineTo(size * 0.93, size * 1.24);
  ctx.lineTo(-size * 0.93, size * 1.24);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = profile.accent;
  ctx.fillRect(-size * 0.16, -size * 0.32, size * 0.1, size * 0.05);
  ctx.fillRect(size * 0.06, -size * 0.32, size * 0.1, size * 0.05);
  ctx.restore();
}

function createArtwork(seed, type = "vehicle") {
  const canvas = document.createElement("canvas");
  const width = 960;
  const height = 620;
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  const random = seededRandom(seed);
  const profile = sceneProfiles.find((item) => item.kind === type) || sceneProfiles[seed % sceneProfiles.length];

  drawBackground(ctx, width, height, profile, random);
  if (type === "vehicle" || type === "city") {
    drawCity(ctx, width, height, profile, random);
    drawVehicle(ctx, width, height, profile);
  } else if (type === "architecture") {
    drawArchitecture(ctx, width, height, profile, random);
  } else if (type === "product") {
    drawProduct(ctx, width, height, profile);
  } else if (type === "nature" || type === "landscape") {
    drawLandscape(ctx, width, height, profile, random);
  } else if (type === "character") {
    drawPortrait(ctx, width, height, profile);
  } else {
    drawMechanical(ctx, width, height, profile, random);
  }

  ctx.fillStyle = "rgba(255,255,255,0.04)";
  for (let x = -height; x < width; x += 18) {
    ctx.save();
    ctx.translate(x, 0);
    ctx.rotate(-0.38);
    ctx.fillRect(0, 0, 1, height * 1.5);
    ctx.restore();
  }

  return {
    id: `asset_local_${seed}_${type}`,
    type,
    label: profile.label,
    src: canvas.toDataURL("image/png"),
  };
}

function createInitialArtwork() {
  state.artworks = [
    createArtwork(17, "vehicle"),
    createArtwork(28, "city"),
    createArtwork(41, "vehicle"),
    createArtwork(63, "architecture"),
    createArtwork(82, "mechanical"),
    createArtwork(103, "product"),
    createArtwork(127, "landscape"),
    createArtwork(151, "vehicle"),
  ];
}

function currentArtwork() {
  return state.artworks[state.selectedIndex] || state.artworks[0];
}

function setGenerationState({ busy = state.generation.busy, source = state.generation.source, message } = {}) {
  state.generation.busy = busy;
  state.generation.source = source;
  if (generateImageButton) {
    generateImageButton.disabled = busy;
    generateImageButton.innerHTML = busy
      ? '<span class="mini-icon icon-refresh" aria-hidden="true"></span>生成中...'
      : '<span class="mini-icon icon-spark" aria-hidden="true"></span>生成图片';
  }
  if (regenerateButton) {
    regenerateButton.disabled = busy;
  }
  if (generationStatus) {
    generationStatus.dataset.source = source;
    generationStatus.textContent = message || (source === "remote" ? "已使用图片服务生成" : source === "error" ? "图片服务请求失败" : "本地预览模式");
  }
}

function appendGeneratedArtworks(items, source, prompt) {
  const type = artworkTypeForPrompt(prompt);
  const sourceLabel = source === "remote" ? "云端结果" : source === "processed" ? "本地 2x 重采样" : "本地预览";
  const normalized = items.map((item, index) => ({
    id: String(item.id || `asset_${source}_${Date.now()}_${index}`),
    assetId: String(item.assetId || ""),
    serverAssetId: String(item.serverAssetId || item.assetId || ""),
    downloadUrl: String(item.downloadUrl || ""),
    type,
    label: item.label || `${sourceLabel} ${index + 1}`,
    src: item.src,
    source,
    revisedPrompt: item.revisedPrompt || "",
  })).filter((item) => item.src);
  if (!normalized.length) return false;
  const startIndex = state.artworks.length;
  state.artworks.push(...normalized);
  state.galleryIndices = normalized.slice(0, 3).map((_, index) => startIndex + index);
  state.selectedIndex = startIndex;
  state.thumbnailPage = Math.floor(startIndex / 5);
  recordGeneratedArtworks(normalized, prompt, source);
  renderArtGallery();
  return true;
}

function createLocalCandidates(count, prompt) {
  const offset = Date.now() % 100000;
  const kinds = [artworkTypeForPrompt(prompt), "city", "architecture", "product", "mechanical", "landscape"];
  return Array.from({ length: Math.max(1, Math.min(4, Number(count) || 1)) }, (_, index) => createArtwork(offset + index * 17, kinds[index % kinds.length]));
}

let libraryDbPromise = null;

function openLibraryDb() {
  if (typeof indexedDB === "undefined") return Promise.resolve(null);
  if (libraryDbPromise) return libraryDbPromise;
  libraryDbPromise = new Promise((resolve) => {
    const request = indexedDB.open("image2-studio-library", 1);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains("items")) request.result.createObjectStore("items", { keyPath: "id" });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => resolve(null);
  });
  return libraryDbPromise;
}

async function saveLibraryItem(item) {
  const db = await openLibraryDb();
  if (!db) return;
  const ownedItem = { ...item, ownerKey: item.ownerKey || state.library.ownerKey };
  await new Promise((resolve) => {
    const transaction = db.transaction("items", "readwrite");
    transaction.objectStore("items").put(ownedItem);
    transaction.oncomplete = resolve;
    transaction.onerror = resolve;
  });
}

async function removeLibraryItemFromDb(id) {
  const db = await openLibraryDb();
  if (!db) return;
  await new Promise((resolve) => {
    const transaction = db.transaction("items", "readwrite");
    transaction.objectStore("items").delete(id);
    transaction.oncomplete = resolve;
    transaction.onerror = resolve;
  });
}

async function loadLibraryItems() {
  const db = await openLibraryDb();
  if (!db) return [];
  return new Promise((resolve) => {
    const request = db.transaction("items", "readonly").objectStore("items").getAll();
    request.onsuccess = () => resolve(
      Array.isArray(request.result)
        ? request.result
          .filter((item) => isLibraryItemOwnedBy(item, state.library.ownerKey))
          .sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)))
        : [],
    );
    request.onerror = () => resolve([]);
  });
}

async function loadRemoteLibraryItems() {
  if (typeof window === "undefined" || !/^https?:$/.test(window.location.protocol)) return [];
  try {
    const body = await authenticatedRequest("/api/works?limit=200");
    const works = Array.isArray(body?.items) ? body.items : Array.isArray(body?.works) ? body.works : [];
    return works.map((item) => normalizeRemoteWork(item, state.library.ownerKey)).filter(Boolean);
  } catch {
    return [];
  }
}

function libraryId() {
  const suffix = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function" ? crypto.randomUUID() : Math.random().toString(36).slice(2);
  return `library_${Date.now()}_${suffix}`;
}

function formatLibraryTime(value) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "刚刚";
  return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(date);
}

function authenticatedHeaders(extra = {}) {
  const token = accessToken();
  return { ...extra, ...(token ? { Authorization: `Bearer ${token}` } : {}) };
}

function authenticatedRequest(path, options = {}) {
  return studioClient.request(path, options);
}

async function loadUsage() {
  try {
    const body = await authenticatedRequest("/api/usage");
    const summary = body.usage || body.item || body;
    if (!summary || typeof summary !== "object") return;
    state.usage = summary;
    const quota = summary.quota || {};
    const used = Math.max(0, Number(quota.used ?? summary.outputs ?? 0) || 0);
    const limit = quota.limit == null ? null : Math.max(0, Number(quota.limit) || 0);
    const remaining = quota.remaining == null || limit == null ? null : Math.max(0, Number(quota.remaining) || 0);
    if (pointBalance) pointBalance.textContent = remaining == null ? "不限" : remaining.toLocaleString("zh-CN");
    if (usageUsed) usageUsed.textContent = used.toLocaleString("zh-CN");
    if (usageLimit) usageLimit.textContent = limit == null ? "不限" : limit.toLocaleString("zh-CN");
    if (usageTrackFill) usageTrackFill.style.width = limit ? `${Math.min(100, (used / limit) * 100)}%` : "0%";
  } catch {
    if (pointBalance) pointBalance.textContent = "--";
  }
}

function syncLibraryEntry(entry) {
  if (typeof window === "undefined" || !/^https?:$/.test(window.location.protocol)) return;
  const src = String(entry.src || "");
  const serverAssetId = serverAssetIdForLibraryItem(entry);
  const workPayload = {
    id: entry.serverWorkId || entry.id,
    ...(serverAssetId ? { asset_id: serverAssetId } : {}),
    title: entry.label,
    prompt: entry.prompt,
    source: entry.source,
    favorite: Boolean(entry.favorite),
    ...(src.length <= 480000 ? { src } : {}),
  };
  const historyPayload = {
    id: `history_${entry.id}`,
    type: "image",
    status: "completed",
    prompt: entry.prompt,
    work_id: entry.id,
    metadata: { source: entry.source, label: entry.label, ...(entry.downloadedAt ? { downloaded_at: entry.downloadedAt } : {}) },
  };
  void authenticatedRequest("/api/works", { method: "POST", body: JSON.stringify(workPayload) }).catch(() => {});
  void authenticatedRequest("/api/history", { method: "POST", body: JSON.stringify(historyPayload) }).catch(() => {});
}

function recordGeneratedArtworks(items, prompt, source) {
  const now = new Date().toISOString();
  const entries = items.map((item, index) => ({
    id: libraryId(),
    artworkId: item.assetId || item.id,
    assetId: item.assetId || item.id,
    // Keep the provider-issued ID separate from local preview IDs.  Local
    // previews are not server assets and should remain removable offline.
    serverAssetId: String(item.serverAssetId || item.assetId || ""),
    src: item.downloadUrl || item.src,
    label: item.label || `生成结果 ${index + 1}`,
    prompt: String(prompt || ""),
    source: source === "remote" ? "云端生成" : source === "processed" ? "本地 2x 重采样" : "本地预览",
    createdAt: now,
    favorite: false,
    ownerKey: state.library.ownerKey,
  }));
  state.library.items = [...entries, ...state.library.items].slice(0, 32);
  entries.forEach((entry) => {
    void saveLibraryItem(entry);
    syncLibraryEntry(entry);
  });
  renderLibrary();
}

async function restoreLibrary() {
  const ownerKey = state.library.ownerKey;
  const items = await loadLibraryItems();
  const remoteItems = await loadRemoteLibraryItems();
  if (ownerKey !== state.library.ownerKey) return;
  state.library.items = mergeLibraryItems(items, remoteItems, 32);
  renderLibrary();
}

function libraryItemsForView() {
  return filterLibraryItems(state.library.items, state.library.view);
}

function renderLibrary() {
  if (!libraryList || !libraryDialog) return;
  const titles = { works: "我的作品", favorites: "收藏夹", history: "历史记录", downloads: "下载管理" };
  const items = libraryItemsForView();
  libraryTitle.textContent = titles[state.library.view] || titles.works;
  libraryCount.textContent = String(items.length);
  document.querySelectorAll("[data-library-view]").forEach((button) => button.classList.toggle("is-active", button.dataset.libraryView === state.library.view));
  libraryEmpty.hidden = items.length > 0;
  libraryList.innerHTML = items.map((item) => {
    const label = escapeMarkup(item.label || "生成结果");
    const prompt = escapeMarkup(item.prompt || "无提示词记录");
    const source = escapeMarkup(item.source || "图片结果");
    const image = escapeMarkup(item.src || "");
    const id = escapeMarkup(item.id);
    const serverAssetId = serverAssetIdForLibraryItem(item);
    const deleteAssetAction = serverAssetId
      ? `<button type="button" data-library-action="delete-asset" data-library-id="${id}">删除资产</button>`
      : "";
    return `<article class="library-item"><img src="${image}" alt="${label}" /><div class="library-item-body"><strong>${label}</strong><p>${prompt}</p><span class="library-item-meta">${source} · ${formatLibraryTime(item.createdAt)}</span><div class="library-item-actions"><button type="button" data-library-action="download" data-library-id="${id}">下载</button><button type="button" class="${item.favorite ? "is-favorite" : ""}" data-library-action="favorite" data-library-id="${id}">${item.favorite ? "取消收藏" : "收藏"}</button>${deleteAssetAction}<button type="button" data-library-action="remove" data-library-id="${id}">移除</button></div></div></article>`;
  }).join("");
}

function openLibrary(view = "works") {
  state.library.view = view;
  renderLibrary();
  if (typeof libraryDialog.showModal === "function" && !libraryDialog.open) libraryDialog.showModal();
}

function libraryItemById(id) {
  return state.library.items.find((item) => item.id === id) || null;
}

function serverAssetIdForLibraryItem(item) {
  if (!item || typeof item !== "object") return "";
  const explicit = String(item.serverAssetId || "").trim();
  if (explicit) return explicit;
  const candidate = String(item.assetId || item.artworkId || "").trim();
  // IDs created by the offline renderer are metadata only.  Calling the
  // server with them would turn a local remove into an unexpected 404.
  return candidate && !candidate.startsWith("asset_local_") ? candidate : "";
}

async function deleteServerAsset(item) {
  const assetId = serverAssetIdForLibraryItem(item);
  if (!assetId || typeof window === "undefined" || !/^https?:$/.test(window.location.protocol)) {
    return false;
  }
  try {
    await authenticatedRequest(`/api/assets/${encodeURIComponent(assetId)}`, { method: "DELETE" });
    return true;
  } catch (error) {
    if (error instanceof ApiRequestError) {
      const detail = error.details?.detail;
      error.code = typeof detail === "object" ? detail?.code || error.code : error.code || "asset_delete_failed";
      error.status = error.status || Number(error.details?.status) || 0;
      error.references = typeof detail === "object" ? detail?.references : undefined;
    }
    throw error;
  }
}

async function downloadLibraryItem(item) {
  if (!item?.src) {
    showToast("该作品没有可下载的图片数据。 ");
    return;
  }
  let href = item.src;
  if (/^\/(api)\//i.test(href)) {
    try {
      const response = await authenticatedRequest(href, { responseType: "response", headers: { Accept: "image/*,application/octet-stream" } });
      href = URL.createObjectURL(await response.blob());
    } catch (error) {
      showToast(error.message || "下载失败");
      return;
    }
  }
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = `${String(item.label || "image2-result").replace(/[^\w\u4e00-\u9fff-]+/g, "-").slice(0, 48) || "image2-result"}.png`;
  anchor.target = "_blank";
  anchor.rel = "noreferrer";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  if (href.startsWith("blob:")) window.setTimeout(() => URL.revokeObjectURL(href), 1000);
  item.downloadedAt = new Date().toISOString();
  await saveLibraryItem(item);
  syncLibraryEntry(item);
  if (state.library.view === "downloads") renderLibrary();
}

async function deleteRemoteLibraryRecord(path) {
  if (typeof window === "undefined" || !/^https?:$/.test(window.location.protocol)) {
    return { ok: true, skipped: true };
  }
  try {
    await authenticatedRequest(path, { method: "DELETE" });
    return { ok: true };
  } catch (error) {
    if (error instanceof ApiRequestError && error.status === 404) return { ok: true };
    if (error instanceof ApiRequestError) {
      return { ok: false, status: error.status, code: String(error.details?.detail?.code || error.code || "remote_delete_failed") };
    }
    return { ok: false, code: "remote_delete_unavailable" };
  }
}

async function deleteLibraryItemFromServer(item) {
  const workId = String(item?.serverWorkId || item?.workId || item?.id || "").trim();
  const assetId = serverAssetIdForLibraryItem(item);
  const workResult = workId
    ? await deleteRemoteLibraryRecord(`/api/works/${encodeURIComponent(workId)}`)
    : { ok: true, skipped: true };
  const historyResult = workResult.ok && workId
    ? await deleteRemoteLibraryRecord(`/api/history/${encodeURIComponent(`history_${workId}`)}`)
    : { ok: workResult.ok, skipped: true, code: workResult.code };
  // A referenced asset can only be removed after its work reference is gone.
  // If work deletion failed, leave the server asset untouched and report the
  // conflict rather than risking a dangling or cross-user delete.
  const assetResult = workResult.ok && historyResult.ok && assetId
    ? await deleteRemoteLibraryRecord(`/api/assets/${encodeURIComponent(assetId)}`)
    : { ok: workResult.ok && historyResult.ok, skipped: true, code: historyResult.code || workResult.code };
  return { work: workResult, history: historyResult, asset: assetResult, ok: workResult.ok && historyResult.ok && assetResult.ok };
}

async function handleLibraryAction(action, id) {
  const item = libraryItemById(id);
  if (!item) return;
  if (action === "download") {
    await downloadLibraryItem(item);
    return;
  }
  if (action === "favorite") {
    item.favorite = !item.favorite;
    await saveLibraryItem(item);
    syncLibraryEntry(item);
    renderLibrary();
    showToast(item.favorite ? "已加入收藏。" : "已取消收藏。 ");
    return;
  }
  if (action === "delete-asset") {
    const assetId = serverAssetIdForLibraryItem(item);
    if (!assetId) {
      showToast("该条目仅存在于本机作品库。 ");
      return;
    }
    if (typeof window !== "undefined" && typeof window.confirm === "function" && !window.confirm("确认删除这项服务端资产吗？删除后无法恢复。")) return;
    try {
      await deleteServerAsset(item);
      state.library.items = state.library.items.filter((candidate) => candidate.id !== id);
      await removeLibraryItemFromDb(id);
      renderLibrary();
      showToast("资产已删除。 ");
    } catch (error) {
      if (error?.code === "asset_in_use" || error?.status === 409) {
        showToast("资产仍被作品、历史记录或 3D 任务引用，请先移除这些引用。 ");
      } else {
        showToast(error?.message || "删除资产失败，请稍后重试。 ");
      }
    }
    return;
  }
  if (action === "remove") {
    const serverResult = await deleteLibraryItemFromServer(item);
    state.library.items = state.library.items.filter((candidate) => candidate.id !== id);
    await removeLibraryItemFromDb(id);
    renderLibrary();
    if (serverResult.asset?.code === "asset_in_use") {
      showToast("作品已移除；服务端资产仍被其他记录引用。 ");
    } else if (!serverResult.ok && serverResult.work?.code === "remote_delete_unavailable") {
      showToast("作品已从本机移除；服务端暂时无法同步删除。 ");
    } else if (!serverResult.ok) {
      showToast("作品已从本机移除；服务端删除未完成。 ");
    } else {
      showToast("作品已从作品库移除。 ");
    }
  }
}

async function dataUrlToBlob(src) {
  const value = String(src || "");
  if (!value) return null;
  if (value.startsWith("data:")) {
    const response = await fetch(value);
    return response.blob();
  }
  const sameOriginApi = value.startsWith("/") && !value.startsWith("//");
  const response = await fetch(value, sameOriginApi ? { headers: authenticatedHeaders() } : undefined);
  if (!response.ok) throw new Error(`无法读取参考图 (${response.status})`);
  return response.blob();
}

async function inspectCutoutTransparency(src) {
  try {
    const blob = await dataUrlToBlob(src);
    if (!blob) return { known: false, transparent: false };
    const mimeType = String(blob.type || "").toLowerCase();
    if (mimeType && mimeType !== "image/png") return { known: true, transparent: false, png: false };

    let image;
    if (typeof createImageBitmap === "function") {
      image = await createImageBitmap(blob);
    } else if (typeof Image !== "undefined") {
      const objectUrl = URL.createObjectURL(blob);
      image = await new Promise((resolve, reject) => {
        const element = new Image();
        element.onload = () => {
          URL.revokeObjectURL(objectUrl);
          resolve(element);
        };
        element.onerror = () => {
          URL.revokeObjectURL(objectUrl);
          reject(new Error("无法读取去背景结果"));
        };
        element.src = objectUrl;
      });
    } else {
      return { known: false, transparent: false };
    }

    const sourceWidth = Number(image.width || image.naturalWidth || 0);
    const sourceHeight = Number(image.height || image.naturalHeight || 0);
    if (!sourceWidth || !sourceHeight) {
      image.close?.();
      return { known: false, transparent: false };
    }
    const scale = Math.min(1, Math.sqrt(1000000 / (sourceWidth * sourceHeight)) || 1);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(sourceWidth * scale));
    canvas.height = Math.max(1, Math.round(sourceHeight * scale));
    const context = canvas.getContext("2d", { willReadFrequently: true });
    if (!context) {
      image.close?.();
      return { known: false, transparent: false };
    }
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
    image.close?.();
    let transparentPixels = 0;
    for (let index = 3; index < pixels.length; index += 4) {
      if (pixels[index] < 32) transparentPixels += 1;
    }
    const pixelCount = pixels.length / 4;
    return { known: true, transparent: transparentPixels >= Math.max(16, Math.floor(pixelCount * 0.001)), png: true };
  } catch {
    // Cross-origin provider URLs and restricted canvases are best-effort checks.
    return { known: false, transparent: false };
  }
}

async function cutoutWarning(items) {
  const checks = await Promise.all((Array.isArray(items) ? items : []).map((item) => inspectCutoutTransparency(item?.src)));
  const known = checks.filter((check) => check.known);
  if (known.length && known.every((check) => !check.transparent)) {
    return "未检测到透明区域；image2 可能返回了不透明背景，请重试或调整提示词。";
  }
  return "";
}

function readAdvancedSettings() {
  const quality = document.querySelector("#qualitySelect")?.value || state.advanced.quality;
  const background = document.querySelector("#backgroundSelect")?.value || state.advanced.background;
  const outputFormat = document.querySelector("#outputFormatSelect")?.value || state.advanced.outputFormat;
  return { quality, background, outputFormat };
}

async function generateImage() {
  if (state.generation.busy) return;
  const prompt = promptInput.value.trim();
  if (!prompt) {
    showToast("先输入创作描述，再生成图片。 ");
    promptInput.focus();
    return;
  }
  if (["image-to-image", "inpaint"].includes(state.currentTool) && !state.referenceImage) {
    showToast("请先选择一张参考图片。 ");
    referenceImageInput?.click();
    return;
  }
  if (state.currentTool === "inpaint" && !state.maskImage) {
    showToast("局部重绘需要先选择 PNG 遮罩。 ");
    maskImageInput?.click();
    return;
  }

  const count = Number(document.querySelector("#countSelect")?.value || 4);
  const model = document.querySelector("#modelSelect")?.value || "gpt-image-2";
  const ratio = document.querySelector("#ratioSelect")?.value || "16:9";
  const style = document.querySelector("#styleSelect")?.value || "";
  const advanced = readAdvancedSettings();
  const size = imageSizeForRatio(ratio);
  const requestPrompt = state.currentTool === "cutout"
    ? prompt
    : style && !prompt.includes(style)
      ? `${prompt}，${style}`
      : prompt;
  const requestId = state.generation.requestId + 1;
  state.generation.requestId = requestId;
  setGenerationState({ busy: true, source: "pending", message: "正在请求图片服务..." });
  showToast("正在生成图片，请稍候... ");

  try {
    let response;
    if (state.currentTool === "inpaint") {
      response = await createFeature.inpaint({ image: state.referenceImage, mask: state.maskImage, prompt: requestPrompt, model, count, size, ...advanced });
    } else if (state.currentTool === "image-to-image") {
      response = await createFeature.edit({ image: state.referenceImage, prompt: requestPrompt, model, count, size, ...advanced });
    } else if (state.currentTool === "cutout") {
      const selected = currentArtwork();
      const image = await dataUrlToBlob(selected?.src);
      if (!image) throw new Error("AI 去背景需要先选择一张候选图片。 ");
      response = await createFeature.cutout({ image, prompt: requestPrompt, model, count, size, quality: advanced.quality });
    } else if (state.currentTool === "style") {
      const selected = currentArtwork();
      const image = await dataUrlToBlob(selected?.src);
      if (!image) throw new Error("风格迁移需要先选择一张候选图片。 ");
      response = await createFeature.styleTransfer({ image, prompt, style, model, count, size, ...advanced });
    } else {
      response = await createFeature.generate({ prompt: requestPrompt, model, count, size, ...advanced });
    }
    if (requestId !== state.generation.requestId) return;
    if (!appendGeneratedArtworks(response.items, "remote", requestPrompt)) {
      throw new Error("图片服务没有返回可展示的图片");
    }
    const transparencyWarning = state.currentTool === "cutout" ? await cutoutWarning(response.items) : "";
    setWorkflowStep("2");
    setGenerationState({ busy: false, source: "remote", message: state.currentTool === "cutout" ? `已展示 ${response.items.length} 张 AI 去背景结果 · 透明 PNG` : `已展示 ${response.items.length} 张图片服务结果 · ${size}` });
    showToast(transparencyWarning || (state.currentTool === "cutout" ? `已生成 ${response.items.length} 张 AI 去背景结果。` : `已生成 ${response.items.length} 张图片。`));
  } catch (error) {
    if (requestId !== state.generation.requestId) return;
    const providerMissing = error instanceof ImageProviderNotConfiguredError || error.code === "image_provider_not_configured";
    const capabilityMissing = error instanceof ImageProviderCapabilityError || error.code === "image_capability_unsupported";
    if (capabilityMissing) {
      setGenerationState({ busy: false, source: "error", message: error.message || "当前图片服务不支持该能力" });
      showToast(error.message || "当前图片服务不支持该能力。 ");
    } else if (providerMissing && state.currentTool === "cutout") {
      setGenerationState({ busy: false, source: "error", message: "图片服务未配置，无法执行 AI 去背景" });
      showToast("AI 去背景需要配置 image2 图片服务；不会伪造本地抠图结果。 ");
    } else if (providerMissing) {
      const localItems = createLocalCandidates(count, prompt);
      appendGeneratedArtworks(localItems, "fallback", requestPrompt);
      setWorkflowStep("2");
      setGenerationState({ busy: false, source: "fallback", message: "图片服务未配置，已展示本地预览" });
      showToast("图片服务未配置，已展示本地预览；配置后可生成真实图片。 ");
    } else {
      setGenerationState({ busy: false, source: "error", message: error.message || "图片服务请求失败" });
      showToast(error.message || "图片生成失败，请稍后重试。 ");
    }
  }
  void loadUsage();
}

function regenerate() {
  return generateImage();
}

function updatePromptLength() {
  promptLength.textContent = `${promptInput.value.length} / 1000`;
}

function showToast(message) {
  window.clearTimeout(state.toastTimer);
  toast.textContent = message;
  toast.classList.add("is-visible");
  state.toastTimer = window.setTimeout(() => toast.classList.remove("is-visible"), 3200);
}

function setActiveButton(selector, item) {
  document.querySelectorAll(selector).forEach((button) => button.classList.toggle("is-active", button === item));
}

function renderArtGallery() {
  const visibleIndices = state.galleryIndices.filter((index) => state.artworks[index]);
  document.querySelectorAll(".candidate-gallery .image-choice").forEach((button, position) => {
    const artIndex = visibleIndices[position];
    const artwork = state.artworks[artIndex];
    button.hidden = !artwork;
    button.disabled = !artwork;
    if (artwork) button.dataset.artIndex = String(artIndex);
    else delete button.dataset.artIndex;
    const image = button.querySelector("img");
    if (artwork && image) {
      image.src = artwork.src;
      image.alt = `${artwork.label}候选图`;
    } else if (image) {
      image.removeAttribute("src");
      image.alt = "";
    }
    const sourceLabel = button.querySelector(".image-actions");
    if (sourceLabel) sourceLabel.textContent = artwork?.source === "remote" ? "云端结果" : artwork?.source === "processed" ? "本地 2x 重采样" : "本地预览";
    button.querySelector(".selected-badge")?.toggleAttribute("hidden", !artwork || artIndex !== state.selectedIndex);
    button.classList.toggle("is-selected", Boolean(artwork) && artIndex === state.selectedIndex);
  });

  const start = state.thumbnailPage * 5;
  const thumbnailIndexes = Array.from({ length: 5 }, (_, index) => (start + index) % state.artworks.length);
  candidateThumbnails.innerHTML = thumbnailIndexes
    .map((artIndex) => {
      const art = state.artworks[artIndex];
      return `<button class="${artIndex === state.selectedIndex ? "is-selected" : ""}" type="button" data-thumbnail-index="${artIndex}" aria-label="选择${art.label}"><img src="${art.src}" alt="${art.label}" /></button>`;
    })
    .join("");

  const selected = currentArtwork();
  if (selected) {
    threeDSourcePreview.src = selected.src;
  }
}

function selectArtwork(index) {
  if (!state.artworks[index]) return;
  state.selectedIndex = index;
  renderArtGallery();
  showToast(`已选中${state.artworks[index].label}，可作为后续 3D 任务输入。`);
}

function makePromptTags() {
  const tagSets = [
    ["赛博朋克", "未来城市", "霓虹光", "夜景", "写实", "动画国风"],
    ["产品视觉", "设计语言", "材质表现", "干净背景", "商业摄影", "高细节"],
    ["电影构图", "柔和光影", "空间叙事", "广角镜头", "概念设计", "真实纹理"],
  ];
  const next = tagSets[Math.floor(Math.random() * tagSets.length)];
  const tagRow = document.querySelector(".tag-row");
  const prefix = tagRow.querySelector("span");
  const refresh = tagRow.querySelector(".refresh-tags");
  tagRow.innerHTML = "";
  tagRow.append(prefix);
  next.forEach((tag) => {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.promptTag = tag;
    button.textContent = tag;
    tagRow.append(button);
  });
  tagRow.append(refresh);
}

function configureTool(tool) {
  if (tool === "three-d") {
    document.querySelector(".three-d-panel")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    setWorkflowStep("3");
    showToast("已打开 3D 模型任务面板。 ");
    return;
  }
  if (tool === "upscale") return upscaleArtwork();
  const toolMeta = {
    "text-to-image": { title: "文生图", description: "将文字描述转为可继续编辑的图片方案。" },
    "image-to-image": { title: "图生图", description: "通过参考图约束构图、材质与视觉方向。" },
    inpaint: { title: "局部重绘", description: "使用 PNG 遮罩指定需要重新生成的区域。" },
    style: { title: "风格迁移", description: "将已选图片带入后续的风格转换流程。" },
    cutout: { title: "AI 去背景", description: "使用 image2 图生图保留主体并生成透明 PNG；结果可能重绘主体。" },
  };
  const meta = toolMeta[tool];
  if (!meta) {
    showToast("该能力已在工作台中预留，等待对应服务接入后开放。");
    return;
  }
  state.currentTool = tool;
  document.querySelector("#toolTitle").textContent = meta.title;
  document.querySelector("#toolDescription").textContent = meta.description;
  document.querySelectorAll("[data-tool]").forEach((button) => button.classList.toggle("is-active", button.dataset.tool === tool));
  if (referenceUpload) referenceUpload.hidden = !["image-to-image", "inpaint"].includes(tool);
  if (maskUpload) maskUpload.hidden = tool !== "inpaint";
  if (referenceRequirement) referenceRequirement.textContent = tool === "inpaint" ? "底图与遮罩必选" : "图生图模式必选";
  showToast(
    tool === "image-to-image"
      ? "图生图模式已就绪，请选择参考图片。"
      : tool === "inpaint"
        ? "请选择底图和 PNG 遮罩。"
        : tool === "cutout"
          ? "已选图片将作为底图，image2 会尝试输出透明背景 PNG。"
          : `${meta.title}模式已切换。`,
  );
}

async function optimizePrompt() {
  const current = promptInput.value.trim();
  if (!current) {
    showToast("先输入创作描述，再使用 AI 助手优化。 ");
    return;
  }
  if (optimizeButton) {
    optimizeButton.disabled = true;
    optimizeButton.setAttribute("aria-busy", "true");
  }
  showToast("正在请求提示词优化服务... ");
  try {
    const response = await createFeature.standardizePrompt({
      prompt: current,
      mode: ["image-to-image", "inpaint", "style", "cutout"].includes(state.currentTool) ? "edit" : "generate",
    });
    if (response.prompt) {
      promptInput.value = response.prompt.slice(0, 1000);
      updatePromptLength();
      showToast("已应用图片服务返回的提示词优化结果。 ");
      return;
    }
    throw new Error("提示词服务没有返回可用结果");
  } catch (error) {
    if (error instanceof ImageProviderNotConfiguredError || error.code === "image_provider_not_configured") {
      const suffix = "，主体清晰，构图平衡，材质层次明确，保留可用于 3D 重建的轮廓信息";
      if (!current.includes("可用于 3D 重建")) {
        promptInput.value = `${current}${suffix}`.slice(0, 1000);
        updatePromptLength();
      }
      showToast("提示词服务未配置，已应用本地优化预览。 ");
    } else {
      showToast(error.message || "提示词优化失败，请稍后重试。 ");
    }
  } finally {
    if (optimizeButton) {
      optimizeButton.disabled = false;
      optimizeButton.removeAttribute("aria-busy");
    }
  }
}

function clearReferenceImage() {
  if (state.referencePreviewUrl) URL.revokeObjectURL(state.referencePreviewUrl);
  state.referencePreviewUrl = "";
  state.referenceImage = null;
  if (referenceImageInput) referenceImageInput.value = "";
  if (referencePreview) referencePreview.hidden = true;
  if (referencePreviewImage) referencePreviewImage.removeAttribute("src");
  if (referenceFileName) referenceFileName.textContent = "";
}

function clearMaskImage() {
  state.maskImage = null;
  if (maskImageInput) maskImageInput.value = "";
  if (maskPreview) maskPreview.hidden = true;
  if (maskFileName) maskFileName.textContent = "";
}

function setReferenceImage(file) {
  if (!(file instanceof Blob) || !String(file.type || "").startsWith("image/")) {
    showToast("请选择 PNG、JPEG 或 WebP 图片。 ");
    return;
  }
  if (Number(file.size) > 2 * 1024 * 1024) {
    showToast("参考图不能超过 2 MB，请压缩后再试。 ");
    return;
  }
  if (state.referencePreviewUrl) URL.revokeObjectURL(state.referencePreviewUrl);
  state.referenceImage = file;
  state.referencePreviewUrl = URL.createObjectURL(file);
  if (referencePreviewImage) referencePreviewImage.src = state.referencePreviewUrl;
  if (referenceFileName) referenceFileName.textContent = file.name || "参考图片";
  if (referencePreview) referencePreview.hidden = false;
  showToast("参考图已载入，可以开始生成。 ");
}

function setMaskImage(file) {
  if (!(file instanceof Blob) || String(file.type || "").toLowerCase() !== "image/png") {
    showToast("遮罩必须是 PNG 图片。 ");
    return;
  }
  if (Number(file.size) > 5 * 1024 * 1024) {
    showToast("遮罩不能超过 5 MB。 ");
    return;
  }
  state.maskImage = file;
  if (maskFileName) maskFileName.textContent = file.name || "mask.png";
  if (maskPreview) maskPreview.hidden = false;
  showToast("遮罩已载入。 ");
}

async function upscaleArtwork() {
  if (state.generation.busy) return;
  const selected = currentArtwork();
  if (!selected?.src) {
    showToast("请先选择一张候选图片。 ");
    return;
  }
  setGenerationState({ busy: true, source: "pending", message: "正在执行本地 2x 重采样..." });
  try {
    const blob = await dataUrlToBlob(selected.src);
    if (!blob) throw new Error("无法读取当前图片");
    const image = typeof createImageBitmap === "function"
      ? await createImageBitmap(blob)
      : await new Promise((resolve, reject) => {
        const element = new Image();
        const objectUrl = URL.createObjectURL(blob);
        element.onload = () => { URL.revokeObjectURL(objectUrl); resolve(element); };
        element.onerror = () => { URL.revokeObjectURL(objectUrl); reject(new Error("浏览器无法读取当前图片")); };
        element.src = objectUrl;
      });
    const sourceWidth = Number(image.width || image.naturalWidth || 0);
    const sourceHeight = Number(image.height || image.naturalHeight || 0);
    if (!sourceWidth || !sourceHeight) throw new Error("当前图片尺寸无效");
    const scale = Math.min(2, Math.sqrt((16 * 1024 * 1024) / (sourceWidth * sourceHeight)) || 1);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(sourceWidth, Math.round(sourceWidth * scale));
    canvas.height = Math.max(sourceHeight, Math.round(sourceHeight * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("浏览器不支持图像重采样");
    context.imageSmoothingEnabled = true;
    context.imageSmoothingQuality = "high";
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    image.close?.();
    const result = {
      id: `asset_local_upscale_${Date.now()}`,
      type: selected.type || artworkTypeForPrompt(promptInput.value),
      label: `${selected.label || "图片"} · 2x`,
      src: canvas.toDataURL("image/png"),
    };
    appendGeneratedArtworks([result], "processed", promptInput.value.trim());
    setGenerationState({ busy: false, source: "processed", message: `已完成本地 ${scale >= 1.99 ? "2x" : "受限 2x"} 高质量重采样` });
    showToast("高清放大完成；这是本地高质量重采样，不会产生云端扣费。 ");
  } catch (error) {
    setGenerationState({ busy: false, source: "error", message: error.message || "高清放大失败" });
    showToast(error.message || "高清放大失败，请换一张图片重试。 ");
  }
}

async function prepareInpaint() {
  configureTool("inpaint");
  setWorkflowStep("2");
  const selected = currentArtwork();
  if (!selected?.src) {
    referenceImageInput?.click();
    return;
  }
  try {
    const blob = await dataUrlToBlob(selected.src);
    if (!blob) throw new Error("无法读取已选图片");
    setReferenceImage(blob);
    maskImageInput?.click();
  } catch (error) {
    showToast(error?.message || "无法载入已选图片，请手动选择底图。 ");
    referenceImageInput?.click();
  }
}

function renderInspiration() {
  const items = inspirationItems.filter((item) => state.inspirationFilter === "all" || item.type === state.inspirationFilter || (state.inspirationFilter === "vehicle" && item.type === "vehicle"));
  inspirationGrid.innerHTML = "";
  items.forEach((item) => {
    const artType = item.type === "character" ? "character" : item.type === "animation" ? "mechanical" : item.type;
    const art = createArtwork(item.seed, artType);
    const button = document.createElement("button");
    button.className = "inspiration-card";
    button.type = "button";
    button.dataset.inspirationId = item.id;
    button.innerHTML = `<span class="inspiration-art"><img src="${art.src}" alt="${item.title}" /></span><div><strong>${item.title}</strong><span>${item.subtitle}</span></div>`;
    inspirationGrid.append(button);
  });
}

function selectInspiration(itemId) {
  const item = inspirationItems.find((candidate) => candidate.id === itemId);
  if (!item) return;
  promptInput.value = item.prompt;
  updatePromptLength();
  configureTool("text-to-image");
  document.querySelector("#create").scrollIntoView({ behavior: "smooth", block: "start" });
  showToast(`已将“${item.title}”带入提示词编辑器。`);
}

function readThreeDOptions() {
  const precision = document.querySelector("input[name='precision']:checked")?.value || "standard";
  const formats = Array.from(document.querySelectorAll("input[name='format']:checked:not(:disabled)")).map((input) => input.value);
  return { precision, formats };
}

function loadThreeDViewerModule() {
  if (!threeDViewerModulePromise) {
    threeDViewerModulePromise = import("./three-d-viewer.js").catch((error) => {
      // Allow a later completed job to retry after a transient asset/module
      // load failure instead of caching a rejected dynamic import forever.
      threeDViewerModulePromise = null;
      throw error;
    });
  }
  return threeDViewerModulePromise;
}

function renderThreeDPreview(job) {
  const previewCopy = document.querySelector("#modelPreview .preview-copy");
  if (!previewCopy) return;
  const clearViewer = () => {
    threeDViewerLoadToken += 1;
    threeDViewer?.clear();
    modelPreview?.classList.remove("has-model");
  };
  if (!job) {
    clearViewer();
    previewCopy.innerHTML = '<span class="tool-icon icon-cube" aria-hidden="true"></span><strong>等待真实模型</strong><small>提交任务后在此显示服务端状态；模型资产由服务商返回。</small>';
    return;
  }
  const status = String(job.status || "queued");
  const result = job.result && typeof job.result === "object" ? job.result : {};
  const assetId = String(result.asset_id || result.assetId || "").trim();
  const assetUrl = String(result.download_url || result.downloadUrl || result.url || (assetId ? `/api/assets/${encodeURIComponent(assetId)}/content` : "")).trim();
  const loadableUrl = /^(https?:|\/)/i.test(assetUrl);
  if (status === "succeeded" && result.available && loadableUrl) {
    previewCopy.innerHTML = `<strong>3D 模型已完成</strong><small>拖动旋转，滚轮缩放。</small><a class="preview-download" href="${escapeMarkup(assetUrl)}" target="_blank" rel="noreferrer">下载模型</a>`;
    const loadToken = ++threeDViewerLoadToken;
    void loadThreeDViewerModule().then(({ ThreeDViewer }) => {
      if (loadToken !== threeDViewerLoadToken) return false;
      threeDViewer ||= new ThreeDViewer(modelPreview);
      modelPreview?.classList.add("has-model");
      return threeDViewer.load(assetUrl);
    }).catch((error) => {
      if (loadToken !== threeDViewerLoadToken) return;
      threeDViewer?.clear();
      modelPreview?.classList.remove("has-model");
      previewCopy.innerHTML = `<span class="tool-icon icon-cube" aria-hidden="true"></span><strong>模型已生成</strong><small>${escapeMarkup(error?.message || "浏览器无法加载该模型，请使用下载链接。")}</small><a class="preview-download" href="${escapeMarkup(assetUrl)}" target="_blank" rel="noreferrer">下载模型</a>`;
    });
    return;
  }
  clearViewer();
  const detail = status === "succeeded"
    ? String(result.message || "任务已完成，但当前服务未提供可下载模型。").trim()
    : status === "failed"
      ? String(job.error?.message || job.error || "任务失败，请检查服务端日志。").trim()
      : `服务端任务${threeDStatusLabel(status)}，进度 ${Math.max(0, Math.min(100, Number(job.progress) || 0))}%。`;
  previewCopy.innerHTML = `<span class="tool-icon icon-cube" aria-hidden="true"></span><strong>${escapeMarkup(threeDStatusLabel(status))}</strong><small>${escapeMarkup(detail)}</small>`;
}

function renderThreeDState() {
  const enabled = Boolean(state.capabilities?.enabled);
  const availableFormats = new Set(state.capabilities?.supportedFormats || []);
  const localSimulation = (state.capabilities?.providers || []).includes("local-simulation");
  providerState.textContent = enabled ? (localSimulation ? "3D 任务服务已接入 · 本地模拟" : "3D 服务已接入") : "3D 服务尚未接入";
  document.querySelector(".provider-status")?.classList.toggle("is-ready", enabled);
  const status = state.threeDJob?.status || "";
  const active = ["queued", "running"].includes(status);
  create3dJobButton.disabled = !enabled || active;
  create3dJobButton.textContent = !enabled ? "等待 3D 服务接入" : active ? "任务进行中..." : "生成 3D 模型";
  if (cancel3dJobButton) cancel3dJobButton.hidden = !enabled || !active;
  if (retry3dJobButton) retry3dJobButton.hidden = !enabled || !["failed", "cancelled"].includes(status);
  document.querySelectorAll("input[name='format']").forEach((input) => {
    const supported = enabled && availableFormats.has(input.value);
    input.disabled = !supported || active;
    if (input.disabled) input.checked = false;
  });
  if (enabled && !active && !document.querySelector("input[name='format']:checked:not(:disabled)")) {
    document.querySelector("input[name='format']:not(:disabled)")?.click();
  }

  if (!state.threeDJob) {
    jobPlaceholder.innerHTML = `<span class="mini-icon icon-plug" aria-hidden="true"></span><div><strong>${enabled ? (localSimulation ? "本地任务模拟已就绪" : "异步任务服务已就绪") : "已保留异步任务接口"}</strong><p>${enabled ? "提交后会显示服务端真实任务状态和进度。" : "接入服务商后将自动支持排队、进度、重试和格式下载。"}</p></div>`;
    renderThreeDPreview(null);
    return;
  }

  const job = state.threeDJob;
  const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
  const detail = job.transient_error || job.error?.message || job.error || (job.status === "succeeded" ? job.result?.message || "任务已完成。" : "正在等待服务端任务状态。");
  jobPlaceholder.innerHTML = `<span class="mini-icon icon-cube" aria-hidden="true"></span><div><strong>任务 ${escapeMarkup(threeDStatusLabel(job.status))} · ${progress}%</strong><p>${escapeMarkup(detail)}</p><div class="job-progress" aria-label="任务进度"><i style="width:${progress}%"></i></div></div>`;
  renderThreeDPreview(job);
}

async function create3DJob() {
  const selected = currentArtwork();
  if (!selected) {
    showToast("请先选择一张候选图片。 ");
    return;
  }
  const { precision, formats } = readThreeDOptions();
  if (!formats.length) {
    showToast("请至少选择一种 3D 输出格式。 ");
    return;
  }
  create3dJobButton.disabled = true;
  setWorkflowStep("3");
  create3dJobButton.textContent = "正在提交任务...";
  try {
    const response = await threeDFeature.createJob({
      sourceAssetId: String(selected.serverAssetId || selected.assetId || selected.id),
      sourceAsset: selected.serverAssetId || selected.assetId
        ? undefined
        : {
          id: selected.id,
          kind: "image",
          src: selected.src,
          label: selected.label,
          prompt: promptInput.value.trim(),
        },
      prompt: promptInput.value.trim(),
      precision,
      formats,
    });
    state.threeDJob = response.job || response;
    rememberThreeDJob(state.threeDJob);
    renderThreeDState();
    showToast("3D 任务已提交，状态将由服务端同步。 ");
    invalidateThreeDPoll();
    void pollThreeDJob(state.threeDPollToken);
  } catch (error) {
    if (error instanceof ThreeDProviderNotConfiguredError || error.code === "three_d_not_configured") {
      showToast("3D 服务尚未接入，接口契约已就绪。 ");
    } else {
      showToast(error.message || "3D 任务提交失败。 ");
    }
    renderThreeDState();
  }
}

async function cancel3DJob() {
  const jobId = state.threeDJob?.id;
  if (!jobId || !["queued", "running"].includes(state.threeDJob?.status)) return;
  cancel3dJobButton.disabled = true;
  try {
    const response = await threeDFeature.cancelJob(jobId);
    state.threeDJob = response.job || response;
    rememberThreeDJob(state.threeDJob);
    invalidateThreeDPoll();
    renderThreeDState();
    showToast("3D 任务已取消。 ");
  } catch (error) {
    showToast(error.message || "取消 3D 任务失败。 ");
  } finally {
    cancel3dJobButton.disabled = false;
  }
}

async function retry3DJob() {
  const jobId = state.threeDJob?.id;
  if (!jobId || !["failed", "cancelled"].includes(state.threeDJob?.status)) return;
  retry3dJobButton.disabled = true;
  try {
    const response = await threeDFeature.retryJob(jobId);
    state.threeDJob = response.job || response;
    rememberThreeDJob(state.threeDJob);
    renderThreeDState();
    showToast("3D 任务已重新排队。 ");
    invalidateThreeDPoll();
    void pollThreeDJob(state.threeDPollToken);
  } catch (error) {
    showToast(error.message || "重试 3D 任务失败。 ");
  } finally {
    retry3dJobButton.disabled = false;
  }
}

function invalidateThreeDPoll() {
  state.threeDPollToken += 1;
  state.threeDPollFailures = 0;
  if (state.threeDPollTimer) window.clearTimeout(state.threeDPollTimer);
  state.threeDPollTimer = null;
}

function rememberThreeDJob(job) {
  persistThreeDJob(job);
}

async function restoreThreeDJob() {
  const saved = readRememberedThreeDJob();
  if (!saved?.id) return;
  try {
    const response = await threeDFeature.getJob(saved.id);
    state.threeDJob = response.job || response;
    rememberThreeDJob(state.threeDJob);
    renderThreeDState();
    if (["queued", "running"].includes(state.threeDJob.status)) {
      invalidateThreeDPoll();
      void pollThreeDJob(state.threeDPollToken);
    }
  } catch (error) {
    if ([404, 403].includes(Number(error?.status))) {
      forgetRememberedThreeDJob();
      return;
    }
    state.threeDJob = { id: saved.id, status: "running", transient_error: "任务状态暂时无法读取，正在自动重试。" };
    renderThreeDState();
    invalidateThreeDPoll();
    scheduleThreeDPoll(state.threeDPollToken);
  }
}

function scheduleThreeDPoll(token) {
  if (token !== state.threeDPollToken) return;
  if (state.threeDPollTimer) window.clearTimeout(state.threeDPollTimer);
  const delay = Math.min(15000, 1800 * (2 ** Math.min(3, state.threeDPollFailures)));
  state.threeDPollTimer = window.setTimeout(() => {
    state.threeDPollTimer = null;
    void pollThreeDJob(token);
  }, delay);
}

async function pollThreeDJob(token = state.threeDPollToken) {
  if (token !== state.threeDPollToken) return;
  const jobId = state.threeDJob?.id;
  if (!jobId) return;
  const terminalStates = new Set(["succeeded", "failed", "cancelled"]);
  try {
    const response = await threeDFeature.getJob(jobId);
    if (token !== state.threeDPollToken) return;
    state.threeDJob = response.job || response;
    state.threeDPollFailures = 0;
    rememberThreeDJob(state.threeDJob);
    renderThreeDState();
    if (!terminalStates.has(state.threeDJob.status)) {
      scheduleThreeDPoll(token);
    }
  } catch (error) {
    if (token !== state.threeDPollToken) return;
    if ([404, 403].includes(Number(error?.status))) {
      forgetRememberedThreeDJob();
      state.threeDJob = null;
      renderThreeDState();
      return;
    }
    state.threeDPollFailures += 1;
    state.threeDJob = { ...state.threeDJob, transient_error: "任务状态暂时无法读取，正在自动重试。" };
    renderThreeDState();
    scheduleThreeDPoll(token);
  }
}

async function loadThreeDCapabilities() {
  try {
    state.capabilities = await threeDFeature.getCapabilities();
  } catch (error) {
    state.capabilities = { enabled: false, supportedFormats: ["glb", "obj", "fbx", "stl"] };
    showToast(`3D 能力检测失败：${error.message}`);
  }
  renderThreeDState();
}

function showContract() {
  if (typeof contractDialog.showModal === "function") {
    contractDialog.showModal();
  } else {
    showToast("请在 README.md 中查看 3D API 契约。 ");
  }
}

function setWorkflowStep(step) {
  const value = String(step);
  document.querySelectorAll("[data-step]").forEach((button) => {
    const active = button.dataset.step === value;
    button.classList.toggle("is-current", active);
    if (active) button.setAttribute("aria-current", "step");
    else button.removeAttribute("aria-current");
  });
}

function openAdvancedSettings() {
  ["quality", "background", "outputFormat"].forEach((key) => {
    const element = document.querySelector(`#${key === "outputFormat" ? "outputFormat" : key}Select`);
    if (element) element.value = state.advanced[key];
  });
  if (typeof advancedDialog?.showModal === "function" && !advancedDialog.open) advancedDialog.showModal();
  else showToast("当前浏览器不支持高级设置弹窗。 ");
}

function handleAction(action) {
  const informationalActions = {
    balance: "点数余额、消费记录和充值入口将在账户服务接入后显示。",
    upgrade: "会员与支付入口尚未接入此独立原型。",
    notice: "目前没有未读通知。",
    "usage-info": "创作额度为工作台层的示例数据，不会发起真实扣费。",
    edit: "局部重绘需要遮罩编辑 API，当前不会伪造可用状态。",
    upscale: "高清放大等待图像服务接入。",
  };
  if (action === "optimize") return optimizePrompt();
  if (action === "auth") return window.image2Auth?.open?.();
  if (action === "account") {
    window.image2Auth?.open?.();
    return;
  }
  if (action === "clear-prompt") {
    promptInput.value = "";
    updatePromptLength();
    promptInput.focus();
    return;
  }
  if (["works", "favorites", "history", "downloads"].includes(action)) return openLibrary(action);
  if (action === "refresh-tags") return makePromptTags();
  if (action === "generate-image") return generateImage();
  if (action === "regenerate") return regenerate();
  if (action === "advanced") return openAdvancedSettings();
  if (action === "edit") return prepareInpaint();
  if (action === "clear-mask") return clearMaskImage();
  if (action === "upscale") return upscaleArtwork();
  if (action === "transfer") return configureTool("style");
  if (action === "continue-3d") {
    document.querySelector(".three-d-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
    setWorkflowStep("3");
    showToast("已选图片将作为未来 3D 任务的 source_asset_id。 ");
    return;
  }
  if (action === "create-3d") return create3DJob();
  if (action === "cancel-3d") return cancel3DJob();
  if (action === "retry-3d") return retry3DJob();
  if (action === "clear-reference") return clearReferenceImage();
  if (action === "contract") return showContract();
  if (action === "refresh-inspiration") {
    state.inspirationFilter = "all";
    document.querySelectorAll("[data-inspiration-filter]").forEach((button) => button.classList.toggle("is-active", button.dataset.inspirationFilter === "all"));
    inspirationItems.push(inspirationItems.shift());
    renderInspiration();
    return showToast("已更新灵感方向。 ");
  }
  if (action === "next-art") {
    state.thumbnailPage = (state.thumbnailPage + 1) % Math.ceil(state.artworks.length / 5);
    return renderArtGallery();
  }
  if (action === "previous-art") {
    state.thumbnailPage = (state.thumbnailPage - 1 + Math.ceil(state.artworks.length / 5)) % Math.ceil(state.artworks.length / 5);
    return renderArtGallery();
  }
  if (informationalActions[action]) showToast(informationalActions[action]);
}

function bindEvents() {
  promptInput.addEventListener("input", updatePromptLength);
  referenceImageInput?.addEventListener("change", (event) => {
    const file = event.target.files?.[0];
    if (file) setReferenceImage(file);
  });
  maskImageInput?.addEventListener("change", (event) => {
    const file = event.target.files?.[0];
    if (file) setMaskImage(file);
  });
  batchToggle?.addEventListener("change", () => {
    if (batchToggle.checked) {
      countSelect.disabled = false;
      if (countSelect.value === "1") countSelect.value = "4";
    } else {
      countSelect.value = "1";
      countSelect.disabled = true;
    }
  });
  advancedForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    state.advanced = readAdvancedSettings();
    advancedDialog?.close();
    showToast("高级生成设置已应用。 ");
  });
  resetAdvancedButton?.addEventListener("click", () => {
    state.advanced = { quality: "auto", background: "auto", outputFormat: "png" };
    ["qualitySelect", "backgroundSelect", "outputFormatSelect"].forEach((id, index) => {
      const values = ["auto", "auto", "png"];
      const element = document.querySelector(`#${id}`);
      if (element) element.value = values[index];
    });
  });
  document.addEventListener("click", (event) => {
    const libraryTab = event.target.closest("[data-library-view]");
    if (libraryTab) {
      state.library.view = libraryTab.dataset.libraryView || "works";
      return renderLibrary();
    }

    const libraryAction = event.target.closest("[data-library-action]");
    if (libraryAction) {
      return handleLibraryAction(libraryAction.dataset.libraryAction, libraryAction.dataset.libraryId);
    }

    const promptTag = event.target.closest("[data-prompt-tag]");
    if (promptTag) {
      const tag = promptTag.dataset.promptTag;
      promptInput.value = `${promptInput.value.trim().replace(/[，,。]?$/, "")}，${tag}`;
      updatePromptLength();
      promptInput.focus();
      return;
    }

    const artChoice = event.target.closest("[data-art-index]");
    if (artChoice) return selectArtwork(Number(artChoice.dataset.artIndex));

    const thumb = event.target.closest("[data-thumbnail-index]");
    if (thumb) return selectArtwork(Number(thumb.dataset.thumbnailIndex));

    const inspiration = event.target.closest("[data-inspiration-id]");
    if (inspiration) return selectInspiration(inspiration.dataset.inspirationId);

    const tool = event.target.closest("[data-tool]");
    if (tool) return configureTool(tool.dataset.tool);

    const material = event.target.closest("[data-material]");
    if (material) {
      setActiveButton("[data-material]", material);
      return showToast("材质预设已选择；实际材质由 3D 服务商返回。 ");
    }

    const filter = event.target.closest("[data-inspiration-filter]");
    if (filter) {
      state.inspirationFilter = filter.dataset.inspirationFilter;
      setActiveButton("[data-inspiration-filter]", filter);
      return renderInspiration();
    }

    const step = event.target.closest("[data-step]");
    if (step) {
      const value = step.dataset.step;
      setWorkflowStep(value);
      if (value === "1") {
        document.querySelector("#promptInput")?.focus();
      } else if (value === "2") {
        document.querySelector(".candidate-gallery")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        showToast("已定位到图片优化与编辑区域。 ");
      } else if (value === "3") {
        document.querySelector(".three-d-panel")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
      return;
    }

    const topnav = event.target.closest("[data-topnav]");
    if (topnav) {
      setActiveButton("[data-topnav]", topnav);
      if (topnav.dataset.topnav === "create") document.querySelector("#create").scrollIntoView({ behavior: "smooth" });
      else if (topnav.dataset.topnav === "inspiration") document.querySelector("#inspiration").scrollIntoView({ behavior: "smooth" });
      else if (topnav.dataset.topnav === "works") openLibrary("works");
      else showToast("该导航页将在项目资产和账户服务接入后开放。 ");
      return;
    }

    const action = event.target.closest("[data-action]");
    if (action) handleAction(action.dataset.action);
  });
}

function initialize() {
  state.library.ownerKey = libraryOwnerKey(window.image2Auth?.getUser?.());
  createInitialArtwork();
  updatePromptLength();
  setGenerationState({ busy: false, source: "fallback", message: "本地预览已就绪" });
  renderArtGallery();
  renderInspiration();
  void restoreLibrary();
  void restoreThreeDJob();
  void loadUsage();
  bindEvents();
  if (batchToggle?.checked === false && countSelect) {
    countSelect.value = "1";
    countSelect.disabled = true;
  }
  loadThreeDCapabilities();
  window.addEventListener("image2-auth-change", (event) => {
    invalidateThreeDPoll();
    state.threeDJob = null;
    forgetRememberedThreeDJob();
    state.library.ownerKey = libraryOwnerKey(event.detail || window.image2Auth?.getUser?.());
    state.library.items = [];
    createInitialArtwork();
    clearReferenceImage();
    clearMaskImage();
    renderArtGallery();
    renderLibrary();
    void loadThreeDCapabilities();
    void loadUsage();
    void restoreLibrary();
  });
}

initialize();
