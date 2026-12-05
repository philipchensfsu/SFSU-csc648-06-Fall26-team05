"""AI editing and custom sections against the local stack (ai/section_scope.py).

A PRD saved with two custom sections (the shared custom_sections fixture:
Background, Problem, Rollout Plan, Risks). With real RLS, A02 staging, the
save core and version history: a chat revision of a custom section is
accepted through the normal save and keeps every section's key, title and
position; a review suggestion can address a comment on a custom section; the
discussion summary names one; a removed section isn't brought back; and
generation refuses a PRD with custom sections. Gemini isn't called and Om's
modules are doubles.
"""

import json
from pathlib import Path

import pytest

from ai import chat_revision, discussion_summary, preview, review_suggestion
from ai.gemini_client import AIError, GeminiResult
from conftest import add_to_prd, org_prd
from errors import ApiError
from prd_save import save_prd
from test_ai_edit_db import (  # noqa: F401
    as_user,
    doubles,
    proposal_status,
    service,
    state,
    verified,
)

FIXTURES = (
    Path(__file__).resolve().parents[2].parent
    / "shared"
    / "fixtures"
    / "prd_document"
    / "valid"
)
if not FIXTURES.exists():  # backend container: app/shared is mounted at /shared
    FIXTURES = Path("/shared/fixtures/prd_document/valid")
DOC = json.loads((FIXTURES / "custom_sections.json").read_text(encoding="utf-8"))[
    "document"
]
BACKGROUND, ROLLOUT = "custom_1a2b3c4d", "custom_00ff00ff"
NEW_ROLLOUT = {  # the model returns attrs.type only
    "type": "section",
    "attrs": {"type": ROLLOUT},
    "content": [
        {
            "type": "paragraph",
            "content": [{"type": "text", "text": "Pilot with two clubs in March."}],
        }
    ],
}


@pytest.fixture(autouse=True)
def ai_on_here(monkeypatch):
    monkeypatch.setenv("AI_ENABLED", "true")
    monkeypatch.setenv("AI_COOLDOWN_SECONDS", "0")


@pytest.fixture
def cast(make_user, make_org, db, service):
    owner, editor = make_user(), make_user()
    prd = org_prd(db, make_org(owner, editor), owner, "Custom sections")
    add_to_prd(db, prd, editor, "editor")
    save_prd(service, verified(service, owner), prd, 1, content_json=DOC)  # revision 2
    return dict(prd=prd, owner=owner, editor=editor)


def types(document):
    return [s["attrs"]["type"] for s in document["content"]]


def titles(document):
    return [s["attrs"].get("title") for s in document["content"]]


def replying(data):
    def call_model(prompt, **kwargs):
        call_model.calls.append({"prompt": prompt, **kwargs})
        return GeminiResult(data=data, model="fake", prompt_tokens=5, output_tokens=7)

    call_model.calls = []
    return call_model


def revise(user, prd, service, call_model, revision=2):
    return chat_revision.propose_revision(
        as_user(user),
        service,
        actor_id=user.id,
        prd_id=prd,
        revision=revision,
        instruction="Say when the pilot starts.",
        session_messages=[],
        modules=doubles(),
        call_model=call_model,
    )


def accept(user, prd, service, body):
    return save_prd(
        service,
        verified(service, user),
        prd,
        body["base_revision"],
        content_json=body["proposal"]["content_json"],
        origin="ai_generated",
        generation_record_id=body["generation_record_id"],
    )


def latest_version(db, prd):
    return db.execute(
        "select id::text, origin, generation_record_id::text, changed_sections "
        "from prd_version where prd_id = %s order by version_no desc limit 1",
        (prd,),
    ).fetchone()


def test_a_revision_of_a_custom_section_is_accepted_through_the_save(cast, db, service):
    call_model = replying({"sections": [NEW_ROLLOUT], "explanation": "Added March."})
    body = revise(cast["editor"], cast["prd"], service, call_model)
    sent = call_model.calls[-1]
    assert json.loads(sent["prompt"])["section_titles"] == {
        BACKGROUND: "Background",
        "problem": "Problem Statement",
        ROLLOUT: "Rollout Plan",
        "risks": "Risks",
    }
    assert sent["response_schema"]["properties"]["sections"]["items"]["properties"][
        "attrs"
    ]["properties"]["type"]["enum"] == types(DOC)
    assert body["proposal"]["section_types"] == [ROLLOUT]

    saved = accept(cast["editor"], cast["prd"], service, body)
    content = saved["content_json"]
    assert types(content) == types(DOC) and titles(content) == titles(DOC)
    for old, new in zip(DOC["content"], content["content"]):
        if old["attrs"]["type"] == ROLLOUT:
            assert "Pilot with two clubs in March." in json.dumps(new)
            assert body["generation_record_id"] in json.dumps(new)  # ai_generated
        else:
            assert new == old
    _, origin, record, changed = latest_version(db, cast["prd"])
    assert (origin, record, changed) == (
        "ai_generated",
        body["generation_record_id"],
        [ROLLOUT],
    )
    assert proposal_status(db, body["generation_record_id"]) == (
        "ai_revision",
        "accepted",
    )
    text = db.execute(
        "select content_text from prd where id = %s", (cast["prd"],)
    ).fetchone()[0]
    assert "Rollout Plan\nPilot with two clubs in March." in text


