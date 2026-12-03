-- Custom sections (Vineela, 2026-12-03): a PRD may hold sections a person
-- names, besides the nine standard ones. Their attrs.type is custom_ plus 8
-- lowercase hex digits (a stable key) and attrs.title holds the name
-- (app/shared/prd_document_schema.v2.json, custom_sections). Comments and
-- review decisions may now point at a custom section that exists in the
-- version they're on; their events carry its name as section_title, since
-- event summaries don't read the document.
--
-- prd_changed_sections and save_prd already key sections by attrs.type, so
-- they need no change.
--
-- Apply after 20261118224047_review_alternatives. Replaces prd_comment's
-- section_type check, adds two helper functions (no client EXECUTE) and
-- replaces add_prd_comment and decide_review (same signatures, so grants
-- stay). Changes no rows.
--
-- Pre-check on the hosted database (expect one row, the name dropped below):
--   select conname from pg_constraint
--   where conrelid = 'prd_comment'::regclass and contype = 'c'
--     and pg_get_constraintdef(oid) like '%section_type%';

alter table prd_comment drop constraint prd_comment_section_type_check;
alter table prd_comment add constraint prd_comment_section_type_check
  check (section_type in (
    'problem', 'goals', 'non_goals', 'target_users', 'user_stories',
    'requirements', 'success_metrics', 'risks', 'open_questions'
  ) or section_type ~ '^custom_[0-9a-f]{8}$');

-- The title of custom section p_section in that version's document, or null
-- if p_section isn't a custom section there.
create function custom_section_title(p_version uuid, p_section text)
returns text
language sql
stable
set search_path = public
as $$
  select s -> 'attrs' ->> 'title'
  from prd_version v,
       jsonb_array_elements(case when jsonb_typeof(v.content_json -> 'content') = 'array'
                                 then v.content_json -> 'content' else '[]'::jsonb end) s
  where v.id = p_version
    and p_section ~ '^custom_[0-9a-f]{8}$'
    and s -> 'attrs' ->> 'type' = p_section
  limit 1
$$;

-- An event's section fields: section_type, plus section_title for a custom one.
create function section_payload(p_section text, p_title text)
returns jsonb
language sql
immutable
as $$
  select jsonb_build_object('section_type', p_section)
         || case when p_title is null then '{}'::jsonb
                 else jsonb_build_object('section_title', p_title) end
$$;

revoke execute on function custom_section_title(uuid, text) from public, anon, authenticated;
revoke execute on function section_payload(text, text) from public, anon, authenticated;

-- As in 20261118214219_comment_mentions, but a custom section in the version
-- is allowed, and its title goes into the events.
create or replace function add_prd_comment(target_prd uuid, target_version uuid, target_section text, comment_body text,
                                mentioned uuid[] default '{}')
returns uuid
language plpgsql
security definer
set search_path = public
as $$
declare
  current_row prd%rowtype;
  dept uuid;
  new_comment uuid;
  people uuid[] := array(select distinct u from unnest(coalesce(mentioned, '{}')) u where u is not null);
  event_payload jsonb;
  custom_title text;
begin
  select * into current_row from prd where id = target_prd for share;
  if not found or not can_view_prd(target_prd) then
    raise exception 'prd_not_found';
  end if;
  if current_row.current_version_id is null then
    raise exception 'no_saved_version';
  end if;
  if target_version is distinct from current_row.current_version_id then
    raise exception 'stale_version';
  end if;
  custom_title := custom_section_title(target_version, target_section);
  if target_section is not null and target_section not in (
    'problem', 'goals', 'non_goals', 'target_users', 'user_stories',
    'requirements', 'success_metrics', 'risks', 'open_questions'
  ) and custom_title is null then
    raise exception 'invalid_section';
  end if;
  if comment_body is null or btrim(comment_body) = '' or char_length(comment_body) > 5000 then
    raise exception 'invalid_body';
  end if;
  if cardinality(people) > 20 then
    raise exception 'too_many_mentions';
  end if;
  if exists (select 1 from unnest(people) u where not can_view_prd_as(u, target_prd)) then
    raise exception 'mention_without_access';
  end if;

  select department_id into dept from organization_member
  where organization_id = current_row.organization_id and user_id = auth.uid() and active;

  insert into prd_comment (prd_id, version_id, section_type, author_id, author_name,
                           department_id, department_name, body)
    values (target_prd, target_version, target_section, auth.uid(),
            (select full_name from profile where id = auth.uid()),
            dept, (select name from department where id = dept), comment_body)
    returning id into new_comment;

  insert into prd_comment_mention (comment_id, user_id, prd_id, user_name)
    select new_comment, u, target_prd, (select full_name from profile where id = u) from unnest(people) u;

  event_payload := section_payload(target_section, custom_title);
  if cardinality(people) > 0 then
    event_payload := event_payload || jsonb_build_object('mentioned_user_ids', to_jsonb(people));
  end if;
  perform record_prd_event(target_prd, 'comment_added', auth.uid(), event_payload,
                           target_version, null, new_comment);
  if cardinality(people) > 0 then
    perform record_prd_event(target_prd, 'mentioned', auth.uid(),
                             section_payload(target_section, custom_title) || jsonb_build_object('user_ids', to_jsonb(people)),
                             target_version, null, new_comment);
  end if;
  return new_comment;
