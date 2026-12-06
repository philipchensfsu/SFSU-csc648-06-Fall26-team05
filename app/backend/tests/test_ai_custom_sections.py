"""AI editing paths and custom sections (ai/section_scope.py), offline.

Decisions (Marco, 2026-12-04): AI may read and edit the content of sections
a PRD already has, standard or custom, and never adds, removes, renames or
reorders one (a removed section isn't brought back). Generation refuses a
PRD that holds custom sections instead of dropping them. Against real RLS,
staging and the save: tests/integration/test_ai_custom_sections_db.py.
"""

import copy
import json
from types import SimpleNamespace

import pytest

import test_preview
from ai import (
    acceptance,
    chat_revision,
    discussion_summary,
    preview,
    review_alternatives,
    review_suggestion,
)
from ai.gemini_client import AIError, GeminiResult
from ai.section_scope import merge_existing, require_sections, scope_of
from errors import ApiError
from prd_document import validate_document
from prd_save import save_prd
from test_chat_revision import (
    AdjustService,
    OwnerAwareUser,
    adjust,
    pending_row,
    revise,
)
from test_section_edit import (
    ACTOR,
    DOC,
    NEW_GOALS,
    PRD,
    RECORD,
    FakeService,
    FakeUserClient,
    Query,
    edit,
    model,
)

BACKGROUND = "custom_1a2b3c4d"
ROLLOUT = "custom_00ff00ff"


def custom(key, title, text):
    return {
        "type": "section",
        "attrs": {"type": key, "title": title},
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
    }


# Background first, Rollout Plan between problem and goals; nine standard ones.
CUSTOM_DOC = {
    **DOC,
    "content": [
        custom(BACKGROUND, "Background", "Students use three apps today."),
        DOC["content"][0],
        custom(ROLLOUT, "Rollout Plan", "Pilot with two clubs."),
        *DOC["content"][1:],
    ],
}
NEW_ROLLOUT = {  # what the model returns: attrs.type only, no title
    "type": "section",
    "attrs": {"type": ROLLOUT},
    "content": [
        {
            "type": "paragraph",
            "content": [{"type": "text", "text": "Pilot with two clubs in March."}],
        }
    ],
}


def types(document):
    return [s["attrs"]["type"] for s in document["content"]]


