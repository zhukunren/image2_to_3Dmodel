import { threeDClient } from "../../api/three-d-client.js";

/**
 * @param {{ client?: typeof threeDClient, onStatus?: (value: unknown) => void }} [dependencies]
 */
export function createThreeDFeature(dependencies = {}) {
  const client = dependencies.client || threeDClient;
  return {
    capabilities: () => client.getCapabilities(),
    getCapabilities: () => client.getCapabilities(),
    create: (options) => client.createJob(options).then((result) => {
      dependencies.onStatus?.(result);
      return result;
    }),
    createJob: (options) => client.createJob(options),
    get: (jobId) => client.getJob(jobId),
    getJob: (jobId) => client.getJob(jobId),
    cancel: (jobId) => client.cancelJob(jobId),
    cancelJob: (jobId) => client.cancelJob(jobId),
    retry: (jobId) => client.retryJob(jobId),
    retryJob: (jobId) => client.retryJob(jobId),
  };
}

export { threeDClient } from "../../api/three-d-client.js";
export { escapeMarkup, threeDStatusLabel } from "./presentation.js";