def test_a_review_suggestion_addresses_a_comment_on_a_custom_section(cast, db, service):
    version = latest_version(db, cast["prd"])[0]
    comment = db.execute(
        "insert into prd_comment (prd_id, version_id, section_type, author_id, body) "
        "values (%s, %s, %s, %s, 'When does the pilot start?') returning id::text",
        (cast["prd"], version, ROLLOUT, cast["editor"].id),
    ).fetchone()[0]
    call_model = replying({"sections": [NEW_ROLLOUT], "explanation": "Added March."})
    body = review_suggestion.propose_review_suggestion(
        as_user(cast["owner"]),
        service,
        actor_id=cast["owner"].id,
        prd_id=cast["prd"],
        revision=2,
        feedback_ids=[comment],
        instruction=None,
        call_model=call_model,
    )
    assert json.loads(call_model.calls[-1]["prompt"])["review_feedback"] == [
        {"section_type": ROLLOUT, "comment": "When does the pilot start?"}
    ]
    assert body["proposal"]["section_types"] == [ROLLOUT]
    saved = accept(cast["owner"], cast["prd"], service, body)
    assert titles(saved["content_json"]) == titles(DOC)
    assert latest_version(db, cast["prd"])[3] == [ROLLOUT]


def test_the_discussion_summary_names_a_custom_section(cast, db, service):
    version = latest_version(db, cast["prd"])[0]
    db.execute(
        "insert into prd_comment (prd_id, version_id, section_type, author_id, body) "
        "values (%s, %s, %s, %s, 'Add a start date.')",
        (cast["prd"], version, ROLLOUT, cast["editor"].id),
    )
    call_model = replying(
        {
            "themes": [],
            "open_questions": [],
            "requested_changes": [
                {"section_type": ROLLOUT, "change": "Add a date.", "refs": ["C1"]}
            ],
            "unresolved_items": [],
        }
    )
    body = discussion_summary.summarize_discussion(
        as_user(cast["editor"]),
        service,
        actor_id=cast["editor"].id,
        prd_id=cast["prd"],
        call_model=call_model,
    )
    [change] = body["summary"]["requested_changes"]
    assert (change["section_type"], change["section_title"]) == (
        ROLLOUT,
        "Rollout Plan",
    )
    enum = call_model.calls[-1]["response_schema"]["properties"]["requested_changes"][
        "items"
    ]["properties"]["section_type"]["enum"]
    assert ROLLOUT in enum and BACKGROUND in enum


def test_a_removed_section_is_not_brought_back(cast, db, service):
    # Remove Risks, as the editor's Remove button would, then ask for it.
    without_risks = {**DOC, "content": DOC["content"][:3]}
    save_prd(
        service,
        verified(service, cast["owner"]),
        cast["prd"],
        2,
        content_json=without_risks,
    )  # revision 3
    risks = {**NEW_ROLLOUT, "attrs": {"type": "risks"}}
    call_model = replying({"sections": [risks], "explanation": "Added risks."})
    before = state(db, cast["prd"])
    with pytest.raises(AIError) as info:
        revise(cast["editor"], cast["prd"], service, call_model, revision=3)
    assert info.value.code == "ai_invalid_output"
    assert "risks" not in json.loads(call_model.calls[-1]["prompt"])["section_titles"]
    assert state(db, cast["prd"]) == before
    assert db.execute(
        "select status, error_message from generation_record where prd_id = %s "
        "order by created_at desc limit 1",
        (cast["prd"],),
    ).fetchone() == ("failed", "ai_invalid_output")
    assert db.execute(
        "select count(*) from ai_proposal where prd_id = %s", (cast["prd"],)
    ).fetchone() == (0,)


def test_generation_refuses_a_prd_with_custom_sections(cast, db, service):
    for key, answer in (
        ("problem", "Students miss events"),
        ("target_users", "Students"),
        ("goals", "More turnout"),
    ):
        db.execute(
            "insert into intake_answer (prd_id, question_key, answer_text) "
            "values (%s, %s, %s)",
            (cast["prd"], key, answer),
        )
    call_model = replying({})
    with pytest.raises(ApiError) as info:
        preview.generate_preview(
            as_user(cast["owner"]),
            service,
            actor_id=cast["owner"].id,
            prd_id=cast["prd"],
            revision=2,
            call_model=call_model,
        )
    assert (info.value.status_code, info.value.code) == (409, "custom_sections_present")
    assert call_model.calls == []
    assert db.execute(
        "select count(*) from generation_record where prd_id = %s", (cast["prd"],)
    ).fetchone() == (0,)
