// Robe Ward – shared client helpers. Loaded before Alpine (CSP build).
(function () {
  "use strict";

  const pending = [];
  let started = false;

  window.RW = {
    // Register an Alpine component: RW.component("name", () => ({ ... })).
    component(name, factory) {
      if (started && window.Alpine) {
        window.Alpine.data(name, factory);
      } else {
        pending.push([name, factory]);
      }
    },

    // Czech plural: RW.plural(3, "vzor", "vzory", "vzorů") -> "3 vzory".
    plural(n, one, few, many) {
      const a = Math.abs(n);
      const word = a === 1 ? one : a >= 2 && a <= 4 ? few : many;
      return n + " " + word;
    },
  };

  document.addEventListener("alpine:init", () => {
    started = true;
    for (const [name, factory] of pending) window.Alpine.data(name, factory);
  });

  // "⋮" menus (<details class="menu">): close on a click elsewhere, on a chosen item and on Escape.
  document.addEventListener("click", (event) => {
    for (const menu of document.querySelectorAll("details.menu[open]")) {
      if (!menu.contains(event.target) || event.target.closest(".menu li")) menu.open = false;
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    for (const menu of document.querySelectorAll("details.menu[open]")) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  });

  // Confirmation for buttons with data-confirm (no inline JS needed).
  document.addEventListener("click", (event) => {
    const el = event.target.closest("[data-confirm]");
    if (el && !window.confirm(el.dataset.confirm)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
})();
