"""Import helpers shared by Add, bulk import and the CLI.

- ``suggest_kind``: the suggested file kind from the filename and type (SPEC §6.4.1);
- ``suggest_cover``: the file to generate the cover from (SPEC §6.4.2);
- ``group_files`` and ``propose``: the bulk-import tree, guessed modes and rows (SPEC §6.5).
"""

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any

from robeward import archives, czech, filetypes, pdf
from robeward.filetypes import FileType

#: Instructions keywords (§6.4.1), compared case- and diacritic-insensitively.
INSTRUCTIONS_KEYWORDS = frozenset(
    czech.fold(word)
    for word in ("návod", "instrukce", "postup", "instructions", "instruction", "manual",
                 "tutorial", "guide", "anleitung")
)
_WORD_SEPARATORS = re.compile(r"[\s_\-.]+")


def filename_words(name: str) -> list[str]:
    """Folded words of a filename, split on whitespace, ``_``, ``-`` and ``.``."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    return [w for w in _WORD_SEPARATORS.split(czech.fold(base)) if w]


def has_instructions_keyword(name: str) -> bool:
    return any(word in INSTRUCTIONS_KEYWORDS for word in filename_words(name))


def suggest_kind(
    original_name: str,
    type: str | None,
    page_width_mm: float | None = None,
    page_height_mm: float | None = None,
) -> str:
    """Suggest ``instructions``, ``pattern`` or ``other`` for a file (§6.4.1; never ``cover``).

    1. an instructions keyword in the filename → ``instructions``;
    2. image or text → ``other``;
    3. PDF larger than A3 → ``pattern``; 4. any other PDF → ``pattern``.
    """
    if has_instructions_keyword(original_name):
        return "instructions"
    if type != filetypes.FileType.PDF:
        return "other"
    if (page_width_mm is not None and page_height_mm is not None
            and pdf.is_larger_than_a3(page_width_mm, page_height_mm)):
        return "pattern"  # rule 3: large-format PDFs are pattern sheets
    return "pattern"


def _field(item: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        if isinstance(item, dict):
            if name in item:
                return item[name]
        elif hasattr(item, name):
            return getattr(item, name)
    return None


def _default_name(item: Any) -> str:
    return _field(item, ("name", "original_name", "original_filename")) or ""


def _default_type(item: Any) -> str | None:
    return _field(item, ("type",))


def _default_kind(item: Any) -> str | None:
    return _field(item, ("kind", "suggested_kind"))


def suggest_cover[T](
    files: Iterable[T],
    *,
    name_of: Callable[[T], str] = _default_name,
    type_of: Callable[[T], str | None] = _default_type,
    kind_of: Callable[[T], str | None] = _default_kind,
) -> T | None:
    """Pick the file to generate the cover from (§6.4.2), or ``None`` for no cover.

    The first image; else the first ``instructions`` PDF or image; else the first ``pattern``
    PDF. "First" is by name in Czech alphabetical order. Items may be ``StagedFile`` objects or
    dicts; by default the name is read from ``name``/``original_name``/``original_filename``, the
    type from ``type`` and the kind from ``kind``/``suggested_kind`` (override with ``name_of``,
    ``type_of`` and ``kind_of``).
    """
    ordered = sorted(files, key=lambda f: czech.sort_key(name_of(f)))
    rules: tuple[Callable[[T], bool], ...] = (
        lambda f: filetypes.is_image(type_of(f)),
        lambda f: kind_of(f) == "instructions" and type_of(f) in filetypes.COVER_SOURCE_TYPES,
        lambda f: kind_of(f) == "pattern" and filetypes.is_pdf(type_of(f)),
    )
    for rule in rules:
        for item in ordered:
            if rule(item):
                return item
    return None


# --- bulk import: the tree (§6.5) ---------------------------------------------------------------
#
# The picked files form a tree. Its top level (path "") holds the roots — picked or dropped
# folders, and folders given to the CLI — plus individually picked files. Archives are folders
# (kind "archive"); their path keeps the archive's filename (``Named/Ella.zip``) and their
# contents live below it (``Named/Ella.zip/A0/strih.pdf``), so an archive never collides with a
# folder and the CLI can name it as ``--split Střihy.zip``. Until an archive is uploaded and
# unpacked its node is *pending*: one placeholder file, no mode.
#
# Rows are derived from the tree, the node modes and the edits (``ImportState``), never stored.

SINGLE = "single"
SPLIT = "split"
MODES = (SINGLE, SPLIT)
TAG_KINDS = ("garment_type", "audience", "fabric", "general")

#: Row statuses.
PENDING = "pending"  # some ticked file (or the cover source) isn't uploaded yet
READY = "ready"  # can be committed
EXCLUDED = "excluded"  # excluded by the user, or no file is ticked
DONE = "done"  # already imported (an import marker exists)

SKIP_HIDDEN = archives.SKIP_HIDDEN
SKIP_UNSUPPORTED = "nepodporovaný typ souboru"
SKIP_UNSAFE = archives.SKIP_UNSAFE

_TYPE_BY_EXTENSION = {
    ".pdf": FileType.PDF,
    ".jpg": FileType.JPEG,
    ".jpeg": FileType.JPEG,
    ".png": FileType.PNG,
    ".webp": FileType.WEBP,
    ".txt": FileType.TXT,
    ".md": FileType.MD,
    ".markdown": FileType.MD,
}
_ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tbz", ".tar.xz",
                     ".txz")


def split_path(path: str) -> list[str] | None:
    """Components of a picked path (NFC, ``/`` or ``\\``); ``None`` if it tries to go up."""
    return archives.path_components(unicodedata.normalize("NFC", path or ""))


def is_archive_name(name: str) -> bool:
    lower = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return any(lower.endswith(s) and len(lower) > len(s) for s in _ARCHIVE_SUFFIXES)


def type_from_name(name: str) -> FileType | None:
    """The type a file probably has, judged by its extension (uploads sniff the content).

    ``None`` means the file isn't supported and isn't uploaded at all.
    """
    if is_archive_name(name):
        return FileType.ZIP if name.lower().endswith(".zip") else FileType.TAR
    return _TYPE_BY_EXTENSION.get(PurePosixPath(name.lower()).suffix)


def file_stem(name: str) -> str:
    """Row name for a single file: the filename without its extension."""
    if is_archive_name(name):
        return archives.archive_stem(name)
    return PurePosixPath(name).stem or name


def within(path: str, node_path: str) -> bool:
    """True if ``path`` is ``node_path`` or lies below it (everything lies below the top)."""
    return node_path == "" or path == node_path or path.startswith(node_path + "/")


@dataclass
class ImportFile:
    """A supported file in the import tree."""

    path: str  # path in the tree, e.g. "Střihy/Named/Ella.zip/A0/strih.pdf"
    source: str  # the picked file it comes from (the archive, for archive contents)
    name: str  # filename shown to the user
    type: str | None = None  # sniffed type once uploaded, before that guessed by extension
    size_bytes: int | None = None
    staged_id: str | None = None
    suggested_kind: str = "other"
    page_count: int | None = None
    paper_size: str | None = None
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None  # the upload was rejected (Czech reason); permanent
    imported_pattern: int | None = None  # already saved into this pattern (import marker)
    placeholder: bool = False  # an archive that isn't uploaded and unpacked yet

    @property
    def uploaded(self) -> bool:
        return self.staged_id is not None

    @property
    def can_be_cover(self) -> bool:
        return (not self.error and not self.placeholder
                and self.type in filetypes.COVER_SOURCE_TYPES)

    @property
    def accepted_kinds(self) -> list[str]:
        kinds = [k for k in filetypes.FILE_KINDS if filetypes.accepted_for_kind(k, self.type)]
        return kinds or list(filetypes.FILE_KINDS)  # unknown yet, or an archive


@dataclass
class Node:
    """A folder of the import tree: the top, a root (picked folder), a folder or an archive."""

    path: str
    name: str
    kind: str  # "top", "root", "folder" or "archive"
    depth: int  # roots and top-level archives are 0, the top is -1
    folders: dict[str, Node] = field(default_factory=dict)  # by path component
    files: list[ImportFile] = field(default_factory=list)  # files directly inside
    placeholder: ImportFile | None = None  # set while an archive is pending

    @property
    def pending(self) -> bool:
        return self.placeholder is not None

    def child_nodes(self) -> list[Node]:
        return sorted(self.folders.values(), key=lambda n: czech.sort_key(n.name))

    def sorted_files(self) -> list[ImportFile]:
        return sorted(self.files, key=lambda f: czech.sort_key(f.name))

    def all_files(self) -> list[ImportFile]:
        """Every file below the node, at any depth (a pending archive as its placeholder)."""
        if self.placeholder is not None:
            return [self.placeholder]
        found = list(self.sorted_files())
        for child in self.child_nodes():
            found.extend(child.all_files())
        return found


@dataclass
class Tree:
    top: Node
    nodes: dict[str, Node]  # every node by path; the top is ""
    skipped: list[dict[str, str]] = field(default_factory=list)  # {"path", "reason"}
    upload: list[str] = field(default_factory=list)  # picked files still to upload


def _get(item: Any, name: str, default: Any = None) -> Any:
    if item is None:
        return default
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _is_unpacked(staged: list[Any]) -> bool:
    """An upload's files came out of an archive (ids ``<upload>.<n>``)."""
    return len(staged) > 1 or any("." in str(_get(f, "id", "")) for f in staged)


