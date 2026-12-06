"""Custom sections in the database: comments, mentions and review decisions
may point at a custom section that exists in their version, and their events
carry its title. Saving one goes through the v2 save like any section."""

import json
import os
from pathlib import Path

import psycopg
import pytest

from conftest import org_prd, save_version

FIXTURES = (
    Path(__file__).resolve().parents[2].parent
    / "shared"
    / "fixtures"
    / "prd_document"
    / "valid"
)
if not FIXTURES.exists():  # backend container: app/shared is mounted at /shared
    FIXTURES = Path("/shared/fixtures/prd_document/valid")
CASE = json.loads((FIXTURES / "custom_sections.json").read_text(encoding="utf-8"))
DOC = CASE["document"]
BACKGROUND = "custom_1a2b3c4d"  # "Background" in the fixture
ROLLOUT = "custom_00ff00ff"  # "Rollout Plan"


@pytest.fixture
def team(make_user, make_org, db):
    """Olive owns a PRD saved with two custom sections; Rae is in the org."""
    olive, rae = make_user(), make_user()
    org = make_org(olive, rae)
    prd = org_prd(db, org, olive, "Custom PRD")
    version = save_version(db, prd, olive, json.dumps(DOC))
    return dict(olive=olive, rae=rae, org=org, prd=prd, version=version)


def post(user, prd, version, section, mentions=()):
    return user.api(
        "POST",
        f"/prds/{prd}/comments",
        json={
            "version_id": version,
            "section_type": section,
            "body": "Is this right?",
            "mentions": list(mentions),
        },
    )


def payloads(db, prd, event_type):
    return [
        row[0]
        for row in db.execute(
            "select payload from prd_event where prd_id = %s and event_type = %s "
            "order by created_at",
            (prd, event_type),
        ).fetchall()
    ]


def test_a_comment_on_a_custom_section_carries_its_title(team, db):
    r = post(team["olive"], team["prd"], team["version"], ROLLOUT)
    assert r.status_code == 201, r.text
    assert r.json()["section_type"] == ROLLOUT
    assert payloads(db, team["prd"], "comment_added") == [
        {"section_type": ROLLOUT, "section_title": "Rollout Plan"}
    ]


def test_a_mention_on_a_custom_section_carries_its_title(team, db):
    r = post(
        team["olive"], team["prd"], team["version"], BACKGROUND, [team["olive"].id]
    )
    assert r.status_code == 201, r.text
    assert payloads(db, team["prd"], "mentioned") == [
        {
            "section_type": BACKGROUND,
            "section_title": "Background",
            "user_ids": [team["olive"].id],
        }
    ]


def test_standard_sections_keep_their_payload(team, db):
    # Standard sections may be commented on whether or not the version has them.
    for section in ("problem", "goals", None):
        assert (
            post(team["olive"], team["prd"], team["version"], section).status_code
            == 201
        )
    assert payloads(db, team["prd"], "comment_added") == [
        {"section_type": "problem"},
        {"section_type": "goals"},
        {"section_type": None},
    ]


@pytest.mark.parametrize("section", ["custom_99999999", "custom_ABCDEF12", "custom_"])
def test_a_custom_section_must_be_in_the_version(team, section):
    r = post(team["olive"], team["prd"], team["version"], section)
    assert r.status_code == 422 and r.json()["code"] == "validation_error"


def test_a_removed_custom_section_takes_no_new_comments(team, db):
    assert post(team["olive"], team["prd"], team["version"], ROLLOUT).status_code == 201
    without = {
        **DOC,
        "content": [s for s in DOC["content"] if s["attrs"]["type"] != ROLLOUT],
    }
    version = save_version(db, team["prd"], team["olive"], json.dumps(without))
    r = post(team["olive"], team["prd"], version, ROLLOUT)
    assert r.status_code == 422 and r.json()["code"] == "validation_error"
    # The earlier comment stays readable.
    items = team["olive"].api("GET", f"/prds/{team['prd']}/comments").json()["items"]
    assert [c["section_type"] for c in items] == [ROLLOUT]


