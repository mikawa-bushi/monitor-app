/* theme.js — ダークテーマ管理 (IIFE + ES5 風 var JS)
 *
 * 契約(U00 §3):
 *   - 切り替えのボタン:   #theme-toggle(ログインページには無い)。押すと何が起きるかを名前にする
 *   - localStorage キー: "monitor-theme"  ("dark" | "light")
 *   - data-theme 属性:   <html data-theme="dark"> で切替
 *   - CustomEvent:        "monitor:themechange"
 *   - 公開 API:          window.MonitorTheme.toggle()
 *
 * <head> 内に同期読み込みすることで FOUC を防ぐ。
 */
(function () {
  "use strict";

  var STORAGE_KEY = "monitor-theme";

  function getInitialTheme() {
    var stored = null;
    try {
      stored = localStorage.getItem(STORAGE_KEY);
    } catch (e) {
      // localStorage が使えない環境
    }
    if (stored === "dark" || stored === "light") {
      return stored;
    }
    // prefers-color-scheme をフォールバックにする
    if (
      window.matchMedia &&
      window.matchMedia("(prefers-color-scheme: dark)").matches
    ) {
      return "dark";
    }
    return "light";
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
  }

  function saveTheme(theme) {
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch (e) {
      // localStorage が使えない環境
    }
  }

  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") || "light";
  }

  function labelButton() {
    var button = document.getElementById("theme-toggle");
    if (!button) return;
    button.title = currentTheme() === "dark" ? "画面を明るい色にする" : "画面を暗い色にする";
    button.setAttribute("aria-label", button.title);
  }

  function toggle() {
    var next = currentTheme() === "dark" ? "light" : "dark";
    applyTheme(next);
    labelButton();
    saveTheme(next);
    document.dispatchEvent(new CustomEvent("monitor:themechange", { detail: { theme: next } }));
  }

  // 即時適用(FOUC防止)
  var initial = getInitialTheme();
  applyTheme(initial);
  document.addEventListener("DOMContentLoaded", labelButton);

  // 公開 API
  window.MonitorTheme = {
    toggle: toggle,
    current: currentTheme,
  };
})();
