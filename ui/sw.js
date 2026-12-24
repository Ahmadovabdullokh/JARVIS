/* JARVIS service worker: app-shell cache для PWA-режима.
 * HTML — network-first; ассеты с ?v=<hash> неизменяемы — cache-first;
 * прочая статика — stale-while-revalidate. RPC (/rpc), /stt и любые
 * POST не кэшируются и не перехватываются.
 */

var CACHE = "jarvis-shell-v10";
var SHELL = [
  "./",
  "./index.html",
  "./manifest.webmanifest"
];

function isLoginPage(response) {
  return Boolean(
    response && response.headers &&
      response.headers.get("X-Jarvis-Login") === "1"
  );
}

function remember(request, response) {
  if (!response || !response.ok) return;
  // Страницу входа не кладём в офлайн-кэш приложения.
  if (isLoginPage(response)) return;
  var clone = response.clone();
  caches.open(CACHE).then(function (cache) {
    cache.put(request, clone).catch(function () {});
  });
}

function offline() {
  return new Response("JARVIS недоступен без сети.", {
    status: 503,
    statusText: "Offline",
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store"
    }
  });
}

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (cache) {
      return Promise.all(
        SHELL.map(function (url) {
          return fetch(url, { cache: "reload" })
            .then(function (response) {
              if (!response || !response.ok) return;
              if (isLoginPage(response)) return;
              return cache.put(url, response.clone());
            })
            .catch(function () {
              /* частичный кэш допустим — страница откроется и так */
            });
        })
      );
    })
  );
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(
        keys
          .filter(function (key) { return key !== CACHE; })
          .map(function (key) { return caches.delete(key); })
      );
    })
  );
  self.clients.claim();
});

self.addEventListener("fetch", function (event) {
  var request = event.request;
  if (request.method !== "GET") {
    return;
  }
  var url = new URL(request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  /* API, health, стримы и MJPEG не кэшируем — всегда сеть */
  if (url.pathname === "/rpc" || url.pathname === "/stt" ||
      url.pathname === "/health" || url.pathname === "/camera.mjpg" ||
      url.pathname === "/camera/frame" ||
      url.pathname === "/camera/landmarks" ||
      url.pathname === "/call/events" ||
      url.pathname.indexOf("/call/tts/") === 0 ||
      url.pathname.indexOf("/call/audio/") === 0) {
    return;
  }

  if (request.mode === "navigate") {
    /* HTML: свежий index с новыми хэшами, кэш — только офлайн. */
    event.respondWith(
      fetch(request)
        .then(function (response) {
          remember(request, response);
          return response;
        })
        .catch(function () {
          return caches.match(request).then(function (cached) {
            if (cached) return cached;
            return caches.match("./index.html").then(function (shell) {
              if (shell) return shell;
              return caches.match("./").then(function (root) {
                return root || offline();
              });
            });
          });
        })
    );
    return;
  }

  if (url.searchParams.has("v")) {
    /* Версионированный ассет неизменяем — сразу из кэша. */
    event.respondWith(
      caches.match(request).then(function (cached) {
        if (cached) return cached;
        return fetch(request).then(function (response) {
          remember(request, response);
          return response;
        }).catch(offline);
      })
    );
    return;
  }

  /* Остальная статика: отдать кэш и обновить его на фоне. */
  event.respondWith(
    caches.match(request).then(function (cached) {
      var network = fetch(request)
        .then(function (response) {
          remember(request, response);
          return response;
        })
        .catch(function () {
          return cached || offline();
        });
      return cached || network;
    })
  );
});
