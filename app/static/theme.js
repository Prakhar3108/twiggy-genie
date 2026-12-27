"use strict";
// Loaded in <head>, so the page never flashes in the wrong colours. Follows the device until the user chooses.
(() => {
  const MOON = '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/>';
  const SUN = '<circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.3M12 19.2v2.3M2.5 12h2.3M19.2 12h2.3M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M18.7 5.3l-1.6 1.6M6.9 17.1l-1.6 1.6"/>';
  const system = matchMedia("(prefers-color-scheme: dark)"), root = document.documentElement;
  const read = () => { try { return localStorage.getItem("theme"); } catch { return null; } };
  function apply(theme = read() || (system.matches ? "dark" : "light")) {
    root.dataset.theme = theme;
    document.querySelectorAll(".theme").forEach((b) => {  // the icon shows what a click brings
      b.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${theme === "dark" ? SUN : MOON}</svg>`;
      b.title = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
      b.setAttribute("aria-label", b.title);
    });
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
