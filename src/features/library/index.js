export {
  filterLibraryItems,
  isLibraryItemOwnedBy,
  libraryOwnerKey,
  mergeLibraryItems,
  normalizeRemoteWork,
} from "../../library.js";

/**
 * @param {{ load?: () => Promise<unknown>, render?: (items: unknown) => void }} [dependencies]
 */
export function createLibraryFeature(dependencies = {}) {
  return {
    load: dependencies.load || (async () => []),
    render: dependencies.render || (() => {}),
  };
}
