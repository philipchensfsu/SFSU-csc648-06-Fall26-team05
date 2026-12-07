# Backend API for the frontend

What the backend accepts and returns **on `develop`**, plus what open PRs will change. It replaces the API parts of
the Frontend Integration Guide v0.1 where they differ (see [Changes from the integration guide](#changes-from-the-integration-guide)).

**Keeping it current:** every backend PR that adds or changes a route updates this file in the same PR. When a PR
merges, its entry moves from [Coming in open PRs](#coming-in-open-prs) into the main reference.

## Basics

- **Base path:** `/api`. Locally the Vite dev server proxies `/api` to the backend (http://localhost:5173 → :8000);
  on Vercel it's the same domain.
- **Auth:** send the Supabase session's access token on every route except health:
  `Authorization: Bearer <access_token>`. The backend works out who the user is from the token; never send a user id
  (or, once orgs land, an org id for the caller's own org).
- **JSON** in and out. IDs are UUID strings; timestamps are ISO 8601 in UTC.
- **Unknown fields are rejected** with 422, so a typo in a field name fails loudly instead of being ignored.
- **Optimistic concurrency on PRDs:** every PRD has a `revision`. Send the revision you last loaded with each update;
  if someone saved since, you get 409 `stale_revision`. Use the `revision` from the response for your next save.

## Errors

Every error has the same shape:

```json
{ "detail": "This PRD changed since you last loaded it. Refresh and try again.", "code": "stale_revision" }
```

- `detail` is always a readable sentence you can show as-is.
- `code` is stable: branch on it, not on `detail` or the status alone.
- 422 errors also include `errors`: `[{ "loc": ["body", "title"], "msg": "...", "type": "..." }]`.

| Status | `code` | When | Suggested handling |
|---|---|---|---|
| 400 | `bad_request` | The request is understood but not allowed as sent (e.g. an unknown intake question, an invalid value) | Show `detail` |
| 400 | `invalid_cursor` | A paged list got a `cursor` it didn't issue (edited, truncated, or from another list) | Drop the cursor and load the first page again |
| 401 | `not_authenticated` | Missing, invalid or expired token | Send the user to sign in again |
| 403 | `forbidden` | Signed in but not allowed (e.g. can see a PRD but can't edit it) | Show `detail`; don't retry |
| 404 | `not_found` | Doesn't exist, **or** exists but you can't see it (same response on purpose) | Show "not found" |
| 405 | `method_not_allowed` | The path exists but not with this HTTP method | A bug in the call; fix the method |
| 409 | `stale_revision` | Someone saved the PRD after you loaded it | Reload the PRD, then let the user reapply their change |
| 409 | `conflict` | Other conflicts | Show `detail` |
| 422 | `validation_error` | Body or parameters don't match the schema (wrong type, too long, unknown field) | Show `detail`; it names the field |
| 500 | `database_error`, `internal_error` | A bug on our side | Show a generic error |
| 503 | `service_unavailable` | Supabase (database or sign-in) is unreachable or overloaded | "Try again shortly"; safe to retry |

AI routes add their own `ai_*` codes; see [Generation preview](#generation-preview-ai) for the full list.

## Health

| Route | Auth | Response |
|---|---|---|
| `GET /api/health` | none | `{"status": "ok"}` |
| `GET /api/health/db` | none | `{"status": "ok"}`, or 503 if the database is unreachable |

## Projects

A project groups a user's PRDs. Projects are private to their owner, and any signed-in user can create them.

`Project`: `{ id, name, owner_id, created_at, updated_at }`

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/projects` | `{ "name": string ≤ 200 }` | 201 `Project` | 422 |
| `GET /api/projects` | | 200 `Project[]`, most recently updated first | |
| `PUT /api/projects/{id}` | `{ "name": string ≤ 200 }` (rename) | 200 `Project` | 404, 422 |
| `DELETE /api/projects/{id}` | | 204. **Deletes the project's PRDs too.** | 404 |

## PRDs

`PRD`:

```json
{
  "id": "uuid", "title": "string", "owner_id": "uuid (the creator)", "organization_id": "uuid", "project_id": "uuid | null",
  "my_role": "owner | editor | viewer | org_admin",
  "status": "draft | in_review | final | assigned",
  "review_state": "in_review | changes_requested | approved | null",
  "content_json": { }, "content_text": "string | null",
  "doc_schema_version": 1, "revision": 3,
  "created_at": "…", "updated_at": "…"
}
```

**Who can do what.** Access comes from the person's role on that PRD, or from being an admin of the PRD's organization.
Status and the old profile role (`pm`, `engineer`, `admin`) grant nothing.

| | View | Edit (title, content, intake answers) | Delete |
|---|---|---|---|
| Owner | yes | yes | yes |
| Editor | yes | yes | no |
| Viewer | yes | no (403) | no (404) |
| Org admin (any PRD in their org) | yes | yes | yes |
| Anyone else | no (404) | no (404) | no (404) |

The creator becomes the PRD's owner, and a PRD can have several owners. Roles stop counting if the person is
deactivated in the organization. Owners and org admins invite people: see [People on a PRD](#people-on-a-prd).

Every PRD belongs to its creator's organization. `my_role` is the caller's access: their role on the PRD, or
`org_admin` when they only see it as an admin of its organization. Use it to decide which buttons to show.

`review_state` is the current [review round](#reviews)'s state, or `null` when nothing is under review (never
submitted, or the last round was superseded by an edit). Use it for badges such as "Changes requested".

| Route | Body / query | Response | Errors |
|---|---|---|---|
| `POST /api/prds` | `{ "title": string ≤ 200, "project_id": uuid \| null }` | 201 `PRD` (status `draft`, revision 1, `my_role: "owner"`), in your organization | 403 `no_organization` if the account has none; 404 if `project_id` isn't one of **your** projects; 422 |
| `GET /api/prds` | optional `?search=text` (matches title and content text); optional `?view=`: `owned` (PRDs you own), `shared` (PRDs you were invited to as editor or viewer: "Shared with me"), `needs_my_approval` (PRDs whose open round is waiting on your decision, also when another reviewer requested changes) or `waiting_for_approval` (PRDs you own with a round in review or changes requested) | 200 `PRD[]`, most recently updated first. Without `view`: every PRD you can see, which for an org admin is every PRD in the org | 422 unknown `view` |
| `GET /api/prds/{id}` | | 200 `PRD` plus `approval`, `capabilities`, `current_version`, `project`, `owners` and `changed_since_approval` (below) | 404 |
| `PUT /api/prds/{id}` | `{ "revision": int, "title"?, "content_json"?, "content_text"? }`: only the fields you send change | 200 `PRD` with the new `revision` | 404 not visible; 403 visible but not editable; 409 `stale_revision`; 422 (`status_not_allowed` if `status` is sent) |
| `DELETE /api/prds/{id}` | | 204 | 404 unless you're an owner or an org admin |

- **`approval`** (only on `GET /api/prds/{id}`) summarizes the current review round:
  `{ "round_id", "round_no", "version_id", "state", "required_count", "approved_count", "reviewers": [...] }`, where
  `reviewers` has the same shape as in a [review round](#reviews) (including each `explanation`). With nothing under
  review, the ids and `state` are `null`, the counts are `0` and `reviewers` is empty. An approved round keeps its counts.
- **`capabilities`** (only on `GET /api/prds/{id}`) says what **you** may do right now. Use it to show or hide buttons
  instead of working it out from `my_role`; the flags use the same rules the routes enforce.

  | Flag | True when |
  |---|---|
  | `can_view`, `can_comment` | always (you can see the PRD; viewers comment too) |
  | `can_edit`, `can_request_ai` | you're an owner, editor or org admin; once the PRD is approved (`final`/`assigned`), owners only |
  | `can_delete`, `can_assign` | you're an owner or org admin (`can_assign`: manage people, choose reviewers) |
  | `can_submit_review` | you're an owner or org admin, the PRD has a saved, non-empty version, and no review is open |
  | `can_approve` | you're a reviewer on the current round who hasn't decided, and the round is still on the current version |
  | `can_update_work_status` | you're an owner or org admin and the PRD is approved ([Work status](#work-status-e14)) |
  | `can_request_classification`, `can_set_routing` | you're an owner or org admin (owning team and priority, A08) |
  | `can_request_review_suggestions` | you're an **owner** (not editors or admins), the PRD has a saved v2 version, and there's at least one comment on it ([Revision suggestions](#revision-suggestions-from-review-feedback-e12)). Use this, not `can_request_ai`, for that button |

- **Detail fields** (only on `GET /api/prds/{id}`, E05):
  - `current_version`: `{ id, version_no }` of the current saved version, or `null` before the first save.
  - `project`: `{ id, name }` of the PRD's folder, or `null`. Everyone who can see the PRD gets the name, even if they
    can't open the project itself; no other PRDs in it are shown.
  - `owners`: `[{ id, name }]` of the PRD's owners (no emails). The full list of people is on the PRD's people route.
  - `changed_since_approval`: `true` when the PRD was approved before and has been edited since (waiting for approval
    again). Show a "changed since approval" banner.
  - There's no separate `/details` route: these fields, `approval` and `capabilities` are the detail read model.
- **Don't send `status` on save.** Review state changes only through the review workflow (Decision 6, #62). Both saves
  reject it with 422 `status_not_allowed`.
- `content_json` is today's v1 shape (`{ description, sections: [...] }`). The Tiptap JSON v2 format is specified in
  [`docs/prd-document-format.md`](prd-document-format.md).

**S03 save (on `develop` behind a switch, #81; off in production).** When the backend runs with `PRD_SAVE_V2=true`,
the same `PUT /api/prds/{id}` goes through the S03 save. It's on in the local Compose stack
([local-development.md](local-development.md)) and off in production until the hosted rollout.

- **Body:** `{ "revision": int, "title"?, "description"?: string | null, "content_json"?: v2 document,
  "generation_record_id"?: uuid, "option"?: 1 | 2, "confirmed_reviewer_ids"?: [uuid] }`. Only the fields you send change;
  `description: null` clears it. `confirmed_reviewer_ids` (1–50) is only for edits to an approved PRD (E09,
  below).
- **Response:** 200 `PRD`, now including `description`, with the new `revision`. The server derives `content_text`
  and keeps a version for each save that changes something. A save that changes nothing returns the PRD unchanged.
- **Errors:**
  - 422 `invalid_document`, with an `errors` list (path and code per problem), for a document that isn't v2,
    including today's v1 shape;
  - 422 `invalid_title` / `invalid_description`;
  - 422 `status_not_allowed` if `status` is sent; 422 for `content_text` (the server derives it);
  - 403 viewer; 404 not visible; 409 `stale_revision`;
  - E09 (approved PRDs and reviews): see **Saving during or after a review** below.
- **Accepting an AI proposal (A05):** send the proposal's `generation_record_id` with the save, plus the title,
  description and `content_json` the person kept (edited or not), and `revision` = the preview's `base_revision`.
  - Sections accepted exactly as proposed get the `ai_generated` mark (the editor's AI highlight); edited sections
    don't. The version records the save as AI-assisted either way.
  - A proposal can be used once, by the person who asked for it, at the revision it was made for. Resending the same
    acceptance after a lost response returns the saved PRD instead of an error.
  - Errors: 409 `proposal_unavailable` (already used, expired, or not yours: discard the preview); 409
    `stale_revision` (the PRD changed since the preview: generate again); 422 `invalid_generation_record` (the
    document carries an `ai_generated` mark the server didn't add); 422 `unsupported_proposal` (this kind of AI
    proposal can't be accepted through the save yet: discard it). Whole drafts from Generate, section edits
    and review suggestions are accepted.
  - **Alternatives** ([feature 09](#alternative-proposals-from-review-feedback-feature-09)): also send `option`, the
    number of the option the person chose. Without it: 422 `option_required`. `option` without
    `generation_record_id` is 422 `validation_error`.

**Saving during or after a review (E09, Decision 9).** Title, description and content edits interact with
[reviews](#reviews):

| PRD state when you save | What happens | Response |
|---|---|---|
| `draft`, or no open round | A normal save | 200 `PRD` |
| A round is open (`in_review` or `changes_requested`) | The round is superseded and continues on the new version with the same reviewers, all back to pending. The PRD stays `in_review`. If no reviewer can still take part, or the save empties the document, the PRD goes back to `draft` | 200 `PRD` (check `status`) |
| Approved (`final` or `assigned`), sent **without** `confirmed_reviewer_ids` | Nothing is saved | 409 `reapproval_required` |
| Approved, sent **with** `confirmed_reviewer_ids` by an **owner** | Saved; the approved round is superseded and a new round starts with the confirmed reviewers. The PRD goes to `in_review` | 200 `PRD` (`status: "in_review"`) |
| Approved, saved by an editor or org admin (not an owner) | Nothing is saved | 403 `owner_required` |

- **The edit modal (approved PRDs):** on 409 `reapproval_required`, keep the edits and show the modal "Your edits need
  new approval". Prefill it with the reviewers of the latest round (`GET /api/prds/{id}/reviews`, first item). The
  owner can add or remove people, then **Apply edits** resends the same save with `confirmed_reviewer_ids`.
  **Discard** drops the edits; nothing is saved.
- Reviewer list errors (the same codes as submitting a review): 422 `validation_error` (empty list),
  `not_in_organization`, `owner_cannot_review`, and
  `empty_prd` (an approved PRD can't be resubmitted empty). 422 `confirmed_reviewers_not_allowed` if you send a list
  for a PRD that isn't approved.
- **Notifications:** an edit during a review notifies everyone who had approved or requested changes (`superseded`).
  Reviewers who hadn't decided get nothing new. An approved PRD's new round notifies the confirmed reviewers
  (`submitted`, `resubmitted: true`). Each save records one event.
- A save that changes nothing never needs a reviewer list and never touches the review.

### Version history (S04)

Read-only history of a PRD's saves. Every save that changes the title, description or document keeps a
permanent snapshot (since the S03 save core). There's no restore; don't show a Restore control.

| Route | Query | Response | Errors |
|---|---|---|---|
| `GET /api/prds/{id}/versions` | `limit` (1–100, default 25), `cursor` | 200 `{ items: [Version], next_cursor }`, newest first | 404 if you can't see the PRD; 400 `invalid_cursor` (start again without one); 422 bad `limit` |
| `GET /api/prds/{id}/versions/{version_id}` | | 200 `Version` plus `title`, `description`, `content_json`, `doc_schema_version`, `generation_record_id` | 404 if you can't see the PRD, or the version isn't one of **this** PRD's |

`Version`: `{ id, version_no, saved_revision, actor: { id, name } | null, origin, created_at, changed_sections, change_summary }`

- **Pages:** send `next_cursor` back as `cursor` for the next page; it's `null` on the last page. Cursors are opaque.
  Pages are stable: a save made while you page doesn't shift them.
- **`origin`:** `pm_edit`, `ai_generated` (an accepted AI proposal, saved by `actor`) or `checkpoint`.
- **`actor`:** `null` for the checkpoint that kept content saved before history existed, and for people whose account
  was deleted. `name` can be `null` if they never set one.
- **`changed_sections`:** section types whose content changed. `change_summary` is a short line such as "Edited title,
  problem" (wording may still change).
- **Who can see it:** anyone who can view the PRD (owner, editor, viewer, org admin), the same as the PRD itself.

### Work status (E14)

`work_status` on every PRD: `not_started` (default), `in_progress` or `done`. It tracks work on an **approved** PRD
and is separate from review state. Changing it doesn't change the revision, make a version or reset a review.

| Route | Body | Response | Errors |
|---|---|---|---|
| `PUT /api/prds/{id}/work-status` | `{ "from": status, "to": status }`: `from` is the status you last saw | 200 `PRD` plus `can_update_work_status` and `changed_since_approval` | 404; 403 `forbidden`; 409 `not_approved` (the PRD isn't `final`/`assigned`); 409 `stale_work_status` (someone changed it: reload); 422 `invalid_transition`; 422 `validation_error` (unknown status) |

- **Who (M3):** the PRD's **owners and org admins**. Decided by Vineela and Marco on 2026-10-31: v1.2 also lets
  assigned implementers change it, but implementer assignments are deferred, so editors, viewers and reviewers get 403.
- **Allowed changes:** not started → in progress, in progress → done, done → in progress (reopen).
- **Only while approved.** When an approved PRD is edited and goes back to review (E09), its work status is kept but
  frozen until the new round is approved. `changed_since_approval: true` means it was approved before and has been
  edited since: show a "changed since approval" banner.
- Moving to `done` notifies the PRD's owners (`work_status_changed`, payload `{ from, to, status }`), except the
  person who changed it. Other changes are recorded without notifications.
- Clients can't write `work_status` through other routes or the Data API.

### People on a PRD

Owners and org admins invite people from the PRD's organization, change their roles and remove them. Anyone on a
PRD can see who's on it and can leave it. A PRD always keeps at least one owner.

`PRDMember`: `{ "user_id": "uuid", "name": "string | null", "role": "owner | editor | viewer", "granted_by": "uuid | null", "added_at": "…" }`

| Route | Body | Response | Errors |
|---|---|---|---|
| `GET /api/prds/{id}/members` | | 200 `PRDMember[]`, in the order they were added (the creator first) | 404 if you can't see the PRD |
| `PUT /api/prds/{id}/members/{user_id}` | `{ "role": "owner" \| "editor" \| "viewer" }` | 200 `PRDMember[]` (the updated list): adds the person, or changes their role | 404 can't see the PRD; 403 `forbidden` not an owner or org admin; 422 `not_in_organization` (not an active member of the PRD's org); 422 `validation_error` unknown role; 409 `owner_required` (demoting the last owner) |
| `DELETE /api/prds/{id}/members/{user_id}` | | 204, also when the person wasn't on it | 404; 403 removing someone else without managing the PRD; 409 `owner_required` (the last owner) |
| `POST /api/prds/{id}/members/teams` | `{ "team_id": "uuid", "role": "editor" \| "viewer" }` | 200 `{ "added": PRDMember[], "skipped": PRDMember[], "members": PRDMember[] }` | 404 can't see the PRD; 403 `forbidden` not an owner or org admin; 422 `team_not_found` (not an active team in the PRD's org); 422 `validation_error` (`owner` or an unknown role) |

- To leave a PRD, `DELETE` with your own `user_id`. Afterwards it's 404 for you unless you're an org admin.
- An owner who demotes themselves loses the right to manage people straight away.
- Pick invitees from the [organization directory](#organization-directory) (`members[].user_id`).
- Inviting someone or changing their role sends them a [notification](#notifications); removing someone doesn't.
  Setting a role someone already has changes nothing.
- **Adding a team** adds the team's active members as individual people, once: someone who joins the team later
  isn't added, and everyone added is managed one by one afterwards. Teams can be added as editors or viewers, not
  owners. People already on the PRD are `skipped` and keep their role (never downgraded or upgraded); `members` is
  the full list afterwards. Show "Added 3, 1 already on it". Pick teams from the
  [organization directory](#organization-directory). The people added get one `team_added`
  [notification](#notifications) each; if nobody was added, nothing is recorded.
- Removing a reviewer who hasn't decided on the open round (and isn't an org admin, so can't see the PRD any more)
  drops their review slot, as [deactivating a reviewer](#managing-members-admins) does.

### AI-recommended teams (feature 08(b))

**Proposed contract (PR #166; builds on #159, which is on `develop`).** The AI suggests up to three of the
organization's teams to add to a PRD, each with a reason. Nothing changes until an owner or org admin picks which
ones to add, each as editors or viewers. Picked teams are added exactly like **Adding a team** above: a snapshot,
nobody already on the PRD changes role, one `team_added` event per team. This is separate from the single
[owning team and priority](#owning-team-and-priority-a08) suggestion, which is unchanged.

| Method and path | Body | Response | Who |
|---|---|---|---|
| `POST /api/prds/{id}/members/team-recommendations` | `{ "revision": int }` | 200 `{ recommendation: { id, teams: [TeamPick] }, base_revision, generation_record_id }`. A preview: nothing on the PRD changes | Owners and org admins |
| `PUT /api/prds/{id}/members/team-recommendations/{recommendation_id}/decision` | `{ "decision": "accepted", "teams": [ { "team_id", "role": "editor" \| "viewer" } ] }` (1–3 of the recommended teams) or `{ "decision": "rejected" }` | 200 `{ status, results: [ { team_id, role, added: PRDMember[], skipped: PRDMember[] } ], members: PRDMember[] }` (`results` is empty for a rejection) | Owners and org admins, checked again here |

`TeamPick` is `{ team_id, name, department, reason, active_members, new_members }`. `new_members` is how many of
its active members aren't on the PRD yet; only teams that would add someone are offered.

```json
{
  "recommendation": {
    "id": "8f1e…",
    "teams": [
      { "team_id": "2c4a…", "name": "Platform", "department": "Engineering", "active_members": 4, "new_members": 4,
        "reason": "The PRD moves checkout to the new payments service that Platform runs." },
      { "team_id": "71b0…", "name": "Growth", "department": "Product", "active_members": 3, "new_members": 2,
        "reason": "The success metrics are conversion targets Growth tracks." }
    ]
  },
  "base_revision": 7,
  "generation_record_id": "c93d…"
}
```

- **Show** each team with its `reason` (plain text) and "adds N people" from `new_members`, with a checkbox and an
  editor/viewer choice per team. Viewer is the safer default. Accept sends only the checked teams; "Not now" rejects.
- **Accepting** adds the checked teams in one step: all of them or none. Editors are added first, so someone in two
  checked teams gets the higher role. People already on the PRD are in `skipped` with their role unchanged (never
  downgraded). Show "Added 5, 2 already on it", and refresh the people list from `members`.
- **Decided once:** a second decision (or another owner deciding at the same time) gets 409
  `recommendation_unavailable`. Ask for a new recommendation instead.
- **Rechecked at accept time:** the caller must still be an owner or an org admin and an active member of the
  PRD's org (403 `forbidden`; 404 if they've left the org and can no longer see the PRD). Each team must still be an
  active team of the PRD's org (422 `team_not_found`: a team was archived since; nothing was added). People who
  left the org since the recommendation aren't added. Any failure adds nobody and leaves the recommendation open.
- **Content edits don't invalidate it.** A recommendation stays acceptable after the PRD is saved (membership isn't
  content). It keeps the revision it was made from as `base_revision`. When that's lower than the PRD's current
  `revision` (from the PRD you already have loaded), show a note such as "Suggested before the latest edits
  (version {base_revision})" and still allow accepting. Asking again gives a fresh one for the current version.
- **Not listed anywhere else:** the recommendation lives in the POST response. If the panel is closed or the page
  reloads, it's just not shown; ask again. An undecided one changes nothing.
- **Errors on request, in the order they're checked:** 404; 403 `forbidden` (editors, viewers); 409
  `stale_revision` (the `revision` sent isn't the PRD's current one: reload); 422 `needs_content` (save something
  first); 422 `no_eligible_teams` (every team member is already on the PRD, or there are no teams). Only then come
  the shared AI codes (`ai_disabled`, `ai_cooldown`, `ai_busy`, then `ai_invalid_output`, `ai_provider_error`, …).
  So with AI switched off, a PRD with no content still gets `needs_content`, not `ai_disabled`. None of these use
  AI quota.
- **A save while the AI is working** doesn't fail the request. The recommendation comes back with the
  `base_revision` whose content the AI read, which is now older than the PRD's `revision`, so show the "Suggested
  before the latest edits" note above.
- **Errors on decide:** 404; 403 `forbidden`; 409 `recommendation_unavailable`; 422 `team_not_recommended` (a team
  that wasn't in this recommendation); 422 `team_not_found`; 422 `validation_error` (accepting without teams,
  rejecting with teams, a team twice, or `owner` as the role).
- **Button flag:** `capabilities.can_assign` (owner or org admin, the same rule as adding people or a team). There's
  no separate AI flag: when AI is off, the request returns `ai_disabled` once the checks above pass.
- **Usage records:** each request is one `generation_record` with trigger `classification` (the same AI usage
  bucket as the owning-team suggestion) and prompt version `prd-team-recommend-v1`, which is how the two are told
  apart. The saved recommendation points at its record through `generation_record_id`.
- **Needs** #159 (`add_team_to_prd`, on `develop`) and the `20261118220955_team_recommendations` migration.

### Comments

Flat comments on a PRD's saved version. Anyone who can view the PRD (owners, editors, viewers, org admins) can read
and post them. New comments go on the PRD's **current** version; older comments stay readable and carry their
`version_no` for a "v2" label. Comments can @mention people. No replies, edits or deletes. Comments never change the PRD, its revision or
its review.

`Comment`:

```json
{
  "id": "uuid", "prd_id": "uuid", "version_id": "uuid", "version_no": 3, "section_type": "goals | null",
  "author": { "id": "uuid | null", "name": "string | null", "department": "string | null" },
  "body": "plain text", "mentions": [{ "id": "uuid", "name": "string | null" }], "created_at": "…"
}
```

| Route | Body | Response | Errors |
|---|---|---|---|
| `GET /api/prds/{id}/comments?version_id=&limit=25&cursor=` | | 200 `{ "items": Comment[], "next_cursor": "string \| null" }`, **oldest first**; without `version_id`, every version's comments | 404 if you can't see the PRD; 400 `invalid_cursor` |
| `POST /api/prds/{id}/comments` | `{ "version_id": "uuid", "section_type": null \| "<section type>", "body": "1–5,000 chars", "mentions"?: ["user_id", …] }` | 201 `Comment` | 404; 409 `no_saved_version` (the PRD has never been saved: disable the comment box); 409 `stale_version` (someone saved since: reload, keep the draft, post again); 422 `validation_error` (blank or too-long body, unknown section, more than 20 mentions); 422 `mention_without_access` (someone mentioned can't see the PRD: nothing is posted) |

- Send the `current_version.id` from `GET /api/prds/{id}` as `version_id`.
- `section_type` is one of the nine section types in [`prd-document-format.md`](prd-document-format.md), or `null`
  for the whole PRD.
- **`body` is plain text: escape it when rendering**, and keep line breaks.
- `author.name` and `author.department` are frozen when the comment is posted, so later renames or department
  moves don't change them.
- Posting notifies the PRD's owners and editors (`comment_added`, with `comment_id` and `version_id` set). Inbox
  `payload`: `{ section_type }`, plus `mentioned_user_ids` when the comment mentions anyone.
- **Mentions:** send the ids of the people mentioned in `mentions` (up to 20; duplicates are ignored). Only people
  who can see the PRD can be mentioned: offer the PRD's people (`GET /api/prds/{id}/members`); org admins can also be
  mentioned. Anyone else rejects the comment with 422 `mention_without_access`; mentioning never gives access.
  - Each mentioned person gets one `mentioned` notification straight away (never batched), **instead of** the
    `comment_added` one. Mentioning yourself notifies no one.
  - `mentions[].name` is frozen when the comment is posted, like `author.name`. The body is still plain text: put
    "@Name" in it for display and highlight it by matching `mentions` names.

### Reviews

An owner (or org admin) submits the PRD's current saved version to reviewers they pick from the org. That opens a
numbered **review round** tied to that version and moves the PRD to `in_review`. Each reviewer then approves or
requests changes; when everyone has approved, the PRD becomes `final`.

`ReviewRound`:

```json
{
  "id": "uuid", "prd_id": "uuid", "round_no": 1, "version_id": "uuid", "version_no": 3,
  "state": "in_review | changes_requested | approved | superseded", "owner_review_allowed": false,
  "submitted_by": "uuid | null", "submitted_at": "…", "completed_at": "… | null",
  "reviewers": [{ "user_id": "uuid", "name": "string | null", "department": "string | null",
                  "state": "pending | approved | changes_requested", "decided_at": "… | null",
                  "explanation": "string | null", "comment_id": "uuid | null" }],
  "removed_reviewers": [{ "user_id": "uuid | null", "name": "string | null", "department": "string | null",
                          "reason": "removed | replaced | reviewer_deactivated | reviewer_removed",
                          "replaced_by": "uuid | null", "removed_by": "uuid | null", "removed_at": "…" }]
}
```

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/prds/{id}/reviews` | `{ "revision": int, "version_id": "uuid", "reviewer_ids": ["uuid", …] }` (1–50) | 201 `{ "round": ReviewRound, "revision": int, "status": "in_review" }` | 404; 403 not an owner or org admin; 409 `stale_revision`, `stale_version`, `no_saved_version`, `review_in_progress`; 422 `empty_prd`, `not_in_organization`, `owner_cannot_review`, `validation_error` (no reviewers) |
| `GET /api/prds/{id}/reviews?limit=25&cursor=` | | 200 `{ "items": ReviewRound[], "next_cursor": … }`, newest first, superseded rounds included | 404; 400 `invalid_cursor` |
| `POST /api/prds/{id}/reviews/{round_id}/reviewers/{user_id}/replace` | `{ "reviewer_id": "uuid" }` | 200 `{ "round": ReviewRound, "revision": int, "status": … }` | 404 can't see the PRD, the round, or that reviewer on it; 403 not an owner or org admin; 409 `round_not_open`, `reviewer_already_decided`, `already_a_reviewer`; 422 `not_in_organization`, `owner_cannot_review` |
| `DELETE /api/prds/{id}/reviews/{round_id}/reviewers/{user_id}` | | 200 `{ "round": ReviewRound, "revision": int, "status": "in_review" \| "final" }` | as replace, plus 409 `last_reviewer` (replace them instead) |
| `PUT /api/prds/{id}/reviews/{round_id}/decision` | `{ "version_id": "uuid", "decision": "approved" \| "changes_requested", "explanation"?: "string", "section_type"?: null \| "<section type>" }` | 200 `{ "round": ReviewRound, "revision": int, "status": "in_review" \| "final" }` | 404 can't see the PRD or round; 403 not a reviewer on it, or `owner_cannot_review`; 409 `stale_version` (the PRD changed since submission), `round_not_current`, `decision_already_made`; 422 `validation_error` (no explanation for changes, over 5,000 characters, unknown section) |

- Send the `revision` and `current_version.id` of the PRD you loaded (`GET /api/prds/{id}`).
- Pick reviewers from the [organization directory](#organization-directory). Reviewers who aren't on the PRD yet
  are added as **viewers**, so they can read and comment. Each reviewer gets a `submitted` notification.
- **Owners can't review their own PRD**, unless the PRD's owners are everyone in the org (`owner_review_allowed`
  is then `true`, and stays so for that round even if someone joins later).
- One round at a time: while a round is `in_review`, `changes_requested` or `approved`, submitting again is 409
  `review_in_progress`.
- **Edits during a review** (with Marco's E09): saving a new version supersedes the round and starts a new one on the
  new version with the same reviewers, all back to pending; the PRD stays `in_review`. Reviewers who had decided get a
  `superseded` notification. The old round keeps its decisions and explanations, so show superseded rounds as history
  (`GET .../reviews`). Reviewers who left are dropped; if none remain, or the PRD is emptied, it goes back to `draft`.
  Edits to an approved PRD are owner-only and go through a modal to confirm the reviewers. Request and response
  details: [Saving during or after a review](#prds).
- The reviewer list is set when the round starts. Names and departments are as of submission. It changes only for
  reviewers who **haven't decided yet**; decisions already made always stay:
  - **Owners and org admins replace or remove them** on an open round (`in_review` or `changes_requested`). A
    replacement starts pending (added as a viewer if needed, same rules as submitting). The last reviewer can only be
    replaced. If removing someone leaves only approvals on an `in_review` round, the round is approved and the PRD
    becomes `final`.
  - **A reviewer who loses access** (deactivated, or removed from the PRD) is dropped automatically, as before.
  - Either way they move to `removed_reviewers` with the `reason`, so show them as history. `removed_by` is `null`
    when the system dropped them.
  - A replace or remove sends a `reviewer_changed` notification to the removed and the added reviewer
    (`payload`: `{ round_no, removed_reviewer_id, added_reviewer_id }`).
- **Deciding:** send the round's `version_id`. **Requesting changes needs an `explanation`**; it's saved as a comment
  on that version (optionally on one section) and shown as the reviewer's `explanation`. An approval can carry an
  optional note the same way.
- One decision per reviewer per round. Sending the same decision again (same explanation) returns 200 and changes
  nothing, so retries are safe; a different decision is 409 `decision_already_made`.
- The last approval makes the round `approved` and the PRD `final`. One change request makes the round
  `changes_requested` (the PRD stays `in_review`); the others can still decide, but the round can't be approved.
  The owner edits and resubmits once the round is superseded (E09).
- Notifications: each approval or change request notifies the owners (`approved`, `changes_requested`). The last
  approval sends a single `round_approved` to the owners and reviewers instead. A change request doesn't also send
  a `comment_added`.

### Activity (E13)

A PRD's activity feed: one event per change (saves, people added or removed, comments, review steps, work status).
Anyone who can view the PRD can read it. Events are never edited or deleted.

`Event`:

```json
{
  "id": "uuid", "type": "member_added",
  "actor": { "id": "uuid | null", "name": "string | null" },
  "summary": "Olive Owner added Ben Lee as an editor",
  "payload": { "user_id": "uuid", "role": "editor" },
  "version_id": "uuid | null", "round_id": "uuid | null", "comment_id": "uuid | null",
  "created_at": "…"
}
```

| Route | Body | Response | Errors |
|---|---|---|---|
| `GET /api/prds/{id}/events?type=&limit=25&cursor=` | | 200 `{ "items": Event[], "next_cursor": "string \| null" }`, **newest first** | 404 if you can't see the PRD; 400 `invalid_cursor`; 422 `validation_error` (unknown `type`) |

- **`summary`** is a full sentence that starts with the actor's name: show it as is, with `created_at`. People it
  mentions (an invited person, a removed reviewer) use their current name, or "a former member".
- **`actor`** is who acted, with their name **when it happened**. It's `null` for system actions (e.g. a round that
  ended because a reviewer was deactivated; the summary says why). `actor.id` is `null` once the account is deleted,
  and the name is kept.
- **`type`** filters the feed; repeat it for several (`?type=approved&type=changes_requested`). Types: `created`,
  `version_saved`, `ai_applied`, `member_added`, `member_role_changed`, `member_removed`, `comment_added`,
  `team_added`, `mentioned`, `submitted`, `approved`, `changes_requested`, `round_approved`, `superseded`,
  `reviewer_changed`,
  `work_status_changed`. Show any
  other type you don't recognise with its `summary`; new types will be added. Nothing records `created` yet, so
  the feed has no "created the PRD" line: show the PRD's own `created_at` for that.
- **`payload`** is the same as the inbox's (see [Notifications](#notifications)); use `version_id`, `round_id` and
  `comment_id` for links.

## Reports (feature 10)

Numbers and recent activity across **the PRDs you can see**: your own PRDs, or every PRD in the org for an org admin.

| Route | Query | Response | Errors |
|---|---|---|---|
| `GET /api/reports/progress` | `team_id`, `project_id`, `owner_id` (all optional), `activity_limit` (1–50, default 20) | 200 `ProgressReport` | 422 bad id or limit |

`ProgressReport`:

```json
{
  "total": 3,
  "by_status": { "draft": 1, "in_review": 1, "final": 1 },
  "by_work_status": { "not_started": 3 },
  "by_priority": { "high": 1, "none": 2 },
  "by_owner": [{ "owner": { "id": "uuid", "name": "Olive Owner" }, "total": 2, "by_status": { "draft": 1, "final": 1 } }],
  "by_team": [{ "team": { "id": "uuid", "name": "Growth" } | null, "total": 1, "by_status": { "draft": 1 } }],
  "activity": [Event + { "prd_id": "uuid", "prd_title": "Alpha" }]
}
```

- **Filters:** `team_id` is the PRD's owning team; `owner_id` keeps PRDs that person owns; `project_id` is the
  folder. They combine.
- **Counts** list only values that occur (a missing key is 0). `by_priority` uses `"none"` for PRDs without one.
  A PRD with several owners counts once for each in `by_owner`. `by_team` has one `team: null` row for PRDs without
  an owning team. Both lists are sorted by `total`, largest first.
- **`activity`** is the newest events across those PRDs, in the [activity feed's](#activity-e13) `Event` shape
  plus the PRD's id and title.
- **No "overdue":** PRDs have no target dates or milestones, and none are planned.

## Intake answers

The interview answers for a PRD, one per question.

`IntakeAnswer`: `{ question_key, answer_text, skipped, answered_at }`

Question keys: `problem`, `target_users`, `goals`, `scope`, `constraints`, `success_metrics`, `notes`.

| Route | Body | Response | Errors |
|---|---|---|---|
| `GET /api/prds/{id}/intake` | | 200 `IntakeAnswer[]` (empty if the PRD isn't visible) | |
| `PUT /api/prds/{id}/intake/{question_key}` | `{ "answer_text": string ≤ 5000, "skipped": bool }` | 200 `IntakeAnswer` (saving again overwrites) | 400 unknown question key; 422 |

## Organizations

**One organization per account.** A normal sign-up names an org and becomes its admin; members join with the org's
code from a "member sign-up" tab. Someone in two orgs uses two accounts. Orgs start with no departments or teams.
The backend finds the caller's org from their token, so routes for your own org never need an org id from you.

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/organizations` | `{ "name": string, 1–200 }` | 201 `{ organization_id }`; caller becomes **admin** | 409 `already_in_organization`; 422 |
| `GET /api/me` | | 200 `{ id, email, full_name, organization }` | |

`organization` in `GET /api/me` is `{ organization_id, name, access_role: "admin" | "member" }`, or **`null`** when the
account has no organization yet: show the "Create your organization" step. Call it after sign-in to decide which
screens to show (admin screens only for `access_role: "admin"`).

### Joining with a code

Each org has a join code that only its admins can see. A member sign-up: create the account, then send the code.

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/organizations/join` | `{ "code": "K7QX-M2PA-9DZR" }` (any case; dashes and spaces optional) | 200 `{ organization_id }`; caller becomes a **member** with no department or team | 404 `invalid_join_code`; 403 `membership_inactive` (deactivated there: ask an admin); 409 `already_in_organization` |
| `GET /api/organizations/{id}/join-code` | | 200 `{ join_code }` (admins only) | 403 members; 404 others |
| `POST /api/organizations/{id}/join-code` | | 200 `{ join_code }`: a **new** code; the old one stops working | 403 members; 404 others |

Reading `organization` straight from Supabase (not through these routes): name the columns, e.g.
`select=id,name`. `select *` fails with 401/403, because clients can't read the `join_code` column.

## Organization directory

Everything the org chart needs in one call. Only active members of the organization can read it.

| Route | Response | Errors |
|---|---|---|
| `GET /api/organizations/{id}/directory` | 200 `{ organization, departments, teams, members }` | 404 if you're not an active member (or it doesn't exist) |

```json
{
  "organization": { "id": "uuid", "name": "Acme" },
  "departments": [ { "id": "uuid", "name": "Product", "head_id": "uuid | null", "archived": false } ],
  "teams": [ { "id": "uuid", "name": "Growth", "department_id": "uuid | null", "lead_id": "uuid | null", "archived": false } ],
  "members": [ {
    "user_id": "uuid", "name": "Ben PM (or null)", "email": "only for admins, else null",
    "department_id": "uuid | null", "team_ids": ["uuid"],
    "access_role": "admin | member", "manager_id": "uuid | null", "title": "string | null"
  } ]
}
```

Members are active members only, sorted by name. Archived departments and teams are included with `archived: true`
so the chart can grey them out.

### Managing departments and teams (admins)

Org admins build the structure their organization uses; it's all optional. Nothing is deleted: archiving replaces
deletion, and archived units stay in the directory with `archived: true`. Responses use the directory's
`department` and `team` shapes.

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/organizations/{id}/departments` | `{ "name": "1–100 chars" }` | 201 department | 409 `name_taken` |
| `PATCH /api/organizations/{id}/departments/{dept_id}` | any of `{ "name", "head_id": uuid \| null, "archived": bool }` | 200 department | 404; 409 `name_taken`, `department_not_empty`; 422 `head_not_in_department`, `not_in_organization` |
| `POST /api/organizations/{id}/teams` | `{ "name": "1–100 chars", "department_id": uuid \| null }` | 201 team | 409 `name_taken`; 422 `not_in_organization` |
| `PATCH /api/organizations/{id}/teams/{team_id}` | any of `{ "name", "department_id": uuid \| null, "lead_id": uuid \| null, "archived": bool }` | 200 team | 404; 409 `name_taken`, `team_not_empty`; 422 `lead_not_in_team`, `not_in_organization` |
| `PUT /api/organizations/{id}/teams/{team_id}/members/{user_id}` | | 204, also if already on it | 404; 409 `team_archived`; 422 `not_in_organization` (not an active member) |
| `DELETE /api/organizations/{id}/teams/{team_id}/members/{user_id}` | | 204, also if not on it | 404; 422 `lead_not_in_team` (clear or change the lead first) |

All routes: 404 if you're not an active member of the organization, 403 if you're a member but not an admin.

- **Only the fields you send change.** Send `null` to clear a head, lead or department.
- **Names** are trimmed and unique among *active* departments (and among active teams), ignoring case; an archived
  unit's name can be reused.
- **Heads and leads:** a department head must be an active member *of that department*, and a team lead must be on
  the team. Move the person in first. Member department changes come with E02 part 2.
- **Archiving** needs the unit to be empty: a department with active members or active teams, or a team with active
  members, is 409 until they're moved out. Archived teams take no new members.
- Team membership never changes anyone's org role or access to PRDs.

### Managing members (admins)

`PATCH /api/organizations/{id}/members/{user_id}` changes one member. Send only what changes; `null` clears
`department_id`, `manager_id` or `title`.

| Body field | Notes |
|---|---|
| `access_role` | `"member"` or `"admin"` (not `null`) |
| `department_id` | a department of this organization (not archived), or `null` |
| `manager_id` | an active member of this organization, or `null`; no loops |
| `title` | up to 100 characters; `""` or `null` clears it |
| `active` | `false` deactivates, `true` reactivates (not `null`) |
| `replacement_manager_id` | only when deactivating someone who manages people: their new manager, or `null` for none |
| `transfer_owner_to` | only when deactivating the only owner of some PRDs: an active member who becomes their owner |

Response: 200 `{ "user_id", "active", "access_role", "department_id", "manager_id", "title" }`.

| Status | `code` | When |
|---|---|---|
| 404 | `not_found` | You're not an active member of the organization, or the person isn't in it |
| 403 | `forbidden` | You're a member but not an admin |
| 409 | `last_admin` | Demoting or deactivating the organization's last active admin. Make someone else an admin first |
| 409 | `has_direct_reports` | Deactivating someone who manages people without `replacement_manager_id`; the body lists them in `reports` (user ids) |
| 409 | `owns_prds` | Deactivating the only owner of some PRDs without `transfer_owner_to`; the body lists them in `prds` (`[{ prd_id, title }]`) |
| 409 | `active_elsewhere` | Reactivating someone who is now active in another organization (one per account) |
| 409 | `department_not_empty`-style directory codes | e.g. moving someone into an archived department |
| 422 | `manager_cycle`, `manager_inactive`, `not_in_organization`, `head_not_in_department` | Reporting lines would loop; the manager or replacement isn't an active member here; moving a department head out of their department |
| 422 | `validation_error` | Unknown field, bad role, title too long |

- **Deactivating** removes the person's access to every PRD in the organization at once (their roles stay, and come
  back if they're reactivated). Their department-head and team-lead positions are cleared. Show the `reports` or
  `prds` lists from a 409 so the admin can choose, then send the request again with the choice.
- New owners from `transfer_owner_to` are recorded like a role change on each PRD.
- **Deactivating a reviewer** drops their *undecided* review slots on open rounds (decisions they already made stay).
  A round left with only approvals completes (the PRD becomes `final`, `round_approved` notifies owners and
  reviewers); a round left with no reviewers is superseded, the PRD goes back to `draft` and the owners get a
  `superseded` notification. Both are system events: `actor_name` is `null`, and the payload has
  `reason: "reviewer_deactivated"` and `removed_reviewer_id`. Removing a reviewer from the PRD does the same with
  `reason: "reviewer_removed"`.
- The organization always keeps at least one active admin, even when two admins change each other at once.

## Generation preview (AI)

`POST /api/prds/{id}/generate` drafts a whole PRD from its interview answers with Gemini. **It's a preview: nothing is
saved.** The user accepts it through the normal save (`generation_record_id` on `PUT`, see the S03 save); rejecting means
discarding it.

| Body | Response | Who |
|---|---|---|
| `{ "revision": int }`: the revision you last loaded | 200 `{ proposal: { title, description, content_json, doc_schema_version: 2, sources: [] }, base_revision, generation_record_id }` | Can edit the PRD; **owners only once it's approved** (`final`/`assigned`), the same as the save |

- **Needs** answers to `problem`, `target_users` and `goals`. It uses the title, the description, all seven
  answers and the PRD's saved AI context (decisions, constraints, open questions, summary).
- `content_json` is a v2 document with all nine sections ([prd-document-format.md](prd-document-format.md)).
  `sources` is always empty for now.
- Keep `generation_record_id`: send it with the save that accepts the draft, so the server knows this content came
  from the AI.
- **No streaming:** show a waiting state. A slow generation can still fail with 502/503; offer a retry.
- **Custom sections:** a draft replaces the whole document and only has the nine standard sections, so a PRD with
  custom sections is refused (409 `custom_sections_present`) before any AI quota is used. Offer the chat's AI
  revisions instead. Standard sections someone removed don't block it.

| Status | `code` | When | Suggested handling |
|---|---|---|---|
| 404 | `not_found` | You can't see the PRD | Show "not found" |
| 403 | `forbidden` | You can view the PRD but not edit it | Hide Generate for viewers |
| 403 | `owner_required` | The PRD is approved and you aren't an owner | Hide Generate (`capabilities.can_request_ai` is false) |
| 409 | `stale_revision` | The PRD was saved after you loaded it, or while the draft was being written | Reload, then generate again |
| 409 | `custom_sections_present` | The PRD has custom sections, which a generated draft would drop | Hide or disable Generate on that PRD; use AI revisions |
| 409 | `intake_changed` | The interview answers changed while the draft was being written | Show the message and a **Generate again** button. Keep this separate from `stale_revision` |
| 422 | `intake_incomplete` | `problem`, `target_users` or `goals` is unanswered | Send the user back to the interview |
| 422 | `invalid_context` | The PRD's saved AI context is malformed | Show `detail` |
| 422 | `validation_error` | Bad body (missing or non-positive `revision`, unknown field) | Show `detail` |
| 429 | `ai_cooldown`, `ai_busy` | Per-user AI limits; the body and the `Retry-After` header include `retry_after` (seconds) | Disable AI actions until then |
| 429 | `ai_disabled` | AI is switched off | Hide AI actions; manual editing works |
| 429 | `ai_provider_rate_limited` | Gemini refused for a rate limit, spending cap or daily quota | "Try again later" |
| 502 | `ai_provider_error`, `ai_invalid_output` | Gemini failed or returned an unusable draft | Offer a retry |
| 503 | `ai_unavailable`, `ai_budget_exhausted` | AI isn't configured or is out of quota | Keep manual editing |

## PRD chat (AI)

`POST /api/prds/{id}/ai/chat` answers questions about one PRD. **Answers only: it never changes the PRD.** To turn
the conversation into proposed changes, use [AI revisions from the chat](#ai-revisions-from-the-chat).

| Body | Response | Who |
|---|---|---|
| `{ "revision": int, "message": "1–2000 chars", "history": [ { "role": "user" \| "assistant", "content": "1–8000 chars" } ] }` (at most 20 history items) | 200 `{ kind: "answer" \| "blocked" \| "clarification", message, base_revision, generation_record_id }` | Can view the PRD |

- `blocked` and `clarification` carry a fixed message; show it like an answer.
- Keep `history` in the browser for the open PRD only, and clear it when another PRD opens.
- **Disabled until Om's guardrail and prompt modules are in** (#80): until then it returns 503 `ai_chat_unavailable`.
- Same limits as generation: one AI request per user at a time, a short cooldown, no streaming.
- Errors: 404 `not_found`, 409 `stale_revision`, 422 `validation_error`, 422 `ai_output_blocked` (the AI declined;
  suggest rewording), 503 `ai_chat_unavailable` (hide the chat), and the shared AI codes from the generation table
  (`ai_cooldown`, `ai_busy`, `ai_disabled`, `ai_provider_rate_limited`, `ai_provider_error`, `ai_invalid_output`,
  `ai_unavailable`, `ai_budget_exhausted`).

## AI section edits

`POST /api/prds/{id}/ai-edit` asks the AI to rewrite **one section** and returns a proposal to preview. **Nothing is
saved**; the person accepts it through the normal save or discards it.

| Body | Response | Who |
|---|---|---|
| `{ "revision": int, "section_type": "goals", "instruction": "1–2000 chars", "session_messages": [ { "role": "user" \| "assistant", "content": "1–8000 chars" } ] }` (at most 20; the chat's recent turns) | 200 `{ kind: "proposal" \| "blocked" \| "clarification", message, proposal, base_revision, generation_record_id }`. `proposal` is `{ section_type, section, content_json }` (null unless `kind` is `"proposal"`) | **Can edit** the PRD; **owners only once it's approved** (`final`/`assigned`), the same as the save. Viewers can still chat; they get 403 here |

- `message` explains the change. `content_json` is the saved document with only that section replaced in place,
  ready to preview.
- **Which sections:** any section the PRD already has, standard or custom (`section_type` is then its
  `custom_…` key; its title is kept). A section the PRD doesn't have, including one someone removed, is 422
  `validation_error` before any AI quota is used: the AI never adds a section.
- **Accept** by saving `content_json` with `generation_record_id` (see the S03 save): unchanged, or with only that
  section edited. Other sections, the title and the description must not change in that save, so save manual edits
  first. An unchanged section gets the AI highlight; an edited one doesn't. Reject by discarding.
- A save in between makes the proposal stale (409). The PRD must already be in the v2 format.
- `session_messages` uses `content`, like the chat's `history` (the integration guide v0.1 example says `text`).
- Like the chat, it returns 503 `ai_chat_unavailable` until Om's guardrail modules are in (#80).
- **Frontend (Om/Aksh):** the editor's Rewrite / Expand / Shorten / Improve / Insert actions each map to `ai-edit`
  with the section's `type` and an instruction (the action, plus any selected text). Lock editing while the request
  runs.
- **Button flag:** `capabilities.can_request_ai`, which is false exactly when this route would refuse with 403.
- Errors: as for the chat, plus 403 `forbidden` (can't edit), 403 `owner_required` (approved, and you aren't an
  owner), 409 `document_not_v2` (hide AI edits for that PRD),
  and on accept 422 `proposal_scope` (the save changed something besides that section: save manual edits first,
  then accept).

## AI revisions from the chat

`POST /api/prds/{id}/ai-revisions` turns what the person and the chat discussed into **one proposal that can change
several sections**, with an explanation. **Nothing is saved**: show it beside the saved PRD (the comparison view) and
accept or discard the whole proposal.

| Body | Response | Who |
|---|---|---|
| `{ "revision": int, "instruction": "1–2000 chars", "session_messages": [ { "role": "user" \| "assistant", "content": "1–8000 chars" } ], "previous_generation_record_id"?: uuid }` (at most 20 messages; the chat's recent turns) | 200 `{ kind: "proposal" \| "blocked" \| "clarification", message, proposal, base_revision, generation_record_id }`. `proposal` is `{ section_types, sections, content_json }` (null unless `kind` is `"proposal"`) | **Can edit** the PRD; **owners only once it's approved**. Same flag as section edits: `capabilities.can_request_ai` |

- `instruction` says what to change ("Apply the improvements we discussed"); `session_messages` gives the conversation
  it refers to. Om's scope check runs on both: `blocked` / `clarification` carry a fixed message to show as-is, and
  there's no proposal.
- `proposal.sections` are only the sections the AI changed, in document order. `content_json` is the **complete**
  saved document with those replaced in place. The AI can change only sections the PRD already has, **custom
  sections included** (their key, title and position are kept), and never adds, removes, renames or reorders one:
  a section someone removed stays removed. `section_types` may hold `custom_…` keys; label them with the section's
  `attrs.title` from `content_json`. Leaving a section out never deletes it, and the title and description are
  never changed. `message` explains the changes.
- **A PRD with no sections** (`{"type": "doc", "content": []}`) is 422 `no_sections` before any AI quota is used:
  there's nothing for the AI to change. Offer Generate or Add section.
- **Accept** by saving `proposal.content_json` **exactly as received** with `generation_record_id`, and **without
  `title` or `description`** in the body (even unchanged ones are refused with 422 `proposal_scope`). Every other
  section must match the saved document, so **save manual edits before asking**. Sections accepted unchanged get the
  AI highlight. Reject by discarding; the proposal expires on its own (about 30 minutes, provisional).
- **Approved PRD:** the accepting save needs `confirmed_reviewer_ids` like any edit to an approved PRD (409
  `reapproval_required` first, then the reviewer dialog). **In review:** it continues the round like any edit (E09).
- **Errors on request:** 404; 403 `forbidden` / `owner_required`; 409 `stale_revision` (reload; keep the instruction
  and conversation so the person can ask again); 409 `document_not_v2`; 422 `validation_error`; 422
  `no_sections`; 503
  `ai_chat_unavailable`; plus the shared AI codes (`ai_cooldown`, `ai_busy`, `ai_disabled`,
  `ai_provider_rate_limited`, `ai_provider_error`, `ai_invalid_output`, `ai_unavailable`, `ai_budget_exhausted`).
- **Errors on accept:** 409 `stale_revision` (someone saved meanwhile: ask for a new proposal), 409
  `proposal_unavailable` (expired or already used: ask again), 409 `reapproval_required`, 422 `proposal_scope`.
- **Request adjustments:** send `"previous_generation_record_id": "<the proposal's generation_record_id>"` with the
  same `revision` (the proposal's `base_revision`) and an `instruction` saying what to change. The server loads that
  proposal itself and revises **it**, not the saved PRD. It must be yours, for this PRD, still pending, unexpired
  and made from the current revision; otherwise 409 `proposal_unavailable` (or `stale_revision`). The response is
  a new proposal: `section_types` lists **every** section changed so far (earlier ones stay in scope for
  acceptance), and `content_json` is again the complete document. Compare it with the **same saved PRD** as before
  and accept the new `generation_record_id`; the old proposal is retired and can't be accepted. A proposal from
  review comments stays one, so only owners can adjust it (403 `owner_required`), and its comment ids are kept. A
  section edit (`/ai-edit`) can be adjusted too and comes back as a revision. A whole generated draft can't
  (`proposal_unavailable`).
- **Adjusting one of a set of alternatives** ([feature 09](#alternative-proposals-from-review-feedback-feature-09)):
  also send `"previous_option": <its number>`. Without it: 422 `option_required`.
- **Needs** the `20261102120000_ai_revision_proposals` migration (a new proposal kind, `ai_revision`).

## Revision suggestions from review feedback (E12)

`POST /api/prds/{id}/review-suggestions` asks the AI how to address chosen review comments and returns one proposal to
preview, with an explanation. **Nothing is saved, and nothing about the review changes**: the AI can't approve,
reject, reply to or resolve anything.

| Body | Response | Who |
|---|---|---|
| `{ "revision": int, "feedback_ids": [uuid] (1–20), "instruction"?: "≤ 2000 chars" }` | 200 `{ explanation, proposal: { section_types, sections, content_json }, base_revision, generation_record_id }` | **Owners only** (Backend Tasks v1.2). Editors, viewers, reviewers and org admins who aren't owners get 403 `owner_required` |

- `feedback_ids` are **comment ids** ([Comments](#comments)), all on this PRD's **current version**. A reviewer's
  change-request explanation is a comment too, so use its `comment_id`.
- `proposal.sections` are only the sections the AI changed; `content_json` is the saved document with those replaced
  in place, ready to preview. As for AI revisions, the AI changes only sections the PRD already has, custom ones
  included, and never adds, removes, renames or reorders one. Feedback on a section the PRD no longer has can't be
  acted on; the explanation says so. `explanation` says how the changes address the feedback and
  what it didn't act on.
- **Accept** by saving `content_json` with `generation_record_id` (see the S03 save), unchanged or with those sections
  edited. Other sections, the title and the description must not change in that save (422 `proposal_scope`).
  Sections accepted unchanged get the AI highlight. Reject by discarding.
- Accepting is a normal edit: during a review it continues the round like any other save (E09).
- **An `instruction` is scope-checked** first, the same check section edits run: if it isn't about this PRD you get
  422 `out_of_scope` or 422 `clarification_needed` with a fixed message to show as-is (`detail`), and no
  suggestion. Without an instruction there's no scope check.
- **Which button flag to use:** `capabilities.can_request_review_suggestions` (on `GET /api/prds/{id}`), **not**
  `can_request_ai`. It's true only for an owner, on a PRD with a saved v2 version and at least one comment on that
  version; `can_request_ai` is broader (editors too) and covers Generate and section edits. AI being off still comes
  back as `ai_disabled` from this route.
- Errors: 404; 403 `owner_required`; 409 `stale_revision` (the PRD changed: reload, pick comments again); 409
  `document_not_v2`; 422 `no_sections` (the PRD has no sections); 422 `invalid_feedback` (an id isn't a comment on this PRD you can see); 422
  `feedback_not_current` (a comment is on an older version); 422 `validation_error`; plus the shared AI codes
  (`ai_cooldown`, `ai_busy`, `ai_disabled`, `ai_provider_rate_limited`, `ai_provider_error`, `ai_invalid_output`,
  `ai_unavailable`, `ai_budget_exhausted`).

## Discussion summary (feature 05)

`POST /api/prds/{id}/discussion-summary` summarizes the comments on one saved version of a PRD, including reviewers'
change-request and approval notes (they're comments too). **Read-only**: nothing is saved, no proposal is staged,
and no review state changes. Every request is a fresh summary (nothing is cached).

| Body | Response | Who |
|---|---|---|
| none, `{}`, or `{ "version_id"?: uuid }` | 200 `DiscussionSummary` | Anyone who can view the PRD, **viewers included**. Asking gives no other rights |

`DiscussionSummary`:

```json
{
  "version_id": "uuid | null", "version_no": 3,
  "comment_count": 12, "summarized_comment_count": 12,
  "summary": {
    "themes": [{ "title": "Budget", "summary": "Reviewers want the costs spelled out.", "comment_ids": ["uuid"] }],
    "open_questions": [{ "question": "Who signs off on the budget?", "comment_ids": ["uuid"] }],
    "requested_changes": [{ "section_type": "risks | null", "section_title": "Risks | null", "change": "Add a budget risk.", "comment_ids": ["uuid"] }],
    "unresolved_items": [{ "item": "The launch date is still disputed.", "comment_ids": ["uuid"] }]
  },
  "generation_record_id": "uuid | null"
}
```

- **Which version:** the PRD's current version unless you send `version_id`. It must be a version of **this** PRD
  (404 `Version not found` otherwise). Only comments on that version are summarized.
- **No comments** (or nothing saved yet): 200 with four empty lists, `comment_count: 0` and
  `generation_record_id: null`. The AI isn't called, so this never hits `ai_cooldown`, `ai_busy` or `ai_disabled`
  and uses no quota. The PRD has nothing saved yet when `version_id` is also `null`.
- **`comment_ids`** point at comments on that version ([Comments](#comments)); every item has at least one. Use them
  to jump to the comment. The server drops any reference the AI made up, and leaves out an item that's left with
  none.
- **Each list has at most 10 items** (and each item at most 20 `comment_ids`). Extra items are cut, not an error.
- **`section_type`** in `requested_changes` is a section this version has (a standard type or a custom section's
  `custom_…` key; a section the version removed is never named), or `null` for the whole PRD. **`section_title`** is its label (a custom
  section's name, or the standard title; `null` for the whole PRD): show it instead of looking the type up.
- **Comment resolution isn't tracked**, so nothing here means "resolved". `unresolved_items` are points the comments
  themselves leave open; the AI is told never to call anything resolved.
- **Long discussions:** the newest comments that fit (up to 100, about 60,000 characters) are summarized. When
  `summarized_comment_count` is less than `comment_count`, say the summary covers the most recent comments.
- **Showing it:** every text field is plain text (no Markdown or HTML): render it as text, never as HTML. The
  summary doesn't name comment authors; the comments it links to do.
- **Button:** show it to anyone who can open the PRD (no capability flag). AI being off comes back as `ai_disabled`,
  only when there are comments to summarize.
- Errors: 404 (you can't see the PRD, or the version); 422 `validation_error` (bad `version_id` or an unknown
  field); plus the shared AI codes (`ai_cooldown`, `ai_busy`, `ai_disabled`, `ai_provider_rate_limited`,
  `ai_provider_error`, `ai_invalid_output`, `ai_unavailable`, `ai_budget_exhausted`).

## Alternative proposals from review feedback (feature 09)

**Proposed contract (draft PR, not on `develop` yet).** `POST /api/prds/{id}/review-alternatives` is E12 with two
options instead of one. It asks the AI for two different ways to address chosen review comments, in **one** AI
request. The person picks one, previews it like an E12 suggestion and accepts it through the normal save. **Nothing
is saved, and nothing about the review changes** until then.

| Body | Response | Who |
|---|---|---|
| `{ "revision": int, "feedback_ids": [uuid] (1–20), "instruction"?: "≤ 2000 chars" }` (the same body as E12) | 200 `{ base_revision, generation_record_id, options: [Option, Option] }` | **Owners only**, as for E12 (403 `owner_required`) |

`Option` is `{ option: int, title, explanation, tradeoffs: [string] (1–4), proposal: { section_types, sections,
content_json } }`. `option` is 1 or 2 today. The save and `previous_option` accept 1–3, so take the number from
the response rather than hard-coding it. `proposal` has the same shape as an E12 proposal:
- `sections`: only the sections this option changes;
- `content_json`: the complete saved document with those sections replaced, ready for the existing preview or diff.

```json
{
  "base_revision": 7,
  "generation_record_id": "5b0c…",
  "options": [
    { "option": 1, "title": "Tighten the goal",
      "explanation": "Makes the goal measurable and adds the budget risk Finance raised.",
      "tradeoffs": ["Quick to review.", "Leaves scope as it is."],
      "proposal": { "section_types": ["goals", "risks"], "sections": [ … ], "content_json": { "type": "doc", … } } },
    { "option": 2, "title": "Phase the release",
      "explanation": "Moves reviews to phase two so the first release fits the budget.",
      "tradeoffs": ["Addresses the budget risk directly.", "Bigger change for reviewers to re-read."],
      "proposal": { "section_types": ["goals", "non_goals", "risks"], "sections": [ … ], "content_json": { … } } }
  ]
}
```

- **One request, one record.** `generation_record_id` identifies the AI request: it's counted once against the
  cooldown and usage limits, whichever option is used. An option is `generation_record_id` + `option`; there's no
  separate id per option.
- **Show both, let the person pick one.** Render `title`, `explanation` and `tradeoffs` as plain text. Comparing
  options is just switching the existing preview between their `content_json`s. Always compare an option with the
  **saved** PRD, not with the other option.
- **Accept** by saving that option's `proposal.content_json` with `generation_record_id`, **`option`** and
  `revision` = `base_revision` (see the S03 save). The rules are E12's: unchanged or with that option's sections
  edited; other sections, the title and the description must not change (422 `proposal_scope`). Sections accepted
  unchanged get the AI highlight. During a review it continues the round like any other save (E09).
- **Accepting one option retires the other** in the same save. The other then gets 409 `proposal_unavailable`, so
  close the options view after a successful accept. Resending the same acceptance after a lost response returns
  the saved PRD. Sending the other option after that is still 409, never a false success.
- **Both accepted at the same moment** (two tabs, or two owners): one wins. The other usually gets 409
  `stale_revision`, because the winner's save moved the revision, and sometimes 409 `proposal_unavailable`. Treat
  both the same: close the options view and reload the PRD.
- **Request adjustments** on the chosen option uses `/ai-revisions` with `previous_generation_record_id` and
  **`previous_option`** (see [AI revisions from the chat](#ai-revisions-from-the-chat)). The answer is a single
  proposal (no `option`) that builds on that option and keeps its comment ids. **Once the AI has produced a valid
  adjustment, neither option of the set can be accepted** (409 `proposal_unavailable`): show the adjusted proposal
  instead. This happens just before the adjustment is stored, so in the rare case that storing it then fails, both
  options are already gone: ask again. If the adjustment request fails earlier (for example `ai_invalid_output`),
  the options stay usable.
  If the other option was accepted first, the adjustment gets 409 `proposal_unavailable`.
- **Discarding** needs no call: options expire with the proposal lifetime (30 minutes today).
- **An `instruction` is scope-checked** first, exactly as for E12 (422 `out_of_scope` / `clarification_needed`,
  show `detail` as-is).
- **Button flag:** the same as E12, `capabilities.can_request_review_suggestions`. The two can sit side by side
  ("Suggest a fix" / "Show two options"), or the options view can replace the single suggestion. That's a UI choice.
- **Sections:** as for E12, each option changes only sections the PRD already has, custom ones included, and
  never adds, removes, renames or reorders one.
- **Errors:** E12's (404; 403 `owner_required`; 409 `stale_revision`; 409 `document_not_v2`; 422 `no_sections`,
  `invalid_feedback`, `feedback_not_current`, `validation_error`; the shared AI codes). Both options come from one
  reply, so if either is malformed (or they're identical) the whole request is 502 `ai_invalid_output`: offer to
  try again.
- **Needs** the `20261118224047_review_alternatives` migration (options on staged proposals, and a save that names
  the option).

## Owning team and priority (A08)

Neither is reviewed material: changing them doesn't change the revision, make a version or reset a review (Decision 9).
The owning team grants no access. PRD responses add `owning_team_id` and `priority` (`low` | `medium` | `high` |
`critical`, or null).

| Route | Body | Response | Who |
|---|---|---|---|
| `POST /api/prds/{id}/classification` | `{ "revision": int }` | 200 `{ suggestion: { id, team_id, priority, rationale }, base_revision, generation_record_id }`. A preview: nothing on the PRD changes | Owner or org admin |
| `PUT /api/prds/{id}/classification/{suggestion_id}/decision` | `{ "decision": "accepted" \| "rejected", "team_id"?, "priority"? }` (adjustments only with `accepted`; `team_id: null` means no team) | 200 `PRD` | Owner or org admin |
| `PUT /api/prds/{id}/routing` | `{ "owning_team_id": uuid \| null, "priority": ... \| null }` | 200 `PRD` | Owner or org admin |

- The suggestion uses AI (same limits and AI error codes as generation). It needs saved content (422 `needs_content`)
  and at least one active team in the org (422 `no_teams`). A save while it runs gives 409 `stale_revision`.
- A suggestion is decided once: a second decision is 409 `suggestion_unavailable`.
- A team must be an active team of the PRD's org (422 `invalid_team`). Editors and viewers get 403.
- Clients can't write `owning_team_id` or `priority` directly (Data API); use these routes.

## Notifications

Each person's in-app inbox. Notifications are created by the actions themselves (for now: being invited to a PRD, alone or
with your team, having your role changed, comments, mentions, review submissions and decisions). You never get one for your own action, and notifications
about a PRD you can no longer see are hidden from the list and the unread count.

`Notification`:

```json
{
  "id": "uuid", "type": "member_added", "prd_id": "uuid", "title": "PRD title",
  "actor_id": "uuid | null", "actor_name": "string | null", "payload": { "user_id": "uuid", "role": "editor" },
  "version_id": "uuid | null", "round_id": "uuid | null", "comment_id": "uuid | null",
  "created_at": "…", "read_at": "… | null", "count": 1, "updated_at": "…"
}
```

| Route | Body | Response | Errors |
|---|---|---|---|
| `GET /api/notifications?unread_only=false&limit=25&cursor=` | | 200 `{ "items": Notification[], "next_cursor": "string \| null", "unread_count": int }`, most recent activity first (`updated_at`) | 400 `invalid_cursor` |
| `PATCH /api/notifications/{id}` | `{ "read": true }` | 200 `Notification`; repeating it succeeds and keeps the first `read_at` | 404 not yours (or the PRD is hidden from you); 422 anything but `read: true` |

- **Paging:** `limit` is 1–100 (default 25). Send `next_cursor` back as `cursor` for the next page; `null` means the end.
  `unread_count` always counts all your unread notifications, whatever page or filter you asked for.
- **`type`** is the event that caused it. Link to the PRD with `prd_id`; `version_id`, `round_id` and `comment_id`
  are set when the event has them. `actor_name` is the actor's name at the time (`null` for system or AI actions).
- **`payload` by type:** `member_added`: `{ user_id, role }`; `member_role_changed`: `{ user_id, from, to }`;
  `team_added`: `{ team_id, team_name, role, user_ids }` (the people added); `mentioned`: `{ section_type, user_ids }`
  (`comment_id` is the comment; never batched);
  `comment_added`: `{ section_type }`; `submitted`: `{ round_no, resubmitted }`; `approved`: `{ round_no }`;
  `changes_requested`: `{ round_no, section_type }`; `round_approved`: `{ round_no, reviewer_id }` (the last
  approver; `null` when the round completed because a pending reviewer lost access or an owner removed them, with
  `reason` (`reviewer_dropped` for an owner's removal) and `removed_reviewer_id`: see [Managing members](#managing-members-admins)); `superseded` (`round_id` is the
  superseded round): after an edit `{ reviewer_ids, continued, version_no, changed, generation_record_id? }`, where
  `continued` is `false` when the PRD went back to draft, or, when the last pending reviewer lost access,
  `{ round_no, reviewer_ids: [], continued: false, reason, removed_reviewer_id }`; `reviewer_changed`: `{ round_no, removed_reviewer_id, added_reviewer_id }` (`added_reviewer_id` is `null` for a
  removal); `work_status_changed`:
  `{ from, to, status }` (only `done` notifies, the owners).
- **Comment batching:** several comments from one person on one PRD, starting within 10 minutes of the first, share
  one unread notification. `count` is how many comments it stands for ("Ed left 3 comments"), `comment_id` points at
  the first one and `updated_at` is when the latest arrived; a growing batch moves back to the top of the inbox. Once
  read, the next comment starts a new notification.
  Other types always have `count: 1`.
- No realtime updates: refetch the unread count when the user navigates or on a timer.
- **Saves never notify.** Each save that changes something records one event for the PRD's history: `version_saved`
  (`{ version_no, changed }`, where `changed` lists `title`, `description` and section types) or, when it accepts
  an AI proposal, `ai_applied` (the same plus `generation_record_id`). Neither creates a notification, so they never
  appear in the inbox.

## Discord (feature 04)

People link their Discord account so the Nautilus bot can answer for them in Discord. The bot only ever shows
what that person could see in Nautilus. Linking is a "Connect Discord" section in the user's settings:

1. The user clicks "Connect Discord": call `POST /api/integrations/discord/link-code` and show the code with a
   countdown and the instruction "Run `/link K7QX-M2PA-9DZR` in Discord".
2. They run it in Discord. The bot links the account; poll `GET /api/integrations/discord/link` every few seconds
   (or offer a "Done" button that checks it) until `linked` is `true`. Stop polling at the code's `expires_at`
   and offer "Get a new code", so a settings page left open doesn't keep calling the API.
3. Linked: show "Connected to Discord" and an "Unlink" button (`DELETE`).

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/integrations/discord/link-code` | | 200 `{ code: "K7QX-M2PA-9DZR", expires_at }` | 401 |
| `GET /api/integrations/discord/link` | | 200 `{ linked, discord_user_id: string \| null, linked_at: … \| null }` | 401 |
| `DELETE /api/integrations/discord/link` | | 204 (also when not linked) | 401 |

- **Codes** last **10 minutes** and work once. Asking for a new code replaces the previous one. This response is the
  only time the code is shown, so don't store it.
- **One Discord account per Nautilus account**, and the other way round. Linking again (with a new code) replaces the
  old link; linking a Discord account that was linked to someone else moves it.
- `discord_user_id` is Discord's numeric user id (a string; it doesn't fit in a JavaScript number). There's no
  Discord username: show "Connected to Discord".
- Linking grants nothing: access is checked each time the bot asks for something, as that person.

### Bot routes (for the Discord bot)

For Marco's bot (`app/discord-bot/`), not the web app. Every request sends two headers:

- **`X-Bot-Secret`:** the shared bot secret (`BOT_API_SECRET` on both sides). Wrong or missing: 401.
- **`X-Discord-User-Id`:** the Discord user id of whoever ran the command (from the interaction, never typed by
  a user). Not a Discord id: 422 `invalid_discord_user`.

Apart from `/link`, every route answers **as the linked person**: exactly what they'd see in Nautilus, nothing
more. Reply **ephemerally** (only the person who ran the command sees it), so PRD details never show to the rest of
a channel.

| Route | Body | Response | Errors |
|---|---|---|---|
| `POST /api/bot/link` | `{ "code": "K7QX-M2PA-9DZR" }` (any case; dashes and spaces optional) | 200 `{ linked: true, full_name }`: reply "Linked as {full_name}" | 404 `invalid_link_code` (unknown, used or expired: create a new one in Nautilus) |
| `GET /api/bot/me` | | 200, the same as `GET /api/me`: `{ id, email, full_name, organization }` | 403 `discord_not_linked` |
| `GET /api/bot/prds?search=&view=&limit=10` | | 200 `{ items: BotPRD[], total }`: the same PRDs, filters and order as `GET /api/prds` (newest change first); `limit` 1–25 | 403; 422 |
| `GET /api/bot/prds/{id}` | | 200 `BotPRD` plus `{ description, approval, owners }` (`approval` and `owners` as in `GET /api/prds/{id}`) | 403; 404 if they can't see it |
| `POST /api/bot/prds/{id}/summary` | optional `{ version_id }` | 200, the same as `POST /api/prds/{id}/discussion-summary` (see [Discussion summary](#discussion-summary-feature-05)) | 403; 404; 422; the shared AI codes (`ai_disabled`, `ai_cooldown`, …) |
| `GET /api/bot/inbox?unread_only=true&limit=10&cursor=` | | 200, the same as `GET /api/notifications`: `{ items, next_cursor, unread_count }`; `limit` 1–25 | 403; 400 `invalid_cursor` |

`BotPRD` is a PRD without its document, short enough for a Discord message:
`{ id, title, status, review_state, work_status, priority, my_role, updated_at }` (values as in [PRDs](#prds)).
Use `total` for "Showing 10 of 23". A summary uses the linked person's own AI allowance, like asking in Nautilus. The inbox is read-only from Discord: marking notifications read stays in
Nautilus.

- **403 `discord_not_linked`** on any route: the Discord account isn't linked (or the person unlinked it, or the
  account is gone). Reply with how to link: create a code in Nautilus settings, then `/link <code>`.
- **503 `bot_not_configured`:** the server has no `BOT_API_SECRET` or `SUPABASE_JWT_SECRET`.
- Linking a Discord account that's already linked moves it to the new person; linking again replaces the old link.

## Coming in open PRs

Not on `develop` yet. Shapes can still change in review; each PR updates its entry here.

### Custom sections (PR: custom sections backend)

A PRD may hold sections a person names, besides the nine standard ones. In the editor, **Add section** offers "Custom section…" with a name (it goes at the end; at most 20), and a custom section has **Rename** next to Edit and Remove. Both are saved with Save, like any edit.

- **In the document** (`content_json`): a custom section is
  `{ "type": "section", "attrs": { "type": "custom_1a2b3c4d", "title": "Rollout Plan" }, "content": [ … ] }`.
  - `attrs.type` is `custom_` plus 8 random lowercase hex digits, made once when the section is added and never
    changed, so comments stay attached when it's renamed. `attrs.title` is its name: 1–80 characters, one line, no
    leading or trailing spaces. Only custom sections have a title; standard ones leave it out (or `null`).
  - They can go anywhere among the standard sections, which keep the standard order. At most 20 per PRD; each
    type at most once.
  - A save with a bad custom section is a 422 like any invalid document. `content_text` labels it with its title.
- **Comments and review decisions** (`POST /api/prds/{id}/comments`, `PUT …/reviews/{round_id}/decision`):
  `section_type` may also be a custom section's type, if that section is in the version you're commenting on
  (otherwise 422 `validation_error`). Comments on a section that was later removed stay readable.
- **Events and notifications:** `comment_added`, `mentioned` and `changes_requested` payloads add
  `section_title` (the custom section's name at the time) when `section_type` is a custom one. Show it instead of
  the type.
- **AI** (PR: AI custom sections): AI revisions, review suggestions, alternatives and `/ai-edit` may change the
  content of custom sections the PRD already has, and keep their key, title and position. The AI never adds,
  removes, renames or reorders a section (standard or custom), so a removed section isn't brought back. Generate
  is refused on a PRD with custom sections (409 `custom_sections_present`). The discussion summary can point a
  requested change at a custom section and returns `section_title`. A PRD with no sections is 422 `no_sections`
  for the AI editing routes.

## Changes from the integration guide

Team decisions (2026-10-29/30) that change the Frontend Integration Guide v0.1:

- **`can_approve` and `can_assign` are worked out, not granted.** Nobody is given them: they're
  [capabilities](#prds) from your role on the PRD. `can_assign` is true for owners and org admins; `can_approve` for a
  reviewer on the current round who hasn't decided yet. Owners and org admins choose the reviewers.
- **Org roles are `admin` and `member` only** (no `viewer`/`editor`). PRD access comes from per-PRD roles: owner, editor, viewer.
- **One org per account.** `GET /api/me` returns `organization` (object or `null`), not a `memberships` list.
- **Members join with an org code**, not admin-created accounts. There's no initial password and no
  `password_change_required` screen.
- **Org structure is optional:** new orgs have no default department or team, and a team may have no department.
- **Don't send `status` when saving a PRD.** A PRD moves from draft to in review when its owners assign reviewers.
