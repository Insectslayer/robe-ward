"""Domain layer: queries and mutations on patterns, tags, files and covers.

Submodules:
- common:   timestamps, errors (NotFound, ConflictError, ValidationError), match_key,
            write_transaction (DB transaction + filesystem side effects)
- patterns: PatternFields, get/list/create/update, set_favorite, trash/restore/purge
- tags:     list_tags, find_tag, get_or_create_tag, resolve_tag_refs, set_pattern_tags,
            tags_for_patterns, suggest_tags
- files:    stage_pdf, staged_pdf_info, find_duplicates, list_files, get_file,
            add_file_from_staging, update_file, reorder_files, remove_file
- covers:   auto_cover_file, cover_image_path, stage_cover, apply_staged_cover, set_auto_cover
- editor:   PatternChanges, FileEntry, save_pattern (everything in one transaction)
- vocab_admin: Settings → Lists (list with usage, create, rename/reset, hide, reorder,
            delete, merge; sizes of a size system)

Sizes and size charts live in robeward.sizes, the FTS index in robeward.search.
"""

from robeward.models.common import ConflictError, NotFound, ValidationError

__all__ = ["ConflictError", "NotFound", "ValidationError"]
