const DEFAULT_OWNER_KEY = "anonymous";

function text(value) {
  return String(value ?? "").trim();
}

export function libraryOwnerKey(user) {
  const id = text(user?.id);
  if (id) return `user:${id}`;
  const email = text(user?.email).toLowerCase();
  return email ? `email:${email}` : DEFAULT_OWNER_KEY;
}

export function normalizeRemoteWork(work, ownerKey = DEFAULT_OWNER_KEY) {
  if (!work || typeof work !== "object") return null;
  const id = text(work.id || work.work_id || work.workId);
  if (!id) return null;
  const assetId = text(work.asset_id || work.assetId);
  const metadata = work.metadata && typeof work.metadata === "object" ? work.metadata : {};
  const createdAt = text(work.created_at || work.createdAt || work.updated_at || work.updatedAt) || new Date().toISOString();
  const src = text(work.src || work.url || work.image_url || work.imageUrl)
    || (assetId ? `/api/assets/${encodeURIComponent(assetId)}/content` : "");
  return {
    id,
    serverWorkId: id,
    artworkId: assetId || id,
    assetId: assetId || id,
    serverAssetId: assetId,
    src,
    label: text(work.title || work.name) || "未命名作品",
    prompt: text(work.prompt),
    source: text(work.source) || "服务端作品",
    createdAt,
    favorite: Boolean(work.favorite ?? work.is_favorite),
    downloadedAt: text(metadata.downloaded_at || metadata.downloadedAt),
    ownerKey,
  };
}

function itemKey(item) {
  return text(item?.serverWorkId || item?.id);
}

export function mergeLibraryItems(localItems, remoteItems, limit = 100) {
  const merged = new Map();
  for (const item of Array.isArray(remoteItems) ? remoteItems : []) {
    const key = itemKey(item);
    if (key) merged.set(key, { ...item });
  }
  for (const item of Array.isArray(localItems) ? localItems : []) {
    const key = itemKey(item);
    if (!key) continue;
    const existing = merged.get(key) || {};
    merged.set(key, {
      ...existing,
      ...item,
      serverWorkId: text(item.serverWorkId || existing.serverWorkId),
      serverAssetId: text(item.serverAssetId || existing.serverAssetId),
      downloadedAt: text(item.downloadedAt || existing.downloadedAt),
    });
  }
  return Array.from(merged.values())
    .sort((left, right) => text(right.createdAt).localeCompare(text(left.createdAt)))
    .slice(0, Math.max(1, Number(limit) || 100));
}

export function filterLibraryItems(items, view = "works") {
  const values = Array.isArray(items) ? items : [];
  if (view === "favorites") return values.filter((item) => Boolean(item?.favorite));
  if (view === "downloads") return values.filter((item) => Boolean(text(item?.downloadedAt)));
  return values;
}

export function isLibraryItemOwnedBy(item, ownerKey) {
  const itemOwner = text(item?.ownerKey);
  if (itemOwner) return itemOwner === text(ownerKey || DEFAULT_OWNER_KEY);
  return text(ownerKey || DEFAULT_OWNER_KEY) === DEFAULT_OWNER_KEY;
}

export { DEFAULT_OWNER_KEY };
