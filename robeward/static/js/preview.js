/* PDF preview page (SPEC §6.3): renders one page at a time with the vendored pdf.js.
 *
 * - Zoom: buttons, keyboard (+ − 0), Ctrl+wheel / trackpad pinch, and two-finger pinch on
 *   touch screens. "Fit width" and "Fit page" follow the pane size.
 * - Navigation: prev/next buttons, the page number field, the thumbnail strip, keyboard
 *   (← → PageUp PageDown Home End) and horizontal swipes when the page fits the width.
 * - Memory: the whole-page canvas is capped at MAX_CANVAS_PIXELS (an A0 page at high zoom
 *   would otherwise need hundreds of MB). When the cap lowers the resolution, a second
 *   "detail" canvas renders just the visible part at full devicePixelRatio after scrolling
 *   stops, so the page stays sharp with bounded memory.
 * - Loads as an ES module (external file, as the CSP has no 'unsafe-inline'); pdf.js gets
 *   isEvalSupported: false because the CSP has no 'unsafe-eval'.
 */
import * as pdfjsLib from "../vendor/pdfjs/pdf.min.mjs";

const MAX_CANVAS_PIXELS = 8 * 1024 * 1024;   // ≈ 32 MB of RGBA per canvas
const MAX_DPR = 3;
const ZOOM_MIN = 0.1;
const ZOOM_MAX = 8;
const ZOOM_STEP = 1.25;
const CSS_UNITS = pdfjsLib.PixelsPerInch ? pdfjsLib.PixelsPerInch.PDF_TO_CSS_UNITS : 96 / 72;
const PANE_PADDING = 16;  // keep in sync with .viewer padding in preview.css

pdfjsLib.GlobalWorkerOptions.workerSrc =
  new URL("../vendor/pdfjs/pdf.worker.min.mjs", import.meta.url).href;

const t = (msgid, params) => (window.RW ? window.RW.t(msgid, params) : msgid);

class Viewer {
  constructor(root) {
    this.root = root;
    this.url = root.dataset.pdfUrl;
    this.pageCount = Number(root.dataset.pageCount) || 1;
    this.pane = root.querySelector(".viewer");
    this.box = root.querySelector(".page-box");
    this.status = root.querySelector(".viewer-status");
    this.pageInput = root.querySelector(".page-input");
    this.zoomOutput = root.querySelector(".zoom-level");
    this.thumbs = Array.from(root.querySelectorAll(".thumb"));

    this.pdf = null;
    this.page = null;          // current PDFPageProxy
    this.pageNum = 1;
    this.zoom = 1;             // 1 = 100 % (real size at 96 CSS px per inch)
    this.mode = "fit-width";   // "fit-width" | "fit-page" | "custom"
    this.canvas = null;
    this.detail = null;
    this.renderTask = null;
    this.detailTask = null;
    this.detailTimer = 0;
    this.renderSeq = 0;
    this.cssSize = { w: 0, h: 0 };
    this.percent = this.makePercentFormat();
  }