def _child(tree: Tree, parent: Node, component: str, kind: str, name: str) -> Node:
    node = parent.folders.get(component)
    if node is None:
        path = f"{parent.path}/{component}" if parent.path else component
        node = Node(path, name, kind, parent.depth + 1)
        parent.folders[component] = node
        tree.nodes[path] = node
    return node


def _folder(tree: Tree, parts: list[str]) -> Node:
    node = tree.top
    for component in parts:
        node = _child(tree, node, component, "root" if node is tree.top else "folder", component)
    return node


def _import_file(path: str, source: str, name: str, size: int | None, staged: Any,
                 error: str | None) -> ImportFile:
    if staged is None:
        file_type = type_from_name(name)
        return ImportFile(path, source, name, file_type and str(file_type), size,
                          suggested_kind=suggest_kind(name, file_type), error=error)
    file_type = _get(staged, "type")
    file_type = str(file_type) if file_type is not None else None
    return ImportFile(
        path, source, name, file_type,
        size_bytes=_get(staged, "size_bytes", size),
        staged_id=str(_get(staged, "id")),
        suggested_kind=_get(staged, "suggested_kind") or suggest_kind(name, file_type),
        page_count=_get(staged, "page_count"),
        paper_size=_get(staged, "paper_size"),
        duplicates=list(_get(staged, "duplicates") or []),
        imported_pattern=_get(staged, "imported_pattern"),
    )


