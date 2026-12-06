"""The shared PRD document spec and the error types of prd_document.py.

The rules come from app/shared/prd_document_schema.v2.json. Import these
through prd_document, the public API.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

SPEC_PATH = (
    Path(__file__).resolve().parent.parent / "shared" / "prd_document_schema.v2.json"
)


@dataclass(frozen=True)
class DocumentError:
    """One problem, with a stable code and a JSON Pointer to where it is."""

    code: str
    path: str
    message: str

    def to_dict(self) -> dict:
        """Return the error as a JSON-ready dict."""
        return {"code": self.code, "path": self.path, "message": self.message}


class InvalidDocument(ValueError):
    """Raised when a PRD document fails validation; holds every error found."""

    def __init__(self, errors: list[DocumentError]):
        """Create the exception from the list of document errors."""
        self.errors = errors
        super().__init__(f"Invalid PRD document ({len(errors)} error(s))")


@lru_cache(maxsize=1)
def load_spec() -> dict:
    """Load the PRD document spec (JSON) once and cache it."""
    with SPEC_PATH.open(encoding="utf-8") as spec_file:
        return json.load(spec_file)


def limit(name: str) -> int:
    """Return a named limit from the document spec, such as max_depth."""
    return load_spec()["limits"][name]["value"]


def section_types() -> list[str]:
    """The nine section types, in standard order."""
    return [entry["type"] for entry in load_spec()["section_types"]["values"]]


def custom_sections() -> dict:
    """The spec's custom_sections block: type pattern and limits."""
    return load_spec()["custom_sections"]


def is_custom_section_type(section_type) -> bool:
    """True for a custom section's type, such as custom_1a2b3c4d."""
    return isinstance(section_type, str) and bool(
        re.fullmatch(custom_sections()["type_pattern"], section_type)
    )


def section_label(node: dict) -> str:
    """The visible label of a valid section node: its title if it's a custom
    section, otherwise the standard title of its type."""
    section_type = node["attrs"]["type"]
    if is_custom_section_type(section_type):
        return node["attrs"]["title"]
    return section_title(section_type)


def section_title(section_type: str) -> str:
    """Return the display title of a standard section type.

    Raises:
        KeyError: If the section type is not in the spec.
    """
    for entry in load_spec()["section_types"]["values"]:
        if entry["type"] == section_type:
            return entry["title"]
    raise KeyError(section_type)


def section_type_of(node):
    """Return a section node's type, or None if the node is not a section."""
    if (
        isinstance(node, dict)
        and node.get("type") == "section"
        and isinstance(node.get("attrs"), dict)
    ):
        section_type = node["attrs"].get("type")
        return section_type if isinstance(section_type, str) else None
    return None
