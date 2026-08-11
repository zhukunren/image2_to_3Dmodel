import { imageClient } from "../../api/image-client.js";

/**
 * @typedef {Object} CreateFeatureDependencies
 * @property {object} [state]
 * @property {typeof imageClient} [image]
 * @property {(value: unknown) => void} [onResult]
 */

/**
 * Transport-only create feature boundary. Rendering and event wiring remain
 * in the legacy app entrypoint until each workflow is migrated.
 * @param {CreateFeatureDependencies} [dependencies]
 */
export function createCreateFeature(dependencies = {}) {
  const image = dependencies.image || imageClient;
  return {
    state: dependencies.state || null,
    standardizePrompt: (options) => image.standardizePrompt(options),
    generate: (options) => image.generate(options).then((result) => {
      dependencies.onResult?.(result);
      return result;
    }),
    edit: (options) => image.edit(options).then((result) => {
      dependencies.onResult?.(result);
      return result;
    }),
    inpaint: (options) => image.inpaint(options),
    cutout: (options) => image.cutout(options),
    styleTransfer: (options) => image.styleTransfer(options),
    cancel: (controller) => controller?.abort?.(),
  };
}

export { imageClient } from "../../api/image-client.js";
export { artworkTypeForPrompt, imageSizeForRatio } from "./presentation.js";
