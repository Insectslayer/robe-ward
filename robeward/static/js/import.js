/* Bulk import page (SPEC §6.5): the `bulkImport` component.
 *
 * Flow for each batch of chosen/dropped files (see web/routes/imports.py):
 *   1. POST /import/proposal with the relative paths → which files to upload, which are
 *      skipped (non-PDF, hidden);
 *   2. upload those one by one to POST /uploads, with progress;
 *   3. POST /import/proposal with the upload ids → proposed patterns (rows), grouped on
 *      the server (the same rule as `robeward import`);
 *   4. the user reviews the rows (name, designer, tags, file roles; merge, split out,
 *      exclude) and commits: POST /import once per row, so each pattern is saved on its
 *      own and failures don't stop the others.
 *
 * Paths are relative to an import root: a picked folder (its own name is dropped), a
 * dropped folder, or nothing for loose files. Tag inputs reuse `tagInput` from
 * pattern_form.js with data-scope="row".
 */
(function () {
  "use strict";

  const KINDS = ["garment_type", "audience", "general"];
  let pageData = null;
  let batchSeq = 0;
  let rowSeq = 0;
  let uploadSeq = 0;
  let queue = Promise.resolve();

  function data() {
    if (pageData === null) {
      const el = document.getElementById("import-data");
      try {
        pageData = el ? JSON.parse(el.textContent) : {};
      } catch (e) {
        pageData = {};
      }
    }
    return pageData;
  }

  async function postJson(url, payload) {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    return resp.json();
  }

  function readEntries(reader) {
    return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
  }

  function entryFile(entry) {
    return new Promise((resolve, reject) => entry.file(resolve, reject));
  }

  // Recursively list a dropped directory (FileSystemDirectoryEntry).
  async function walkDirectory(dir, prefix, root, out) {
    const reader = dir.createReader();
    for (;;) {
      const chunk = await readEntries(reader); // returns at most ~100 entries per call
      if (!chunk.length) break;
      for (const entry of chunk) {
        const path = prefix ? prefix + "/" + entry.name : entry.name;
        if (entry.isFile) {
          try {
            out.push({ file: await entryFile(entry), path: path, root: root });
          } catch (e) {
            // unreadable entry (permissions, vanished): ignore
          }
        } else if (entry.isDirectory) {
          await walkDirectory(entry, path, root, out);
        }
      }
    }
  }

  function folderPickingSupported() {
    const input = document.createElement("input");
    if (!("webkitdirectory" in input)) return false;
    // iOS/iPadOS Safari expose the property but can't pick folders.
    const ua = navigator.userAgent || "";
    const iOS = /iPad|iPhone|iPod/.test(ua) ||
      (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
    return !iOS;
  }

  RW.component("bulkImport", () => ({
    roles: [],
    folderSupported: true,
    dragging: false,
    // Upload progress of all batches: {key, path, status: queued|uploading|done|error,
    // progress, error}.
    uploads: [],
    busy: false,
    skipped: [],
    errors: [],
    rows: [],
    committing: false,

    init() {
      this.roles = data().roles || [];
      this.folderSupported = folderPickingSupported();
    },

    // ------------------------------------------------------------------ choosing files
    pickFiles() {
      this.$refs.fileInput.click();
    },
    pickFolder() {
      this.$refs.folderInput.click();
    },
    onFilesChosen(event) {
      const input = event.target;
      const list = Array.from(input.files || []).map((f) => ({ file: f, path: f.name, root: "" }));
      input.value = "";
      this.enqueue(list);
    },
    onFolderChosen(event) {
      const input = event.target;
      const root = "b" + (++batchSeq);
      const list = Array.from(input.files || []).map((f) => {
        // webkitRelativePath starts with the picked folder's own name; it's the root.
        const parts = (f.webkitRelativePath || f.name).split("/");
        return { file: f, path: parts.length > 1 ? parts.slice(1).join("/") : parts[0], root: root };
      });
      input.value = "";
      this.enqueue(list);
    },
    onDragOver() {
      this.dragging = true;
    },
    onDragLeave() {
      this.dragging = false;
    },
    onDrop(event) {
      this.dragging = false;
      const dt = event.dataTransfer;
      if (!dt) return;
      // Entries must be taken synchronously, before the event is over.
      const items = Array.from(dt.items || []);
      const entries = items
        .map((it) => (it.kind === "file" && it.webkitGetAsEntry ? it.webkitGetAsEntry() : null))
        .filter(Boolean);
      if (!entries.length) {
        this.enqueue(Array.from(dt.files || []).map((f) => ({ file: f, path: f.name, root: "" })));
        return;
      }
      const files = Array.from(dt.files || []);
      const batch = ++batchSeq;
      const work = (async () => {
        const out = [];
        let k = 0;
        for (const entry of entries) {
          if (entry.isDirectory) {
            await walkDirectory(entry, "", "b" + batch + "-" + (k++), out);
          } else if (entry.isFile) {
            let file = files.find((f) => f.name === entry.name);
            try {
              file = await entryFile(entry);
            } catch (e) {
              // keep the DataTransfer file
            }
            if (file) out.push({ file: file, path: entry.name, root: "" });
          }
        }
        return out;
      })();
      work.then((list) => this.enqueue(list));
    },
    dropzoneClass() {
      return { "is-dragging": this.dragging };
    },

    // ------------------------------------------------------------------- processing
    enqueue(list) {
      if (!list.length) return;
      queue = queue.then(() => this.processBatch(list)).catch(() => {
        this.errors.push({ path: "", error: RW.t("Something went wrong. Please try again.") });
      }).finally(() => {
        this.busy = this.uploads.some((u) => u.status === "queued" || u.status === "uploading");
      });
      this.busy = true;
    },
    async processBatch(list) {
      this.busy = true;
      const plan = await postJson("/import/proposal", {
        files: list.map((e) => ({ path: e.path, root: e.root })),
      });
      for (const s of plan.skipped || []) this.skipped.push({ path: s.path, reason: s.reason });
      const todo = (plan.importable || []).map((i) => {
        const u = {
          key: "u" + (++uploadSeq), path: list[i].path, status: "queued", progress: 0,
          error: "", upload_id: null,
        };
        this.uploads.push(u);
        return { entry: list[i], key: u.key };
      });
      const uploaded = [];
      for (const job of todo) {
        const uploadId = await this.upload(job.entry.file, job.key);
        if (uploadId) {
          uploaded.push({ path: job.entry.path, root: job.entry.root, upload_id: uploadId });
        }
      }
      if (!uploaded.length) return;
      const proposal = await postJson("/import/proposal", {
        files: uploaded, known: this.knownFiles(),
      });
      for (const m of proposal.missing || []) {
        this.errors.push({ path: m.path, error: RW.t("An uploaded file has expired. Please upload it again.") });
      }
      for (const row of proposal.rows || []) this.rows.push(this.makeRow(row));
    },
    uploadByKey(key) {
      return this.uploads.find((u) => u.key === key);
    },
    upload(file, key) {
      return new Promise((resolve) => {
        const u = this.uploadByKey(key);
        u.status = "uploading";
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/uploads");
        xhr.setRequestHeader("Accept", "application/json");
        xhr.upload.addEventListener("progress", (ev) => {
          if (ev.lengthComputable) u.progress = Math.round((ev.loaded / ev.total) * 100);
        });
        xhr.addEventListener("load", () => {
          let body = null;
          try {
            body = JSON.parse(xhr.responseText);
          } catch (e) {
            body = null;
          }
          if (xhr.status === 200 && body && body.files && body.files.length) {
            u.status = "done";
            u.progress = 100;
            u.upload_id = body.files[0].upload_id;
            resolve(u.upload_id);
            return;
          }
          u.status = "error";
          u.error = xhr.status === 413 ? RW.t("The file is too large.") :
            (body && body.errors && body.errors.length && body.errors[0].error) ||
            RW.t("Something went wrong. Please try again.");
          resolve(null);
        });
        xhr.addEventListener("error", () => {
          u.status = "error";
          u.error = RW.t("Something went wrong. Please try again.");
          resolve(null);
        });
        const body = new FormData();
        body.append("file", file, file.name);
        xhr.send(body);
      });
    },
    knownFiles() {
      const out = [];
      for (const row of this.rows) {
        for (const f of row.files) if (f.sha256) out.push({ sha256: f.sha256, path: f.path });
      }
      return out;
    },
    makeRow(r) {
      const tags = {};
      for (const kind of KINDS) tags[kind] = [];
      return {
        key: "r" + (++rowSeq), name: r.name, designer: "", tags: tags,
        files: (r.files || []).map((f) => Object.assign({}, f)),
        included: !!r.included, checked: false, expanded: false,
        status: "", error: "", url: "", resultName: "",
      };
    },

    // ------------------------------------------------------------------- upload status
    uploadDone() {
      return this.uploads.filter((u) => u.status === "done" || u.status === "error").length;
    },
    uploadProgress() {
      if (!this.uploads.length) return 0;
      let total = 0;
      for (const u of this.uploads) total += u.status === "error" ? 100 : u.progress;
      return Math.round(total / this.uploads.length);
    },
    uploadStatusText() {
      const n = this.uploads.length;
      if (this.busy) {
        if (!n) return RW.t("Reading files…");
        return RW.t("Uploading file %(done)s of %(total)s…", {
          done: RW.formatNumber(Math.min(this.uploadDone() + 1, n)), total: RW.formatNumber(n),
        });
      }
      return RW.tn("%(count)s file uploaded.", this.uploads.filter((u) => u.status === "done").length);
    },
    showUploads() {
      return this.busy || this.uploads.length > 0;
    },
    uploadErrors() {
      return this.uploads.filter((u) => u.status === "error").concat(this.errors);
    },
    skippedSummary() {
      return RW.tn("%(count)s file was skipped.", this.skipped.length);
    },

    // ------------------------------------------------------------------- rows
    isDone(row) {
      return row.status === "ok";
    },
    isEditable(row) {
      return row.status !== "ok" && row.status !== "saving" && !this.committing;
    },
    includedFiles(row) {
      return row.files.filter((f) => f.included);
    },
    willImport(row) {
      return row.included && row.status !== "ok" && this.includedFiles(row).length > 0;
    },
    rowClass(row) {
      return {
        "is-excluded": !row.included || !this.includedFiles(row).length,
        "is-done": row.status === "ok",
        "has-error": row.status === "error",
        "is-saving": row.status === "saving",
      };
    },
    setName(row, event) {
      row.name = event.target.value;
    },
    setDesigner(row, event) {
      row.designer = event.target.value;
    },
    toggleIncluded(row) {
      row.included = !row.included;
      // Including a row whose files are all excluded (duplicates) includes them again.
      if (row.included && !this.includedFiles(row).length) {
        for (const f of row.files) f.included = true;
      }
    },
    toggleChecked(row) {
      row.checked = !row.checked;
    },
    toggleExpanded(row) {
      row.expanded = !row.expanded;
    },
    filesToggleText(row) {
      const n = row.files.length;
      const included = this.includedFiles(row).length;
      if (included === n) return RW.tn("%(count)s file", n);
      return RW.tn("%(included)s of %(count)s file included", n, {
        included: RW.formatNumber(included),
      });
    },
    expandedAttr(row) {
      return row.expanded ? "true" : "false";
    },
    rowDuplicateText(row) {
      const n = row.files.filter((f) => this.isDuplicate(f)).length;
      if (!n) return "";
      if (n === row.files.length) {
        return RW.t("All files of this pattern are duplicates, so it is excluded. Include it to import it anyway.");
      }
      return RW.tn("%(count)s file is a duplicate and excluded.", n);
    },
    rowStatusText(row) {
      if (row.status === "saving") return RW.t("Importing…");
      if (row.status === "error") return row.error;
      return "";
    },
    importedText() {
      return RW.t("Imported:");
    },
    nameLabel(row) {
      return row.name;
    },

    // files
    isDuplicate(f) {
      return !!((f.duplicates && f.duplicates.length) || f.batch_duplicate_of);
    },
    fileClass(f) {
      return { "is-excluded": !f.included, "is-duplicate": this.isDuplicate(f) };
    },
    toggleFile(f) {
      f.included = !f.included;
    },
    setRole(f, event) {
      f.role = event.target.value;
    },
    libraryDuplicateText() {
      return RW.t("Already in your library:");
    },
    duplicateHref(d) {
      // A pattern in the trash has no detail page; link to its entry on the trash page.
      return d.in_trash ? "/trash#pattern-" + d.pattern_id : "/patterns/" + d.pattern_id;
    },
    duplicateName(d) {
      return d.in_trash ? RW.t("%(name)s (in the trash)", { name: d.pattern_name }) : d.pattern_name;
    },
    batchDuplicateText(f) {
      return f.batch_duplicate_of ?
        RW.t("Same file as %(path)s in this import.", { path: f.batch_duplicate_of }) : "";
    },
    splitFile(row, index) {
      const f = row.files[index];
      if (!f || row.files.length < 2) return;
      row.files.splice(index, 1);
      const pos = this.rows.indexOf(row);
      const copy = this.makeRow({ name: f.suggested_name || f.name, files: [f], included: true });
      copy.designer = row.designer;
      for (const kind of KINDS) copy.tags[kind] = row.tags[kind].map((t) => Object.assign({}, t));
      copy.included = f.included;
      this.rows.splice(pos + 1, 0, copy);
    },
    canSplit(row) {
      return row.files.length > 1;
    },
    removeRowFromImport(row) {
      row.included = false;
    },

    // selection & merging
    checkedRows() {
      return this.rows.filter((r) => r.checked && r.status !== "ok");
    },
    canMerge() {
      return this.checkedRows().length > 1 && !this.committing;
    },
    selectionText() {
      return RW.tn("%(count)s row selected", this.checkedRows().length);
    },
    allChecked() {
      const open = this.rows.filter((r) => r.status !== "ok");
      return open.length > 0 && open.every((r) => r.checked);
    },
    toggleAll() {
      const value = !this.allChecked();
      for (const r of this.rows) if (r.status !== "ok") r.checked = value;
    },
    mergeSelected() {
      const chosen = this.checkedRows();
      if (chosen.length < 2) return;
      const target = chosen[0];
      for (const row of chosen.slice(1)) {
        for (const f of row.files) target.files.push(f);
        if (!target.designer && row.designer) target.designer = row.designer;
        for (const kind of KINDS) {
          for (const t of row.tags[kind]) {
            if (!target.tags[kind].some((x) => x.value === t.value)) target.tags[kind].push(t);
          }
        }
        if (row.included) target.included = true;
        this.rows.splice(this.rows.indexOf(row), 1);
      }
      target.checked = false;
      target.expanded = true;
    },

    // apply to all
    applyDesignerToAll() {
      const value = this.$refs.allDesigner.value.trim();
      for (const r of this.rows) if (r.status !== "ok") r.designer = value;
    },

    // ------------------------------------------------------------------- commit
    pendingRows() {
      return this.rows.filter((r) => this.willImport(r));
    },
    canCommit() {
      return !this.committing && !this.busy && this.pendingRows().length > 0;
    },
    commitLabel() {
      if (this.committing) return RW.t("Importing…");
      return RW.tn("Import %(count)s pattern", this.pendingRows().length);
    },
    rowPayload(row) {
      const tags = {};
      for (const kind of KINDS) tags[kind] = row.tags[kind].map((t) => t.value);
      return {
        name: row.name, designer: row.designer, tags: tags,
        files: this.includedFiles(row).map((f) => ({ upload_id: f.upload_id, role: f.role })),
      };
    },
    async commit() {
      if (!this.canCommit()) return;
      this.committing = true;
      for (const row of this.pendingRows()) {
        row.status = "saving";
        row.error = "";
        try {
          const body = await postJson("/import", { rows: [this.rowPayload(row)] });
          const result = body.results[0];
          if (result.ok) {
            row.status = "ok";
            row.url = result.url;
            row.resultName = result.name;
            row.checked = false;
            row.expanded = false;
          } else {
            row.status = "error";
            row.error = result.error;
          }
        } catch (e) {
          row.status = "error";
          row.error = RW.t("Something went wrong. Please try again.");
        }
      }
      this.committing = false;
    },
    resultSummary() {
      const ok = this.rows.filter((r) => r.status === "ok").length;
      const failed = this.rows.filter((r) => r.status === "error").length;
      if (!ok && !failed) return "";
      const parts = [RW.tn("%(count)s pattern imported.", ok)];
      if (failed) parts.push(RW.tn("%(count)s pattern could not be imported.", failed));
      return parts.join(" ");
    },
    hasRows() {
      return this.rows.length > 0;
    },
  }));
})();
