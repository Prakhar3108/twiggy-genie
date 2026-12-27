"use strict";
// Loaded in <head>, so the page never flashes in the wrong colours. Follows the device until the user chooses.
(() => {
  const system = matchMedia("(prefers-color-scheme: dark)"), root = document.documentElement;
  const read = () => { try { return localStorage.getItem("theme"); } catch { return null; } };
  function apply(theme = read() || (system.matches ? "dark" : "light")) {
    root.dataset.theme = theme;
    document.querySelectorAll(".theme").forEach((b) => { b.textContent = theme === "dark" ? "Light mode" : "Dark mode"; });
  }
  apply();
  system.addEventListener("change", () => apply());
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    document.querySelectorAll(".theme").forEach((b) => {
      b.onclick = () => {
        const next = root.dataset.theme === "dark" ? "light" : "dark";
        try { localStorage.setItem("theme", next); } catch { /* private mode: lasts until reload */ }
        apply(next);
      };
    });
  });
})();
