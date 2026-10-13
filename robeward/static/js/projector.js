/* "Project" button + dialog (SPEC §8; markup in templates/partials/project_dialog.html).
 *
 * Any button.js-project on the page (data-file-id, data-file-name, data-file-role,
 * data-file-path) opens the local Pattern Projector in a new tab (when it's built) and
 * shows the dialog with Download and Copy path. Upstream can't receive a file from another
 * page, so the user loads the file with Pattern Projector's own file picker.
 *
 * The clipboard API only exists in secure contexts (https or localhost); on a LAN address
 * such as http://192.168.1.20 the path is selected and copied with execCommand, and if
 * that fails too the user is asked to copy the selected text.
 */
(function () {
  "use strict";

  const PROJECTOR_TAB = "robeward-projector";

  RW.component("projectDialog", () => ({
    built: false,
    projectorUrl: "",
    name: "",
    role: "",
    path: "",
    downloadUrl: "",
    blocked: false,
    copyMessage: "",

    init() {
      this.built = this.$root.dataset.built === "true";
      this.projectorUrl = this.$root.dataset.projectorUrl || "";
      // Delegated so buttons swapped in later (htmx) work too. The handler runs inside the
      // click's user activation, so window.open isn't treated as a popup.
      this._onClick = (event) => {
        const button = event.target.closest(".js-project");
        if (button && button.dataset.fileId) {
          event.preventDefault();
          this.open(button.dataset);
        }
      };
      document.addEventListener("click", this._onClick);
    },

    destroy() {
      document.removeEventListener("click", this._onClick);
    },

    open(data) {
      this.name = data.fileName || "";
      this.role = data.fileRole || "";
      this.path = data.filePath || "";
      this.downloadUrl = "/files/" + encodeURIComponent(data.fileId) + "/raw?download=1";
      this.copyMessage = "";
      this.blocked = false;
      if (this.built && this.projectorUrl) {
        const win = window.open(this.projectorUrl, PROJECTOR_TAB);
        this.blocked = !win;
      }
      const dialog = this.$refs.dialog;
      if (!dialog.open) dialog.showModal();
    },

    close() {
      this.$refs.dialog.close();
    },

    selectPath() {
      const input = this.$refs.path;
      input.focus();
      input.select();
      input.setSelectionRange(0, input.value.length);
    },

    copyPath() {
      const text = this.path;
      const done = () => { this.copyMessage = RW.t("Path copied."); };
      const fallback = () => {
        this.selectPath();
        let ok = false;
        try {
          ok = document.execCommand("copy");
        } catch (e) {
          ok = false;
        }
        this.copyMessage = ok ? RW.t("Path copied.")
          : RW.t("Couldn't copy automatically. The path is selected: copy it with Ctrl+C (⌘C on a Mac).");
      };
      if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, fallback);
      } else {
        fallback();
      }
    },
  }));
})();
