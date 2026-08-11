/**
 * @param {{ load?: (options?: unknown) => Promise<unknown>, record?: (entry: unknown) => Promise<unknown> }} [dependencies]
 */
export function createHistoryFeature(dependencies = {}) {
  return {
    load: dependencies.load || (async () => []),
    record: dependencies.record || (async (entry) => entry),
  };
}
