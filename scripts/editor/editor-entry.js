// Robe Ward – Markdown editor bundle entry (Milkdown core, CommonMark + GFM).
//
// Built by scripts/build_editor.py into robeward/static/vendor/editor.min.js. It exposes
// `window.RWEditor.create(options)`, which robeward/static/js/editor.js (the Alpine component)
// uses. Nothing here touches the network: images are never loaded (they are shown as a text
// placeholder), there are no fonts, icons or remote styles.

import {
  Editor,
  defaultValueCtx,
  editorViewCtx,
  editorViewOptionsCtx,
  remarkStringifyOptionsCtx,
  rootCtx,
  serializerCtx,
} from "@milkdown/kit/core";
import { clipboard } from "@milkdown/kit/plugin/clipboard";
import { history } from "@milkdown/kit/plugin/history";
import {
  blockquoteSchema,
  bulletListSchema,
  codeBlockSchema,
  commonmark,
  createCodeBlockCommand,
  emphasisSchema,
  headingSchema,
  inlineCodeSchema,
  hrSchema,
  linkSchema,
  listItemSchema,
  orderedListSchema,
  paragraphSchema,
  remarkPreserveEmptyLinePlugin,
  strongSchema,
  toggleEmphasisCommand,
  toggleInlineCodeCommand,
  toggleStrongCommand,
  wrapInBlockquoteCommand,
  wrapInBulletListCommand,
  wrapInHeadingCommand,
  wrapInOrderedListCommand,
} from "@milkdown/kit/preset/commonmark";
import { gfm, strikethroughSchema, toggleStrikethroughCommand } from "@milkdown/kit/preset/gfm";
import { lift, setBlockType } from "@milkdown/kit/prose/commands";
import { Fragment } from "@milkdown/kit/prose/model";
import { liftListItem } from "@milkdown/kit/prose/schema-list";
import { AllSelection, Plugin, Selection, TextSelection } from "@milkdown/kit/prose/state";
import { $prose, callCommand, replaceAll } from "@milkdown/kit/utils";

const HEADING_LEVEL = 3;

// The empty-line placeholder of the commonmark preset serialises empty paragraphs as `<br />`,
// which our server-side renderer (raw HTML disabled) would show literally. Leave it out.
const preset = commonmark.filter((plugin) => !remarkPreserveEmptyLinePlugin.includes(plugin));

function markActive(state, type) {
  const { from, $from, to, empty } = state.selection;
  if (empty) return Boolean(type.isInSet(state.storedMarks || $from.marks()));
  return state.doc.rangeHasMark(from, to, type);
}

// Innermost ancestor of the selection start with the given node type: {node, pos, depth}.
function ancestor(state, type) {
  const { $from } = state.selection;
  for (let depth = $from.depth; depth > 0; depth--) {
    const node = $from.node(depth);
    if (node.type === type) return { node, pos: $from.before(depth), depth };
  }
  return null;
}

// Innermost list (bullet or ordered) around the selection.
function innermostList(state, types) {
  const { $from } = state.selection;
  for (let depth = $from.depth; depth > 0; depth--) {
    const node = $from.node(depth);
    if (node.type === types.bullet || node.type === types.ordered) {
      return { node, pos: $from.before(depth), depth };
    }
  }
  return null;
}

// Extent of a mark around position `pos` within its parent text block.
function markRange(state, pos, type) {
  const $pos = state.doc.resolve(pos);
  const parent = $pos.parent;
  const start = $pos.start();
  let index = $pos.index();
  let child = parent.maybeChild(index);
  if (!child || !type.isInSet(child.marks)) {
    index -= 1;
    child = parent.maybeChild(index);
    if (!child || !type.isInSet(child.marks)) return null;
  }
  let from = start;
  for (let i = 0; i < index; i++) from += parent.child(i).nodeSize;
  let to = from + child.nodeSize;
  let i = index;
  while (i > 0 && type.isInSet(parent.child(i - 1).marks)) {
    i -= 1;
    from -= parent.child(i).nodeSize;
  }
  i = index;
  while (i < parent.childCount - 1 && type.isInSet(parent.child(i + 1).marks)) {
    i += 1;
    to += parent.child(i).nodeSize;
  }
  return { from, to };
}

