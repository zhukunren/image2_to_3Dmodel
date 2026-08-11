export function imageSizeForRatio(ratio) {
  return {
    "16:9": "16:9",
    "1:1": "1:1",
    "9:16": "9:16",
    "4:3": "4:3",
  }[ratio] || "16:9";
}

export function artworkTypeForPrompt(prompt) {
  const value = String(prompt || "").toLowerCase();
  if (/车|载具|汽车|vehicle|car|automobile/.test(value)) return "vehicle";
  if (/建筑|房屋|空间|architecture|building/.test(value)) return "architecture";
  if (/人物|肖像|角色|人像|character|portrait/.test(value)) return "character";
  if (/产品|设备|商品|product|device/.test(value)) return "product";
  if (/自然|山|海|森林|风景|nature|landscape/.test(value)) return "landscape";
  if (/机械|机甲|机器人|机械|robot|mecha|mechanical/.test(value)) return "mechanical";
  if (/城市|街道|city|street/.test(value)) return "city";
  return "vehicle";
}