def test_the_table_check_allows_only_the_custom_key_shape(team, db):
    for section in ("custom_ABCDEF12", "appendix"):
        with pytest.raises(psycopg.errors.CheckViolation):
            with db.transaction():
                db.execute(
                    "insert into prd_comment (prd_id, version_id, section_type, body) "
                    "values (%s, %s, %s, 'x')",
                    (team["prd"], team["version"], section),
                )


def test_clients_cant_call_the_helpers(team):
    for fn, args in (
        ("custom_section_title", {"p_version": team["version"], "p_section": ROLLOUT}),
        ("section_payload", {"p_section": ROLLOUT, "p_title": "x"}),
    ):
        r = team["olive"].rest("POST", f"rpc/{fn}", json=args)
        assert r.status_code in (401, 403, 404), (fn, r.text)


def test_a_change_request_on_a_custom_section(team, db):
    olive, rae = team["olive"], team["rae"]
    revision = db.execute(
        "select revision from prd where id = %s", (team["prd"],)
    ).fetchone()[0]
    r = olive.api(
        "POST",
        f"/prds/{team['prd']}/reviews",
        json={
            "revision": revision,
            "version_id": team["version"],
            "reviewer_ids": [rae.id],
        },
    )
    assert r.status_code == 201, r.text
    round_id = r.json()["round"]["id"]
    r = rae.api(
        "PUT",
        f"/prds/{team['prd']}/reviews/{round_id}/decision",
        json={
            "version_id": team["version"],
            "decision": "changes_requested",
            "explanation": "Which lot?",
            "section_type": ROLLOUT,
        },
    )
    assert r.status_code == 200, r.text
    assert payloads(db, team["prd"], "changes_requested") == [
        {"round_no": 1, "section_type": ROLLOUT, "section_title": "Rollout Plan"}
    ]
    [comment] = olive.api("GET", f"/prds/{team['prd']}/comments").json()["items"]
    assert comment["section_type"] == ROLLOUT


@pytest.mark.skipif(
    os.environ.get("LOCAL_PRD_SAVE_V2", "").lower() not in ("true", "1", "on", "yes"),
    reason="the API isn't running with PRD_SAVE_V2=true",
)
def test_saving_custom_sections_through_the_api(make_user, db):
    alice = make_user()
    prd = alice.api("POST", "/prds", json={"title": "Draft"}).json()
    r = alice.api(
        "PUT", f"/prds/{prd['id']}", json={"revision": 1, "content_json": DOC}
    )
    assert r.status_code == 200, r.text
    assert r.json()["content_text"] == CASE["expect"]["content_text"]
    assert r.json()["content_json"] == DOC
    changed = db.execute(
        "select changed_sections from prd_version where prd_id = %s order by version_no desc limit 1",
        (prd["id"],),
    ).fetchone()[0]
    assert changed == [BACKGROUND, "problem", ROLLOUT, "risks"]

    renamed = json.loads(json.dumps(DOC))
    renamed["content"][2]["attrs"]["title"] = "Launch Plan"
    r = alice.api(
        "PUT", f"/prds/{prd['id']}", json={"revision": 2, "content_json": renamed}
    )
    assert r.status_code == 200, r.text
    changed = db.execute(
        "select changed_sections from prd_version where prd_id = %s order by version_no desc limit 1",
        (prd["id"],),
    ).fetchone()[0]
    assert changed == [ROLLOUT]  # a rename changes that section only

    bad = json.loads(json.dumps(DOC))
    del bad["content"][0]["attrs"]["title"]
    r = alice.api(
        "PUT", f"/prds/{prd['id']}", json={"revision": 3, "content_json": bad}
    )
    assert r.status_code == 422, r.text