def enum_of(schema):
    return schema["properties"]["sections"]["items"]["properties"]["attrs"][
        "properties"
    ]["type"]["enum"]


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    for name in (
        "AI_ENABLED",
        "AI_COOLDOWN_SECONDS",
        "AI_LEASE_SECONDS",
        "AI_REQUEST_BUDGET_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_the_fixture_is_a_valid_document():
    assert validate_document(CUSTOM_DOC) == []


# --- the shared scope ------------------------------------------------------------


def test_the_scope_is_the_documents_sections_in_order_with_their_labels():
    scope = scope_of(CUSTOM_DOC)
    assert scope.types == tuple(types(CUSTOM_DOC))
    titles = scope.titles()
    assert list(titles) == types(CUSTOM_DOC)
    assert titles[BACKGROUND] == "Background" and titles[ROLLOUT] == "Rollout Plan"
    assert titles["problem"] == "Problem Statement"
    assert ROLLOUT in scope and "custom_99999999" not in scope


def test_a_document_without_sections_has_nothing_to_edit():
    with pytest.raises(ApiError) as info:
        require_sections(scope_of({"type": "doc", "content": []}))
    assert (info.value.status_code, info.value.code) == (422, "no_sections")


def test_merging_keeps_the_saved_title_and_position():
    renamed = {**NEW_ROLLOUT, "attrs": {"type": ROLLOUT, "title": "Launch"}}
    merged = merge_existing(CUSTOM_DOC, renamed)
    assert types(merged) == types(CUSTOM_DOC)
    assert merged["content"][2]["attrs"] == {"type": ROLLOUT, "title": "Rollout Plan"}
    assert merged["content"][2]["content"] == NEW_ROLLOUT["content"]
    assert validate_document(merged) == []


# --- chat revisions (the editor's AI editing path) --------------------------------


def chat_reply(*sections, explanation="Done."):
    return {"sections": list(sections), "explanation": explanation}


def test_a_chat_revision_edits_a_custom_section_in_place():
    service = FakeService()
    call_model = model(reply=chat_reply(NEW_ROLLOUT, NEW_GOALS))
    body = revise(
        FakeUserClient(content=copy.deepcopy(CUSTOM_DOC)), service, call_model
    )
    proposal = body["proposal"]
    merged = proposal["content_json"]
    assert validate_document(merged) == []
    assert types(merged) == types(CUSTOM_DOC)  # nothing added, moved or removed
    assert merged["content"][2]["attrs"]["title"] == "Rollout Plan"
    assert merged["content"][2]["content"] == NEW_ROLLOUT["content"]
    # Document order, custom ones included (not just the nine standard types).
    assert proposal["section_types"] == [ROLLOUT, "goals"]
    assert proposal["sections"][0]["attrs"] == {
        "type": ROLLOUT,
        "title": "Rollout Plan",
    }
    assert service.records[-1]["p_proposal_content"] == proposal
    assert service.records[-1]["p_prompt_version"] == chat_revision.PROMPT_VERSION


def test_the_model_sees_the_sections_with_their_names_and_may_return_only_those():
    call_model = model(reply=chat_reply(NEW_ROLLOUT))
    revise(FakeUserClient(content=copy.deepcopy(CUSTOM_DOC)), FakeService(), call_model)
    main_call = call_model.calls[1]
    data = json.loads(main_call["prompt"])
    assert data["section_titles"] == scope_of(CUSTOM_DOC).titles()
    assert list(data["section_titles"]) == types(CUSTOM_DOC)
    assert enum_of(main_call["response_schema"]) == types(CUSTOM_DOC)
    assert "can't add, remove, rename or reorder" in " ".join(
        main_call["system_instruction"].split()
    )


@pytest.mark.parametrize(
    "section",
    [
        {**NEW_ROLLOUT, "attrs": {"type": "custom_99999999"}},  # unknown custom id
        {**NEW_ROLLOUT, "attrs": {"type": "custom_XYZ"}},  # not even a custom id
    ],
)
def test_an_unknown_section_fails_and_is_recorded(section):
    service = FakeService()
    with pytest.raises(AIError) as info:
        revise(
            FakeUserClient(content=copy.deepcopy(CUSTOM_DOC)),
            service,
            model(reply=chat_reply(section)),
        )
    assert info.value.code == "ai_invalid_output"
    assert service.records[-1]["p_error_code"] == "ai_invalid_output"
    assert all(r["p_proposal_kind"] is None for r in service.records)  # nothing staged


def test_a_removed_standard_section_stays_removed():
    doc = copy.deepcopy(CUSTOM_DOC)
    doc["content"] = [s for s in doc["content"] if s["attrs"]["type"] != "goals"]
    call_model = model(reply=chat_reply(NEW_GOALS))
    with pytest.raises(AIError):
        revise(FakeUserClient(content=doc), FakeService(), call_model)
    assert "goals" not in enum_of(call_model.calls[1]["response_schema"])
    assert "goals" not in json.loads(call_model.calls[1]["prompt"])["section_titles"]


def test_a_prd_without_sections_is_refused_before_the_gate_and_the_model():
    user = FakeUserClient(content={"type": "doc", "content": []})
    service, call_model = FakeService(), model()
    with pytest.raises(ApiError) as info:
        revise(user, service, call_model)
    assert (info.value.status_code, info.value.code) == (422, "no_sections")
    assert call_model.calls == [] and service.records == []
    assert "ai_admit" not in user.calls


# --- accepting it (A05, through the normal save) ----------------------------------


class AcceptService:
    def __init__(self, proposal_content):
        self.proposal = {
            "prd_id": PRD,
            "requester_id": ACTOR,
            "kind": "ai_revision",
            "base_revision": 4,
            "status": "pending",
            "context_patch": None,
            "content": proposal_content,
        }
        self.calls = []

    def table(self, name):
        data = (
            [self.proposal]
            if name == "ai_proposal"
            else [{"content_json": copy.deepcopy(CUSTOM_DOC)}]
        )
        query = SimpleNamespace(execute=lambda: SimpleNamespace(data=data))
        query.select = lambda *_: query
        query.eq = lambda *_: query
        return query

    def rpc(self, name, params):
        self.calls.append(params)
        return SimpleNamespace(
            execute=lambda: SimpleNamespace(data={"id": PRD, "revision": 5})
        )


def staged_revision():
    service = FakeService()
    revise(
        FakeUserClient(content=copy.deepcopy(CUSTOM_DOC)),
        service,
        model(reply=chat_reply(NEW_ROLLOUT)),
    )
    return service.records[-1]["p_proposal_content"]


def accept(service, content):
    return save_prd(
        service,
        SimpleNamespace(id=ACTOR),
        PRD,
        4,
        content_json=content,
        origin="ai_generated",
        generation_record_id=RECORD,
    )


def test_accepting_a_custom_section_edit_marks_only_that_section():
    proposal = staged_revision()
    service = AcceptService(proposal)
    accept(service, copy.deepcopy(proposal["content_json"]))
    saved = service.calls[0]["p_content_json"]
    marked = [
        s["attrs"]["type"] for s in saved["content"] if "ai_generated" in json.dumps(s)
    ]
    assert marked == [ROLLOUT]
    assert types(saved) == types(CUSTOM_DOC)
    assert saved["content"][2]["attrs"]["title"] == "Rollout Plan"


def test_accepting_cannot_also_change_another_custom_section():
    proposal = staged_revision()
    content = copy.deepcopy(proposal["content_json"])
    content["content"][0]["content"][0]["content"][0]["text"] = "Sneaky."
    with pytest.raises(acceptance.AcceptanceError) as info:
        accept(AcceptService(proposal), content)
    assert info.value.code == "proposal_scope"


def custom_pending_row():
    """A pending chat revision of CUSTOM_DOC that changed Rollout Plan."""
    return pending_row(
        content={
            "section_types": [ROLLOUT],
            "sections": [merge_existing(CUSTOM_DOC, NEW_ROLLOUT)["content"][2]],
            "content_json": merge_existing(CUSTOM_DOC, NEW_ROLLOUT),
        }
    )


def test_adjusting_a_pending_custom_section_edit_keeps_it_in_document_order():
    new_background = {
        **NEW_ROLLOUT,
        "attrs": {"type": BACKGROUND, "title": "Renamed?"},  # a title is ignored
    }
    service = AdjustService(custom_pending_row())
    call_model = model(reply=chat_reply(NEW_GOALS, new_background))
    body = adjust(
        OwnerAwareUser(content=copy.deepcopy(CUSTOM_DOC)), service, call_model
    )
    proposal = body["proposal"]
    # The pending Rollout Plan change stays; Background and goals are added,
    # listed in document order (not the nine standard types' order).
    assert proposal["section_types"] == [BACKGROUND, ROLLOUT, "goals"]
    assert [s["attrs"]["type"] for s in proposal["sections"]] == [
        BACKGROUND,
        ROLLOUT,
        "goals",
    ]
    merged = proposal["content_json"]
    assert validate_document(merged) == []
    assert types(merged) == types(CUSTOM_DOC)
    assert [s["attrs"].get("title") for s in merged["content"]] == [
        s["attrs"].get("title") for s in CUSTOM_DOC["content"]
    ]
    assert merged["content"][2]["content"] == NEW_ROLLOUT["content"]
    # The adjust call sees the pending document's sections with their names.
    sent = call_model.calls[1]
    assert enum_of(sent["response_schema"]) == types(CUSTOM_DOC)
    assert json.loads(sent["prompt"])["section_titles"][ROLLOUT] == "Rollout Plan"
    assert sent["system_instruction"] == chat_revision.ADJUST_SYSTEM_INSTRUCTION
    assert service.retired == ["pp-1"]


def test_accepting_an_adjusted_custom_section_edit_covers_both_sections():
    service = AdjustService(custom_pending_row())
    adjust(
        OwnerAwareUser(content=copy.deepcopy(CUSTOM_DOC)),
        service,
        model(reply=chat_reply({**NEW_ROLLOUT, "attrs": {"type": BACKGROUND}})),
    )
    proposal = service.records[-1]["p_proposal_content"]
    accepting = AcceptService(proposal)
    accept(accepting, copy.deepcopy(proposal["content_json"]))
    saved = accepting.calls[0]["p_content_json"]
    marked = [
        s["attrs"]["type"] for s in saved["content"] if "ai_generated" in json.dumps(s)
    ]
    assert marked == [BACKGROUND, ROLLOUT]


# --- review suggestions (E12) and alternatives (feature 09) -----------------------


class CommentQuery(Query):
    def in_(self, column, values):
        self.filters_in = (column, set(values))
        return self

    def execute(self):
        response = super().execute()
        column, values = getattr(self, "filters_in", (None, None))
        if column:
            response.data = [r for r in response.data if r.get(column) in values]
        return response


class OwnerClient(FakeUserClient):
    """An owner of a PRD with one comment on the Rollout Plan."""

    def __init__(self, content):
        super().__init__(content=content)
        self.tables["prd"][0].update(
            current_version_id="v1", description="", context={}
        )
        self.tables["prd_comment"] = [
            {
                "id": "c1",
                "prd_id": PRD,
                "version_id": "v1",
                "section_type": ROLLOUT,
                "body": "Say when the pilot starts.",
                "created_at": "2026-12-04T10:00:00Z",
            }
        ]

    def table(self, name):
        return CommentQuery(self, name)

    def rpc(self, name, params):
        if name == "is_prd_owner":
            self.calls.append(name)
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=True))
        return super().rpc(name, params)


