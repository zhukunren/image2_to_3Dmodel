import { request as apiRequest } from "./api/request.js";

function readToken() {
  return String(window.__image2AccessToken || "").trim();
}

function readUser() {
  return window.__image2User || null;
}

function saveSession(body) {
  const token = String(body?.access_token || body?.token || "").trim();
  if (!token) throw new Error("登录服务没有返回会话令牌");
  window.__image2AccessToken = token;
  window.__image2User = body.user || null;
  return body.user || null;
}

function clearSession() {
  window.__image2AccessToken = "";
  window.__image2User = null;
}

async function request(path, options = {}) {
  const token = window.__image2AccessToken || readToken();
  return apiRequest(path, {
    ...options,
    getAccessToken: () => token,
    errorCode: "auth_request_failed",
    errorMessage: "请求失败",
  });
}

function setDialogMode(registering) {
  const form = document.querySelector("#authForm");
  const title = document.querySelector("#authTitle");
  const submit = document.querySelector("#authSubmit");
  const switchButton = document.querySelector("#authSwitch");
  const nameField = document.querySelector(".auth-name-field");
  if (!title || !submit || !switchButton || !nameField) return;
  if (form) form.dataset.registering = registering ? "true" : "false";
  title.textContent = registering ? "创建工作台账户" : "登录工作台";
  submit.textContent = registering ? "注册并登录" : "登录";
  switchButton.textContent = registering ? "已有账户，返回登录" : "创建新账户";
  nameField.hidden = !registering;
  document.querySelector("#authPassword")?.setAttribute("autocomplete", registering ? "new-password" : "current-password");
}

function updateButton(user) {
  const button = document.querySelector("#authButton");
  const avatar = document.querySelector(".avatar-button");
  if (button) button.textContent = user ? String(user.name || user.email || "已登录").slice(0, 12) : "登录";
  if (avatar) avatar.textContent = user ? String(user.name || user.email || "U").trim().slice(0, 2).toUpperCase() : "YU";
}

async function openAuthDialog() {
  const dialog = document.querySelector("#authDialog");
  if (!dialog) return;
  const current = window.__image2User || readUser();
  const status = document.querySelector("#authStatus");
  const logout = document.querySelector("#authLogout");
  if (current) {
    setDialogMode(false);
    if (status) status.textContent = `当前账户：${current.email || current.name || "已登录"}`;
    if (logout) logout.hidden = false;
  } else {
    setDialogMode(false);
    if (status) status.textContent = "";
    if (logout) logout.hidden = true;
  }
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

async function submitAuth(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const registering = form.dataset.registering === "true";
  const status = document.querySelector("#authStatus");
  const submit = document.querySelector("#authSubmit");
  const payload = {
    email: document.querySelector("#authEmail")?.value.trim(),
    password: document.querySelector("#authPassword")?.value || "",
  };
  if (registering) payload.name = document.querySelector("#authName")?.value.trim() || "";
  if (submit) submit.disabled = true;
  if (status) status.textContent = registering ? "正在创建账户..." : "正在登录...";
  try {
    const body = await request(registering ? "/api/auth/register" : "/api/auth/login", { method: "POST", body: JSON.stringify(payload) });
    const user = saveSession(body);
    updateButton(user);
    if (status) status.textContent = "登录成功";
    window.dispatchEvent(new CustomEvent("image2-auth-change", { detail: user }));
    window.setTimeout(() => document.querySelector("#authDialog")?.close(), 250);
  } catch (error) {
    if (status) status.textContent = error.message || "登录失败";
  } finally {
    if (submit) submit.disabled = false;
  }
}

function initialize() {
  updateButton(window.__image2User);
  // Same-origin sessions are restored through the HttpOnly cookie.  The
  // bearer token returned by login remains memory-only for cross-origin APIs.
  void request("/api/auth/me", { retries: 0 }).then((body) => {
    window.__image2User = body?.user || null;
    updateButton(window.__image2User);
    window.dispatchEvent(new CustomEvent("image2-auth-change", { detail: window.__image2User }));
  }).catch(() => {});
  const form = document.querySelector("#authForm");
  const switchButton = document.querySelector("#authSwitch");
  const authButton = document.querySelector("#authButton");
  const logout = document.querySelector("#authLogout");
  form?.addEventListener("submit", submitAuth);
  switchButton?.addEventListener("click", () => {
    const registering = form?.dataset.registering !== "true";
    if (form) form.dataset.registering = registering ? "true" : "false";
    setDialogMode(registering);
  });
  authButton?.addEventListener("click", openAuthDialog);
  logout?.addEventListener("click", async () => {
    try { await request("/api/auth/logout", { method: "POST" }); } catch { /* expired sessions are already logged out */ }
    clearSession();
    updateButton(null);
    window.dispatchEvent(new CustomEvent("image2-auth-change", { detail: null }));
    document.querySelector("#authDialog")?.close();
  });
}

window.image2Auth = {
  getAccessToken: () => readToken(),
  getUser: () => readUser(),
  clear: clearSession,
  open: openAuthDialog,
};

initialize();
