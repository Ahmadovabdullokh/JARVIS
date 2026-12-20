(function () {
  "use strict";

  const STORAGE_KEY = "jarvis.character.v1";
  let current = null;

  function readStorage() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (error) {
      return null;
    }
  }

  function writeStorage(character) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(character));
    } catch (error) {
      /* localStorage может быть недоступен в PWA-режиме */
    }
  }

  function fieldsOf(character) {
    const ui = (character && character.ui) || {};
    const address = (character && character.address) || "сэр";
    return Object.assign({}, ui, {
      name: (character && character.name) || "JARVIS",
      address: address,
      greeting: "Все системы в норме, " + address + ".",
    });
  }

  function applyFieldValues(character) {
    const values = fieldsOf(character);
    document.querySelectorAll("[data-char-field]").forEach(function (node) {
      const key = node.getAttribute("data-char-field");
      if (Object.prototype.hasOwnProperty.call(values, key) &&
          values[key] != null) {
        node.textContent = String(values[key]);
      }
    });
  }

  function applyThemeColor() {
    const meta = document.querySelector('meta[name="theme-color"]');
    if (!meta || !document.body) return;
    const value = window.getComputedStyle(document.body)
      .getPropertyValue("--bg").trim();
    if (value) meta.setAttribute("content", value);
  }

  function apply(character, options) {
    if (!character || !character.id || !document.body) return null;
    current = character;
    document.body.dataset.character = character.id;
    document.documentElement.dataset.character = character.id;
    applyFieldValues(character);
    const ui = character.ui || {};
    document.title = ui.document_title || ui.brand || character.name || "JARVIS";
    applyThemeColor();
    if (!options || options.remember !== false) {
      writeStorage(character);
    }
    document.dispatchEvent(new CustomEvent("jarvis:character", {
      detail: character,
    }));
    return character;
  }

  function restore() {
    const cached = readStorage();
    if (cached && cached.id) {
      apply(cached, { remember: false });
      return cached;
    }
    return null;
  }

  function get() {
    return current;
  }

  function name() {
    return (current && current.name) || "JARVIS";
  }

  function address() {
    return (current && current.address) || "сэр";
  }

  window.JarvisTheme = {
    apply: apply,
    restore: restore,
    get: get,
    name: name,
    address: address,
    fieldsOf: fieldsOf,
  };

  if (document.body) {
    restore();
  } else {
    document.addEventListener("DOMContentLoaded", restore);
  }
})();
