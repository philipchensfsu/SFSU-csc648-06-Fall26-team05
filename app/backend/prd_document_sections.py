"""The document-level section rules behind prd_document.validate_document.

Each section type, standard or custom, appears at most once; standard
sections keep the standard order; only custom sections have a title, and a
PRD has at most custom_sections.max_count of them. Custom sections may sit
anywhere among the standard ones.
"""

from __future__ import annotations

from prd_document_spec import (
    custom_sections,
    is_custom_section_type,
    section_type_of,
    section_types,
)


def check_sections(checker, document: dict) -> None:
    """Check the top-level sections, adding any problems to checker."""
    children = document.get("content")
    if not isinstance(children, list):
        return
    rules = checker.spec["rules"]
    order = {section_type: rank for rank, section_type in enumerate(section_types())}
    max_custom = custom_sections()["max_count"]
    seen = set()
    last_rank = -1
    custom_count = 0
    for index, child in enumerate(children):
        section_type = section_type_of(child)
        custom = is_custom_section_type(section_type)
        if section_type not in order and not custom:
            continue  # an invalid type is reported with the attributes
        _check_title(checker, child, index, custom)
        if section_type in seen:
            if rules["unique_section_types"]["enforced"]:
                checker.add(
                    "duplicate_section",
                    f"/content/{index}/attrs/type",
                    f"The {section_type} section appears more than once.",
                )
            continue
        seen.add(section_type)
        if custom:
            custom_count += 1
            if custom_count == max_custom + 1:
                checker.add(
                    "too_many_custom_sections",
                    f"/content/{index}",
                    f"A PRD may have at most {max_custom} custom sections.",
                )
            continue
        if (
            rules["standard_section_order"]["enforced"]
            and order[section_type] < last_rank
        ):
            checker.add(
                "section_order",
                f"/content/{index}",
                f"The {section_type} section is out of the standard order.",
            )
        last_rank = max(last_rank, order[section_type])


def _check_title(checker, section: dict, index: int, custom: bool) -> None:
    # A custom section needs a title; a standard one has none (absent or
    # null). The title's own shape is checked with the other attributes.
    title = section["attrs"].get("title")
    path = f"/content/{index}/attrs/title"
    if custom and title is None:
        checker.add("missing_attr", path, "A custom section needs a title.")
    elif not custom and title is not None:
        checker.add(
            "invalid_attr",
            path,
            "Only custom sections have a title; a standard section's comes from its type.",
        )
