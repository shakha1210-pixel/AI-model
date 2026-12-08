// Umumiy autentifikatsiya yordamchisi: server tanlagan rejimga amal qiladi.
(function () {
  "use strict";
  let cookieMode = false;
  const modeReady = fetch("/auth/session-config", { credentials: "same-origin", cache: "no-store" })
    .then((response) => response.ok ? response.json() : {})
    .then((config) => { cookieMode = config.cookie_auth_enabled === true; })
    .catch(() => {});
  function cookieValue(name) {
    const prefix = name + "=";
    const item = document.cookie.split("; ").find((part) => part.startsWith(prefix));
    return item ? decodeURIComponent(item.slice(prefix.length)) : "";
  }
  function authHeaders(extra, method) {
    const headers = { ...(extra || {}) };
    const token = cookieMode ? "" : localStorage.getItem("access_token");
    if (cookieMode) localStorage.removeItem("access_token");
    if (token) headers.Authorization = "Bearer " + token;
    const requestMethod = (method || headers.method || "GET").toUpperCase();
    if (cookieMode && !["GET", "HEAD", "OPTIONS"].includes(requestMethod)) {
      const csrf = cookieValue("apeiron_csrf");
      if (csrf) headers["X-CSRF-Token"] = csrf;
    }
    return headers;
  }
  function hasSessionHint() {
    return cookieMode ? Boolean(cookieValue("apeiron_session_hint")) : Boolean(localStorage.getItem("access_token"));
  }
  function goToLogin() {
    localStorage.removeItem("access_token");
    localStorage.removeItem("user_name");
    localStorage.removeItem("user_email");
    window.location.href = "login.html";
  }
  async function authFetch(path, options) {
    await modeReady;
    const opts = { ...(options || {}) };
    opts.headers = authHeaders(opts.headers, opts.method);
    opts.credentials = "same-origin";
    const res = await fetch(path, opts);
    if (res.status === 401) { goToLogin(); return new Promise(() => {}); }
    return res;
  }
  modeReady.then(() => { if (cookieMode) localStorage.removeItem("access_token"); });
  window.AuthFetch = { authHeaders, authFetch, goToLogin, hasSessionHint, cookieValue };
})();
