(function () {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const pending = new Map();
  let sequence = 0;
  let attached = false;
  let queue = Promise.resolve();

  // Раньше токен хранился в localStorage; теперь вход только через
  // HttpOnly-cookie, а URL не содержит секретов (не попадает в историю/прокси).
  try {
    localStorage.removeItem("jarvis_remote_token");
  } catch (error) {
    /* storage unavailable */
  }

  function packageReady() {
    return Boolean(
      window.webview2 &&
        window.webview2.api &&
        typeof window.webview2.api.rpc === "function" &&
        window.webview2.transport &&
        window.webview2.transport.wmemo
    );
  }

  function remoteMode() {
    return /^https?:$/.test(window.location.protocol);
  }

  function fail(id, message) {
    const item = pending.get(id);
    if (!item) return;
    pending.delete(id);
    clearTimeout(item.timer);
    item.reject(new Error(message || "Ошибка JARVIS"));
  }

  const METHOD_TIMEOUTS = {
    bootstrap: 30000,
    mini_bootstrap: 30000,
    client_ready: 30000,
    doctor_check: 60000,
    camera_look: 90000,
    mini_result: 30000,
    mini_speak: 30000,
    get_pairing: 30000,
    remote_start: 45000,
    send_message: 30000,
  };

  function timeoutFor(method) {
    if (method === "client_error") return 6000;
    return METHOD_TIMEOUTS[method] || 20000;
  }

  function remoteRpc(id, method, payload, timeoutMs) {
    // Авторизация — HttpOnly-cookie от POST /login. Токен в URL не нужен.
    const controller =
      typeof AbortController !== "undefined" ? new AbortController() : null;
    let aborted = false;
    const abortTimer = controller
      ? setTimeout(function () {
          aborted = true;
          try {
            controller.abort();
          } catch (error) {
            /* abort недоступен */
          }
        }, timeoutMs)
      : null;
    return fetch("/rpc", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      signal: controller ? controller.signal : undefined,
      body: JSON.stringify({
        type: "jarvis_request",
        id: id,
        method: method,
        payload: payload || {},
      }),
    })
      .then(function (response) {
        return response.text().then(function (text) {
          let data = null;
          try {
            data = JSON.parse(text);
          } catch (error) {
            data = null;
          }
          if (data && data.type === "jarvis_response") {
            deliver(data);
            return;
          }
          if (response.status === 401 || response.status === 403) {
            fail(id, "Требуется вход в JARVIS");
            return;
          }
          fail(
            id,
            response.ok
              ? "Некорректный ответ сервера"
              : "Ошибка сервера: HTTP " + response.status
          );
        });
      })
      .catch(function (error) {
        if (aborted) {
          fail(id, "Таймаут ответа JARVIS");
        } else {
          fail(
            id,
            error && error.name === "AbortError"
              ? "Таймаут ответа JARVIS"
              : "Нет связи с JARVIS"
          );
        }
      })
      .then(function () {
        if (abortTimer) clearTimeout(abortTimer);
      });
  }

  function pywebviewReady() {
    return Boolean(
      window.pywebview &&
        window.pywebview.api &&
        typeof window.pywebview.api.rpc === "function"
    );
  }

  function available() {
    return Boolean(remoteMode() || packageReady() || pywebviewReady());
  }

  function deliver(data) {
    if (!data || data.type !== "jarvis_response") return;
    const item = pending.get(data.id);
    if (!item) return;
    pending.delete(data.id);
    clearTimeout(item.timer);
    if (data.ok) {
      item.resolve(data.data);
    } else {
      item.reject(new Error(data.error || "Ошибка JARVIS"));
    }
  }

  function onMessage(event) {
    let data;
    try {
      data = JSON.parse(event.data);
    } catch (error) {
      return;
    }
    deliver(data);
  }

  window.__jarvisDeliver = function (text) {
    try {
      deliver(JSON.parse(text));
    } catch (error) {
      /* malformed payload */
    }
  };

  function attach() {
    if (attached || !(window.chrome && window.chrome.webview)) {
      return attached;
    }
    window.chrome.webview.addEventListener("message", onMessage);
    attached = true;
    return true;
  }

  async function waitForBridge(timeout = 8000) {
    const started = Date.now();
    attach();
    while (!available()) {
      if (Date.now() - started > timeout) {
        throw new Error("WebView2 bridge не готов");
      }
      await sleep(40);
      attach();
    }
    return true;
  }

  function sendRequest(id, method, payload, timeoutMs) {
    const message = JSON.stringify({
      type: "jarvis_request",
      id: id,
      method: method,
      payload: payload || {},
    });
    if (remoteMode()) {
      return remoteRpc(id, method, payload, timeoutMs);
    }
    if (pywebviewReady()) {
      return window.pywebview.api
        .rpc(message)
        .then(function (text) {
          try {
            deliver(JSON.parse(text));
          } catch (error) {
            /* malformed payload */
          }
        })
        .catch(function (error) {
          fail(id, (error && error.message) || "Ошибка моста JARVIS");
        });
    }
    if (window.webview2 && window.webview2.api && window.webview2.api.rpc) {
      return window.webview2.api
        .rpc(message)
        .then(function (text) {
          try {
            deliver(JSON.parse(text));
          } catch (error) {
            /* fall back to the message listener */
          }
        })
        .catch(function (error) {
          fail(id, (error && error.message) || "Ошибка моста JARVIS");
        });
    }
    throw new Error("WebView2 bridge не готов");
  }

  function rpcOnce(method, payload) {
    const timeoutMs = timeoutFor(method);
    return waitForBridge(Math.min(8000, timeoutMs)).then(
      () =>
        new Promise((resolve, reject) => {
          const id =
            "req-" +
            Date.now().toString(36) +
            "-" +
            (++sequence).toString(36);
          const timer = setTimeout(() => {
            pending.delete(id);
            reject(new Error("Таймаут ответа JARVIS"));
          }, timeoutMs);
          pending.set(id, { resolve, reject, timer });
          try {
            const sent = sendRequest(id, method, payload, timeoutMs);
            if (sent && typeof sent.catch === "function") {
              sent.catch(function () {});
            }
          } catch (error) {
            pending.delete(id);
            clearTimeout(timer);
            reject(error);
          }
        })
    );
  }

  function rpc(method, payload) {
    if (method === "client_error") {
      // Диагностика ошибок не должна вставать в общую очередь и
      // блокировать poll/команды; ошибки доставки игнорируем.
      if (!available()) return Promise.resolve();
      return rpcOnce(method, payload).catch(function () {});
    }
    const run = queue.then(() => rpcOnce(method, payload));
    queue = run.catch(() => {});
    return run;
  }

  async function call(name, ...args) {
    return rpc("window_action", {
      action: name,
      args: args,
    });
  }

  window.__JARVIS_API_MODE__ = pywebviewReady()
    ? "pywebview"
    : "package-rpc-ready";
  window.JarvisApi = { waitForBridge, rpc, call };
})();