def _strip(rel_path: str, count: int) -> list[str]:
    parts = split_path(rel_path) or []
    return parts[count:]


def group_files(sources: Iterable[Mapping[str, Any]]) -> Tree:
    """Build the import tree from the picked files (SPEC §6.5).

    Each source is ``{"path": "Střihy/Ella/návod.pdf", "size": 123, "upload": None | upload}``:
    the path as picked (a picked folder's name first; individually picked files have no
    folder), the size in bytes if known, and the upload result once uploaded (an
    ``UploadResult`` or its dict: ``files`` — ``StagedFile`` objects or dicts, optionally with
    ``imported_pattern`` —, ``skipped`` and ``error``). Hidden, system and unsupported files are
    skipped and listed in ``tree.skipped``; files still to upload are listed in ``tree.upload``.
    """
    top = Node("", "", "top", -1)
    tree = Tree(top, {"": top})
    picked: dict[str, tuple[list[str], Mapping[str, Any]]] = {}
    for source in sources:
        raw = str(source.get("path") or "")
        parts = split_path(raw)
        if not parts:
            tree.skipped.append({"path": raw, "reason": SKIP_UNSAFE})
            continue
        picked["/".join(parts)] = (parts, source)

    for path, (parts, source) in picked.items():
        if any(filetypes.is_hidden_name(p) for p in parts):
            tree.skipped.append({"path": path, "reason": SKIP_HIDDEN})
            continue
        upload = source.get("upload")
        error = _get(upload, "error")
        staged = [] if error else list(_get(upload, "files") or [])
        name = parts[-1]
        is_archive = _is_unpacked(staged) or (not staged and not error and is_archive_name(name))
        if not is_archive and not staged and type_from_name(name) is None:
            tree.skipped.append({"path": path, "reason": SKIP_UNSUPPORTED})
            continue
        parent = _folder(tree, parts[:-1])
        size = source.get("size")
        if not is_archive:
            parent.files.append(_import_file(path, path, name, size,
                                             staged[0] if staged else None, error))
            if upload is None:
                tree.upload.append(path)
            continue
        node = _child(tree, parent, name, "archive", archives.archive_stem(name))
        if upload is None:
            file_type = type_from_name(name)
            node.placeholder = ImportFile(path, path, name, file_type and str(file_type), size,
                                          placeholder=True)
            tree.upload.append(path)
            continue
        # Staging names an archive's contents "<folders>/<archive stem>/<path inside>".
        for item in staged:
            rel = _strip(str(_get(item, "rel_path") or ""), len(parts))
            if not rel:
                rel = [str(_get(item, "original_name") or "soubor")]
            folder = node
            for component in rel[:-1]:
                folder = _child(tree, folder, component, "folder", component)
            file_path = f"{folder.path}/{rel[-1]}"
            file_name = str(_get(item, "original_name") or rel[-1])
            folder.files.append(_import_file(file_path, path, file_name, None, item, None))
        for skipped in _get(upload, "skipped") or []:
            rel = _strip(str(_get(skipped, "name") or ""), len(parts))
            tree.skipped.append({"path": "/".join([path, *rel]),
                                 "reason": str(_get(skipped, "reason") or "")})
    _prune(tree, top)
    return tree


