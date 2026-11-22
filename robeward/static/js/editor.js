// Robe Ward – Markdown editor component (docs/SPEC.md §6.6), used by macros/editor.html.
//
// Two modes, both editable: "rich" (Milkdown, vendor/editor.min.js -> window.RWEditor) and
// "markdown" (the plain textarea). The textarea is the single source the form submits; in rich
// mode it is rewritten from the editor on every change. Without the bundle (or without JS) the
// textarea alone works.
(function () {
  "use strict";

  const MODE_KEY = "rw.editor.mode";
  const COMMANDS = ["bold", "italic", "strike", "heading", "bullet", "ordered", "task", "quote",
    "link", "code", "codeBlock"];

  function storedMode() {
    try {
      return window.localStorage.getItem(MODE_KEY) === "markdown" ? "markdown" : "rich";
    } catch (e) {
      return "rich";
    }
  }

  function storeMode(mode) {
    try {
      window.localStorage.setItem(MODE_KEY, mode);
    } catch (e) {
      // Private mode or blocked storage: the mode is just not remembered.
    }
  }

  RW.component("mdEditor", () => {
    // Kept out of Alpine's reactive data on purpose: ProseMirror objects must not be proxied.
    let controller = null;
    let richSource = null; // Markdown the rich editor content corresponds to
    let dirty = false; // rich content edited since the last sync to the textarea
    let form = null;
    let onSubmit = null;

    const data = {
      richAvailable: false,
      isRich: false,
      isMarkdown: true,

      init() {
        const textarea = this.$refs.source;
        if (!window.RWEditor || !textarea) return;
        this.richAvailable = true;
        richSource = textarea.value;
        // Same height as the textarea (rows x line height); CSSOM styles are CSP-safe.
        this.$refs.surface.style.minHeight = (textarea.rows || 8) * 1.45 + 1 + "em";
        controller = window.RWEditor.create({
          root: this.$refs.surface,
          markdown: textarea.value,
          onChange: () => {
            dirty = true;
            this.syncFromRich();
          },
          onState: () => this.refreshState(),
        });
        controller.ready.then(() => {
          const surface = this.$refs.surface.querySelector("[contenteditable]");
          const label = textarea.id &&
            document.querySelector('label[for="' + CSS.escape(textarea.id) + '"]');
          if (surface) {
            surface.setAttribute("role", "textbox");
            surface.setAttribute("aria-multiline", "true");
            if (label) surface.setAttribute("aria-label", label.textContent.trim());
          }
          // Typed into the textarea while the editor was still loading.
          if (this.isRich && textarea.value !== richSource) this.loadRich();
          this.refreshState();
        }, (error) => {
          console.error("Rich editor failed to start, using plain Markdown.", error);
          this.richAvailable = false;
          this.setMode("markdown", false);
        });

        // Keep focus (and the on-screen keyboard) in the editor when a toolbar button is tapped.
        this.$refs.toolbar.addEventListener("mousedown", (event) => {
          if (event.target.closest("button")) event.preventDefault();
        });

        form = textarea.form;
        if (form) {
          onSubmit = () => this.syncFromRich();
          form.addEventListener("submit", onSubmit, true);
        }
        this.setMode(storedMode(), false);
      },

      destroy() {
        if (form && onSubmit) form.removeEventListener("submit", onSubmit, true);
        if (controller) controller.destroy();
        controller = null;
        form = null;
      },

      setMode(mode, focus) {
        const rich = mode === "rich" && this.richAvailable;
        if (rich && !this.isRich) this.loadRich();
        if (!rich && this.isRich) this.syncFromRich();
        this.isRich = rich;
        this.isMarkdown = !rich;
        if (focus) {
          if (rich) controller.focus();
          else this.$nextTick(() => this.$refs.source.focus());
        }
      },

      showRich() {
        storeMode("rich");
        this.setMode("rich", true);
      },

      showMarkdown() {
        storeMode("markdown");
        this.setMode("markdown", true);
      },

      // Markdown -> rich: parse the textarea, unless it is what the editor already shows.
      loadRich() {
        const value = this.$refs.source.value;
        if (!controller || value === richSource) return;
        if (!controller.setMarkdown(value)) return; // not ready: done once it is
        richSource = value;
        dirty = false;
      },

      // Rich -> Markdown: serialise edits into the textarea (the submitted field). Unedited
      // content is left as typed, so merely switching modes never reformats the Markdown.
      syncFromRich() {
        if (!controller || !this.isRich || !dirty) return;
        const value = controller.getMarkdown();
        if (value === undefined) return;
        const textarea = this.$refs.source;
        dirty = false;
        richSource = value;
        textarea.value = value;
        textarea.dispatchEvent(new Event("input", { bubbles: true }));
      },

      // Toolbar button: the command name is in data-cmd.
      command(event) {
        const button = event && event.currentTarget;
        if (!controller || !button) return;
        controller.run(button.dataset.cmd);
      },

      refreshState() {
        const active = controller ? controller.active() : {};
        for (const name of COMMANDS) this[name] = Boolean(active[name]);
      },
    };
    for (const name of COMMANDS) data[name] = false;
    return data;
  });
})();
