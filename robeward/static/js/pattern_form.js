/* Pattern add/edit form components (Alpine CSP build: all logic lives here; templates
 * only use property names, method calls and simple comparisons).
 *
 * - patternForm: root of the <form>; file list (uploads with progress, role, label,
 *   order, removal), cover choice, blocks submit while uploads are running.
 * - tagInput: chips + autocomplete from /suggest/{kind}, with "Create “…”".
 * - sizesEditor: size systems, from–to ranges, size checkboxes, inline custom system,
 *   and the size chart grid (rows = selected sizes, columns = measurement types).
 *
 * Initial state comes from <script type="application/json" id="pattern-form-data">.
 */
(function () {
  "use strict";

  let formData = null;
  function data() {
    if (formData === null) {
      const el = document.getElementById("pattern-form-data");
      try {
        formData = el ? JSON.parse(el.textContent) : {};
      } catch (e) {
        formData = {};
      }
    }
    return formData;
  }

  function clone(value) {
    return JSON.parse(JSON.stringify(value === undefined ? null : value));
  }

  // Case- and accent-insensitive comparison key (like the server's match_key).
  function matchKey(text) {
    return String(text || "").normalize("NFKD").replace(/[̀-ͯ]/g, "")
      .toLowerCase().replace(/\s+/g, " ").trim();
  }

  // ---------------------------------------------------------------------- patternForm
  let pendingSeq = 0;

  RW.component("patternForm", () => ({
    files: [],
    removed: [],
    roles: [],
    coverSource: "auto",
    coverFileKey: "",
    dragging: false,

    init() {
      const d = data();
      this.files = (clone(d.files) || []).map((f) => Object.assign(
        { pending: false, progress: 100, error: "", duplicates: [] }, f));
      this.removed = clone(d.removed_files) || [];
      this.roles = d.roles || [];
      this.coverSource = (d.cover && d.cover.source) || "auto";
      this.coverFileKey = (d.cover && d.cover.file_key) || "";
    },

    // --- uploads
    pickFiles() {
      this.$refs.fileInput.click();
    },
    onFilesChosen(event) {
      const input = event.target;
      for (const file of Array.from(input.files || [])) this.upload(file);
      input.value = "";
    },
    onDragOver() {
      this.dragging = true;
    },
    onDragLeave() {
      this.dragging = false;
    },
    onDrop(event) {
      this.dragging = false;
      const list = event.dataTransfer ? Array.from(event.dataTransfer.files || []) : [];
      for (const file of list) this.upload(file);
    },
    dropzoneClass() {
      return { "is-dragging": this.dragging };
    },
    rowByKey(key) {
      return this.files.find((f) => f.key === key);
    },
    upload(file) {
      const key = "pending:" + (++pendingSeq);
      this.files.push({
        key: key, pending: true, progress: 0, error: "", name: file.name, details: "",
        role: "other", label: "", duplicates: [], id: null, upload_id: null,
      });
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/uploads");
      xhr.setRequestHeader("Accept", "application/json");
      xhr.upload.addEventListener("progress", (ev) => {
        const row = this.rowByKey(key);
        if (row && ev.lengthComputable) row.progress = Math.round((ev.loaded / ev.total) * 100);
      });
      xhr.addEventListener("load", () => {
        const row = this.rowByKey(key);
        if (!row) return;
        let body = null;
        try {
          body = JSON.parse(xhr.responseText);
        } catch (e) {
          body = null;
        }
        row.pending = false;
        if (xhr.status === 200 && body && body.files && body.files.length) {
          const info = body.files[0];
          Object.assign(row, info, { pending: false, progress: 100, error: "" });
          this.suggestName(info.suggested_name);
        } else if (xhr.status === 413) {
          row.error = RW.t("The file is too large.");
        } else {
          row.error = (body && body.errors && body.errors.length && body.errors[0].error) ||
            RW.t("Something went wrong. Please try again.");
        }
      });
      xhr.addEventListener("error", () => {
        const row = this.rowByKey(key);
        if (row) {
          row.pending = false;
          row.error = RW.t("Something went wrong. Please try again.");
        }
      });
      const body = new FormData();
      body.append("file", file, file.name);
      xhr.send(body);
    },
    suggestName(name) {
      const input = this.$refs.name;
      if (input && name && !input.value.trim()) input.value = name;
    },

    // --- rows
    isReady(f) {
      return !f.pending && !f.error && (f.id !== null || !!f.upload_id);
    },
    readyFiles() {
      return this.files.filter((f) => this.isReady(f));
    },
    isUploading() {
      return this.files.some((f) => f.pending);
    },
    fileRowClass(f) {
      return { "has-error": !!f.error, "is-pending": f.pending };
    },
    fieldName(prefix, f) {
      return prefix + ":" + f.key;
    },
    setRole(f, event) {
      f.role = event.target.value;
    },
    setLabel(f, event) {
      f.label = event.target.value;
    },
    moveUp(i) {
      if (i <= 0) return;
      const moved = this.files.splice(i, 1)[0];
      this.files.splice(i - 1, 0, moved);
    },
    moveDown(i) {
      if (i >= this.files.length - 1) return;
      const moved = this.files.splice(i, 1)[0];
      this.files.splice(i + 1, 0, moved);
    },
    removeFile(i) {
      const f = this.files[i];
      if (!f) return;
      if (f.id) {
        const ok = window.confirm(RW.t(
          "Remove “%(name)s” from this pattern? The stored file is deleted when you save.",
          { name: f.name }));
        if (!ok) return;
        this.removed.push(f.id);
      }
      if (this.coverFileKey === f.key) this.coverFileKey = "";
      this.files.splice(i, 1);
    },
    removedText() {
      return RW.tn("%(count)s file will be deleted when you save.", this.removed.length);
    },
    hasDuplicates(f) {
      return !!(f.duplicates && f.duplicates.length);
    },
    duplicateText() {
      return RW.t("This file is already in your library:");
    },
    duplicateHint() {
      return RW.t("Keep it to add it anyway, or remove it to skip.");
    },
    duplicateHref(d) {
      // A pattern in the trash has no detail page; link to its entry on the trash page.
      return d.in_trash ? "/trash#pattern-" + d.pattern_id : "/patterns/" + d.pattern_id;
    },
    duplicateName(d) {
      return d.in_trash ? RW.t("%(name)s (in the trash)", { name: d.pattern_name }) : d.pattern_name;
    },

    // --- cover
    setCoverSource(event) {
      this.coverSource = event.target.value;
    },

    // --- submit
    onSubmit(event) {
      if (this.isUploading()) {
        event.preventDefault();
        window.alert(RW.t("Please wait until all uploads have finished."));
      }
    },
  }));

  // ------------------------------------------------------------------------- tagInput
  RW.component("tagInput", () => ({
    kind: "",
    field: "",
    selected: [],
    query: "",
    options: [],
    open: false,
    active: -1,
    timer: null,
    requestSeq: 0,

    init() {
      this.kind = this.$el.dataset.kind;
      this.field = this.$el.dataset.field;
      // With data-scope="<name>", the chips live in `<name>.tags[kind]` of an enclosing
      // Alpine scope (e.g. an x-for row of the bulk import table) and are edited in place.
      const scope = this.$el.dataset.scope;
      const owner = scope ? this[scope] : null;
      if (owner && owner.tags) {
        if (!Array.isArray(owner.tags[this.kind])) owner.tags[this.kind] = [];
        this.selected = owner.tags[this.kind];
      } else {
        this.selected = clone((data().tags || {})[this.kind]) || [];
      }
    },
    focusInput() {
      this.$refs.input.focus();
    },
    onFocus() {
      this.refresh();
    },
    onBlur() {
      window.setTimeout(() => { this.open = false; }, 150);
    },
    onInput() {
      window.clearTimeout(this.timer);
      this.timer = window.setTimeout(() => this.refresh(), 150);
    },
    async refresh() {
      const q = this.query.trim();
      const seq = ++this.requestSeq;
      let items = [];
      try {
        const resp = await fetch("/suggest/" + encodeURIComponent(this.kind) + "?q=" +
          encodeURIComponent(q), { headers: { Accept: "application/json" } });
        if (resp.ok) items = await resp.json();
      } catch (e) {
        items = [];
      }
      if (seq !== this.requestSeq) return; // a newer request is running
      const chosen = new Set(this.selected.map((t) => matchKey(t.name)));
      const options = items
        .filter((it) => !chosen.has(matchKey(it.name)))
        .map((it) => ({ value: "id:" + it.id, name: it.name, create: false }));
      const qKey = matchKey(q);
      if (qKey && !items.some((it) => matchKey(it.name) === qKey) && !chosen.has(qKey)) {
        options.push({ value: "new:" + q.replace(/\s+/g, " "), name: q.replace(/\s+/g, " "),
          create: true });
      }
      this.options = options;
      this.active = options.length ? 0 : -1;
      this.open = document.activeElement === this.$refs.input;
    },
    optionLabel(opt) {
      return opt.create ? RW.t("Create “%(name)s”", { name: opt.name }) : opt.name;
    },
    optionClass(i) {
      const opt = this.options[i];
      return { active: i === this.active, create: !!(opt && opt.create) };
    },
    noMatchesText() {
      return RW.t("No matches");
    },
    removeLabel(tag) {
      return RW.t("Remove %(name)s", { name: tag.name });
    },
    choose(opt) {
      if (!this.selected.some((t) => t.value === opt.value)) {
        this.selected.push({ value: opt.value, name: opt.name });
      }
      this.query = "";
      this.options = [];
      this.open = false;
      this.$refs.input.focus();
    },
    remove(i) {
      this.selected.splice(i, 1);
    },
    onKeydown(event) {
      const n = this.options.length;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (!this.open) this.refresh();
        else if (n) this.active = (this.active + 1) % n;
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (n) this.active = (this.active - 1 + n) % n;
      } else if (event.key === "Enter" || (event.key === "," && this.query.trim())) {
        // Never submit the form from a tag input.
        event.preventDefault();
        if (this.open && this.active >= 0 && this.options[this.active]) {
          this.choose(this.options[this.active]);
        } else if (this.query.trim()) {
          this.refresh().then(() => {
            const exact = this.options.find((o) => matchKey(o.name) === matchKey(this.query));
            if (exact) this.choose(exact);
          });
        }
      } else if (event.key === "Escape") {
        this.open = false;
      } else if (event.key === "Backspace" && !this.query && this.selected.length) {
        this.selected.pop();
      }
    },
  }));

  // ---------------------------------------------------------------------- sizesEditor
  RW.component("sizesEditor", () => ({
    systems: [],
    active: [],
    selected: {},
    rangeFrom: {},
    rangeTo: {},
    mtypes: [],
    columns: [],
    chart: {},
    chartErrors: {},
    newSystemOpen: false,
    newSystemName: "",
    newSystemSizes: "",
    newSystemError: "",
    creating: false,

    init() {
      const d = data();
      this.systems = clone(d.systems) || [];
      this.mtypes = d.measurement_types || [];
      const selected = {};
      for (const id of d.selected_sizes || []) selected[id] = true;
      this.selected = selected;
      this.active = this.systems
        .filter((sys) => sys.sizes.some((s) => selected[s.id]))
        .map((sys) => sys.id);
      for (const id of this.active) this.syncRange(this.systemById(id));
      this.columns = (d.chart_columns || []).slice();
      this.chart = Object.assign({}, d.chart || {});
      for (const key of d.chart_errors || []) this.chartErrors[key] = true;
      if (!this.columns.length && this.active.length) this.applyDefaultColumns();
    },

    // --- systems
    systemById(id) {
      return this.systems.find((s) => s.id === id);
    },
    activeSystems() {
      return this.active.map((id) => this.systemById(id)).filter(Boolean);
    },
    availableSystems() {
      return this.systems.filter((s) => !this.active.includes(s.id));
    },
    onAddSystem(event) {
      const value = event.target.value;
      event.target.value = "";
      if (value === "new") {
        this.newSystemOpen = true;
        this.newSystemError = "";
        return;
      }
      const id = Number(value);
      if (id && !this.active.includes(id)) this.activate(id);
    },
    activate(id) {
      this.active.push(id);
      if (!this.columns.length) this.applyDefaultColumns();
    },
    removeSystem(sys) {
      this.active = this.active.filter((id) => id !== sys.id);
      for (const s of sys.sizes) delete this.selected[s.id];
      delete this.rangeFrom[sys.id];
      delete this.rangeTo[sys.id];
    },
    cancelNewSystem() {
      this.newSystemOpen = false;
      this.newSystemName = "";
      this.newSystemSizes = "";
      this.newSystemError = "";
    },
    async createSystem() {
      if (this.creating) return;
      this.creating = true;
      this.newSystemError = "";
      const body = new FormData();
      body.append("name", this.newSystemName);
      body.append("sizes", this.newSystemSizes);
      try {
        const resp = await fetch("/size-systems", {
          method: "POST", body: body, headers: { Accept: "application/json" },
        });
        const result = await resp.json();
        if (!resp.ok) {
          this.newSystemError = result.error || RW.t("Something went wrong. Please try again.");
          return;
        }
        this.systems.push(result);
        this.activate(result.id);
        for (const s of result.sizes) this.selected[s.id] = true;
        this.syncRange(this.systemById(result.id));
        this.cancelNewSystem();
      } catch (e) {
        this.newSystemError = RW.t("Something went wrong. Please try again.");
      } finally {
        this.creating = false;
      }
    },

    // --- ranges & checkboxes
    syncRange(sys) {
      if (!sys) return;
      const chosen = sys.sizes.filter((s) => this.selected[s.id]);
      this.rangeFrom[sys.id] = chosen.length ? chosen[0].id : null;
      this.rangeTo[sys.id] = chosen.length ? chosen[chosen.length - 1].id : null;
    },
    isRangeFrom(sys, s) {
      return this.rangeFrom[sys.id] === s.id;
    },
    isRangeTo(sys, s) {
      return this.rangeTo[sys.id] === s.id;
    },
    setRangeFrom(sys, event) {
      this.rangeFrom[sys.id] = event.target.value ? Number(event.target.value) : null;
      if (this.rangeTo[sys.id] == null) this.rangeTo[sys.id] = this.rangeFrom[sys.id];
      this.applyRange(sys);
    },
    setRangeTo(sys, event) {
      this.rangeTo[sys.id] = event.target.value ? Number(event.target.value) : null;
      if (this.rangeFrom[sys.id] == null) this.rangeFrom[sys.id] = this.rangeTo[sys.id];
      this.applyRange(sys);
    },
    applyRange(sys) {
      const ids = sys.sizes.map((s) => s.id);
      const a = ids.indexOf(this.rangeFrom[sys.id]);
      const b = ids.indexOf(this.rangeTo[sys.id]);
      if (a < 0 || b < 0) return;
      const lo = Math.min(a, b);
      const hi = Math.max(a, b);
      ids.forEach((id, i) => {
        if (i >= lo && i <= hi) this.selected[id] = true;
        else delete this.selected[id];
      });
    },
    isSelected(s) {
      return !!this.selected[s.id];
    },
    toggleSize(s) {
      if (this.selected[s.id]) delete this.selected[s.id];
      else this.selected[s.id] = true;
    },
    sizeCheckClass(s) {
      return { checked: !!this.selected[s.id] };
    },

    // --- chart
    rows() {
      const out = [];
      const several = this.active.length > 1;
      for (const sys of this.activeSystems()) {
        for (const s of sys.sizes) {
          if (this.selected[s.id]) {
            out.push({ id: s.id, label: s.label, systemName: several ? sys.name : "" });
          }
        }
      }
      return out;
    },
    mtypeById(id) {
      return this.mtypes.find((m) => m.id === id);
    },
    columnTypes() {
      return this.columns.map((id) => this.mtypeById(id)).filter(Boolean);
    },
    availableColumns() {
      return this.mtypes.filter((m) => !this.columns.includes(m.id));
    },
    applyDefaultColumns() {
      const d = data();
      const cols = (d.default_columns || []).slice();
      const usesHeight = this.activeSystems().some((sys) => sys.slug === "kids_height");
      if (usesHeight && d.height_column && !cols.includes(d.height_column)) {
        cols.unshift(d.height_column);
      }
      this.columns = cols;
    },
    onAddColumn(event) {
      const id = Number(event.target.value);
      event.target.value = "";
      if (id && !this.columns.includes(id)) this.columns.push(id);
    },
    removeColumn(col) {
      this.columns = this.columns.filter((id) => id !== col.id);
      for (const key of Object.keys(this.chart)) {
        if (key.endsWith("-" + col.id)) delete this.chart[key];
      }
    },
    removeColumnLabel(col) {
      return RW.t("Remove %(name)s", { name: col.name });
    },
    cellKey(row, col) {
      return row.id + "-" + col.id;
    },
    cellName(row, col) {
      return "chart-" + this.cellKey(row, col);
    },
    cellValue(row, col) {
      return this.chart[this.cellKey(row, col)] || "";
    },
    cellLabel(row, col) {
      return RW.t("%(measurement)s for size %(size)s, in cm", {
        measurement: col.name, size: row.label,
      });
    },
    setCell(row, col, event) {
      const key = this.cellKey(row, col);
      this.chart[key] = event.target.value;
      delete this.chartErrors[key];
    },
    cellClass(row, col) {
      const key = this.cellKey(row, col);
      const value = this.chart[key];
      const parsed = RW.parseNumber(value);
      const invalid = !!this.chartErrors[key] ||
        (parsed !== null && (Number.isNaN(parsed) || parsed <= 0));
      return { invalid: invalid };
    },
  }));
})();