  makePercentFormat() {
    const locale = (window.RW && window.RW.catalog.number_locale) || undefined;
    try {
      return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 });
    } catch (e) {
      return new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 0 });
    }
  }

  async start() {
    this.bindUi();
    const hashPage = Number((location.hash.match(/page=(\d+)/) || [])[1]);
    if (hashPage) this.pageNum = this.clampPage(hashPage);
    this.updateNav();
    try {
      this.loadingTask = pdfjsLib.getDocument({
        url: this.url,
        isEvalSupported: false,
        disableAutoFetch: true,   // fetch only the ranges needed for the shown page
        rangeChunkSize: 262144,
        enableXfa: false,
      });
      this.pdf = await this.loadingTask.promise;
      this.pageCount = this.pdf.numPages;
      this.pageNum = this.clampPage(this.pageNum);
      await this.showPage(this.pageNum);
    } catch (err) {
      console.error("Robe Ward preview:", err);
      this.setStatus(t("The PDF could not be displayed. Use “Open PDF” to view it in the browser."), true);
    }
  }

  setStatus(text, isError) {
    this.status.textContent = text || "";
    this.status.hidden = !text;
    this.status.classList.toggle("error", !!isError);
  }

  clampPage(n) {
    return Math.min(Math.max(1, Math.round(n) || 1), this.pageCount);
  }

  // --- UI wiring --------------------------------------------------------------------------

  bindUi() {
    this.root.addEventListener("click", (event) => {
      const el = event.target.closest("[data-action], .thumb");
      if (!el || !this.root.contains(el)) return;
      if (el.classList.contains("thumb")) {
        this.goTo(Number(el.dataset.page));
        return;
      }
      switch (el.dataset.action) {
        case "prev": this.goTo(this.pageNum - 1); break;
        case "next": this.goTo(this.pageNum + 1); break;
        case "zoom-in": this.setZoom(this.zoom * ZOOM_STEP); break;
        case "zoom-out": this.setZoom(this.zoom / ZOOM_STEP); break;
        case "fit-width": this.setMode("fit-width"); break;
        case "fit-page": this.setMode("fit-page"); break;
        default: break;
      }
    });

    this.pageInput.addEventListener("change", () => {
      const n = parseInt(this.pageInput.value, 10);
      if (Number.isFinite(n)) this.goTo(n);
      else this.pageInput.value = String(this.pageNum);
    });
    this.pageInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        this.pageInput.dispatchEvent(new Event("change"));
        this.pageInput.select();
      }
    });
    this.pageInput.addEventListener("focus", () => this.pageInput.select());

    document.addEventListener("keydown", (event) => this.onKey(event));

    this.pane.addEventListener("scroll", () => this.scheduleDetail(), { passive: true });
    this.pane.addEventListener("wheel", (event) => this.onWheel(event), { passive: false });
    this.bindTouch();

    let resizeTimer = 0;
    const observer = new ResizeObserver(() => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (this.page && this.mode !== "custom") this.render();
      }, 120);
    });
    observer.observe(this.pane);

    window.addEventListener("pagehide", () => {
      if (this.loadingTask) this.loadingTask.destroy();
    });
  }

  onKey(event) {
    if (event.defaultPrevented || event.altKey || event.metaKey) return;
    const target = event.target;
    if (target && (target.closest("input, textarea, select, [contenteditable]")
                   || target.closest("dialog"))) return;
    if (document.querySelector("dialog[open]")) return;
    if (event.ctrlKey) {
      // Ctrl + / Ctrl - / Ctrl 0 zoom the page instead of the browser UI.
      if (["+", "=", "-", "0"].includes(event.key)) event.preventDefault();
      else return;
    }
    let handled = true;
    switch (event.key) {
      case "ArrowLeft": case "PageUp": this.goTo(this.pageNum - 1); break;
      case "ArrowRight": case "PageDown": this.goTo(this.pageNum + 1); break;
      case "Home": this.goTo(1); break;
      case "End": this.goTo(this.pageCount); break;
      case "+": case "=": this.setZoom(this.zoom * ZOOM_STEP); break;
      case "-": case "_": this.setZoom(this.zoom / ZOOM_STEP); break;
      case "0": this.setMode("fit-width"); break;
      default: handled = false;
    }
    if (handled) event.preventDefault();
  }

  onWheel(event) {
    // Trackpad pinch arrives as ctrl+wheel in Chrome and Firefox.
    if (!event.ctrlKey) return;
    event.preventDefault();
    const factor = Math.exp(-event.deltaY * (event.deltaMode === 1 ? 0.05 : 0.0025));
    this.setZoom(this.zoom * factor, { x: event.clientX, y: event.clientY });
  }

  bindTouch() {
    let pinch = null;
    let swipe = null;
    const dist = (a, b) => Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);

    this.pane.addEventListener("touchstart", (event) => {
      if (event.touches.length === 2) {
        const [a, b] = event.touches;
        pinch = {
          d0: dist(a, b) || 1,
          zoom0: this.zoom,
          anchor: { x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 },
          ratio: 1,
        };
        swipe = null;
      } else if (event.touches.length === 1) {
        const touch = event.touches[0];
        swipe = { x: touch.clientX, y: touch.clientY, t: Date.now() };
      }
    }, { passive: true });

    this.pane.addEventListener("touchmove", (event) => {
      if (pinch && event.touches.length === 2) {
        event.preventDefault();
        const [a, b] = event.touches;
        pinch.ratio = dist(a, b) / pinch.d0;
        const zoom = this.clampZoom(pinch.zoom0 * pinch.ratio);
        this.previewZoom(zoom, pinch.anchor);
      }
    }, { passive: false });

    this.pane.addEventListener("touchend", (event) => {
      if (pinch && event.touches.length < 2) {
        const zoom = this.clampZoom(pinch.zoom0 * pinch.ratio);
        const anchor = pinch.anchor;
        pinch = null;
        this.mode = "custom";
        this.zoom = zoom;
        this.render({ anchorKeep: anchor });
        return;
      }
      if (swipe && event.changedTouches.length === 1 && event.touches.length === 0) {
        const touch = event.changedTouches[0];
        const dx = touch.clientX - swipe.x;
        const dy = touch.clientY - swipe.y;
        const fitsWidth = this.pane.scrollWidth <= this.pane.clientWidth + 1;
        if (fitsWidth && Date.now() - swipe.t < 600 && Math.abs(dx) > 60
            && Math.abs(dx) > 2 * Math.abs(dy)) {
          // Swipe left = next page; reversed for right-to-left layouts.
          const rtl = getComputedStyle(this.root).direction === "rtl";
          this.goTo(this.pageNum + ((dx < 0) !== rtl ? 1 : -1));
        }
        swipe = null;
      }
    }, { passive: true });
  }

  // --- navigation & zoom ------------------------------------------------------------------

  goTo(n) {
    const page = this.clampPage(n);
    if (page === this.pageNum && this.page) return;
    this.pageNum = page;
    this.updateNav();
    if (this.pdf) this.showPage(page);
  }

  updateNav() {
    this.pageInput.value = String(this.pageNum);
    this.root.querySelector('[data-action="prev"]').disabled = this.pageNum <= 1;
    this.root.querySelector('[data-action="next"]').disabled = this.pageNum >= this.pageCount;
    for (const thumb of this.thumbs) {
      const current = Number(thumb.dataset.page) === this.pageNum;
      if (current) {
        thumb.setAttribute("aria-current", "page");
        thumb.scrollIntoView({ block: "nearest", inline: "nearest" });
      } else {
        thumb.removeAttribute("aria-current");
      }
    }
    try {
      history.replaceState(null, "", "#page=" + this.pageNum);
    } catch (e) { /* ignore */ }
  }

  clampZoom(z) {
    return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));
  }

  setMode(mode) {
    this.mode = mode;
    if (this.page) this.render({ anchorKeep: null, resetScroll: true });
  }

  setZoom(zoom, anchor) {
    const z = this.clampZoom(zoom);
    if (Math.abs(z - this.zoom) < 1e-4 && this.mode === "custom") return;
    this.mode = "custom";
    this.zoom = z;
    if (this.page) {
      const anchorKeep = anchor || this.paneCenter();
      this.previewZoom(z, anchorKeep);
      this.render({ anchorKeep: null });
    }
  }

  paneCenter() {
    const r = this.pane.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }

  // Resize the page box (stretching the current canvas) and keep the point under
  // `anchor` (client coordinates) in place: instant feedback while the page re-renders.
  previewZoom(zoom, anchor) {
    if (!this.page || !this.cssSize.w) return;
    const base = this.page.getViewport({ scale: CSS_UNITS });
    const w = base.width * zoom;
    const h = base.height * zoom;
    const boxRect = this.box.getBoundingClientRect();
    const rx = (anchor.x - boxRect.left) / boxRect.width;
    const ry = (anchor.y - boxRect.top) / boxRect.height;
    this.setBoxSize(w, h);
    const newBox = this.box.getBoundingClientRect();
    this.pane.scrollLeft += (newBox.left + rx * w) - anchor.x;
    this.pane.scrollTop += (newBox.top + ry * h) - anchor.y;
  }

  setBoxSize(w, h) {
    this.box.style.width = w + "px";
    this.box.style.height = h + "px";
    this.cssSize = { w, h };
  }

  fitZoom(page) {
    const base = page.getViewport({ scale: CSS_UNITS });
    const availW = Math.max(50, this.pane.clientWidth - 2 * PANE_PADDING);
    const availH = Math.max(50, this.pane.clientHeight - 2 * PANE_PADDING);
    const fitW = availW / base.width;
    if (this.mode === "fit-page") return Math.min(fitW, availH / base.height);
    return fitW;
  }

  // --- rendering --------------------------------------------------------------------------

  async showPage(n) {
    const seq = ++this.renderSeq;
    this.setStatus(t("Loading…"));
    let page;
    try {
      page = await this.pdf.getPage(n);
    } catch (err) {
      console.error(err);
      this.setStatus(t("This page could not be displayed."), true);
      return;
    }
    if (seq !== this.renderSeq) return;
    if (this.page && this.page !== page) this.page.cleanup();
    this.page = page;
    await this.render({ resetScroll: true, seq });
  }

  cancelTasks() {
    if (this.renderTask) this.renderTask.cancel();
    if (this.detailTask) this.detailTask.cancel();
    this.renderTask = null;
    this.detailTask = null;
    clearTimeout(this.detailTimer);
  }

  dpr() {
    return Math.min(MAX_DPR, Math.max(1, window.devicePixelRatio || 1));
  }

  async render(opts = {}) {
    const page = this.page;
    if (!page) return;
    const seq = opts.seq || ++this.renderSeq;
    this.cancelTasks();
    if (this.mode !== "custom") this.zoom = this.clampZoom(this.fitZoom(page));
    this.zoomOutput.value = this.percent.format(this.zoom);
    this.zoomOutput.textContent = this.zoomOutput.value;

    const viewport = page.getViewport({ scale: this.zoom * CSS_UNITS });
    const cssW = viewport.width;
    const cssH = viewport.height;
    if (opts.anchorKeep) this.previewZoom(this.zoom, opts.anchorKeep);
    else this.setBoxSize(cssW, cssH);
    if (opts.resetScroll) {
      this.pane.scrollTop = 0;
      this.pane.scrollLeft = 0;
    }

    // Cap the backing store: devicePixelRatio for sharpness, but never more than
    // MAX_CANVAS_PIXELS (then the detail canvas takes over for the visible part).
    const dpr = this.dpr();
    let outputScale = dpr;
    if (cssW * cssH * dpr * dpr > MAX_CANVAS_PIXELS) {
      outputScale = Math.sqrt(MAX_CANVAS_PIXELS / (cssW * cssH));
    }
    const canvas = document.createElement("canvas");
    canvas.className = "page-canvas";
    canvas.width = Math.max(1, Math.floor(cssW * outputScale));
    canvas.height = Math.max(1, Math.floor(cssH * outputScale));
    canvas.setAttribute("aria-hidden", "true");
    const sx = canvas.width / cssW;
    const sy = canvas.height / cssH;
    const task = page.render({
      canvas,
      viewport,
      transform: (sx !== 1 || sy !== 1) ? [sx, 0, 0, sy, 0, 0] : null,
    });
    this.renderTask = task;
    try {
      await task.promise;
    } catch (err) {
      freeCanvas(canvas);
      if (err && err.name === "RenderingCancelledException") return;
      console.error(err);
      if (seq === this.renderSeq) this.setStatus(t("This page could not be displayed."), true);
      return;
    }
    if (seq !== this.renderSeq || this.page !== page) {
      freeCanvas(canvas);
      return;
    }
    this.renderTask = null;
    this.replaceCanvas(canvas);
    this.removeDetail();
    this.capped = outputScale < dpr * 0.98;
    this.setStatus("");
    this.box.setAttribute("aria-label", t("Page %(num)s", { num: this.pageNum }));
    if (this.capped) this.scheduleDetail(0);
  }

  replaceCanvas(canvas) {
    const old = this.canvas;
    this.box.insertBefore(canvas, this.box.firstChild);
    if (old) {
      old.remove();
      freeCanvas(old);
    }
    this.canvas = canvas;
  }

  removeDetail() {
    if (this.detail) {
      this.detail.remove();
      freeCanvas(this.detail);
      this.detail = null;
    }
  }

  scheduleDetail(delay = 150) {
    if (!this.capped || !this.page) return;
    clearTimeout(this.detailTimer);
    this.detailTimer = setTimeout(() => this.renderDetail(), delay);
  }

  // Render the visible part of the page (plus a margin) at full resolution.
  async renderDetail() {
    const page = this.page;
    if (!page || !this.capped || this.renderTask) return;
    if (this.detailTask) this.detailTask.cancel();
    const { w: cssW, h: cssH } = this.cssSize;
    const paneRect = this.pane.getBoundingClientRect();
    const boxRect = this.box.getBoundingClientRect();
    const marginX = paneRect.width * 0.25;
    const marginY = paneRect.height * 0.25;
    const x0 = Math.max(0, Math.floor(paneRect.left - boxRect.left - marginX));
    const y0 = Math.max(0, Math.floor(paneRect.top - boxRect.top - marginY));
    const x1 = Math.min(cssW, Math.ceil(paneRect.right - boxRect.left + marginX));
    const y1 = Math.min(cssH, Math.ceil(paneRect.bottom - boxRect.top + marginY));
    const w = x1 - x0;
    const h = y1 - y0;
    if (w <= 0 || h <= 0) return;
    let ds = this.dpr();
    if (w * h * ds * ds > MAX_CANVAS_PIXELS) ds = Math.sqrt(MAX_CANVAS_PIXELS / (w * h));

    const viewport = page.getViewport({
      scale: this.zoom * CSS_UNITS * ds,
      offsetX: -x0 * ds,
      offsetY: -y0 * ds,
    });
    const canvas = document.createElement("canvas");
    canvas.className = "detail-canvas";
    canvas.width = Math.max(1, Math.floor(w * ds));
    canvas.height = Math.max(1, Math.floor(h * ds));
    canvas.setAttribute("aria-hidden", "true");
    const seq = this.renderSeq;
    const task = page.render({ canvas, viewport });
    this.detailTask = task;
    try {
      await task.promise;
    } catch (err) {
      freeCanvas(canvas);
      if (!(err && err.name === "RenderingCancelledException")) console.error(err);
      return;
    }
    if (this.detailTask === task) this.detailTask = null;
    if (seq !== this.renderSeq || this.page !== page) {
      freeCanvas(canvas);
      return;
    }
    canvas.style.left = x0 + "px";
    canvas.style.top = y0 + "px";
    canvas.style.width = w + "px";
    canvas.style.height = h + "px";
    this.removeDetail();
    this.box.appendChild(canvas);
    this.detail = canvas;
  }
}

function freeCanvas(canvas) {
  // Release the backing store right away (browsers can be slow to GC large canvases).
  canvas.width = 0;
  canvas.height = 0;
}

const root = document.getElementById("preview");
if (root) new Viewer(root).start();
