/**
 * Browser-cache boundary for the active 3D job.
 *
 * Only the opaque job identifier is cached so a page reload can resume a
 * status poll. Authentication credentials and provider responses never enter
 * this storage.
 */

export const THREE_D_JOB_STORAGE_KEY = "image2-studio-three-d-job";

function resolveStorage(storage) {
  if (storage !== undefined) return storage;
  try {
    return globalThis.localStorage;
  } catch {
    return null;
  }
}

/** @param {{ id?: string }|null|undefined} job @param {Storage} [storage] */
export function rememberThreeDJob(job, storage) {
  const id = String(job?.id || "").trim();
  const target = resolveStorage(storage);
  if (!id || !target?.setItem) return false;
  try {
    target.setItem(THREE_D_JOB_STORAGE_KEY, JSON.stringify({ id }));
    return true;
  } catch {
    return false;
  }
}

/** @param {Storage} [storage] @returns {{ id: string }|null} */
export function readRememberedThreeDJob(storage) {
  const target = resolveStorage(storage);
  if (!target?.getItem) return null;
  try {
    const value = JSON.parse(target.getItem(THREE_D_JOB_STORAGE_KEY) || "null");
    const id = String(value?.id || "").trim();
    return id ? { id } : null;
  } catch {
    return null;
  }
}

/** @param {Storage} [storage] */
export function forgetRememberedThreeDJob(storage) {
  const target = resolveStorage(storage);
  if (!target?.removeItem) return false;
  try {
    target.removeItem(THREE_D_JOB_STORAGE_KEY);
    return true;
  } catch {
    return false;
  }
}
