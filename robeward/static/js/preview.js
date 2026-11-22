// Robe Ward – preview page (SPEC §6.3): a small PDF viewer on the vendored pdf.js and the
// image zoom toggle. Loaded as an ES module; pdf.js is imported only when a PDF is shown.
// No inline styles in the HTML (CSP): sizes are set through CSSOM properties.

const PDFJS_URL = "/static/vendor/pdfjs/pdf.min.mjs";
const PDFJS_WORKER_URL = "/static/vendor/pdfjs/pdf.worker.min.mjs";

// 100 % = the printed size: PDF points (1/72 in) to CSS pixels (1/96 in).
const CSS_PX_PER_PT = 96 / 72;
// Cap on the canvas backing store (an A0 page at 400 % would otherwise need ~1 GB).
const MAX_CANVAS_PIXELS = 4096 * 4096;
const ZOOM_MIN = 0.1;
const ZOOM_MAX = 4;
const ZOOM_STEP = 1.25;

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function formatZoom(zoom) {
  return Math.round(zoom * 100) + " %";
}

// --- PDF ------------------------------------------------------------------------------------

class PdfViewer {
  constructor(root) {
    this.root = root;
    this.pageCount = Number(root.dataset.pages) || 1;
    this.stage = root.querySelector("[data-role=stage]");
    this.status = root.querySelector("[data-role=status]");
    this.pageInput = root.querySelector("[data-role=page-input]");
    this.zoomOutput = root.querySelector("[data-role=zoom]");
    this.buttons = {};
    for (const button of root.querySelectorAll("[data-action]")) {
      this.buttons[button.dataset.action] = button;
    }
    this.thumbs = new Map();
    for (const link of root.querySelectorAll(".strip [data-page]")) {
      this.thumbs.set(Number(link.dataset.page), link);
    }
    this.doc = null;
    this.page = 1;
    this.fit = "width"; // "width", "page" or null (manual zoom)
    this.zoom = 1;
    this.canvas = null;
    this.renderTask = null;
    this.renderSeq = 0;
  }

  async start() {
    this.bind();
    this.page = this.pageFromHash() || 1;
    this.updateControls();
    let pdfjs;
    try {
      pdfjs = await import(PDFJS_URL);
      pdfjs.GlobalWorkerOptions.workerSrc = PDFJS_WORKER_URL;
      this.pdfjs = pdfjs;
      this.doc = await pdfjs.getDocument({
        url: this.root.dataset.src,
        isEvalSupported: false,
        enableXfa: false,
      }).promise;
    } catch (error) {
      console.error("cannot load the PDF", error);
      this.showStatus("PDF se nepodařilo načíst. Zkuste ho otevřít tlačítkem Otevřít.");
      return;
    }
    this.pageCount = this.doc.numPages;
    this.pageInput.max = String(this.pageCount);
    this.page = clamp(this.page, 1, this.pageCount);
    await this.render();
  }

