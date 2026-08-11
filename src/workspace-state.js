export function createWorkspaceState() {
  return {
    artworks: [],
    galleryIndices: [0, 1, 2],
    selectedIndex: 0,
    thumbnailPage: 0,
    inspirationFilter: "all",
    capabilities: null,
    threeDJob: null,
    threeDPollToken: 0,
    threeDPollTimer: null,
    threeDPollFailures: 0,
    toastTimer: null,
    currentTool: "text-to-image",
    referenceImage: null,
    referencePreviewUrl: "",
    maskImage: null,
    library: {
      view: "works",
      items: [],
      ownerKey: "anonymous",
    },
    generation: {
      busy: false,
      source: "fallback",
      requestId: 0,
    },
    usage: null,
    advanced: {
      quality: "auto",
      background: "auto",
      outputFormat: "png",
    },
  };
}