def _prune(tree: Tree, node: Node) -> bool:
    """Drop folders without any supported file; returns whether ``node`` has content."""
    for component, child in list(node.folders.items()):
        if not _prune(tree, child):
            del node.folders[component]
            del tree.nodes[child.path]
    return bool(node.files or node.folders or node.pending)


def guess_mode(node: Node) -> str:
    """The guessed mode of a node (SPEC §6.5).

    1. While the node holds only a single folder (and no supported files), look at that folder.
    2. If what's left holds two or more folders and no supported files of its own: split.
    3. Otherwise: one pattern.
    """
    while len(node.folders) == 1 and not node.files and not node.pending:
        node = next(iter(node.folders.values()))
    return SPLIT if len(node.folders) >= 2 and not node.files else SINGLE


def node_mode(node: Node, modes: Mapping[str, str]) -> str:
    """The mode in effect: the user's choice, else split for the top and roots, else guessed."""
    if node.kind == "top":
        return SPLIT
    if node.pending:
        return SINGLE
    chosen = modes.get(node.path)
    if chosen in MODES:
        return chosen
    return SPLIT if node.kind == "root" else guess_mode(node)


# --- bulk import: state, overlay and rows -----------------------------------------------------


def _str_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v) for v in value if isinstance(v, (str, int)) and str(v).strip()]