  bind() {
    const on = (action, handler) => {
      const button = this.buttons[action];
      if (button) button.addEventListener("click", handler);
    };
    on("prev", () => this.go(this.page - 1));
    on("next", () => this.go(this.page + 1));
    on("zoom-in", () => this.setZoom(this.zoom * ZOOM_STEP));
    on("zoom-out", () => this.setZoom(this.zoom / ZOOM_STEP));
    on("fit-width", () => this.setFit("width"));
    on("fit-page", () => this.setFit("page"));
    on("actual-size", () => this.setZoom(1));

    this.pageInput.addEventListener("change", () => {
      const value = parseInt(this.pageInput.value, 10);
      if (Number.isNaN(value)) {
        this.pageInput.value = String(this.page);
      } else {
        this.go(value);
      }
    });

    for (const [page, link] of this.thumbs) {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        this.go(page);
        this.stage.focus({ preventScroll: true });
      });
    }

    document.addEventListener("keydown", (event) => {
      const target = event.target;
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      if (target.closest && target.closest("input, textarea, select")) return;
      let handled = true;
      switch (event.key) {
        case "PageUp":
        case "ArrowLeft":
          this.go(this.page - 1);
          break;
        case "PageDown":
        case "ArrowRight":
          this.go(this.page + 1);
          break;
        case "Home":
          this.go(1);
          break;
        case "End":
          this.go(this.pageCount);
          break;
        case "+":
        case "=":
          this.setZoom(this.zoom * ZOOM_STEP);
          break;
        case "-":
          this.setZoom(this.zoom / ZOOM_STEP);
          break;
        default:
          handled = false;
      }
      if (handled) event.preventDefault();
    });

    window.addEventListener("hashchange", () => {
      const page = this.pageFromHash();
      if (page && page !== this.page) this.go(page);
    });

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      if (!this.fit) return;
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => this.render(), 150);
    });
  }

  pageFromHash() {
    const match = /^#strana=(\d+)$/.exec(window.location.hash);
    return match ? Number(match[1]) : null;
  }

  go(page) {
    const target = clamp(page, 1, this.pageCount);
    if (target === this.page && this.canvas) {
      this.updateControls();
      return;
    }
    this.page = target;
    history.replaceState(null, "", "#strana=" + target);
    this.updateControls();
    this.stage.scrollTop = 0;
    this.render();
  }

  setZoom(zoom) {
    this.fit = null;
    this.zoom = clamp(zoom, ZOOM_MIN, ZOOM_MAX);
    this.render();
  }

  setFit(fit) {
    this.fit = fit;
    this.render();
  }

  updateControls() {
    this.pageInput.value = String(this.page);
    this.buttons.prev.disabled = this.page <= 1;
    this.buttons.next.disabled = this.page >= this.pageCount;
    this.buttons["zoom-out"].disabled = this.zoom <= ZOOM_MIN + 1e-6;
    this.buttons["zoom-in"].disabled = this.zoom >= ZOOM_MAX - 1e-6;
    this.buttons["fit-width"].setAttribute("aria-pressed", String(this.fit === "width"));
    this.buttons["fit-page"].setAttribute("aria-pressed", String(this.fit === "page"));
    this.buttons["actual-size"].setAttribute(
      "aria-pressed", String(!this.fit && Math.abs(this.zoom - 1) < 1e-6));
    this.zoomOutput.textContent = this.doc ? formatZoom(this.zoom) : "–";
    for (const [page, link] of this.thumbs) {
      if (page === this.page) {
        link.setAttribute("aria-current", "true");
      } else {
        link.removeAttribute("aria-current");
      }
    }
    const current = this.thumbs.get(this.page);
    if (current) current.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  showStatus(text) {
    this.status.textContent = text;
    this.status.classList.remove("hidden");
  }

  // The room for the page inside the stage, in CSS pixels.
  available() {
    const style = getComputedStyle(this.stage);
    const padX = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
    const padY = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    // The stage reserves the scrollbar gutter (CSS), so clientWidth doesn't change when a
    // fitted page starts to scroll.
    return {
      width: Math.max(50, this.stage.clientWidth - padX - 2),
      height: Math.max(50, this.stage.clientHeight - padY - 4),
    };
  }

  async render() {
    if (!this.doc) return;
    const seq = ++this.renderSeq;
    const page = await this.doc.getPage(this.page);
    if (seq !== this.renderSeq) return;

    const natural = page.getViewport({ scale: CSS_PX_PER_PT });
    if (this.fit) {
      const room = this.available();
      const byWidth = room.width / natural.width;
      const byHeight = room.height / natural.height;
      this.zoom = clamp(this.fit === "page" ? Math.min(byWidth, byHeight) : byWidth,
                        ZOOM_MIN, ZOOM_MAX);
    }
    this.updateControls();

    const viewport = page.getViewport({ scale: CSS_PX_PER_PT * this.zoom });
    const cssWidth = Math.floor(viewport.width);
    const cssHeight = Math.floor(viewport.height);
    const outputScale = Math.min(window.devicePixelRatio || 1,
                                 Math.sqrt(MAX_CANVAS_PIXELS / (cssWidth * cssHeight)));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.floor(cssWidth * outputScale));
    canvas.height = Math.max(1, Math.floor(cssHeight * outputScale));
    canvas.style.width = cssWidth + "px";
    canvas.style.height = cssHeight + "px";
    canvas.setAttribute("aria-label", "Strana " + this.page);

    if (this.renderTask) this.renderTask.cancel();
    const sx = canvas.width / viewport.width;
    const sy = canvas.height / viewport.height;
    const task = page.render({
      canvas,
      viewport,
      transform: sx !== 1 || sy !== 1 ? [sx, 0, 0, sy, 0, 0] : null,
    });
    this.renderTask = task;
    try {
      await task.promise;
    } catch (error) {
      if (error && error.name === "RenderingCancelledException") return;
      console.error("cannot render page", this.page, error);
      this.showStatus("Stranu se nepodařilo vykreslit.");
      return;
    } finally {
      if (this.renderTask === task) this.renderTask = null;
    }
    if (seq !== this.renderSeq) return;
    this.status.classList.add("hidden");
    // Swap only when the new page is drawn, so the old one stays visible meanwhile.
    if (this.canvas) {
      this.canvas.replaceWith(canvas);
    } else {
      this.stage.appendChild(canvas);
    }
    this.canvas = canvas;
  }
}

// --- image ----------------------------------------------------------------------------------

function initImage(root) {
  const button = root.querySelector("[data-action=zoom-toggle]");
  const image = root.querySelector("[data-role=image]");
  if (!button || !image) return;
  const toggle = () => {
    const actual = image.classList.toggle("actual");
    image.classList.toggle("fit", !actual);
    button.setAttribute("aria-pressed", String(actual));
  };
  button.addEventListener("click", toggle);
  image.addEventListener("click", toggle);
}

for (const root of document.querySelectorAll("[data-image-preview]")) initImage(root);
for (const root of document.querySelectorAll("[data-pdf-viewer]")) new PdfViewer(root).start();
