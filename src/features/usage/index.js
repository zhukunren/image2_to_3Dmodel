/**
 * @param {{ load?: () => Promise<unknown> }} [dependencies]
 */
export function createUsageFeature(dependencies = {}) {
  return { load: dependencies.load || (async () => null) };
}