def suggest(user, service, call_model):
    return review_suggestion.propose_review_suggestion(
        user,
        service,
        actor_id=ACTOR,
        prd_id=PRD,
        revision=4,
        feedback_ids=["c1"],
        instruction=None,
        call_model=call_model,
    )


def test_a_review_suggestion_can_address_feedback_on_a_custom_section():
    service = FakeService()
    call_model = model(reply=chat_reply(NEW_ROLLOUT))
    body = suggest(OwnerClient(copy.deepcopy(CUSTOM_DOC)), service, call_model)
    proposal = body["proposal"]
    assert proposal["section_types"] == [ROLLOUT]
    assert proposal["sections"][0]["attrs"] == {
        "type": ROLLOUT,
        "title": "Rollout Plan",
    }
    assert types(proposal["content_json"]) == types(CUSTOM_DOC)
    data = json.loads(call_model.calls[0]["prompt"])
    assert data["review_feedback"] == [
        {"section_type": ROLLOUT, "comment": "Say when the pilot starts."}
    ]
    assert data["section_titles"][ROLLOUT] == "Rollout Plan"
    assert enum_of(call_model.calls[0]["response_schema"]) == types(CUSTOM_DOC)
    assert service.records[-1]["p_prompt_version"] == review_suggestion.PROMPT_VERSION


