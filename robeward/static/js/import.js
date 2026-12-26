// Robe Ward – bulk import page (docs/SPEC.md §6.5).
//
// The page keeps only UI state and the upload queue. The tree, the rows and their statuses are
// computed by the server: every structural change posts the picked paths, the upload ids and
// the edits (`state`) to POST /import/proposal and re-renders the returned `items`. Files are
// uploaded one by one via POST /uploads; each row is committed with its own POST /import.
(function () {
  "use strict";

  const TAG_KINDS = ["garment_type", "audience", "fabric", "general"];
  const BACKOFF_MS = [1000, 3000, 9000]; // 3 automatic retries, then "Zkusit znovu"
  const MAX_RECOMMITS = 2; // automatic re-upload + commit after expired uploads
  const REFRESH_DELAY_MS = 250;
  const PLACEHOLDER = "/static/img/cover-placeholder.svg";

  function fold(text) {
    return String(text).normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
      .replace(/\s+/g, " ").trim();
  }

  function splitNames(value) {
    return String(value || "").split(",").map((s) => s.replace(/\s+/g, " ").trim())
      .filter(Boolean);
  }

  function fmtSize(bytes) {
    if (bytes === null || bytes === undefined) return "";
    if (bytes < 1024) return bytes + " B";
    const units = ["kB", "MB", "GB"];
    let size = bytes;
    for (const unit of units) {
      size /= 1024;
      if (size < 1024 || unit === "GB") {
        const text = size >= 100 ? size.toFixed(0) : size.toFixed(1);
        return text.replace(".", ",") + " " + unit;
      }
    }
    return "";
  }

  // Read all entries of a dropped directory (readEntries returns them in batches).
  function readAll(reader) {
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

  async function walkEntry(entry) {
    if (entry.isFile) {
      return new Promise((resolve) => entry.file(
        (file) => resolve([{ file, path: entry.fullPath.replace(/^\/+/, "") || file.name }]),
        () => resolve([])));
    }
    if (entry.isDirectory) {
      const children = await readAll(entry.createReader());
      const lists = await Promise.all(children.map(walkEntry));
      return lists.flat();
    }
    return [];
  }

  RW.component("bulkImport", () => {
    // Not reactive: the picked File objects and bookkeeping of requests.
    const filesByPath = new Map();
    const queue = [];
    let uploading = null;
    let refreshTimer = null;
    let refreshBusy = false;
    let refreshAgain = false;
    let stateVersion = 0;
    let syncedVersion = -1;
    let settleWaiters = [];
    let committing = false;
    const recommits = new Map(); // row key -> number of automatic recommits
    const tagColors = new Map(); // "<kind>:<folded name>" -> color slug

    return {
      kindLabels: {},
      picked: [], // [{path, size}] in pick order
      uploads: {}, // path -> {state, loaded, total, uploadId, error, attempts}
      state: {
        modes: {}, files: {}, rows: {}, merges: [], split_out: [],
        defaults: { garment_type: [], audience: [], fabric: [], general: [] },
      },
      items: [],
      skipped: [],
      counts: {},
      results: {}, // row key -> {status, message, errors, ...}
      selected: {},
      expanded: {},
      onlyFailed: false,
      dragging: false,
      autoCommit: false,
      busy: false, // a switch is being applied
      message: "",

      init() {
        try {
          this.kindLabels = JSON.parse(this.$el.dataset.kindLabels || "{}");
        } catch (e) {
          this.kindLabels = {};
        }
        const colors = JSON.parse(this.$el.dataset.tagColors || "{}");
        for (const [kind, names] of Object.entries(colors)) {
          for (const [name, color] of Object.entries(names)) tagColors.set(kind + ":" + fold(name), color);
        }
        window.addEventListener("beforeunload", (event) => {
          if (this.hasUnfinishedWork()) {
            event.preventDefault();
            event.returnValue = "";
          }
        });
      },

      // --- picking -------------------------------------------------------------------------

      dropzoneClass() {
        return this.dragging ? "over" : "";
      },
      dragOver() {
        this.dragging = true;
      },
      dragLeave(event) {
        if (!event.currentTarget.contains(event.relatedTarget)) this.dragging = false;
      },
      drop(event) {
        this.dragging = false;
        const dt = event.dataTransfer;
        const entries = [];
        // webkitGetAsEntry must be called synchronously, during the drop event.
        for (const item of dt.items || []) {
          const entry = item.webkitGetAsEntry ? item.webkitGetAsEntry() : null;
          if (entry) entries.push(entry);
        }
        if (!entries.length) {
          this.addFiles(Array.from(dt.files || []).map((file) => ({ file, path: file.name })));
          return;
        }
        Promise.all(entries.map(walkEntry)).then((lists) => this.addFiles(lists.flat()));
      },
      pick(event) {
        const input = event.target;
        const folder = input.dataset.pick === "folder";
        const list = Array.from(input.files || []).map((file) => ({
          file,
          path: (folder && file.webkitRelativePath) || file.name,
        }));
        input.value = "";
        this.addFiles(list);
      },
      addFiles(list) {
        if (!list.length) return;
        for (const { file, path } of list) {
          if (!filesByPath.has(path)) this.picked.push({ path, size: file.size });
          else {
            const known = this.picked.find((p) => p.path === path);
            if (known) known.size = file.size;
            delete this.uploads[path]; // picked again: upload the new file
          }
          filesByPath.set(path, file);
        }
        this.message = "";
        this.changed(true);
      },
      hasPicked() {
        return this.picked.length > 0;
      },

      // --- proposal --------------------------------------------------------------------------

      changed(now) {
        stateVersion += 1;
        this.scheduleRefresh(now ? 0 : REFRESH_DELAY_MS);
      },
      scheduleRefresh(delay) {
        clearTimeout(refreshTimer);
        refreshTimer = setTimeout(() => {
          refreshTimer = null;
          this.refresh();
        }, delay || 0);
      },
      requestBody(sw) {
        return {
          files: this.picked.map((p) => {
            const u = this.uploads[p.path];
            const out = { path: p.path, size: p.size };
            if (u && u.state === "done") out.upload_id = u.uploadId;
            if (u && u.state === "rejected") out.error = u.error;
            return out;
          }),
          state: this.state,
          switch: sw || null,
        };
      },
      async refresh(sw) {
        if (refreshBusy) {
          refreshAgain = true;
          return;
        }
        refreshBusy = true;
        const version = stateVersion;
        let data = null;
        try {
          const resp = await fetch("/import/proposal", {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify(this.requestBody(sw)),
          });
          if (!resp.ok) throw new Error("HTTP " + resp.status);
          data = await resp.json();
          this.message = "";
        } catch (e) {
          this.message = "Návrh importu se nepodařilo načíst. Zkouším znovu…";
          refreshAgain = true;
        }
        if (data) {
          if (sw) {
            // The server applied the switch and cleared the overlay in its subtree.
            this.state.modes = data.state.modes;
            this.state.merges = data.state.merges;
            this.state.split_out = data.state.split_out;
          }
          this.apply(data);
          syncedVersion = version;
        }
        refreshBusy = false;
        if (refreshAgain || stateVersion !== syncedVersion) {
          refreshAgain = false;
          this.scheduleRefresh(data ? REFRESH_DELAY_MS : 3000);
        } else {
          const waiters = settleWaiters;
          settleWaiters = [];
          waiters.forEach((resolve) => resolve());
          this.afterRefresh();
        }
      },
      // Resolves once the rows on screen match the current state.
      settle() {
        if (!refreshBusy && stateVersion === syncedVersion && !refreshTimer) {
          return Promise.resolve();
        }
        return new Promise((resolve) => settleWaiters.push(resolve));
      },
      apply(data) {
        for (const item of data.items) {
          item.id = (item.type === "node" ? "n:" : "r:") + (item.path || item.key);
          if (item.type === "row") {
            const edit = this.state.rows[item.key];
            if (edit && typeof edit.name === "string") item.name = edit.name;
          }
        }
        this.items = data.items;
        this.skipped = data.skipped;
        this.counts = data.counts;
        for (const path of data.expired || []) delete this.uploads[path];
        for (const path of data.upload || []) this.enqueue(path);
      },
      afterRefresh() {
        // Re-commit rows whose uploads had expired, once they are uploaded again.
        for (const key of recommits.keys()) {
          const row = this.findRow(key);
          const result = this.results[key];
          if (row && row.status === "ready" && result && result.status === "reuploading") {
            this.commitRow(row);
          }
        }
        if (this.autoCommit) this.processCommits();
      },

      // --- uploads ---------------------------------------------------------------------------

      enqueue(path) {
        const current = this.uploads[path];
        if (current && current.state !== "expired") return;
        const picked = this.picked.find((p) => p.path === path);
        if (!filesByPath.has(path)) return;
        this.uploads[path] = {
          state: "queued", loaded: 0, total: picked ? picked.size : 0, attempts: 0,
          uploadId: null, error: null,
        };
        queue.push(path);
        this.pump();
      },
      pump() {
        if (uploading || !queue.length) return;
        const path = queue.shift();
        const u = this.uploads[path];
        if (!u || u.state !== "queued") {
          this.pump();
          return;
        }
        uploading = path;
        u.state = "uploading";
        u.loaded = 0;
        const file = filesByPath.get(path);
        const form = new FormData();
        form.append("file", file, file.name);
        form.append("rel_path", path);
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/uploads");
        xhr.setRequestHeader("Accept", "application/json");
        xhr.upload.onprogress = (event) => {
          if (event.lengthComputable) {
            u.loaded = event.loaded;
            u.total = event.total;
          }
        };
        const done = () => {
          uploading = null;
          this.pump();
        };
        const retry = () => {
          u.attempts += 1;
          if (u.attempts <= BACKOFF_MS.length) {
            u.state = "retrying";
            setTimeout(() => {
              if (u.state !== "retrying") return;
              u.state = "queued";
              queue.push(path);
              this.pump();
            }, BACKOFF_MS[u.attempts - 1]);
          } else {
            u.state = "failed";
          }
          done();
        };
        xhr.onload = () => {
          let data = null;
          try {
            data = JSON.parse(xhr.responseText);
          } catch (e) {
            data = null;
          }
          if (xhr.status === 200 && data && data.upload_id) {
            u.state = "done";
            u.uploadId = data.upload_id;
            u.loaded = u.total;
            this.changed(false);
          } else if (xhr.status >= 400 && xhr.status < 500 && xhr.status !== 408 &&
                     xhr.status !== 429) {
            u.state = "rejected";
            u.error = (data && data.error) ||
              (xhr.status === 413 ? "Soubor je příliš velký." : "Soubor byl odmítnut.");
            this.changed(false);
          } else {
            retry();
            return;
          }
          done();
        };
        xhr.onerror = retry;
        xhr.ontimeout = retry;
        xhr.send(form);
      },
      reupload(path) {
        const u = this.uploads[path];
        if (u && (u.state === "queued" || u.state === "uploading")) return;
        delete this.uploads[path];
        this.enqueue(path);
      },
      retryUpload(f) {
        this.reupload(f.source);
      },
      uploadOf(f) {
        return this.uploads[f.source] || null;
      },
      uploadFailed(f) {
        const u = this.uploadOf(f);
        return !!u && u.state === "failed";
      },
      uploadStateText(f) {
        if (f.error) return "Odmítnuto: " + f.error;
        if (f.uploaded) return "";
        const u = this.uploadOf(f);
        if (!u) return f.import ? "čeká na nahrání" : "";
        if (u.state === "uploading") {
          const pct = u.total ? Math.floor((100 * u.loaded) / u.total) : 0;
          return "nahrávám " + pct + " %";
        }
        if (u.state === "queued") return "čeká na nahrání";
        if (u.state === "retrying") return "nahrání přerušeno, zkouším znovu (" + u.attempts + "/3)";
        if (u.state === "failed") return "nahrání selhalo";
        if (u.state === "done" && f.placeholder) return "rozbaluji…";
        return "";
      },
      uploadClass(f) {
        if (f.error || this.uploadFailed(f)) return "status-err";
        const u = this.uploadOf(f);
        return u && u.state === "retrying" ? "status-warn" : "muted";
      },
      uploadText() {
        const all = Object.values(this.uploads);
        const waiting = all.filter((u) => ["queued", "uploading", "retrying"].includes(u.state));
        const failed = all.filter((u) => u.state === "failed").length;
        let text = "";
        if (waiting.length) text = "nahrává se " + RW.plural(waiting.length, "soubor", "soubory", "souborů");
        if (failed) text += (text ? ", " : "") + "nenahráno: " + failed;
        return text;
      },
      isUploading() {
        return Object.values(this.uploads)
          .some((u) => ["queued", "uploading", "retrying"].includes(u.state));
      },
      uploadPercent() {
        return this.percentOf(Object.values(this.uploads));
      },
      rowPercent(row) {
        return this.percentOf(row.sources.map((s) => this.uploads[s]).filter(Boolean));
      },
      percentOf(uploads) {
        let loaded = 0;
        let total = 0;
        for (const u of uploads) {
          const size = u.total || 1;
          total += size;
          loaded += u.state === "done" || u.state === "rejected" ? size : Math.min(u.loaded, size);
        }
        return total ? Math.floor((100 * loaded) / total) : 0;
      },

      // --- edits -----------------------------------------------------------------------------

      rowEdit(key) {
        if (!this.state.rows[key]) this.state.rows[key] = {};
        return this.state.rows[key];
      },
      fileEdit(path) {
        if (!this.state.files[path]) this.state.files[path] = {};
        return this.state.files[path];
      },
      setName(row, event) {
        row.name = event.target.value;
        this.rowEdit(row.key).name = event.target.value;
        this.clearFieldError(row, "name");
        stateVersion += 1;
        this.scheduleRefresh(800);
      },
      setImport(f, event) {
        this.fileEdit(f.path).import = event.target.checked;
        this.changed(true);
      },
      setKind(f, event) {
        this.fileEdit(f.path).kind = event.target.value;
        this.changed(true);
      },
      // The cover is one of the row's imported files; "" = no cover, no more suggestions.
      toggleCover(row, f) {
        this.rowEdit(row.key).cover = f.is_cover ? "" : f.path;
        this.clearFieldError(row, "cover");
        this.changed(true);
      },
      canBeCover(row, f) {
        return f.can_be_cover && f.import && !this.isLocked(row);
      },
      coverUrl(row) {
        const f = row.files.find((file) => file.is_cover && file.staged_id);
        return f ? "/uploads/" + f.staged_id + "/thumb.webp?w=160" : PLACEHOLDER;
      },
      thumbFailed(event) {
        if (!event.target.src.endsWith(PLACEHOLDER)) event.target.src = PLACEHOLDER;
      },
      toggleExcluded(row) {
        this.rowEdit(row.key).excluded = !row.excluded;
        this.changed(true);
      },
      splitOut(f) {
        if (!this.state.split_out.includes(f.path)) this.state.split_out.push(f.path);
        this.changed(true);
      },
      unsplit(row) {
        this.state.split_out = this.state.split_out.filter((p) => p !== row.key);
        this.changed(true);
      },
      canSplitOut(row, f) {
        return row.files.length > 1 && !f.placeholder && !f.error && !this.isLocked(row);
      },
      unmerge(row) {
        this.state.merges = this.state.merges.filter((m) => m.into !== row.key);
        this.changed(true);
      },
      isSelected(row) {
        return !!this.selected[row.key];
      },
      toggleSelected(row) {
        if (this.selected[row.key]) delete this.selected[row.key];
        else this.selected[row.key] = true;
      },
      selectedCount() {
        return this.rows().filter((r) => this.selected[r.key] && !this.isLocked(r)).length;
      },
      mergeLabel() {
        return "Sloučit vybrané (" + this.selectedCount() + ")";
      },
      mergeSelected() {
        const keys = this.rows().filter((r) => this.selected[r.key] && !this.isLocked(r))
          .map((r) => r.key);
        if (keys.length < 2) return;
        this.state.merges.push({ into: keys[0], rows: keys.slice(1) });
        this.selected = {};
        this.changed(true);
      },
      setMode(node, mode) {
        if (!node || node.pending || node.mode === mode || this.busy) return;
        if (node.overlays > 0 && !window.confirm(
          "Přepnutím se zruší ruční sloučení a oddělení souborů v této složce (" +
          node.overlays + "). Pokračovat?")) return;
        this.busy = true;
        stateVersion += 1;
        clearTimeout(refreshTimer);
        refreshTimer = null;
        const run = () => {
          if (refreshBusy) {
            setTimeout(run, 50);
            return;
          }
          this.refresh({ path: node.path, mode }).finally(() => {
            this.busy = false;
          });
        };
        run();
      },
      // Not once a pattern from the folder is imported (or being saved).
      canJoin(node) {
        return !this.rows().some((r) => this.isLocked(r) && (r.node + "/").startsWith(node.path + "/"));
      },
      canSplit(row) {
        return !!row.switch && !row.switch.pending && row.files.length > 1 && !row.excluded &&
          !this.isLocked(row);
      },
      splitTitle(row) {
        return row.switch && row.switch.has_folders
          ? "Rozdělit podle složek: z každé podsložky bude samostatný střih"
          : "Z každého souboru bude samostatný střih";
      },

      // tags
      defaultsHas(kind, name) {
        return this.state.defaults[kind].some((n) => fold(n) === fold(name));
      },
      addDefault(kind, event) {
        const names = splitNames(event.target.value);
        event.target.value = "";
        for (const name of names) {
          if (!this.defaultsHas(kind, name)) this.state.defaults[kind].push(name);
        }
        if (names.length) this.changed(true);
      },
      // Picking a suggestion from the datalist adds the tag right away.
      pickedDefault(kind, event) {
        if (!event.inputType || event.inputType === "insertReplacementText") {
          this.addDefault(kind, event);
        }
      },
      pickedRowTag(row, kind, event) {
        if (!event.inputType || event.inputType === "insertReplacementText") {
          this.addRowTag(row, kind, event);
        }
      },
      removeDefault(kind, name) {
        this.state.defaults[kind] = this.state.defaults[kind].filter((n) => n !== name);
        this.changed(true);
      },
      tagEdit(row, kind) {
        const edit = this.rowEdit(row.key);
        if (!edit.tags) edit.tags = {};
        if (!edit.tags[kind]) edit.tags[kind] = { add: [], remove: [] };
        return edit.tags[kind];
      },
      addRowTag(row, kind, event) {
        const names = splitNames(event.target.value);
        event.target.value = "";
        if (!names.length) return;
        const change = this.tagEdit(row, kind);
        for (const name of names) {
          change.remove = change.remove.filter((n) => fold(n) !== fold(name));
          if (!this.defaultsHas(kind, name) && !change.add.some((n) => fold(n) === fold(name))) {
            change.add.push(name);
          }
          if (!row.tags[kind].some((n) => fold(n) === fold(name))) row.tags[kind].push(name);
        }
        this.changed(false);
      },
      removeRowTag(row, kind, name) {
        const change = this.tagEdit(row, kind);
        change.add = change.add.filter((n) => fold(n) !== fold(name));
        if (this.defaultsHas(kind, name)) change.remove.push(name);
        row.tags[kind] = row.tags[kind].filter((n) => n !== name);
        this.changed(false);
      },
      rowTags(row) {
        return TAG_KINDS.flatMap((kind) => (row.tags[kind] || [])
          .map((name) => ({ key: kind + ":" + name, kind, name })));
      },
      tagColor(kind, name) {
        const color = tagColors.get(kind + ":" + fold(name));
        return color ? "color--" + color : "";
      },

      // --- commit ----------------------------------------------------------------------------

      rows() {
        return this.items.filter((i) => i.type === "row");
      },
      findRow(key) {
        return this.items.find((i) => i.type === "row" && i.key === key) || null;
      },
      resultOf(row) {
        return this.results[row.key] || null;
      },
      isDone(row) {
        return row.status === "done";
      },
      isLocked(row) {
        const r = this.resultOf(row);
        return this.isDone(row) || (!!r && ["committing", "reuploading"].includes(r.status));
      },
      canExclude(row) {
        return !this.isLocked(row) && (row.excluded || row.status !== "excluded");
      },
      showCommit(row) {
        return !this.isDone(row) && row.status !== "excluded";
      },
      canCommit(row) {
        return row.status === "ready" && !this.isLocked(row);
      },
      commitLabel(row) {
        const r = this.resultOf(row);
        if (r && r.status === "committing") return "Ukládám…";
        if (r && ["error", "invalid"].includes(r.status)) return "Zkusit znovu";
        return "Importovat";
      },
      async commitRow(row) {
        if (row.status !== "ready" || this.isDone(row)) return;
        const key = row.key;
        const previous = this.results[key];
        if (previous && previous.status === "committing") return;
        this.results[key] = { status: "committing" };
        await this.settle();
        const current = this.findRow(key);
        if (!current || current.status !== "ready") {
          delete this.results[key];
          return;
        }
        const body = Object.assign({}, current.commit, { name: current.name, tags: current.tags });
        let resp = null;
        let data = null;
        try {
          resp = await fetch("/import", {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify(body),
          });
          try {
            data = await resp.json();
          } catch (e) {
            data = null;
          }
        } catch (e) {
          this.results[key] = { status: "error", message: "Server neodpovídá." };
          return;
        }
        if (resp.ok && data && ["imported", "already_imported"].includes(data.status)) {
          recommits.delete(key);
          this.results[key] = data;
          stateVersion += 1;
          this.scheduleRefresh(0);
        } else if (resp.status === 409 && data && data.status === "missing_uploads") {
          const tries = (recommits.get(key) || 0) + 1;
          if (tries > MAX_RECOMMITS) {
            recommits.delete(key);
            this.results[key] = { status: "error", message: data.message };
            return;
          }
          recommits.set(key, tries);
          this.results[key] = { status: "reuploading", message: "Nahrávám znovu soubory, které na serveru vypršely…" };
          const missing = new Set(data.missing || []);
          for (const f of current.files) {
            if (missing.has(f.staged_id)) this.reupload(f.source);
          }
        } else if (resp.status === 422 && data && data.errors) {
          this.results[key] = { status: "invalid", errors: data.errors };
        } else {
          const text = (data && data.message) || "Chyba serveru (" + resp.status + ").";
          this.results[key] = { status: "error", message: text };
        }
      },
      commitAll() {
        this.autoCommit = true;
        this.processCommits();
      },
      async processCommits() {
        if (committing) return;
        committing = true;
        try {
          for (;;) {
            const next = this.rows().find((r) => r.status === "ready" && !this.resultOf(r));
            if (!next) break;
            await this.commitRow(next);
          }
        } finally {
          committing = false;
        }
        const waiting = this.rows().some((r) => r.status === "pending" && !this.resultOf(r));
        if (!waiting) this.autoCommit = false;
      },
      canCommitAll() {
        return this.rows().some((r) => ["ready", "pending"].includes(r.status) && !this.resultOf(r));
      },
      // "Importovat vše" is at work: something is being saved or still uploading.
      isImporting() {
        return this.autoCommit && this.rows().some((r) => !this.isFailed(r) &&
          (["ready", "pending"].includes(r.status)));
      },
      // Every pattern is imported or left out.
      isFinished() {
        const rows = this.rows();
        return rows.some((r) => this.isDone(r)) &&
          rows.every((r) => ["done", "excluded"].includes(r.status));
      },
      hasRetryable() {
        return Object.values(this.results).some((r) => ["error", "invalid"].includes(r.status)) ||
          Object.values(this.uploads).some((u) => u.state === "failed");
      },
      retryAll() {
        for (const [key, r] of Object.entries(this.results)) {
          if (["error", "invalid"].includes(r.status)) delete this.results[key];
        }
        for (const [path, u] of Object.entries(this.uploads)) {
          if (u.state === "failed") this.reupload(path);
        }
        this.commitAll();
      },

      // --- display ---------------------------------------------------------------------------

      isFailed(row) {
        const r = this.resultOf(row);
        if (r && ["error", "invalid"].includes(r.status)) return true;
        return row.files.some((f) => f.import && this.uploadFailed(f));
      },
      itemVisible(item) {
        if (!this.onlyFailed) return true;
        return item.type === "row" && this.isFailed(item);
      },
      toggleOnlyFailed(event) {
        this.onlyFailed = event.target.checked;
      },
      itemClass(item) {
        return "import-item indent-" + Math.min(Math.max(item.depth, 0), 8);
      },
      rowClass(row) {
        let cls = "import-row";
        if (this.isSelected(row) && !this.isLocked(row)) cls += " selected";
        if (this.isDone(row)) cls += " done";
        else if (this.isFailed(row)) cls += " failed";
        else if (row.excluded) cls += " excluded";
        return cls;
      },
      statusText(row) {
        const r = this.resultOf(row);
        if (this.isDone(row)) return "✓ importováno";
        if (r && r.status === "committing") return "";
        if (r && r.status === "reuploading") return "nahrávám znovu…";
        if (r && r.status === "invalid") return "opravte chyby";
        if (r && r.status === "error") return "selhalo";
        if (row.status === "excluded") return row.excluded ? "vynecháno" : "vynechá se: " + this.nothingText(row);
        if (this.isFailed(row)) return "nahrání selhalo";
        if (row.status === "pending") {
          const percent = this.rowPercent(row);
          return percent > 0 && percent < 100 ? "nahrává se " + percent + " %" : "čeká na nahrání";
        }
        return ""; // ready: the button says it
      },
      nothingText(row) {
        return row.files.every((f) => f.duplicate) ? "už je v knihovně" : "žádný soubor k importu";
      },
      statusClass(row) {
        const r = this.resultOf(row);
        if (this.isDone(row)) return "small status-ok";
        if ((r && ["error", "invalid"].includes(r.status)) || this.isFailed(row)) return "small status-err";
        return "small muted";
      },
      rowMessage(row) {
        const r = this.resultOf(row);
        if (r && r.message) return r.message;
        return "";
      },
      messageClass(row) {
        const r = this.resultOf(row);
        if (r && r.status === "error") return "status-err";
        return "muted";
      },
      rowErrors(row) {
        const r = this.resultOf(row);
        if (!r || r.status !== "invalid" || !r.errors) return [];
        const names = {};
        for (const f of row.files) if (f.staged_id) names["file:" + f.staged_id] = f.name;
        const out = [];
        for (const [field, text] of Object.entries(r.errors)) {
          if (field === "files" && Object.keys(r.errors).some((k) => k.startsWith("file:"))) continue;
          out.push(names[field] ? names[field] + ": " + text : text);
        }
        return [...new Set(out)];
      },
      fieldClass(row, field) {
        const r = this.resultOf(row);
        return r && r.status === "invalid" && r.errors && r.errors[field] ? "invalid" : "";
      },
      clearFieldError(row, field) {
        const r = this.resultOf(row);
        if (r && r.status === "invalid" && r.errors) delete r.errors[field];
      },
      patternUrl(row) {
        const r = this.resultOf(row);
        const id = row.pattern_id || (r && r.pattern_id);
        return id ? "/patterns/" + id : "#";
      },
      isExpanded(row) {
        return !!this.expanded[row.key];
      },
      toggleExpanded(row) {
        if (this.expanded[row.key]) delete this.expanded[row.key];
        else this.expanded[row.key] = true;
      },
      filesLabel(row) {
        const total = row.files.length;
        const text = RW.plural(total, "soubor", "soubory", "souborů");
        return row.included_count !== total ? text + ", importuje se " + row.included_count : text;
      },
      fileClass(f) {
        if (f.error) return "file-rejected";
        return f.import || f.placeholder ? "" : "file-unticked";
      },
      canTick(row, f) {
        return !f.error && !f.placeholder && !this.isLocked(row);
      },
      fileMeta(f) {
        if (f.placeholder) return "archiv – obsah se zobrazí po nahrání";
        const parts = [];
        if (f.type_label) parts.push(f.type_label);
        if (f.page_count) parts.push(RW.plural(f.page_count, "strana", "strany", "stran"));
        if (f.paper_size) parts.push(f.paper_size);
        if (f.size_bytes) parts.push(fmtSize(f.size_bytes));
        return parts.join(" · ");
      },
      kindLabel(kind) {
        return this.kindLabels[kind] || kind;
      },
      dupLabel(dup) {
        return dup.pattern_name + (dup.in_trash ? " (v koši)" : "");
      },
      nodeTitle(node) {
        const kind = node.kind === "archive" ? " (archiv)" : "";
        return node.name + kind;
      },
      modeNote(node) {
        return node.chosen || node.kind === "root" ? "" : "rozděleno podle odhadu";
      },
      summaryText() {
        const rows = this.rows();
        const imported = rows.filter((r) => r.status === "done").length;
        const failed = this.failedCount();
        const skipped = rows.filter((r) => r.status === "excluded").length;
        const parts = [];
        if (imported) parts.push(RW.plural(imported, "importován", "importovány", "importováno"));
        if (failed) parts.push(RW.plural(failed, "selhal", "selhaly", "selhalo"));
        if (skipped) parts.push(RW.plural(skipped, "vynechán", "vynechány", "vynecháno"));
        const total = RW.plural(rows.length, "střih", "střihy", "střihů");
        return parts.length ? total + ": " + parts.join(", ") : total;
      },
      failedCount() {
        return this.rows().filter((r) => this.isFailed(r)).length;
      },
      skippedText() {
        return "Přeskočené soubory: " + this.skipped.length;
      },
      hasUnfinishedWork() {
        if (Object.values(this.uploads).some((u) => ["queued", "uploading", "retrying"].includes(u.state))) {
          return true;
        }
        return this.rows().some((r) => ["ready", "pending"].includes(r.status));
      },
    };
  });
})();