end;
$$;

-- As in 20261101010606_review_decisions, but a custom section in the round's
-- version is allowed, and its title goes into the changes_requested event.
create or replace function decide_review(target_prd uuid, target_round uuid, target_version uuid,
                                         decision text, explanation text, target_section text)
returns void
language plpgsql
security definer
set search_path = public
as $$
declare
  current_row prd%rowtype;
  round_row review_round%rowtype;
  slot_row review_slot%rowtype;
  note text := nullif(btrim(explanation), '');
  previous_note text;
  dept uuid;
  new_comment uuid;
  custom_title text;
begin
  select * into current_row from prd where id = target_prd for update;
  if not found or not can_view_prd(target_prd) then
    raise exception 'prd_not_found';
  end if;
  select * into round_row from review_round where id = target_round and prd_id = target_prd for update;
  if not found then
    raise exception 'round_not_found';
  end if;
  if round_row.state = 'superseded' then
    raise exception 'round_not_current';
  end if;
  if target_version is distinct from round_row.version_id
     or round_row.version_id is distinct from current_row.current_version_id then
    raise exception 'stale_version';
  end if;
  select * into slot_row from review_slot where round_id = target_round and reviewer_id = auth.uid() for update;
  if not found then
    raise exception 'not_a_reviewer';
  end if;
  if is_prd_owner(target_prd) and not round_row.owner_review_allowed then
    raise exception 'owner_cannot_review';
  end if;
  if decision is null or decision not in ('approved', 'changes_requested') then
    raise exception 'invalid_decision';
  end if;
  if (decision = 'changes_requested' and note is null) or char_length(explanation) > 5000 then
    raise exception 'invalid_explanation';
  end if;
  custom_title := custom_section_title(round_row.version_id, target_section);
  if target_section is not null and target_section not in (
    'problem', 'goals', 'non_goals', 'target_users', 'user_stories',
    'requirements', 'success_metrics', 'risks', 'open_questions'
  ) and custom_title is null then
    raise exception 'invalid_section';
  end if;

  if slot_row.state <> 'pending' then
    select nullif(btrim(body), '') into previous_note from prd_comment where id = slot_row.comment_id;
    if slot_row.state = decision and note is not distinct from previous_note then
      return;
    end if;
    raise exception 'decision_already_made';
  end if;

  if note is not null then
    select department_id into dept from organization_member
    where organization_id = current_row.organization_id and user_id = auth.uid() and active;
    insert into prd_comment (prd_id, version_id, section_type, author_id, author_name,
                             department_id, department_name, body)
      values (target_prd, round_row.version_id, target_section, auth.uid(),
              (select full_name from profile where id = auth.uid()),
              dept, (select name from department where id = dept), explanation)
      returning id into new_comment;
  end if;

  update review_slot set state = decision, decided_at = now(), comment_id = new_comment
  where round_id = target_round and reviewer_id = auth.uid();

  if decision = 'changes_requested' then
    update review_round set state = 'changes_requested' where id = target_round and state = 'in_review';
    perform record_prd_event(target_prd, 'changes_requested', auth.uid(),
                             jsonb_build_object('round_no', round_row.round_no) || section_payload(target_section, custom_title),
                             round_row.version_id, target_round, new_comment);
  elsif round_row.state = 'in_review'
        and not exists (select 1 from review_slot where round_id = target_round and state <> 'approved') then
    update review_round set state = 'approved', completed_at = now() where id = target_round;
    update prd set status = 'final' where id = target_prd;
    perform record_prd_event(target_prd, 'round_approved', auth.uid(),
                             jsonb_build_object('round_no', round_row.round_no, 'reviewer_id', auth.uid()),
                             round_row.version_id, target_round, new_comment);
  else
    perform record_prd_event(target_prd, 'approved', auth.uid(),
                             jsonb_build_object('round_no', round_row.round_no),
                             round_row.version_id, target_round, new_comment);
  end if;
end;
$$;