def test_a_review_suggestion_cannot_add_a_custom_section():
    service = FakeService()
    new = custom("custom_abcdef12", "Budget", "Fifty dollars.")
    with pytest.raises(AIError):
        suggest(
            OwnerClient(copy.deepcopy(CUSTOM_DOC)),
            service,
            model(reply=chat_reply(new)),
        )
    assert service.records[-1]["p_error_code"] == "ai_invalid_output"


def test_a_review_suggestion_on_a_prd_without_sections_is_refused_first():
    user, call_model = OwnerClient({"type": "doc", "content": []}), model()
    with pytest.raises(ApiError) as info:
        suggest(user, FakeService(), call_model)
    assert info.value.code == "no_sections" and call_model.calls == []


def alternatives_reply(*option_sections):
    return GeminiResult(
        data={
            "options": [
                {
                    "title": f"Option {i}",
                    "explanation": "Because.",
                    "tradeoffs": ["Shorter."],
                    "sections": list(sections),
                }
                for i, sections in enumerate(option_sections, start=1)
            ]
        },
        model="fake",
        prompt_tokens=1,
        output_tokens=1,
    )


def test_alternatives_may_edit_custom_sections_and_keep_their_titles():
    background = {**NEW_ROLLOUT, "attrs": {"type": BACKGROUND}}
    options = review_alternatives.checked_options(
        alternatives_reply([NEW_ROLLOUT], [background, NEW_GOALS]), CUSTOM_DOC
    )
    assert [o["proposal"]["section_types"] for o in options] == [
        [ROLLOUT],
        [BACKGROUND, "goals"],
    ]
    for option in options:
        merged = option["proposal"]["content_json"]
        assert types(merged) == types(CUSTOM_DOC) and validate_document(merged) == []
    assert options[1]["proposal"]["content_json"]["content"][0]["attrs"]["title"] == (
        "Background"
    )
    schema = review_alternatives.response_schema(scope_of(CUSTOM_DOC))
    assert schema["properties"]["options"]["items"]["properties"]["sections"]["items"][
        "properties"
    ]["attrs"]["properties"]["type"]["enum"] == types(CUSTOM_DOC)


def test_alternatives_with_an_unknown_section_fail_whole():
    unknown = {**NEW_ROLLOUT, "attrs": {"type": "custom_99999999"}}
    with pytest.raises(AIError):
        review_alternatives.checked_options(
            alternatives_reply([NEW_ROLLOUT], [unknown]), CUSTOM_DOC
        )


# --- /ai-edit (one section; no frontend uses it, kept consistent) ------------------


def test_ai_edit_can_edit_an_existing_custom_section():
    call_model = model(reply={"section": NEW_ROLLOUT, "message": "Added the month."})
    body = edit(
        FakeUserClient(content=copy.deepcopy(CUSTOM_DOC)),
        FakeService(),
        call_model,
        section=ROLLOUT,
    )
    section = body["proposal"]["section"]
    assert section["attrs"] == {"type": ROLLOUT, "title": "Rollout Plan"}
    assert types(body["proposal"]["content_json"]) == types(CUSTOM_DOC)
    assert json.loads(call_model.calls[1]["prompt"])["section_title"] == "Rollout Plan"