def clean_tag_names(values: Iterable[str]) -> list[str]:
    """Whitespace-normalised, non-empty names, without case/diacritic duplicates."""
    names, seen = [], set()
    for value in values:
        name = " ".join(str(value).split())
        key = czech.fold(name)
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    return names


@dataclass
class ImportState:
    """What the user changed on top of the tree (SPEC §6.5); JSON-friendly.

    - ``modes``: node path → ``single``/``split``;
    - ``files``: per file path ``{"kind": ..., "import": bool}``;
    - ``rows``: per row key (node or file path) ``{"name": ..., "tags": {kind: {"add": [...],
      "remove": [...]}}, "cover": file path or "" (no cover), "excluded": bool}``;
    - ``merges``: ``[{"into": row key, "rows": [row keys]}]`` and ``split_out``: file paths
      that form a row of their own — the overlay that doesn't fit the tree;
    - ``defaults``: tag names per kind added to every row;
    - ``allow_duplicates``: duplicate files start ticked (CLI ``--allow-duplicates``).
    """

    modes: dict[str, str] = field(default_factory=dict)
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    merges: list[dict[str, Any]] = field(default_factory=list)
    split_out: list[str] = field(default_factory=list)
    defaults: dict[str, list[str]] = field(default_factory=dict)
    allow_duplicates: bool = False

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> ImportState:
        """Parse untrusted JSON, dropping anything malformed."""
        data = data if isinstance(data, Mapping) else {}

        def mapping(value: Any) -> dict[str, Any]:
            return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}

        modes = {k: v for k, v in mapping(data.get("modes")).items() if v in MODES}
        files = {}
        for path, edit in mapping(data.get("files")).items():
            if isinstance(edit, Mapping):
                clean: dict[str, Any] = {}
                if isinstance(edit.get("kind"), str):
                    clean["kind"] = edit["kind"]
                if isinstance(edit.get("import"), bool):
                    clean["import"] = edit["import"]
                files[path] = clean
        rows = {}
        for key, edit in mapping(data.get("rows")).items():
            if not isinstance(edit, Mapping):
                continue
            clean = {}
            if isinstance(edit.get("name"), str):
                clean["name"] = edit["name"]
            if isinstance(edit.get("cover"), str):
                clean["cover"] = edit["cover"]
            if isinstance(edit.get("excluded"), bool):
                clean["excluded"] = edit["excluded"]
            tags = {}
            for kind, change in mapping(edit.get("tags")).items():
                if kind in TAG_KINDS and isinstance(change, Mapping):
                    tags[kind] = {"add": _str_list(change.get("add")),
                                  "remove": _str_list(change.get("remove"))}
            if tags:
                clean["tags"] = tags
            rows[key] = clean
        merges = []
        for merge in data.get("merges") or []:
            if isinstance(merge, Mapping) and isinstance(merge.get("into"), str):
                merges.append({"into": merge["into"], "rows": _str_list(merge.get("rows"))})
        defaults = {kind: clean_tag_names(_str_list(names))
                    for kind, names in mapping(data.get("defaults")).items() if kind in TAG_KINDS}
        split_out = list(dict.fromkeys(_str_list(data.get("split_out"))))
        return cls(modes, files, rows, merges, split_out, defaults,
                   data.get("allow_duplicates") is True)

    def to_json(self) -> dict[str, Any]:
        return {"modes": self.modes, "files": self.files, "rows": self.rows,
                "merges": self.merges, "split_out": self.split_out, "defaults": self.defaults,
                "allow_duplicates": self.allow_duplicates}

    def overlays_within(self, node_path: str) -> int:
        """Number of manual merges and split-outs inside a node's subtree."""
        merges = sum(1 for m in self.merges
                     if any(within(k, node_path) for k in [m["into"], *m["rows"]]))
        return merges + sum(1 for p in self.split_out if within(p, node_path))