function create(options) {
  const { root, markdown = "", onChange = () => {}, onState = () => {}, askLink } = options;
  let editor = null;
  let silent = false;
  let destroyed = false;

  // Shows images as a text placeholder (never loads them) and keeps the toolbar in sync.
  const viewPlugin = $prose(
    () =>
      new Plugin({
        props: {
          nodeViews: {
            image(node) {
              const dom = document.createElement("span");
              dom.className = "editor-image";
              dom.textContent = "[obrázek" + (node.attrs.alt ? ": " + node.attrs.alt : "") + "]";
              dom.title = node.attrs.src || "";
              return { dom };
            },
          },
          handleDOMEvents: {
            // Clicking the checkbox area of a task-list item toggles it.
            mousedown(view, event) {
              const li = event.target.closest && event.target.closest('li[data-item-type="task"]');
              if (!li || !view.dom.contains(li)) return false;
              const rect = li.getBoundingClientRect();
              const padding = parseFloat(getComputedStyle(li).paddingLeft) || 0;
              if (event.clientX > rect.left + padding) return false;
              const $pos = view.state.doc.resolve(view.posAtDOM(li, 0));
              for (let depth = $pos.depth; depth > 0; depth--) {
                const node = $pos.node(depth);
                if (node.attrs.checked != null) {
                  const tr = view.state.tr.setNodeMarkup($pos.before(depth), undefined, {
                    ...node.attrs,
                    checked: !node.attrs.checked,
                  });
                  view.dispatch(tr);
                  event.preventDefault();
                  return true;
                }
              }
              return false;
            },
          },
        },
        view: () => ({
          update(view, prevState) {
            if (destroyed) return;
            if (!silent && !view.state.doc.eq(prevState.doc)) onChange();
            onState();
          },
        }),
      }),
  );

  const ready = Editor.make()
    .config((ctx) => {
      ctx.set(rootCtx, root);
      ctx.set(defaultValueCtx, markdown);
      ctx.update(editorViewOptionsCtx, (prev) => ({
        ...prev,
        attributes: { class: "editor-surface markdown", spellcheck: "true" },
      }));
      ctx.update(remarkStringifyOptionsCtx, (prev) => ({
        ...prev,
        bullet: "-",
        emphasis: "_",
        strong: "*",
        rule: "-",
        fences: true,
        listItemIndent: "one",
      }));
    })
    .use(preset)
    .use(gfm)
    .use(history)
    .use(clipboard)
    .use(viewPlugin)
    .create()
    .then((instance) => {
      editor = instance;
      if (destroyed) instance.destroy();
      return instance;
    });

  function withCtx(fn) {
    if (!editor || destroyed) return undefined;
    return editor.action(fn);
  }

  function types(ctx) {
    return {
      strong: strongSchema.type(ctx),
      emphasis: emphasisSchema.type(ctx),
      strike: strikethroughSchema.type(ctx),
      code: inlineCodeSchema.type(ctx),
      link: linkSchema.type(ctx),
      heading: headingSchema.type(ctx),
      paragraph: paragraphSchema.type(ctx),
      quote: blockquoteSchema.type(ctx),
      codeBlock: codeBlockSchema.type(ctx),
      bullet: bulletListSchema.type(ctx),
      ordered: orderedListSchema.type(ctx),
      item: listItemSchema.type(ctx),
      hr: hrSchema.type(ctx),
    };
  }

  function activeIn(ctx) {
    const state = ctx.get(editorViewCtx).state;
    const t = types(ctx);
    const list = innermostList(state, t);
    const item = ancestor(state, t.item);
    const task = Boolean(item && item.node.attrs.checked != null);
    return {
      bold: markActive(state, t.strong),
      italic: markActive(state, t.emphasis),
      strike: markActive(state, t.strike),
      code: markActive(state, t.code),
      link: markActive(state, t.link),
      heading: Boolean(ancestor(state, t.heading)),
      bullet: Boolean(list && list.node.type === t.bullet) && !task,
      ordered: Boolean(list && list.node.type === t.ordered) && !task,
      task,
      quote: Boolean(ancestor(state, t.quote)),
      codeBlock: Boolean(ancestor(state, t.codeBlock)),
    };
  }

  // Turns the innermost list around the selection into a bullet, ordered or task list
  // (`checked` null for a plain list, false for a task list).
  function retypeList(view, t, list, listType, checked) {
    const target = listType === "ordered" ? t.ordered : t.bullet;
    const tr = view.state.tr.setNodeMarkup(list.pos, target, list.node.attrs);
    list.node.forEach((child, offset) => {
      if (child.type === t.item) {
        tr.setNodeMarkup(list.pos + 1 + offset, undefined, { ...child.attrs, listType, checked });
      }
    });
    view.dispatch(tr);
  }

  // Bullet/numbered list button: wrap, lift out of the same kind of list, or switch kinds.
  function toggleList(ctx, view, t, listType) {
    const active = activeIn(ctx);
    const list = innermostList(view.state, t);
    const wantOrdered = listType === "ordered";
    if (list && !active.task && (list.node.type === t.ordered) === wantOrdered) {
      liftListItem(t.item)(view.state, view.dispatch);
    } else if (list) {
      retypeList(view, t, list, listType, null);
    } else {
      callCommand((wantOrdered ? wrapInOrderedListCommand : wrapInBulletListCommand).key)(ctx);
    }
  }

  // Task list button: makes the whole list a task list, or a plain bullet list again.
  function toggleTask(ctx, view, t) {
    const active = activeIn(ctx);
    if (!innermostList(view.state, t)) callCommand(wrapInBulletListCommand.key)(ctx);
    const list = innermostList(view.state, t);
    if (list) retypeList(view, t, list, "bullet", active.task ? null : false);
  }

  // Inserts a horizontal rule after the current top-level block, then an empty paragraph to
  // continue typing in. (Milkdown's insertHrCommand misplaces the cursor at a paragraph end.)
  function insertRule(view, t) {
    const { state } = view;
    const { $to } = state.selection;
    const pos = $to.depth > 0 ? $to.after(1) : state.doc.content.size;
    const tr = state.tr.insert(pos, [t.hr.create(), t.paragraph.create()]);
    tr.setSelection(TextSelection.create(tr.doc, pos + 2)).scrollIntoView();
    view.dispatch(tr);
  }

  function toggleLink(view, t) {
    const state = view.state;
    const { from, to, empty } = state.selection;
    if (markActive(state, t.link)) {
      const range = empty ? markRange(state, from, t.link) : { from, to };
      if (range) view.dispatch(state.tr.removeMark(range.from, range.to, t.link));
      return;
    }
    const href = (askLink ? askLink() : window.prompt("Adresa odkazu:", "https://")) || "";
    const url = href.trim();
    if (!url || url === "https://") return;
    const mark = t.link.create({ href: url });
    if (empty) {
      view.dispatch(state.tr.insert(from, state.schema.text(url, [mark])));
    } else {
      view.dispatch(state.tr.addMark(from, to, mark));
    }
  }

  function run(name) {
    return withCtx((ctx) => {
      const view = ctx.get(editorViewCtx);
      const t = types(ctx);
      // Ctrl+A selects the document node itself; block commands need a text range.
      if (view.state.selection instanceof AllSelection) {
        const { doc } = view.state;
        const sel = TextSelection.between(Selection.atStart(doc).$from, Selection.atEnd(doc).$to);
        view.dispatch(view.state.tr.setSelection(sel));
      }
      const active = activeIn(ctx);
      switch (name) {
        case "bold":
          callCommand(toggleStrongCommand.key)(ctx);
          break;
        case "italic":
          callCommand(toggleEmphasisCommand.key)(ctx);
          break;
        case "strike":
          callCommand(toggleStrikethroughCommand.key)(ctx);
          break;
        case "code":
          callCommand(toggleInlineCodeCommand.key)(ctx);
          break;
        case "heading":
          if (active.heading) setBlockType(t.paragraph)(view.state, view.dispatch);
          else callCommand(wrapInHeadingCommand.key, HEADING_LEVEL)(ctx);
          break;
        case "bullet":
          toggleList(ctx, view, t, "bullet");
          break;
        case "ordered":
          toggleList(ctx, view, t, "ordered");
          break;
        case "task":
          toggleTask(ctx, view, t);
          break;
        case "quote":
          if (active.quote) lift(view.state, view.dispatch);
          else callCommand(wrapInBlockquoteCommand.key)(ctx);
          break;
        case "codeBlock":
          if (active.codeBlock) setBlockType(t.paragraph)(view.state, view.dispatch);
          else callCommand(createCodeBlockCommand.key)(ctx);
          break;
        case "hr":
          insertRule(view, t);
          break;
        case "link":
          toggleLink(view, t);
          break;
        default:
          return false;
      }
      view.focus();
      return true;
    });
  }

  // Empty top-level paragraphs (blank lines typed with Enter) would serialise to runs of blank
  // lines that Markdown collapses anyway; leave them out.
  function serialize(ctx) {
    const { doc } = ctx.get(editorViewCtx).state;
    const paragraph = paragraphSchema.type(ctx);
    const blocks = [];
    doc.forEach((node) => {
      if (node.type !== paragraph || node.content.size > 0) blocks.push(node);
    });
    return ctx.get(serializerCtx)(doc.copy(Fragment.fromArray(blocks)));
  }

  function getMarkdown() {
    const md = withCtx(serialize);
    return md === undefined ? undefined : md.replace(/\n+$/, "");
  }

  // Replaces the content (and the undo history). False if the editor is not ready yet.
  function setMarkdown(md) {
    if (!editor || destroyed) return false;
    silent = true;
    try {
      editor.action(replaceAll(md || "", true));
    } finally {
      silent = false;
    }
    return true;
  }

  return {
    ready,
    run,
    getMarkdown,
    setMarkdown,
    active: () => withCtx(activeIn) || {},
    focus: () => withCtx((ctx) => ctx.get(editorViewCtx).focus()),
    destroy() {
      if (destroyed) return;
      destroyed = true;
      if (editor) editor.destroy();
    },
  };
}

window.RWEditor = { create };
