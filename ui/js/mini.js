(function () {
  "use strict";

  const U = window.JarvisUtils;
  const api = window.JarvisApi;

  const els = {
    app: document.getElementById("app"),
    button: document.getElementById("mini-button"),
    panel: document.getElementById("panel"),
    header: document.getElementById("panel-header"),
    result: document.getElementById("result"),
    input: document.getElementById("chat-input"),
    form: document.getElementById("chat-form"),
    send: document.getElementById("send-button"),
    status: document.getElementById("status-text"),
    engine: document.getElementById("engine-text"),
    stop: document.getElementById("btn-stop"),
    pin: document.getElementById("btn-pin"),
    collapse: document.getElementById("btn-collapse"),
    close: document.getElementById("btn-close"),
    badge: document.getElementById("mini-badge"),
    agentBadge: document.getElementById("agent-badge"),
    toasts: document.getElementById("toasts"),
  };

  const state = {
    mode: "button",
    busy: false,
    bridgeReady: false,
    jobId: null,
    lastAction: "",
    lastText: "",
    lastResult: null,
    chat: [],
    settings: {},
    character: null,
    engines: {},
    polling: false,
    timer: null,
  };

  const drag = {
    active: false,
    moved: false,
    ready: false,
    startX: 0,
    startY: 0,
    winX: 0,
    winY: 0,
    lastSent: 0,
    pointerId: null,
    captureTarget: null,
  };

  const ACTION_LABELS = {
    explain_screen: "Объясняю экран",
    ask_screen: "Смотрю на экран",
    read_page: "Читаю страницу",
    summarize_page: "Делаю краткое резюме",
    translate_screen: "Перевожу экран",
    translate_page: "Перевожу страницу",
    ask_page: "Ищу ответ на странице",
  };

  function assistantName() {
    return (window.JarvisTheme && window.JarvisTheme.name()) || "JARVIS";
  }

  function applyCharacter(character) {
    if (!character || !character.id) return;
    if (state.character && state.character.id === character.id) return;
    state.character = character;
    if (window.JarvisTheme) {
      window.JarvisTheme.apply(character);
    }
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function escape(value) {
    return U.escapeHtml(value);
  }

  function setMode(mode) {
    state.mode = mode === "panel" ? "panel" : "button";
    document.body.dataset.mode = state.mode;
    els.app.className = "app mode-" + state.mode;
    if (state.mode === "panel") {
      setTimeout(function () {
        if (els.input) els.input.focus();
      }, 60);
    }
  }

  window.__miniSetMode = setMode;
  window.__miniFocus = function () {
    if (els.input) els.input.focus();
  };

  function setStatus(text) {
    if (els.status) els.status.textContent = String(text || "");
  }

  function setEngine(text) {
    if (els.engine) els.engine.textContent = String(text || "");
  }

  function setBusy(busy, text) {
    state.busy = Boolean(busy);
    document.body.classList.toggle("busy", state.busy);
    if (els.stop) els.stop.hidden = !state.busy;
    if (els.send) els.send.disabled = state.busy;
    document.querySelectorAll(".quick").forEach(function (button) {
      button.disabled = state.busy;
    });
    if (els.badge) els.badge.hidden = !state.busy;
    if (state.busy) {
      setStatus(text || "Работаю…");
    } else if (!text) {
      setStatus("Готов");
    } else {
      setStatus(text);
    }
  }

  function toast(message, type) {
    if (!els.toasts) return;
    const item = document.createElement("div");
    item.className = "toast " + (type || "");
    item.textContent = String(message || "");
    els.toasts.appendChild(item);
    setTimeout(function () {
      item.style.opacity = "0";
      item.style.transform = "translateY(5px)";
      setTimeout(function () {
        item.remove();
      }, 180);
    }, 2800);
  }

  async function rpc(method, payload) {
    if (!api) throw new Error("Мост JARVIS недоступен.");
    return api.rpc(method, payload || {});
  }

  function currentScope() {
    const checked = document.querySelector(
      'input[name="scope"]:checked'
    );
    return checked ? checked.value : "active";
  }

  function actionLabel(action) {
    if (action === "chat") return assistantName() + " выполняет задачу";
    return ACTION_LABELS[action] || "Работаю";
  }

  function metaLine(meta) {
    const parts = [];
    if (meta.title) {
      parts.push(escape(U.truncate(meta.title, 90)));
    }
    if (meta.url) {
      const url = escape(meta.url);
      parts.push(
        '<a href="' +
          escape(meta.url) +
          '" target="_blank" rel="noreferrer">ссылка</a>'
      );
    }
    if (meta.source) {
      parts.push("источник: " + escape(meta.source));
    }
    if (meta.chars) {
      parts.push(escape(meta.chars) + " симв.");
    }
    if (meta.truncated) {
      parts.push("обрезано");
    }
    if (meta.engine) {
      parts.push(escape(meta.engine));
    }
    if (!parts.length) return "";
    return (
      '<div class="meta-line">' +
      parts
        .map(function (part) {
          return '<span class="chip">' + part + "</span>";
        })
        .join("") +
      "</div>"
    );
  }

  function actionsHtml() {
    return (
      '<div class="result-actions">' +
      '<button type="button" data-act="copy">Копировать</button>' +
      '<button type="button" data-act="speak">Озвучить</button>' +
      '<button type="button" data-act="main">В основной чат</button>' +
      '<button type="button" data-act="stop">Стоп</button>' +
      "</div>"
    );
  }

  function pendingHtml(label) {
    return (
      '<div class="pending"><span class="spinner"></span><span>' +
      escape(label || "Работаю…") +
      "</span></div>"
    );
  }

  function chatMessageHtml(message) {
    const role = message.role === "user" ? "user" : "assistant";
    const name = role === "user" ? "Вы" : assistantName();
    const body =
      role === "user"
        ? escape(message.text).replace(/\n/g, "<br>")
        : U.renderMarkdown(message.text || "");
    return (
      '<div class="chat-message ' +
      role +
      '">' +
      '<div class="chat-role">' +
      name +
      "</div>" +
      '<div class="chat-body">' +
      body +
      "</div>" +
      "</div>"
    );
  }

  function renderChat() {
    let html = state.chat.map(chatMessageHtml).join("");
    if (state.busy && state.lastAction === "chat") {
      html += pendingHtml(assistantName() + " выполняет задачу…");
    }
    if (state.chat.length) {
      html += actionsHtml();
    }
    els.result.innerHTML = html || "";
    els.result.scrollTop = els.result.scrollHeight;
  }

  function renderResult(result) {
    const text = String(result.text || "");
    const meta = result.meta || {};
    const body = text
      ? U.renderMarkdown(text)
      : '<div class="empty-text">Пустой ответ.</div>';
    els.result.innerHTML =
      metaLine(meta) + '<div class="result-body">' + body + "</div>" + actionsHtml();
    els.result.scrollTop = 0;
    els.result.scrollTop = els.result.scrollHeight;
  }

  function showError(message) {
    const text = String(message || "Неизвестная ошибка.");
    els.result.innerHTML =
      '<div class="chat-message assistant">' +
      '<div class="chat-role">Ошибка</div>' +
      '<div class="chat-body">' +
      escape(text) +
      "</div></div>" +
      actionsHtml();
    toast(text, "error");
    setBusy(false, "Ошибка");
  }

  function showResult(result) {
    if (!result) return;
    state.lastResult = result;
    state.lastText = String(result.text || "");
    state.lastAction = result.action || state.lastAction;
    if (state.lastAction === "chat") {
      state.chat.push({ role: "assistant", text: state.lastText });
      setBusy(false, "Готов");
      renderChat();
    } else {
      renderResult(result);
      setBusy(false, "Готов");
    }
    const elapsed = result.elapsed
      ? " · " + Number(result.elapsed).toFixed(1) + " c"
      : "";
    setEngine((result.engine || "") + elapsed);
    if (result.ok === false) {
      toast(result.error || "Не удалось выполнить действие.", "error");
    }
  }

  async function loadResult(jobId) {
    try {
      const data = await rpc("mini_result", { job_id: jobId });
      if (data && data.result) {
        showResult(data.result);
        return;
      }
      if (data && data.job && data.job.error) {
        showError(data.job.error);
      }
    } catch (error) {
      showError(error.message || String(error));
    }
  }

  async function runAction(action, extraOptions) {
    if (state.busy) {
      toast(assistantName() + " ещё занят. Дождитесь ответа или нажмите «Стоп».");
      return;
    }
    const options = Object.assign(
      {
        region: currentScope(),
      },
      extraOptions || {}
    );
    state.lastAction = action;
    state.jobId = null;
    if (action === "chat") {
      state.chat.push({ role: "user", text: String(options.text || "") });
      renderChat();
      setBusy(true, assistantName() + " выполняет задачу…");
    } else {
      els.result.innerHTML = pendingHtml(actionLabel(action));
      setBusy(true, actionLabel(action));
    }
    try {
      const response = await rpc("mini_action", {
        action: action,
        options: options,
      });
      if (response && response.job_id) {
        state.jobId = response.job_id;
      }
    } catch (error) {
      showError(error.message || String(error));
    }
  }

  function askWithInput(action) {
    const question = String(els.input.value || "").trim();
    if (!question) {
      toast("Напишите вопрос в поле ниже.");
      els.input.focus();
      return;
    }
    els.input.value = "";
    runAction(action, { question: question });
  }

  function handleEvent(event) {
    const type = String(event.type || "");
    const payload = event.payload || {};
    if (type === "screen_assistant_started") {
      state.jobId = payload.job_id || state.jobId;
      setBusy(
        true,
        payload.label ? payload.label + "…" : "Работаю…"
      );
      return;
    }
    if (type === "screen_assistant_progress") {
      const label = actionLabel(payload.action);
      const percent = Number(payload.percent || 0);
      const message = payload.message ? " · " + payload.message : "";
      setStatus(label + " · " + percent + "%" + message);
      return;
    }
    if (type === "screen_assistant_result") {
      loadResult(payload.job_id || state.jobId);
      return;
    }
    if (type === "screen_assistant_error") {
      showError(payload.error || "Не удалось выполнить действие.");
      setBusy(false, "Ошибка");
      return;
    }
    if (type === "screen_assistant_state") {
      if (!payload.busy && state.busy) {
        // Результат придёт отдельным событием; не сбрасываем раньше.
        setStatus("Завершаю…");
      }
      return;
    }
    if (type === "transcript_preview") {
      const text = String(payload || "");
      if (text && els.input && !state.busy) {
        els.input.value = text;
        els.input.focus();
        toast("Голос распознан — проверьте текст.", "warning");
      }
    }
  }

  async function poll() {
    if (document.hidden) return;
    if (!state.bridgeReady || state.polling) return;
    state.polling = true;
    try {
      const data = await rpc("mini_events");
      if (data && data.character) {
        applyCharacter(data.character);
      }
      const events = (data && data.events) || [];
      events.forEach(handleEvent);
    } catch (error) {
      /* мост может быть занят — повторим на следующем тике */
    } finally {
      state.polling = false;
    }
  }

  function pollInterval() {
    if (document.hidden) return 2000;
    if (state.busy) return 450;
    return state.mode === "panel" ? 450 : 1500;
  }

  function startPolling() {
    if (state.timer) return;
    const loop = async function () {
      await poll();
      state.timer = setTimeout(loop, pollInterval());
    };
    state.timer = setTimeout(loop, pollInterval());
  }

  function applyBootstrap(data) {
    state.settings = (data && data.settings) || {};
    state.engines = (data && data.engines) || {};
    if (data && data.character) {
      applyCharacter(data.character);
    }
    const perf = data && data.performance;
    if (perf && (perf.low || perf.ui_lite || perf.tier === "low")) {
      document.body.classList.add("perf-lite");
    }
    const ocr = state.engines.ocr || {};
    const vision = state.engines.vision || {};
    const llm = state.engines.llm || {};
    const agent = state.engines.agent || {};
    const parts = [];
    parts.push(ocr.available ? "OCR" : "vision");
    if (vision.model) parts.push(vision.model);
    if (llm.model) parts.push(llm.model);
    setEngine(parts.join(" · "));
    if (els.agentBadge) {
      els.agentBadge.hidden = !(agent.available && agent.actions);
    }
    if (data && data.enabled === false) {
      els.result.innerHTML =
        '<div class="empty-state"><div class="empty-title">Выключено</div>' +
        '<div class="empty-text">Мини-ассистент отключён в настройках.</div></div>';
      setBusy(false, "Отключено");
      return;
    }
    if (data && data.busy && data.current) {
      state.lastAction = data.current.action || state.lastAction;
      state.jobId = data.current.job_id || null;
      setBusy(
        true,
        actionLabel(state.lastAction) + "…"
      );
    }
    if (data && data.last_result) {
      showResult(data.last_result);
    }
  }

  async function boot() {
    if (!api) {
      setStatus("Мост JARVIS недоступен");
      return;
    }
    try {
      await api.waitForBridge();
      state.bridgeReady = true;
    } catch (error) {
      setStatus("Нет связи с JARVIS");
      setTimeout(boot, 1200);
      return;
    }
    try {
      const data = await rpc("mini_bootstrap");
      applyBootstrap(data);
    } catch (error) {
      toast(error.message || String(error), "error");
    }
    startPolling();
  }

  function handleResultAction(action) {
    if (action === "copy") {
      if (!state.lastText) {
        toast("Нечего копировать.");
        return;
      }
      rpc("mini_copy", { text: state.lastText })
        .then(function () {
          toast("Скопировано.");
        })
        .catch(function (error) {
          toast(error.message || String(error), "error");
        });
      return;
    }
    if (action === "speak") {
      if (!state.lastText) {
        toast("Нечего озвучивать.");
        return;
      }
      rpc("mini_speak", { text: state.lastText })
        .then(function () {
          toast("Озвучиваю.");
        })
        .catch(function (error) {
          toast(error.message || String(error), "error");
        });
      return;
    }
    if (action === "main") {
      rpc("mini_open_main").catch(function () {});
      return;
    }
    if (action === "stop") {
      rpc("mini_stop_agent").catch(function () {});
      rpc("mini_cancel", { job_id: state.jobId || undefined }).catch(
        function () {}
      );
      setBusy(false, "Остановлено");
      return;
    }
  }

  function collapse() {
    setMode("button");
    rpc("mini_window", { action: "collapse" }).catch(function () {});
  }

  function bind() {
    function startWindowDrag(event) {
      if (event.button !== 0) return;
      if (event.target.closest("button")) return;
      drag.active = true;
      drag.moved = false;
      drag.ready = false;
      drag.startX = event.screenX;
      drag.startY = event.screenY;
      drag.pointerId = event.pointerId;
      drag.captureTarget = event.currentTarget;
      if (drag.captureTarget && drag.captureTarget.setPointerCapture) {
        try {
          drag.captureTarget.setPointerCapture(event.pointerId);
        } catch (error) {
          /* pointer capture недоступен */
        }
      }
      rpc("mini_window", { action: "state" })
        .then(function (result) {
          drag.winX = result.x;
          drag.winY = result.y;
          drag.ready = true;
        })
        .catch(function () {});
    }

    function endWindowDrag(cancelled) {
      if (!drag.active) return;
      drag.active = false;
      if (drag.captureTarget && drag.pointerId != null &&
          drag.captureTarget.releasePointerCapture) {
        try {
          drag.captureTarget.releasePointerCapture(drag.pointerId);
        } catch (error) {
          /* уже отпущен */
        }
      }
      drag.pointerId = null;
      drag.captureTarget = null;
      if (cancelled) {
        drag.moved = false;
        return;
      }
      setTimeout(function () {
        drag.moved = false;
      }, 150);
    }

    els.button.addEventListener("pointerdown", function (event) {
      if (state.mode !== "button") return;
      startWindowDrag(event);
    });

    if (els.header) {
      els.header.addEventListener("pointerdown", startWindowDrag);
    }

    document.addEventListener("pointermove", function (event) {
      if (!drag.active) return;
      const dx = event.screenX - drag.startX;
      const dy = event.screenY - drag.startY;
      if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
        drag.moved = true;
      }
      if (!drag.moved || !drag.ready) return;
      const now = Date.now();
      if (now - drag.lastSent < 30) return;
      drag.lastSent = now;
      rpc("mini_window", {
        action: "move",
        x: drag.winX + dx,
        y: drag.winY + dy,
      }).catch(function () {});
    });

    document.addEventListener("pointerup", function () {
      endWindowDrag(false);
    });
    document.addEventListener("pointercancel", function () {
      endWindowDrag(true);
    });

    els.button.addEventListener("click", function () {
      if (drag.moved) {
        drag.moved = false;
        return;
      }
      if (state.mode === "button") {
        setMode("panel");
        rpc("mini_window", { action: "expand" }).catch(function () {});
      } else {
        collapse();
      }
    });

    els.collapse.addEventListener("click", collapse);
    els.close.addEventListener("click", function () {
      setMode("button");
      rpc("mini_window", { action: "hide" }).catch(function () {});
    });
    els.pin.addEventListener("click", function () {
      rpc("mini_window", { action: "pin" })
        .then(function (result) {
          toast(
            result && result.always_on_top
              ? "Закреплено поверх окон."
              : "Закрепление снято."
          );
        })
        .catch(function () {});
    });

    document.querySelectorAll(".quick").forEach(function (button) {
      button.addEventListener("click", function () {
        const action = button.getAttribute("data-action");
        if (action === "ask_screen" || action === "ask_page") {
          askWithInput(action);
        } else {
          runAction(action);
        }
      });
    });

    els.form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (state.busy) {
        toast(assistantName() + " ещё занят. Дождитесь ответа или нажмите «Стоп».");
        return;
      }
      const text = String(els.input.value || "").trim();
      if (!text) return;
      els.input.value = "";
      runAction("chat", { text: text });
    });

    els.input.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        if (event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        els.form.dispatchEvent(new Event("submit"));
      }
    });

    els.stop.addEventListener("click", function () {
      handleResultAction("stop");
    });

    els.result.addEventListener("click", function (event) {
      const target = event.target.closest("[data-act]");
      if (!target) return;
      handleResultAction(target.getAttribute("data-act"));
    });

    document.querySelectorAll('input[name="scope"]').forEach(function (input) {
      input.addEventListener("change", function () {
        state.settings.scope = currentScope();
      });
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (state.mode === "panel") {
        collapse();
      } else {
        rpc("mini_window", { action: "hide" }).catch(function () {});
      }
    });

  }

  document.addEventListener("visibilitychange", function () {
    document.body.classList.toggle("mini-paused", document.hidden);
    if (!document.hidden && state.bridgeReady) poll();
  });

  document.addEventListener("DOMContentLoaded", function () {
    bind();
    setMode("button");
    document.body.classList.toggle("mini-paused", document.hidden);
    setTimeout(boot, 60);
  });
})();