def clear_overlay(state: ImportState, node_path: str) -> tuple[ImportState, int]:
    """Drop the merges and split-outs inside a node's subtree (its switch changed).

    Returns the new state and how many were dropped.
    """
    merges = [m for m in state.merges
              if not any(within(k, node_path) for k in [m["into"], *m["rows"]])]
    split_out = [p for p in state.split_out if not within(p, node_path)]
    removed = len(state.merges) - len(merges) + len(state.split_out) - len(split_out)
    return replace(state, merges=merges, split_out=split_out), removed


def switch_mode(tree: Tree, state: ImportState, node_path: str,
                mode: str | None = None) -> tuple[ImportState, int]:
    """Set a node's mode (default: flip it) and clear the overlay in its subtree.

    Returns the new state and the number of merges and split-outs dropped.
    """
    node = tree.nodes.get(node_path)
    if node is None or node.kind == "top" or node.pending:
        return state, 0
    if mode not in MODES:
        mode = SINGLE if node_mode(node, state.modes) == SPLIT else SPLIT
    state, removed = clear_overlay(state, node_path)
    return replace(state, modes={**state.modes, node_path: mode}), removed


def effective_tags(defaults: Mapping[str, list[str]],
                   edit: Mapping[str, Mapping[str, list[str]]] | None) -> dict[str, list[str]]:
    """Tags of a row per kind: the defaults plus the row's additions minus its removals."""
    result = {}
    for kind in TAG_KINDS:
        change = (edit or {}).get(kind) or {}
        removed = {czech.fold(t) for t in change.get("remove", [])}
        names = clean_tag_names([*defaults.get(kind, []), *change.get("add", [])])
        result[kind] = [n for n in names if czech.fold(n) not in removed]
    return result


@dataclass
class RowFile:
    """A file in a row with the user's choices applied."""

    file: ImportFile
    kind: str
    included: bool  # the import checkbox
    is_cover: bool = False

    def as_dict(self, row_node: str) -> dict[str, Any]:
        f = self.file
        rel = f.path[len(row_node) + 1:] if row_node and f.path.startswith(row_node + "/") \
            else f.name
        return {
            "path": f.path,
            "rel": rel,
            "name": f.name,
            "source": f.source,
            "type": f.type,
            "type_label": filetypes.TYPE_LABELS.get(f.type, "") if f.type else "",
            "size_bytes": f.size_bytes,
            "staged_id": f.staged_id,
            "uploaded": f.uploaded,
            "placeholder": f.placeholder,
            "kind": self.kind,
            "kind_default": f.suggested_kind,
            "accepted_kinds": f.accepted_kinds,
            "import": self.included,
            "duplicates": f.duplicates,
            "duplicate": bool(f.duplicates),
            "error": f.error,
            "page_count": f.page_count,
            "paper_size": f.paper_size,
            "can_be_cover": f.can_be_cover,
            "is_cover": self.is_cover,
            "cover_only": self.is_cover and not self.included,
            "imported_pattern": f.imported_pattern,
        }


