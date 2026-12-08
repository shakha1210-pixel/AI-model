// Umumiy autentifikatsiya yordamchisi: cookie rejimida CSRF headerini yuboradi.
(function () {
  "use strict";
  function cookieValue(name) {
    const prefix = name + "=";
    const item = document.cookie.split("; ").find((part) => part.startsWith(prefix));
    return item ? decodeURIComponent(item.slice(prefix.length)) : "";
  }
  function authHeaders(extra, method) {
    const headers = { ...(extra || {}) };
    const cookieSession = Boolean(cookieValue("apeiron_session_hint"));
    const token = cookieSession ? "" : localStorage.getItem("access_token");
    if (cookieSession) localStorage.removeItem("access_token");
    if (token) headers.Authorization = "Bearer " + token;
    const requestMethod = (method || headers.method || "GET").toUpperCase();
    if (!["GET", "HEAD", "OPTIONS"].includes(requestMethod)) {
      const csrf = cookieValue("apeiron_csrf");
      if (csrf) headers["X-CSRF-Token"] = csrf;
    }
    return headers;
  }
  function hasSessionHint() {
    return Boolean(cookieValue("apeiron_session_hint") || localStorage.getItem("access_token"));
  }
  function goToLogin() {
    localStorage.removeItem("access_token");
    localStorage.removeItem("user_name");
    localStorage.removeItem("user_email");
    window.location.href = "login.html";
  }
  async function authFetch(path, options) {
    const opts = { ...(options || {}) };
    opts.headers = authHeaders(opts.headers, opts.method);
    opts.credentials = "same-origin";
    const res = await fetch(path, opts);
    if (res.status === 401) { goToLogin(); return new Promise(() => {}); }
    return res;
  }
  if (cookieValue("apeiron_session_hint")) localStorage.removeItem("access_token");
  window.AuthFetch = { authHeaders, authFetch, goToLogin, hasSessionHint, cookieValue };
})();