def test_ai_edit_refuses_a_section_the_prd_does_not_have():
    user, call_model = FakeUserClient(content=copy.deepcopy(CUSTOM_DOC)), model()
    with pytest.raises(ApiError) as info:
        edit(user, FakeService(), call_model, section="custom_99999999")
    assert (info.value.status_code, info.value.code) == (422, "validation_error")
    assert call_model.calls == [] and "ai_admit" not in user.calls


# --- discussion summary references -------------------------------------------------


def summary_reply(section_type):
    return GeminiResult(
        data={
            "themes": [],
            "open_questions": [],
            "requested_changes": [
                {"section_type": section_type, "change": "Add a date.", "refs": ["C1"]}
            ],
            "unresolved_items": [],
        },
        model="fake",
        prompt_tokens=1,
        output_tokens=1,
    )


def test_a_requested_change_can_point_at_a_custom_section_by_name():
    titles = discussion_summary.section_titles(CUSTOM_DOC)
    assert titles[ROLLOUT] == "Rollout Plan" and titles["risks"] == "Risks"
    summary = discussion_summary.checked_summary(
        summary_reply(ROLLOUT), {"C1": "id-1"}, titles
    )
    assert summary["requested_changes"] == [
        {
            "section_type": ROLLOUT,
            "section_title": "Rollout Plan",
            "change": "Add a date.",
            "comment_ids": ["id-1"],
        }
    ]
    enum = discussion_summary.response_schema(list(titles))["properties"][
        "requested_changes"
    ]["items"]["properties"]["section_type"]["enum"]
    assert ROLLOUT in enum and BACKGROUND in enum and "whole_prd" in enum


def test_a_custom_section_the_version_does_not_hold_is_invalid():
    titles = discussion_summary.section_titles(DOC)  # no custom sections
    with pytest.raises(AIError):
        discussion_summary.checked_summary(
            summary_reply(ROLLOUT), {"C1": "id-1"}, titles
        )


def test_versions_without_a_v2_document_offer_the_standard_sections():
    for document in (None, {"sections": []}, {"type": "doc", "content": "x"}):
        assert list(discussion_summary.section_titles(document)) == list(
            discussion_summary.section_titles(DOC)
        )


def test_the_summary_offers_only_the_sections_the_version_has_in_order():
    doc = copy.deepcopy(CUSTOM_DOC)
    doc["content"] = [s for s in doc["content"] if s["attrs"]["type"] != "goals"]
    titles = discussion_summary.section_titles(doc)
    assert list(titles) == types(doc) and "goals" not in titles
    enum = discussion_summary.response_schema(list(titles))["properties"][
        "requested_changes"
    ]["items"]["properties"]["section_type"]["enum"]
    assert enum == [*types(doc), "whole_prd"]
    with pytest.raises(AIError):  # a removed standard section is never named
        discussion_summary.checked_summary(
            summary_reply("goals"), {"C1": "id-1"}, titles
        )


def test_a_version_without_sections_offers_only_the_whole_prd():
    titles = discussion_summary.section_titles({"type": "doc", "content": []})
    assert titles == {}
    enum = discussion_summary.response_schema(list(titles))["properties"][
        "requested_changes"
    ]["items"]["properties"]["section_type"]["enum"]
    assert enum == ["whole_prd"]
    summary = discussion_summary.checked_summary(
        summary_reply("whole_prd"), {"C1": "id-1"}, titles
    )
    assert summary["requested_changes"][0]["section_title"] is None


# --- generation over custom sections -----------------------------------------------


def test_generation_is_refused_when_the_prd_has_custom_sections():
    user = test_preview.FakeUserClient()
    user.tables["prd"][0]["content_json"] = copy.deepcopy(CUSTOM_DOC)
    call_model = test_preview.gemini()
    with pytest.raises(ApiError) as info:
        preview.generate_preview(
            user,
            None,
            actor_id=ACTOR,
            prd_id=test_preview.PRD,
            revision=3,
            call_model=call_model,
        )
    assert (info.value.status_code, info.value.code) == (409, "custom_sections_present")
    assert call_model.calls == [] and "ai_admit" not in user.calls


def test_generation_still_runs_when_only_standard_sections_were_removed():
    user = test_preview.FakeUserClient()
    user.tables["prd"][0]["content_json"] = {**DOC, "content": DOC["content"][:2]}
    call_model = test_preview.gemini()
    body = preview.generate_preview(
        user,
        test_preview.FakeService(user),
        actor_id=ACTOR,
        prd_id=test_preview.PRD,
        revision=3,
        call_model=call_model,
    )
    assert len(call_model.calls) == 1
    assert len(body["proposal"]["content_json"]["content"]) == 9