@dataclass
class Row:
    """A proposed pattern."""

    key: str  # node path (one-pattern node) or file path (single file)
    node: str  # the node the row is shown under (its own path for a one-pattern node)
    origin: str  # "node", "file" (loose file in a split node) or "split" (split out by the user)
    depth: int
    name: str
    default_name: str
    files: list[RowFile]
    tags: dict[str, list[str]]
    cover: str | None  # path of the cover source
    cover_default: str | None
    status: str
    excluded: bool  # excluded by the user
    pattern_id: int | None = None
    merged: list[str] = field(default_factory=list)  # keys of rows merged into this one
    switch: dict[str, Any] | None = None  # the node switch, for one-pattern node rows

    @property
    def included_files(self) -> list[RowFile]:
        return [rf for rf in self.files if rf.included and not rf.file.placeholder]

    @property
    def cover_file(self) -> RowFile | None:
        return next((rf for rf in self.files if rf.file.path == self.cover), None)

    def commit_spec(self) -> dict[str, Any]:
        """What ``POST /import`` (and ``bulk_import.commit_row``) takes for this row."""
        cover = self.cover_file
        return {
            "key": self.key,
            "name": self.name,
            "tags": self.tags,
            "files": [{"staged_id": rf.file.staged_id, "kind": rf.kind}
                      for rf in self.included_files if rf.file.staged_id],
            "cover": ({"staged_id": cover.file.staged_id}
                      if cover is not None and cover.file.staged_id else None),
        }

    def as_dict(self) -> dict[str, Any]:
        cover = self.cover_file
        return {
            "type": "row",
            "key": self.key,
            "node": self.node,
            "origin": self.origin,
            "depth": self.depth,
            "name": self.name,
            "default_name": self.default_name,
            "files": [rf.as_dict(self.node if self.origin == "node" else "") for rf in self.files],
            "file_count": len(self.files),
            "included_count": len(self.included_files),
            "tags": self.tags,
            "cover": self.cover,
            "cover_default": self.cover_default,
            "cover_only": bool(cover and not cover.included),
            "cover_options": [{"path": rf.file.path, "name": rf.file.name,
                               "imported": rf.included}
                              for rf in self.files if rf.file.can_be_cover],
            "status": self.status,
            "excluded": self.excluded,
            "pattern_id": self.pattern_id,
            "merged": self.merged,
            "switch": self.switch,
            "sources": list(dict.fromkeys(rf.file.source for rf in self.files)),
            "commit": self.commit_spec(),
        }


@dataclass
class _BaseRow:
    key: str
    node: str
    origin: str
    depth: int
    default_name: str
    files: list[ImportFile]
    switch_node: Node | None = None
    merged: list[str] = field(default_factory=list)


@dataclass
class Proposal:
    """Rows and the display list for a tree and state (what ``POST /import/proposal`` returns)."""

    items: list[dict[str, Any]]  # node heads and rows in display order (indented by depth)
    rows: list[Row]
    skipped: list[dict[str, str]]
    upload: list[str]
    state: ImportState

    def counts(self) -> dict[str, int]:
        counts = {PENDING: 0, READY: 0, EXCLUDED: 0, DONE: 0}
        for row in self.rows:
            counts[row.status] += 1
        return counts

    def as_dict(self) -> dict[str, Any]:
        return {"items": self.items, "skipped": self.skipped, "upload": self.upload,
                "counts": self.counts(), "state": self.state.to_json()}


def _switch_info(node: Node, state: ImportState) -> dict[str, Any]:
    guessed = None if node.pending else (SPLIT if node.kind == "root" else guess_mode(node))
    return {
        "path": node.path,
        "name": node.name,
        "kind": node.kind,
        "mode": None if node.pending else node_mode(node, state.modes),
        "guessed": guessed,
        "chosen": node.path in state.modes and not node.pending,
        "pending": node.pending,
        "overlays": state.overlays_within(node.path),
        "has_folders": bool(node.folders),
    }


def _layout(node: Node, state: ImportState, out: list[tuple[str, Any]]) -> None:
    """Display order: a split node's head, its child nodes, then its loose files."""
    if node.kind != "top" and node_mode(node, state.modes) == SINGLE:
        out.append(("row", _BaseRow(node.path, node.path, "node", node.depth, node.name,
                                    node.all_files(), node)))
        return
    if node.kind != "top":
        out.append(("node", node))
    for child in node.child_nodes():
        _layout(child, state, out)
    for f in node.sorted_files():
        out.append(("row", _BaseRow(f.path, node.path, "file", node.depth + 1,
                                    file_stem(f.name), [f])))


