"""Which sections an AI edit may touch, read from the document it revises.

Decisions (Marco, 2026-12-04, custom sections):

- AI may read and edit the content of the sections a document already has,
  standard or custom (#213: attrs.type custom_ plus 8 hex digits, with a
  title). It never adds, removes, renames or reorders a section, so a
  section someone removed isn't brought back either. A section's title and
  position stay as the person left them.
- Initial generation (ai/generation.py) still drafts the nine standard
  sections; it isn't an edit of an existing document and doesn't use this.

The editing paths (chat revisions, review suggestions, alternatives and the
/ai-edit route) build one SectionScope from the document, give the model its
types and labels, restrict the response schema to those types, and merge
the reply with merge_existing. The model only returns attrs.type: the saved
attrs (a custom section's title included) are put back on merge.
"""

from __future__ import annotations

from dataclasses import dataclass

from errors import ApiError
from prd_document import section_label

NO_SECTIONS = (
    422,
    "This PRD has no sections for the AI to change. Add a section or generate a draft first.",
    "no_sections",
)


@dataclass(frozen=True)
class SectionScope:
    """The sections of one document, in document order, with their labels."""

    types: tuple[str, ...]
    labels: tuple[str, ...]

    def titles(self) -> dict[str, str]:
        """Section type to visible label, in document order, for prompts."""
        return dict(zip(self.types, self.labels))

    def label(self, section_type: str) -> str | None:
        """The label of a section in this document, or None if it isn't here."""
        return self.titles().get(section_type)

    def __contains__(self, section_type) -> bool:
        return section_type in self.types


def scope_of(document: dict) -> SectionScope:
    """The sections a valid v2 document holds."""
    sections = document.get("content") or []
    return SectionScope(
        types=tuple(s["attrs"]["type"] for s in sections),
        labels=tuple(section_label(s) for s in sections),
    )


def require_sections(scope: SectionScope) -> None:
    """422 no_sections before any model call when there's nothing to edit."""
    if not scope.types:
        raise ApiError(*NO_SECTIONS)


def merge_existing(document: dict, section: dict) -> dict:
    """The document with the section of the same type replaced in place.

    The saved section's attrs are kept (its type and, for a custom section,
    its title), whatever attrs the reply had. Every other section stays
    exactly where it is. Raises KeyError if the document has no section of
    that type: callers check the reply against the scope first, so this is a
    safety net, never a way to add a section.
    """
    content = list(document.get("content") or [])
    section_type = section["attrs"]["type"]
    for index, saved in enumerate(content):
        if saved["attrs"]["type"] == section_type:
            content[index] = {**section, "attrs": dict(saved["attrs"])}
            return {**document, "content": content}
    raise KeyError(section_type)
