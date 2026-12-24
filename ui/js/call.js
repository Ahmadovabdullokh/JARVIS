(function () {
  "use strict";

  const Api = window.JarvisApi;
  const U = window.JarvisUtils;

  const el = {};

  function byId(id) {
    return document.getElementById(id);
  }

  function init() {
    if (el.overlay) return true;
    el.overlay = byId("call-overlay");
    if (!el.overlay) return false;
    el.caller = byId("call-caller");
    el.avatar = byId("call-avatar");
    el.brand = byId("call-brand");
    el.status = byId("call-status");
    el.timer = byId("call-timer");
    el.message = byId("call-message");
    el.actions = byId("call-actions");
    el.incall = byId("call-incall-actions");
    el.answer = byId("call-answer");
    el.decline = byId("call-decline");
    el.end = byId("call-end");
    if (el.answer) {
      el.answer.addEventListener("click", answerCurrent);
    }
    if (el.decline) {
      el.decline.addEventListener("click", declineCurrent);
    }
    if (el.end) {
      el.end.addEventListener("click", endCurrent);
    }
    return true;
  }

  const state = {
    current: null,
    mode: "idle", // idle | ringing | incall | ended
    hideTimer: 0,
    timerInterval: 0,
    connectedAt: 0,
    audioCtx: null,
    ringInterval: 0,
  };

  function toast(message, kind) {
    if (U && typeof U.toast === "function") {
      U.toast(message, kind || "error");
    }
  }

  // ------------------------------------------------------------------
  // Рингтон через Web Audio (без внешних файлов)
  // ------------------------------------------------------------------

  function ringBurst() {
    try {
      const AudioCtor = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtor) return;
      if (!state.audioCtx) {
        state.audioCtx = new AudioCtor();
      }
      const ctx = state.audioCtx;
      if (ctx.state === "suspended") {
        ctx.resume().catch(function () {});
      }
      const now = ctx.currentTime;
      [0, 0.32].forEach(function (offset) {
        [880, 1040].forEach(function (freq, index) {
          const osc = ctx.createOscillator();
          const gain = ctx.createGain();
          osc.type = "sine";
          osc.frequency.setValueAtTime(freq, now + offset);
          const start = now + offset + index * 0.14;
          gain.gain.setValueAtTime(0.0001, start);
          gain.gain.exponentialRampToValueAtTime(0.11, start + 0.02);
          gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.13);
          osc.connect(gain);
          gain.connect(ctx.destination);
          osc.start(start);
          osc.stop(start + 0.15);
        });
      });
    } catch (error) {
      /* звук недоступен — остаётся визуальный звонок */
    }
  }

  function startRingtone() {
    stopRingtone();
    ringBurst();
    state.ringInterval = window.setInterval(ringBurst, 2300);
  }

  function stopRingtone() {
    if (state.ringInterval) {
      window.clearInterval(state.ringInterval);
      state.ringInterval = 0;
    }
    if (state.audioCtx) {
      try {
        state.audioCtx.close();
      } catch (error) {}
      state.audioCtx = null;
    }
  }

  function unlockAudio() {
    const ctx = state.audioCtx;
    if (ctx && ctx.state === "suspended") {
      try {
        ctx.resume().catch(function () {});
      } catch (error) {}
    }
  }

  ["pointerdown", "keydown", "touchstart"].forEach(function (name) {
    document.addEventListener(name, unlockAudio, { passive: true });
  });

  function vibrate() {
    try {
      if (navigator.vibrate) {
        navigator.vibrate([500, 400, 500, 900]);
      }
    } catch (error) {}
  }

  function stopVibrate() {
    try {
      if (navigator.vibrate) navigator.vibrate(0);
    } catch (error) {}
  }

  // ------------------------------------------------------------------
  // Таймер разговора
  // ------------------------------------------------------------------

  function startTimer() {
    stopTimer();
    state.connectedAt = Date.now();
    updateTimer();
    state.timerInterval = window.setInterval(updateTimer, 500);
  }

  function stopTimer() {
    if (state.timerInterval) {
      window.clearInterval(state.timerInterval);
      state.timerInterval = 0;
    }
  }

  function updateTimer() {
    if (!el.timer) return;
    const elapsed = Math.max(
      0,
      Math.floor((Date.now() - state.connectedAt) / 1000)
    );
    const mm = String(Math.floor(elapsed / 60)).padStart(2, "0");
    const ss = String(elapsed % 60).padStart(2, "0");
    el.timer.textContent = mm + ":" + ss;
  }

  // ------------------------------------------------------------------
  // Отрисовка
  // ------------------------------------------------------------------

  function clearHideTimer() {
    if (state.hideTimer) {
      window.clearTimeout(state.hideTimer);
      state.hideTimer = 0;
    }
  }

  function populate(call) {
    const character = (call && call.character) || {};
    const name = character.name || "JARVIS";
    const ui = character.ui || {};
    const brand = ui.brand || name;
    if (el.caller) el.caller.textContent = name;
    if (el.brand) el.brand.textContent = brand;
    if (el.avatar) {
      el.avatar.textContent = name.trim().charAt(0).toUpperCase() || "J";
    }
    if (el.message) {
      el.message.textContent = call && call.text ? call.text : "";
    }
  }

  function showOverlay() {
    if (!init()) return;
    clearHideTimer();
    el.overlay.classList.remove("hidden");
  }

  function hideOverlay() {
    if (!el.overlay) return;
    clearHideTimer();
    stopRingtone();
    stopVibrate();
    stopTimer();
    el.overlay.classList.add("hidden");
    el.overlay.classList.remove("is-ringing", "is-incall");
    state.current = null;
    state.mode = "idle";
  }

  function showIncoming(call, options) {
    if (!init()) return;
    if (!call || !call.id) return;
    if (call.desktop === false && !(options && options.force)) return;
    state.current = call;
    state.mode = "ringing";
    populate(call);
    showOverlay();
    el.overlay.classList.add("is-ringing");
    el.overlay.classList.remove("is-incall");
    if (el.status) el.status.textContent = "Входящий звонок…";
    if (el.timer) el.timer.hidden = true;
    if (el.message) el.message.hidden = true;
    if (el.actions) el.actions.hidden = false;
    if (el.incall) el.incall.hidden = true;
    startRingtone();
    if (call.vibrate !== false) vibrate();
  }

  function showInCall(call) {
    if (!init()) return;
    if (!call || !call.id) return;
    if (state.current && state.current.id !== call.id) return;
    state.current = call;
    state.mode = "incall";
    populate(call);
    showOverlay();
    stopRingtone();
    stopVibrate();
    el.overlay.classList.remove("is-ringing");
    el.overlay.classList.add("is-incall");
    if (el.status) el.status.textContent = "Идёт разговор";
    if (el.timer) {
      el.timer.hidden = false;
      startTimer();
    }
    if (el.message) {
      el.message.hidden = !(call.text);
      el.message.textContent = call.text || "";
    }
    if (el.actions) el.actions.hidden = true;
    if (el.incall) el.incall.hidden = false;
  }

  function showEnded(call) {
    if (!init()) return;
    if (state.current && call && call.id && state.current.id !== call.id) {
      return;
    }
    if (
      state.mode === "ended" &&
      (!call || !call.id || !state.current ||
        state.current.id === call.id)
    ) {
      // Повторный sync/событие не должны перезапускать таймер скрытия.
      return;
    }
    const wasInCall = state.mode === "incall";
    stopRingtone();
    stopVibrate();
    stopTimer();
    el.overlay.classList.remove("is-ringing", "is-incall");
    if (el.actions) el.actions.hidden = true;
    if (el.incall) el.incall.hidden = true;
    if (el.timer) el.timer.hidden = true;
    let message = "Звонок завершён";
    const callState = call ? call.state : "";
    if (callState === "declined") message = "Звонок отклонён";
    else if (callState === "missed") message = "Пропущенный звонок";
    else if (!wasInCall && el.status) message = "Звонок завершён";
    if (el.status) el.status.textContent = message;
    state.mode = "ended";
    clearHideTimer();
    state.hideTimer = window.setTimeout(function () {
      hideOverlay();
    }, wasInCall ? 700 : 900);
  }

  function showAnsweredElsewhere(call) {
    if (!init()) return;
    stopRingtone();
    stopVibrate();
    el.overlay.classList.remove("is-ringing");
    if (el.actions) el.actions.hidden = true;
    if (el.incall) el.incall.hidden = true;
    if (el.timer) el.timer.hidden = true;
    if (el.status) {
      el.status.textContent = call && call.answered_by === "android"
        ? "Звонок принят на телефоне"
        : "Звонок принят";
    }
    state.mode = "ended";
    clearHideTimer();
    state.hideTimer = window.setTimeout(hideOverlay, 1200);
  }

  // ------------------------------------------------------------------
  // Публичные действия
  // ------------------------------------------------------------------

  function isRemoteMode() {
    return /^https?:$/.test(window.location.protocol);
  }

  async function callAction(action, callId) {
    if (isRemoteMode()) {
      const response = await fetch("/call/ack", {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ call_id: callId, action: action }),
      });
      const data = await response.json();
      if (!data || !data.ok) {
        throw new Error((data && data.error) || "Ошибка звонка");
      }
      return { ok: true, call: data.call };
    }
    if (action === "answered") {
      return Api.rpc("call_answer", { call_id: callId });
    }
    if (action === "declined") {
      return Api.rpc("call_decline", { call_id: callId });
    }
    return Api.rpc("call_end", { call_id: callId });
  }

  async function answerCurrent() {
    const call = state.current;
    if (!call || !call.id || state.mode !== "ringing") return;
    try {
      const result = await callAction("answered", call.id);
      const answered = (result && result.call) || call;
      showInCall(answered);
    } catch (error) {
      toast(error.message || "Не удалось ответить на звонок.");
    }
  }

  async function declineCurrent() {
    const call = state.current;
    if (!call || !call.id) return;
    stopRingtone();
    stopVibrate();
    try {
      await callAction("declined", call.id);
    } catch (error) {
      /* событие call_ended всё равно придёт */
    }
    showEnded({ id: call.id, state: "declined" });
  }

  async function endCurrent() {
    const call = state.current;
    if (!call || !call.id) return;
    try {
      const result = await callAction("ended", call.id);
      const finished = (result && result.call) || {};
      showEnded({
        id: call.id,
        state: finished.state || "ended",
      });
    } catch (error) {
      // Сервер не подтвердил завершение: не прячем оверлей, чтобы
      // пользователь видел, что звонок ещё активен, и мог повторить.
      // Таймер при этом продолжает идти (его остановит showEnded).
      if (el.status) el.status.textContent = "Не удалось завершить звонок";
      toast(error.message || "Не удалось завершить звонок.");
    }
  }

  // ------------------------------------------------------------------
  // Обработчики событий/снимков
  // ------------------------------------------------------------------

  function incoming(call) {
    if (!call || !call.id) return;
    if (state.current && state.current.id === call.id
        && state.mode === "ringing") {
      state.current = call;
      populate(call);
      return;
    }
    showIncoming(call);
  }

  function answered(call) {
    if (!call || !call.id) return;
    if (!state.current || state.current.id !== call.id) {
      return;
    }
    if (state.mode === "incall") {
      return;
    }
    stopRingtone();
    stopVibrate();
    if (call.answered_by === "desktop") {
      showInCall(call);
    } else {
      showAnsweredElsewhere(call);
    }
  }

  function ended(call) {
    if (!call || !call.id) return;
    if (state.current && state.current.id !== call.id) return;
    if (!state.current) {
      // После перезагрузки HUD мог пропустить начало звонка.
      if (call.state === "ringing") return;
    }
    showEnded(call);
  }

  function sync(call) {
    if (!init()) return;
    if (!call) {
      if (state.current && state.mode !== "ended") {
        showEnded({ id: state.current.id, state: "ended" });
      }
      return;
    }
    if (call.desktop === false) return;
    if (!state.current || state.current.id !== call.id) {
      if (call.state === "ringing") {
        showIncoming(call);
      } else if (
        call.state === "answered" &&
        (call.answered_by === "desktop" || call.direction === "to_pc")
      ) {
        // После перезагрузки HUD восстанавливаем экран идущего звонка.
        state.current = null;
        showInCall(call);
      }
      return;
    }
    if (call.state === "ringing" && state.mode !== "ringing") {
      showIncoming(call);
    } else if (call.state === "answered" && state.mode === "ringing") {
      answered(call);
    } else if (call.state === "answered" && state.mode !== "incall") {
      if (call.answered_by === "desktop") {
        showInCall(call);
      }
    } else if (call.state !== "ringing" && call.state !== "answered") {
      showEnded(call);
    }
  }

  window.JarvisCall = {
    incoming: incoming,
    answered: answered,
    ended: ended,
    sync: sync,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