def _apply_overlay(entries: list[tuple[str, Any]], state: ImportState) -> list[tuple[str, Any]]:
    """Apply the split-outs, then the merges (stale entries are ignored)."""
    by_file = {f.path: row for kind, row in entries if kind == "row" for f in row.files}
    splits: dict[str, list[_BaseRow]] = {}
    for path in state.split_out:
        row = by_file.get(path)
        if row is None or row.key == path or len(row.files) < 2:
            continue
        f = next(f for f in row.files if f.path == path)
        row.files.remove(f)
        new = _BaseRow(path, row.node, "split", row.depth, file_stem(f.name), [f])
        splits.setdefault(row.key, []).append(new)
        by_file[path] = new
    result: list[tuple[str, Any]] = []
    for kind, item in entries:
        result.append((kind, item))
        if kind == "row":
            result.extend(("row", r) for r in splits.get(item.key, []))
    rows = {item.key: item for kind, item in result if kind == "row"}
    removed: set[str] = set()
    for merge in state.merges:
        target = rows.get(merge["into"])
        if target is None or target.key in removed:
            continue
        for key in merge["rows"]:
            other = rows.get(key)
            if other is None or other is target or key in removed:
                continue
            target.files.extend(other.files)
            target.merged.extend([key, *other.merged])
            removed.add(key)
        target.files.sort(key=lambda f: czech.sort_key(f.path))
    return [(k, i) for k, i in result if k != "row" or i.key not in removed]


def _finish_row(base: _BaseRow, state: ImportState) -> Row:
    edit = state.rows.get(base.key, {})
    files = []
    for f in base.files:
        change = state.files.get(f.path, {})
        accepted = f.accepted_kinds
        kind = change.get("kind")
        if kind not in accepted:
            kind = f.suggested_kind if f.suggested_kind in accepted else accepted[0]
        if f.placeholder:
            included = True
        elif f.error:
            included = False
        else:
            included = change.get("import", not f.duplicates or state.allow_duplicates)
        files.append(RowFile(f, kind, bool(included)))
    options = [rf for rf in files if rf.file.can_be_cover]
    suggested = suggest_cover(options, name_of=lambda rf: rf.file.name,
                              type_of=lambda rf: rf.file.type, kind_of=lambda rf: rf.kind)
    cover_default = suggested.file.path if suggested else None
    cover = cover_default
    if "cover" in edit:
        if edit["cover"] == "":
            cover = None
        elif any(rf.file.path == edit["cover"] for rf in options):
            cover = edit["cover"]
    for rf in files:
        rf.is_cover = rf.file.path == cover
    name = edit["name"] if isinstance(edit.get("name"), str) else base.default_name
    row = Row(base.key, base.node, base.origin, base.depth, name, base.default_name, files,
              effective_tags(state.defaults, edit.get("tags")), cover, cover_default, READY,
              bool(edit.get("excluded")), merged=base.merged)
    imported = [rf.file.imported_pattern for rf in files if rf.file.imported_pattern]
    included = [rf for rf in files if rf.included]
    cover_file = row.cover_file
    if imported:
        row.status, row.pattern_id = DONE, imported[0]
    elif row.excluded or not included:
        row.status = EXCLUDED
    elif (any(not rf.file.uploaded for rf in included)
          or (cover_file is not None and not cover_file.file.uploaded)):
        row.status = PENDING
    if base.switch_node is not None:
        row.switch = _switch_info(base.switch_node, state)
    return row


def propose(tree: Tree, state: ImportState | None = None) -> Proposal:
    """Derive the rows of the import (SPEC §6.5) from the tree, the modes and the edits.

    One-pattern node → one row with every file below it; split node → its child nodes plus one
    row per loose file; then split-outs and merges are applied, then per-file and per-row edits.
    """
    state = state or ImportState()
    entries: list[tuple[str, Any]] = []
    _layout(tree.top, state, entries)
    entries = _apply_overlay(entries, state)
    items: list[dict[str, Any]] = []
    rows: list[Row] = []
    for kind, item in entries:
        if kind == "node":
            items.append({"type": "node", "depth": item.depth, **_switch_info(item, state)})
        else:
            row = _finish_row(item, state)
            rows.append(row)
            items.append(row.as_dict())
    return Proposal(items, rows, list(tree.skipped), list(tree.upload), state)
