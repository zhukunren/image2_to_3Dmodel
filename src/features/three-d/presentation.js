export function escapeMarkup(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[character]));
}

export function threeDStatusLabel(status) {
  return {
    queued: "排队中",
    running: "生成中",
    succeeded: "已完成",
    failed: "生成失败",
    cancelled: "已取消",
  }[status] || "等待服务端响应";
}

