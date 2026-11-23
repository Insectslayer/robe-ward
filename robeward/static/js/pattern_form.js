// Robe Ward – the Add/Edit pattern form (docs/SPEC.md §6.4, §6.6), used by
// templates/patterns/form.html. Three Alpine components (CSP build: all logic lives here):
//
//   tagInput     chips + autocomplete (GET /suggest/<kind>) + inline "Vytvořit „…“"; posts
//                "tag" (id) and "new_tag" ("<kind>:<name>", created on save)
//   sizePicker   size systems with a from–to range and per-size checkboxes; "Nová soustava"
//                creates a system right away (POST /sizes)
//   patternForm  name default, uploads (POST /uploads: files, folders, archives, progress),
//                new and existing files (kind, label, remove, replace, duplicates) and the cover
(function () {
  "use strict";

  const NBSP = " ";

  // --- helpers --------------------------------------------------------------------------------

  function fold(text) {
    return (text || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
      .replace(/\s+/g, " ").trim();
  }

  function readJson(el, key, fallback) {
    try {
      const raw = el.dataset[key];
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) {
      console.error("Invalid data-" + key, e);
      return fallback;
    }
  }

  function formatNumber(value, decimals) {
    return value.toFixed(decimals).replace(".", ",");
  }

  function formatSize(bytes) {
    if (bytes === null || bytes === undefined) return "";
    if (bytes < 1024) return bytes + NBSP + "B";
    let size = bytes;
    for (const unit of ["kB", "MB", "GB"]) {
      size /= 1024;
      if (size < 1024 || unit === "GB") {
        return formatNumber(size, size >= 100 ? 0 : 1) + NBSP + unit;
      }
    }
    return "";
  }

  let keySeq = 0;
  function nextKey() {
    keySeq += 1;
    return "k" + keySeq;
  }

  // A name for the pattern from an upload: the top folder, else the filename without extension.
  function nameFromPath(relPath) {
    const parts = (relPath || "").split("/").filter(Boolean);
    if (parts.length > 1) return parts[0];
    const base = parts[0] || "";
    const stripped = base.replace(/\.(tar\.gz|tar\.bz2|tar\.xz|tgz|zip|tar)$/i, "");
    if (stripped !== base) return stripped;
    const dot = base.lastIndexOf(".");
    return dot > 0 ? base.slice(0, dot) : base;
  }

  function isHiddenName(name) {
    const lower = name.toLowerCase();
    return name.startsWith(".") || lower === "thumbs.db" || lower === "desktop.ini" ||
      lower === "__macosx";
  }

  // All files below dropped entries, as [{file, relPath}] (folders recursively).
  function collectEntries(entries) {
    const out = [];
    function readDir(dir) {
      const reader = dir.createReader();
      return new Promise((resolve) => {
        const all = [];
        const next = () => reader.readEntries((batch) => {
          if (!batch.length) return resolve(all);
          all.push(...batch);
          next();
        }, () => resolve(all));
        next();
      });
    }
    function walk(entry, prefix) {
      if (isHiddenName(entry.name) && prefix) return Promise.resolve();
      if (entry.isFile) {
        return new Promise((resolve) => entry.file((file) => {
          out.push({ file, relPath: prefix + file.name });
          resolve();
        }, () => resolve()));
      }
      if (entry.isDirectory) {
        return readDir(entry).then((children) =>
          Promise.all(children.map((c) => walk(c, prefix + entry.name + "/"))));
      }
      return Promise.resolve();
    }
    return Promise.all(entries.map((e) => walk(e, ""))).then(() => out);
  }

  // --- tag input ------------------------------------------------------------------------------

  RW.component("tagInput", () => ({
    kind: "",
    tags: [],
    query: "",
    results: [],
    isOpen: false,
    active: 0,
    requestSeq: 0,
    blurTimer: null,

    init() {
      this.kind = this.$el.dataset.kind;
      this.tags = readJson(this.$el, "tags", []).map((t) => ({ ...t, key: nextKey() }));
    },

    // Suggestions minus chosen tags, plus "Vytvořit „…“" when no name matches exactly.
    get options() {
      const chosen = new Set(this.tags.map((t) => (t.id ? "id" + t.id : "n" + fold(t.name))));
      const options = this.results
        .filter((r) => !chosen.has("id" + r.id))
        .map((r) => ({ key: "id" + r.id, id: r.id, name: r.name, color: r.color, label: r.name }));
      const name = this.query.trim().replace(/\s+/g, " ");
      const folded = fold(name);
      const exists = this.results.some((r) => fold(r.name) === folded) ||
        this.tags.some((t) => fold(t.name) === folded);
      if (name && !exists) {
        options.push({ key: "new", id: null, name, color: null, label: "Vytvořit „" + name + "“" });
      }
      return options;
    },

    get noOptions() {
      return this.isOpen && this.options.length === 0;
    },

    search() {
      const seq = ++this.requestSeq;
      const url = "/suggest/" + encodeURIComponent(this.kind) + "?q=" +
        encodeURIComponent(this.query.trim());
      fetch(url, { headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : []))
        .then((items) => {
          if (seq !== this.requestSeq) return; // a newer request is on its way
          this.results = items;
          this.active = 0;
          this.isOpen = true;
        })
        .catch(() => {});
    },

    openList() {
      clearTimeout(this.blurTimer);
      this.search();
    },

    closeSoon() {
      this.blurTimer = setTimeout(() => this.close(), 150);
    },

    close() {
      this.isOpen = false;
    },

    focusInput() {
      this.$refs.input.focus();
    },

    move(step) {
      const count = this.options.length;
      if (!count) return;
      this.isOpen = true;
      this.active = (this.active + step + count) % count;
    },

    pickActive() {
      if (this.isOpen && this.options.length) this.pick(this.active);
    },

    pick(index) {
      const option = this.options[index];
      if (!option) return;
      this.tags.push({ id: option.id, name: option.name, color: option.color, key: nextKey() });
      this.query = "";
      this.results = [];
      this.search();
    },

    remove(index) {
      this.tags.splice(index, 1);
    },

    backspace() {
      if (this.query === "" && this.tags.length) this.tags.pop();
    },

    isNew(tag) {
      return !tag.id;
    },

    chipClass(tag) {
      return tag.color ? "chip color--" + tag.color : "chip";
    },

    optionClass(index) {
      return index === this.active ? "active" : "";
    },

    removeLabel(tag) {
      return "Odebrat " + tag.name;
    },

    fieldName(tag) {
      return tag.id ? "tag" : "new_tag";
    },

    fieldValue(tag) {
      return tag.id ? String(tag.id) : this.kind + ":" + tag.name;
    },
  }));

  // --- size picker ----------------------------------------------------------------------------

  RW.component("sizePicker", () => ({
    systems: [],
    selected: [],
    shownKinds: [],
    creating: false,
    newKind: "",
    newLabels: "",
    newErrors: {},
    saving: false,

    init() {
      this.systems = readJson(this.$el, "systems", []).map((s) => ({ ...s, from: null, to: null }));
      this.selected = readJson(this.$el, "selected", []);
      const chosen = new Set(this.selected);
      this.shownKinds = this.systems
        .filter((s) => s.sizes.some((z) => chosen.has(z.id)))
        .map((s) => s.kind);
    },

    get shown() {
      return this.shownKinds.map((k) => this.systems.find((s) => s.kind === k)).filter(Boolean);
    },

    get noneShown() {
      return this.shownKinds.length === 0;
    },

    available() {
      return this.systems.filter((s) => !this.shownKinds.includes(s.kind)).map((s) => s.kind);
    },

    isSelected(id) {
      return this.selected.includes(id);
    },

    boxClass(size) {
      const cls = size.color ? "color--" + size.color : "";
      return this.isSelected(size.id) ? cls + " checked" : cls;
    },

    toggle(id) {
      const i = this.selected.indexOf(id);
      if (i >= 0) this.selected.splice(i, 1);
      else this.selected.push(id);
    },

    setFrom(system, event) {
      system.from = event.target.value ? Number(event.target.value) : null;
      this.applyRange(system);
    },

    setTo(system, event) {
      system.to = event.target.value ? Number(event.target.value) : null;
      this.applyRange(system);
    },

    // Both ends chosen: exactly the sizes between them (inclusive) are checked in this system.
    applyRange(system) {
      if (system.from === null || system.to === null) return;
      const ids = system.sizes.map((s) => s.id);
      let a = ids.indexOf(system.from);
      let b = ids.indexOf(system.to);
      if (a < 0 || b < 0) return;
      if (a > b) [a, b] = [b, a];
      const range = ids.slice(a, b + 1);
      this.selected = this.selected.filter((id) => !ids.includes(id)).concat(range);
    },

    rangeLabel(system, end) {
      return system.kind + " " + end;
    },

    // "38–44" style summary of the checked sizes of a system.
    summary(system) {
      const runs = [];
      let run = null;
      system.sizes.forEach((size, index) => {
        if (!this.isSelected(size.id)) {
          run = null;
          return;
        }
        if (run && run.end === index - 1) {
          run.end = index;
          run.last = size.label;
        } else {
          run = { end: index, first: size.label, last: size.label };
          runs.push(run);
        }
      });
      if (!runs.length) return "nic nevybráno";
      return runs.map((r) => (r.first === r.last ? r.first : r.first + "–" + r.last)).join(", ");
    },

    addSystem(event) {
      const value = event.target.value;
      event.target.value = "";
      if (value === "__new__") {
        this.creating = true;
        this.newErrors = {};
        this.$nextTick(() => document.getElementById("new-system-kind").focus());
      } else if (value && !this.shownKinds.includes(value)) {
        this.shownKinds.push(value);
      }
    },

    removeSystem(system) {
      const ids = system.sizes.map((s) => s.id);
      this.selected = this.selected.filter((id) => !ids.includes(id));
      this.shownKinds = this.shownKinds.filter((k) => k !== system.kind);
      system.from = null;
      system.to = null;
    },

    cancelCreate() {
      this.creating = false;
      this.newKind = "";
      this.newLabels = "";
      this.newErrors = {};
    },

    createSystem() {
      if (this.saving) return;
      this.saving = true;
      fetch("/sizes", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ kind: this.newKind, labels: this.newLabels }),
      })
        .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
        .then(({ ok, body }) => {
          if (!ok) {
            this.newErrors = body.errors || { kind: "Soustavu se nepodařilo vytvořit." };
            return;
          }
          this.systems.push({ kind: body.kind, sizes: body.sizes, from: null, to: null });
          this.systems.sort((a, b) => a.kind.localeCompare(b.kind, "cs"));
          this.shownKinds.push(body.kind);
          this.cancelCreate();
        })
        .catch(() => {
          this.newErrors = { kind: "Spojení se serverem selhalo." };
        })
        .finally(() => {
          this.saving = false;
        });
    },
  }));

  // --- the form: name, files, cover -----------------------------------------------------------

  const MAX_PARALLEL_UPLOADS = 2;

  RW.component("patternForm", () => {
    const queue = []; // [{file, relPath, upload, target}] waiting to be sent
    let running = 0;

    return {
      mode: "new",
      patternId: null,
      name: "",
      nameAuto: true,
      newFiles: [],
      coverOnly: [],
      existingFiles: [],
      cover: "none",
      coverTouched: false,
      hasCover: false,
      kindLabels: {},
      typeLabels: {},
      uploads: [],
      rejected: [],
      coverError: "",
      dragging: false,

      init() {
        Object.assign(this, readJson(this.$el, "state", {}));
      },

      get uploading() {
        return this.uploads.length > 0;
      },

      get nameIsAuto() {
        return this.nameAuto && this.name !== "";
      },

      onSubmit(event) {
        if (this.uploading) event.preventDefault();
      },

      // --- name -----------------------------------------------------------------------------
      // The name follows the first accepted upload (its folder, or archive, else the filename
      // without extension) while the field is empty and the user hasn't typed into it.

      nameEdited() {
        this.nameAuto = this.name.trim() === "";
      },

      suggestName(relPath) {
        if (this.nameAuto && this.name.trim() === "") this.name = nameFromPath(relPath);
      },

      // --- uploading ------------------------------------------------------------------------

      dropClass() {
        return this.dragging ? "over" : "";
      },

      dragOver() {
        this.dragging = true;
      },

      dragLeave() {
        this.dragging = false;
      },

      drop(event) {
        this.dragging = false;
        const dt = event.dataTransfer;
        const items = Array.from(dt.items || []);
        const entries = items
          .map((item) => (item.webkitGetAsEntry ? item.webkitGetAsEntry() : null))
          .filter(Boolean);
        if (entries.length) {
          collectEntries(entries).then((files) => this.enqueue(files));
        } else {
          this.enqueue(Array.from(dt.files || []).map((file) => ({ file, relPath: file.name })));
        }
      },

      pickFiles(event) {
        const input = event.target;
        const files = Array.from(input.files || [])
          .map((file) => ({ file, relPath: file.webkitRelativePath || file.name }))
          .filter((f) => !f.relPath.split("/").slice(0, -1).some(isHiddenName) &&
            !(f.relPath.includes("/") && isHiddenName(f.file.name)));
        input.value = "";
        this.enqueue(files);
      },

      enqueue(files, target) {
        if (!files.length) return;
        files.sort((a, b) => a.relPath.localeCompare(b.relPath, "cs"));
        for (const item of files) {
          this.uploads.push({ key: nextKey(), name: item.relPath, progress: 0, loaded: 0,
            total: item.file.size });
          queue.push({ ...item, upload: this.uploads[this.uploads.length - 1], target });
        }
        this.pump();
      },

      pump() {
        while (running < MAX_PARALLEL_UPLOADS && queue.length) {
          running += 1;
          this.send(queue.shift());
        }
      },

      send(item) {
        const xhr = new XMLHttpRequest();
        const data = new FormData();
        data.append("file", item.file, item.file.name);
        data.append("rel_path", item.relPath);
        xhr.open("POST", "/uploads");
        xhr.responseType = "json";
        xhr.upload.addEventListener("progress", (e) => {
          if (e.lengthComputable) {
            item.upload.loaded = e.loaded;
            item.upload.progress = Math.round((e.loaded / e.total) * 100);
          }
        });
        const finish = (result) => {
          running -= 1;
          this.uploads = this.uploads.filter((u) => u.key !== item.upload.key);
          this.handleResult(item, result);
          this.pump();
          if (!running && !queue.length) this.uploadsDone();
        };
        xhr.addEventListener("load", () => {
          let body = xhr.response;
          if (!body || typeof body !== "object") {
            body = { error: xhr.status === 413 ? "Soubor je příliš velký." :
              "Nahrání se nezdařilo (chyba " + xhr.status + ")." };
          }
          finish(body);
        });
        xhr.addEventListener("error", () => finish({ error: "Spojení se serverem selhalo." }));
        xhr.send(data);
      },

      progressText(upload) {
        return upload.progress >= 100 ? "kontroluji…" : upload.progress + " %";
      },

      handleResult(item, result) {
        const target = item.target;
        if (target && target.type === "replace") return this.replacementResult(target.file, result);
        if (target && target.type === "cover") return this.coverResult(result);
        if (result.error) {
          this.rejected.push({ key: nextKey(), name: item.relPath, reason: result.error });
        }
        for (const skipped of result.skipped || []) {
          this.rejected.push({ key: nextKey(), name: skipped.name, reason: skipped.reason });
        }
        const staged = result.files || [];
        if (staged.length) this.suggestName(staged[0].rel_path);
        for (const file of staged) {
          this.newFiles.push({ ...file, kind: file.suggested_kind, label: "", dup_ok: false,
            error: "" });
        }
      },

      uploadsDone() {
        this.refreshCoverSuggestion();
      },

      clearRejected() {
        this.rejected = [];
      },

      // --- file rows ------------------------------------------------------------------------

      noFiles() {
        return !this.newFiles.length && !this.existingFiles.length;
      },

      kindLabel(kind) {
        return this.kindLabels[kind] || kind;
      },

      folderOf(file) {
        const parts = (file.rel_path || "").split("/");
        return parts.length > 1 ? parts.slice(0, -1).join("/") + "/" : "";
      },

      metaText(file) {
        const parts = [this.typeLabels[file.type] || file.type];
        if (file.page_count) parts.push(RW.plural(file.page_count, "strana", "strany", "stran"));
        if (file.paper_size) parts.push(file.paper_size);
        parts.push(formatSize(file.size_bytes));
        return parts.filter(Boolean).join(" · ");
      },

      hasDuplicates(file) {
        return Boolean(file && file.duplicates && file.duplicates.length);
      },

      showDuplicateWarning(file) {
        return this.hasDuplicates(file) && !file.dup_ok;
      },

      dupLabel(dup) {
        return dup.pattern_name + (dup.in_trash ? " (v koši)" : "");
      },

      acceptDuplicate(file) {
        file.dup_ok = true;
      },

      newRowClass(file) {
        return (this.showDuplicateWarning(file) ? "duplicate " : "") + (file.error ? "has-error" : "");
      },

      existingRowClass(file) {
        return (file.remove ? "removed " : "") + (file.replace ? "replaced " : "") +
          (file.error ? "has-error" : "");
      },

      setKind(file, event) {
        file.kind = event.target.value;
        file.error = "";
        this.refreshCoverSuggestion();
      },

      removeNew(file) {
        this.newFiles = this.newFiles.filter((f) => f.id !== file.id);
        if (this.cover === "staged:" + file.id) this.coverSourceGone();
        this.refreshCoverSuggestion();
      },

      newAsCover(file) {
        this.newFiles = this.newFiles.filter((f) => f.id !== file.id);
        this.coverOnly.push(file);
        this.chooseCover("staged:" + file.id);
      },

      // Existing files (Edit) --------------------------------------------------------------

      kindsFor(file) {
        return file.replace ? file.replace.accepted_kinds : file.accepted_kinds;
      },

      replaceId(file) {
        return file.replace ? file.replace.id : "";
      },

      replaceDupOk(file) {
        return file.replace && file.dup_ok ? "1" : "";
      },

      removeConfirm(file) {
        return "Odebrat soubor „" + file.name + "“? Při uložení se trvale smaže.";
      },

      removeExisting(file) {
        file.remove = true;
        if (this.cover === "file:" + file.id) this.coverSourceGone();
      },

      undoRemove(file) {
        file.remove = false;
      },

      existingAsCover(file) {
        file.remove = true;
        this.chooseCover("file:" + file.id);
      },

      pickReplacement(file, event) {
        const input = event.target;
        const picked = input.files && input.files[0];
        input.value = "";
        if (!picked) return;
        file.error = "";
        this.enqueue([{ file: picked, relPath: picked.name }], { type: "replace", file });
      },

      replacementResult(file, result) {
        const staged = result.files || [];
        if (result.error) {
          file.error = result.error;
        } else if (staged.length !== 1) {
          file.error = "Soubor lze nahradit jen jedním souborem, ne archivem s více soubory.";
        } else {
          file.replace = staged[0];
          file.dup_ok = false;
        }
      },

      replaceKindProblem(file) {
        if (!file.replace || file.replace.accepted_kinds.includes(file.kind)) return "";
        return "Nový soubor (" + (this.typeLabels[file.replace.type] || file.replace.type) +
          ") nelze uložit jako „" + this.kindLabel(file.kind) + "“; zvolte jiný druh.";
      },

      cancelReplace(file) {
        file.replace = null;
        file.error = "";
      },

      // --- cover ----------------------------------------------------------------------------

      coverOptions() {
        const options = [];
        if (this.mode === "edit" && this.hasCover) {
          options.push({ value: "keep", label: "Ponechat současný náhled" });
        }
        options.push({ value: "none",
          label: this.mode === "edit" && this.hasCover ? "Odstranit náhled" : "Bez náhledu" });
        for (const item of this.coverOnly) {
          options.push({ value: "staged:" + item.id, id: item.id, label: item.original_name,
            hint: "jen jako náhled", removable: true });
        }
        for (const file of this.newFiles) {
          if (file.can_be_cover) {
            options.push({ value: "staged:" + file.id, label: file.original_name,
              hint: "nový soubor" });
          }
        }
        for (const file of this.existingFiles) {
          const value = "file:" + file.id;
          if (file.can_be_cover && (!file.remove || this.cover === value)) {
            options.push({ value, label: file.name,
              hint: file.remove ? "soubor střihu, při uložení se odebere" : "soubor střihu" });
          }
        }
        return options;
      },

      chooseCover(value) {
        this.cover = value;
        this.coverTouched = true;
        this.coverError = "";
      },

      coverSourceGone() {
        this.cover = this.mode === "edit" && this.hasCover ? "keep" : "none";
      },

      removeCoverOnly(id) {
        this.coverOnly = this.coverOnly.filter((c) => c.id !== id);
        if (this.cover === "staged:" + id) this.coverSourceGone();
      },

      pickCover(event) {
        const input = event.target;
        const picked = input.files && input.files[0];
        input.value = "";
        if (!picked) return;
        this.coverError = "";
        this.enqueue([{ file: picked, relPath: picked.name }], { type: "cover" });
      },

      coverResult(result) {
        const staged = result.files || [];
        if (result.error) {
          this.coverError = result.error;
        } else if (staged.length !== 1 || !staged[0].can_be_cover) {
          this.coverError = "Náhled lze vytvořit jen z jednoho obrázku (JPEG, PNG, WebP) nebo PDF.";
        } else {
          this.coverOnly.push(staged[0]);
          this.chooseCover("staged:" + staged[0].id);
        }
      },

      // Add: preselect the suggested cover (importer.suggest_cover) until the user picks one.
      refreshCoverSuggestion() {
        if (this.mode !== "new" || this.coverTouched) return;
        const candidates = this.newFiles.map((f) => ({ id: f.id, name: f.original_name,
          type: f.type, kind: f.kind }));
        if (!candidates.length) {
          this.cover = "none";
          return;
        }
        fetch("/suggest/cover", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify(candidates),
        })
          .then((r) => (r.ok ? r.json() : { id: null }))
          .then((body) => {
            if (!this.coverTouched) this.cover = body.id ? "staged:" + body.id : "none";
          })
          .catch(() => {});
      },
    };
  });
})();
