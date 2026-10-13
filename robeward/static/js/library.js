/* Library page (Alpine CSP build: logic lives here, templates only call methods).
 *
 * - libraryPage: the filter drawer on narrow screens (open/close, Escape, backdrop).
 * - sizeFilter: shows the sizes of the chosen size system and unchecks the others.
 * - measureFilter: remembers the "fits my measurements" values per browser
 *   (localStorage) and fills them in when the URL brings none.
 *
 * Also trims the parameters of the library's htmx requests (empty fields, measurement
 * values while the fit filter is off, the default sort) so pushed URLs stay readable.
 */
(function () {
  "use strict";

  const STORAGE_KEY = "robeward.library.measurements";
  const DEFAULT_SORT = "added";
  const DEFAULT_TOLERANCE = 2; // cm, as robeward.sizes.DEFAULT_TOLERANCE_CM

  function readStored() {
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      const value = raw ? JSON.parse(raw) : null;
      return value && typeof value === "object" ? value : null;
    } catch (e) {
      return null;
    }
  }

  function writeStored(value) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    } catch (e) {
      /* storage unavailable (private mode, quota): remembering is best effort */
    }
  }

  // ---------------------------------------------------------------------- libraryPage
  RW.component("libraryPage", () => ({
    drawerOpen: false,
    lastFocus: null,

    init() {
      this.$el.classList.add("has-js");
    },
    openDrawer() {
      this.lastFocus = document.activeElement;
      this.drawerOpen = true;
      this.$nextTick(() => {
        const first = document.querySelector("#library-form input, #library-form select");
        const close = document.querySelector(".lib-drawer-close");
        (close || first)?.focus();
      });
    },
    closeDrawer() {
      if (!this.drawerOpen) return;
      this.drawerOpen = false;
      if (this.lastFocus && this.lastFocus.focus) this.lastFocus.focus();
    },
    drawerClass() {
      return { "is-open": this.drawerOpen };
    },
    expanded() {
      return this.drawerOpen ? "true" : "false";
    },
  }));

  // ----------------------------------------------------------------------- sizeFilter
  RW.component("sizeFilter", () => ({
    system: "",

    init() {
      this.system = this.$refs.system.value;
    },
    hiddenFor(systemId) {
      return String(systemId) !== this.system;
    },
    onSystemChange() {
      this.system = this.$refs.system.value;
      // Runs before the change event bubbles to the form (htmx), so the request only
      // carries sizes of the chosen system.
      for (const box of this.$el.querySelectorAll(".lib-sizes")) {
        if (box.dataset.system === this.system) continue;
        for (const input of box.querySelectorAll("input[type=checkbox]")) input.checked = false;
      }
    },
  }));

  // -------------------------------------------------------------------- measureFilter
  RW.component("measureFilter", () => ({
    init() {
      if (this.$el.dataset.fromUrl === "1") return;
      const stored = readStored();
      if (!stored) return;
      let restoredMore = false;
      for (const input of this.$el.querySelectorAll("input[data-mtype]")) {
        const value = stored.values ? stored.values[input.dataset.mtype] : null;
        if (value && !input.value) {
          input.value = value;
          if (this.$refs.more && this.$refs.more.contains(input)) restoredMore = true;
        }
      }
      const tol = this.$el.querySelector("input[data-tolerance]");
      if (tol && stored.tolerance) tol.value = stored.tolerance;
      if (restoredMore) this.$refs.more.open = true;
    },
    save() {
      const values = {};
      for (const input of this.$el.querySelectorAll("input[data-mtype]")) {
        const v = input.value.trim();
        if (v) values[input.dataset.mtype] = v;
      }
      const tol = this.$el.querySelector("input[data-tolerance]");
      writeStored({ values, tolerance: tol ? tol.value.trim() : "" });
    },
  }));

  // ------------------------------------------------------------ request parameters
  function isLibraryRequest(elt) {
    return elt && (elt.id === "library-form" || elt.getAttribute("form") === "library-form");
  }

  document.addEventListener("htmx:configRequest", (event) => {
    const detail = event.detail;
    if (!isLibraryRequest(detail.elt)) return;
    const params = detail.parameters;
    const fitOn = params.get("fit") === "1" || params.get("nochart") === "1";
    for (const key of Array.from(params.keys())) {
      const values = params.getAll(key).filter((v) => v !== "");
      const measurement = key === "tol" || key.startsWith("m_");
      if (!values.length || (measurement && !fitOn) ||
          (key === "sort" && values[0] === DEFAULT_SORT) ||
          (key === "tol" && RW.parseNumber(values[0]) === DEFAULT_TOLERANCE)) {
        params.delete(key);
      }
    }
  });
})();
