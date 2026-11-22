// Robe Ward – library page (docs/SPEC.md §6.1): selection mode, "select all matching", the
// bulk action bar, the size-system picker and the filter drawer on narrow screens.
//
// The selection lives in the DOM: each card has a checkbox `name="ids" form="bulk"`, so the
// bulk form submits the checked cards natively. "Vybrat vše (N)" switches to all-matching mode:
// the form sends `all=1` plus the current query string (a hidden input inside #results) and the
// ids the user unchecked afterwards (`exclude`); the server resolves the ids. Replacing
// #results (new search or filters) clears the selection.
(function () {
  "use strict";

  // Back/Forward: no htmx history snapshots (they would restore stale form state); htmx reloads
  // the page from the server instead, which renders the bookmarked query.
  document.addEventListener("DOMContentLoaded", () => {
    if (window.htmx) {
      window.htmx.config.historyCacheSize = 0;
      window.htmx.config.refreshOnHistoryMiss = true;
    }
  });

  function cardBoxes() {
    return Array.from(document.querySelectorAll('input[name="ids"][form="bulk"]'));
  }

  function markCard(box) {
    const card = box.closest(".card");
    if (card) card.classList.toggle("selected", box.checked);
  }

  RW.component("library", () => ({
    selecting: false,
    allMode: false,
    excluded: [],
    count: 0,
    total: 0,
    tagCount: 0,
    drawerOpen: false,
    sys: "",

    init() {
      this.readTotal();
      const sysSelect = this.$root.querySelector('select[name="sys"]');
      if (sysSelect) this.sys = sysSelect.value;
      document.body.addEventListener("htmx:afterSettle", (event) => this.afterSettle(event));
    },

    // --- bindings ---------------------------------------------------------------------------
    get rootClass() {
      return this.selecting ? "selecting" : "";
    },
    get drawerClass() {
      return this.drawerOpen ? "open" : "collapsed";
    },
    get allValue() {
      return this.allMode ? "1" : "";
    },
    get noSelection() {
      return this.count === 0;
    },
    get noTags() {
      return this.count === 0 || this.tagCount === 0;
    },
    get countText() {
      const text = "Vybráno: " + RW.plural(this.count, "střih", "střihy", "střihů");
      return this.allMode ? text + " (všechny odpovídající)" : text;
    },
    get selectAllText() {
      return "Vybrat vše (" + this.total + ")";
    },
    get selectButtonText() {
      return this.selecting ? "Ukončit výběr" : "Vybrat";
    },
    get drawerButtonText() {
      return this.drawerOpen ? "Skrýt filtry" : "Filtry";
    },

    // --- selection --------------------------------------------------------------------------
    readTotal() {
      const meta = document.getElementById("results-meta");
      this.total = meta ? parseInt(meta.dataset.total || "0", 10) : 0;
    },

    recount() {
      this.count = this.allMode
        ? Math.max(this.total - this.excluded.length, 0)
        : cardBoxes().filter((box) => box.checked).length;
    },

    toggleSelecting() {
      this.selecting = !this.selecting;
      if (!this.selecting) this.clearSelection();
    },

    selectAll() {
      this.allMode = true;
      this.excluded = [];
      for (const box of cardBoxes()) {
        box.checked = true;
        markCard(box);
      }
      this.recount();
    },

    clearSelection() {
      this.allMode = false;
      this.excluded = [];
      for (const box of cardBoxes()) {
        box.checked = false;
        markCard(box);
      }
      this.recount();
    },

    onChange(event) {
      const el = event.target;
      if (el.name === "ids" && el.form && el.form.id === "bulk") {
        if (this.allMode) {
          this.excluded = this.excluded.filter((id) => id !== el.value);
          if (!el.checked) this.excluded.push(el.value);
        }
        markCard(el);
        this.recount();
      } else if (el.name === "tag_ids") {
        this.tagCount = el.form.querySelectorAll('input[name="tag_ids"]:checked').length;
      }
    },

    afterSettle(event) {
      const target = event.detail && event.detail.target;
      if (target && target.id === "results") {
        // New search or filters: the old selection no longer applies.
        this.readTotal();
        this.clearSelection();
      } else if (this.allMode) {
        // Next page loaded by infinite scroll: new cards are part of "all matching".
        for (const box of cardBoxes()) {
          box.checked = !this.excluded.includes(box.value);
          markCard(box);
        }
      }
    },

    // --- filters ----------------------------------------------------------------------------
    sysChanged(event) {
      this.sys = event.target.value;
      // Sizes of other systems no longer apply (runs before htmx sends the form).
      for (const box of this.$root.querySelectorAll('input[name="size"]')) {
        const list = box.closest("[data-sys]");
        if (list && list.dataset.sys !== this.sys) box.checked = false;
      }
    },

    toggleDrawer() {
      this.drawerOpen = !this.drawerOpen;
    },
  }));
})();
