// sw.js — Apeiron uchun oddiy PWA service worker.
//
// MAQSAD: o'rnatiladigan PWA/TWA uchun statik assetlarni boshqarish.
// API javoblari, autentifikatsiyalangan so'rovlar va foydalanuvchiga
// tegishli ma'lumotlar hech qachon service-worker cache'iga yozilmaydi.

const CACHE_NAME = "apeiron-static-v1";

// Legacy API yo'llari. Yangi API endpointlar /api/ ostida bo'ladi;
// ularning barchasi quyida alohida ravishda cache'dan chiqariladi.
const API_PATH_RE = /^\\/(chat|auth|history|sessions|files|projects|google-docs|rate-limit|usage|health)(\\/|$)/;

self.addEventListener("install", (event) => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // Hech qanday API yoki Authorization bilan yuborilgan javobni
  // offline cache'ga yozmaymiz (jumladan /api/workspace/*).
  if (url.pathname === "/api" || url.pathname.startsWith("/api/")) return;
  if (API_PATH_RE.test(url.pathname)) return;
  if (request.headers.has("Authorization")) return;

  event.respondWith(
    fetch(request)
      .then((response) => {
        if (response && response.ok && response.type === "basic") {
          const cacheControl = response.headers.get("Cache-Control") || "";
          if (!/\\b(no-store|private)\\b/i.test(cacheControl)) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(request, clone));
          }
        }
        return response;
      })
      .catch(() => caches.match(request))
  );
});
