-- Idempotent patch: allow COS/COO clevel_letter to reach cgo, cawo and project_manager.
-- Mirrors org_coo_events_guard() in deploy/coo-gate/org_coo_role.sql exactly.
-- Safe to re-run as hub owner; does not alter passwords, grants, or triggers.

\set ON_ERROR_STOP on

CREATE OR REPLACE FUNCTION org_coo_events_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  IF current_user <> 'org_coo' THEN
    RETURN NEW;
  END IF;
  IF NEW.kind = 'coo_respawn_request' THEN
    IF NEW.task_id IS NOT NULL THEN
      RAISE EXCEPTION 'org_coo coo_respawn_request must have task_id NULL';
    END IF;
    IF NEW.payload IS NULL
       OR jsonb_typeof(NEW.payload::jsonb) IS DISTINCT FROM 'object'
       OR ARRAY(SELECT k FROM jsonb_object_keys(NEW.payload::jsonb) AS k ORDER BY k)
          IS DISTINCT FROM ARRAY['by_session', 'host', 'role']
       OR jsonb_typeof(NEW.payload::jsonb -> 'role') IS DISTINCT FROM 'string'
       OR ((NEW.payload::jsonb ->> 'role') IN ('cto', 'cmo', 'cgo', 'cfo')) IS DISTINCT FROM TRUE
       OR jsonb_typeof(NEW.payload::jsonb -> 'host') IS DISTINCT FROM 'string'
       OR ((NEW.payload::jsonb ->> 'host') = 'contabo') IS DISTINCT FROM TRUE
       OR jsonb_typeof(NEW.payload::jsonb -> 'by_session') IS DISTINCT FROM 'string'
       OR COALESCE(NEW.payload::jsonb ->> 'by_session', '') = '' THEN
      RAISE EXCEPTION 'org_coo coo_respawn_request payload must have keys role (cto/cmo/cgo/cfo), host (contabo), by_session';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.kind = 'coo_audit' THEN
    IF NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate' THEN
      RAISE EXCEPTION 'org_coo coo_audit must have task_id NULL and actor coo_gate';
    END IF;
    IF NEW.payload IS NULL
       OR jsonb_typeof(NEW.payload::jsonb) IS DISTINCT FROM 'object'
       OR ARRAY(SELECT k FROM jsonb_object_keys(NEW.payload::jsonb) AS k ORDER BY k)
          IS DISTINCT FROM ARRAY['input', 'ok', 'session_id', 'tool']
       OR jsonb_typeof(NEW.payload::jsonb -> 'session_id') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'session_id'), 0) NOT BETWEEN 1 AND 64
       OR jsonb_typeof(NEW.payload::jsonb -> 'tool') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'tool'), 0) NOT BETWEEN 1 AND 100
       OR jsonb_typeof(NEW.payload::jsonb -> 'input') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'input'), 2001) > 2000
       OR jsonb_typeof(NEW.payload::jsonb -> 'ok') IS DISTINCT FROM 'boolean' THEN
      RAISE EXCEPTION 'org_coo coo_audit payload must have keys session_id (1-64 chars), tool (1-100 chars), input (text, at most 2000 chars), ok (boolean)';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.kind = 'coo_field_note' THEN
    IF NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate' THEN
      RAISE EXCEPTION 'org_coo coo_field_note must have task_id NULL and actor coo_gate';
    END IF;
    IF NEW.payload IS NULL
       OR jsonb_typeof(NEW.payload::jsonb) IS DISTINCT FROM 'object'
       OR ARRAY(SELECT k FROM jsonb_object_keys(NEW.payload::jsonb) AS k ORDER BY k)
          IS DISTINCT FROM ARRAY['session_id', 'skill', 'tag', 'text']
       OR jsonb_typeof(NEW.payload::jsonb -> 'session_id') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'session_id'), 0) NOT BETWEEN 1 AND 64
       OR jsonb_typeof(NEW.payload::jsonb -> 'skill') IS DISTINCT FROM 'string'
       OR ((NEW.payload::jsonb ->> 'skill') ~ '^[A-Za-z0-9_.-]{3,80}$') IS DISTINCT FROM TRUE
       OR jsonb_typeof(NEW.payload::jsonb -> 'tag') IS DISTINCT FROM 'string'
       OR ((NEW.payload::jsonb ->> 'tag') IN ('MISSING', 'WRONG', 'COSTLY', 'CONFIRMED')) IS DISTINCT FROM TRUE
       OR jsonb_typeof(NEW.payload::jsonb -> 'text') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'text'), 0) NOT BETWEEN 1 AND 600
       OR COALESCE(position(E'\n' IN (NEW.payload::jsonb ->> 'text')), 1) > 0
       OR COALESCE(position(E'\r' IN (NEW.payload::jsonb ->> 'text')), 1) > 0 THEN
      RAISE EXCEPTION 'org_coo coo_field_note payload must have keys session_id (1-64 chars), skill (A-Za-z0-9_.- 3-80 chars), tag (MISSING/WRONG/COSTLY/CONFIRMED), text (one line, 1-600 chars)';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.kind = 'coo_agy_request' THEN
    IF NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate' THEN
      RAISE EXCEPTION 'org_coo coo_agy_request must have task_id NULL and actor coo_gate';
    END IF;
    IF NEW.payload IS NULL OR jsonb_typeof(NEW.payload::jsonb) IS DISTINCT FROM 'object' THEN
      RAISE EXCEPTION 'org_coo coo_agy_request payload must be a JSON object';
    END IF;
    IF (NEW.payload::jsonb ->> 'action') = 'list' THEN
      IF ARRAY(SELECT k FROM jsonb_object_keys(NEW.payload::jsonb) AS k ORDER BY k)
           IS DISTINCT FROM ARRAY['action', 'by_session', 'host']
         OR jsonb_typeof(NEW.payload::jsonb -> 'by_session') IS DISTINCT FROM 'string'
         OR COALESCE(length(NEW.payload::jsonb ->> 'by_session'), 0) NOT BETWEEN 1 AND 64
         OR jsonb_typeof(NEW.payload::jsonb -> 'host') IS DISTINCT FROM 'string'
         OR ((NEW.payload::jsonb ->> 'host') IN ('mac', 'contabo', 'winbox')) IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION 'org_coo coo_agy_request list payload must have keys action, by_session (1-64 chars), host (mac/contabo/winbox)';
      END IF;
      RETURN NEW;
    END IF;
    IF (NEW.payload::jsonb ->> 'action') = 'send' THEN
      IF ARRAY(SELECT k FROM jsonb_object_keys(NEW.payload::jsonb) AS k ORDER BY k)
           IS DISTINCT FROM ARRAY['action', 'by_session', 'host', 'message', 'target']
         OR jsonb_typeof(NEW.payload::jsonb -> 'by_session') IS DISTINCT FROM 'string'
         OR COALESCE(length(NEW.payload::jsonb ->> 'by_session'), 0) NOT BETWEEN 1 AND 64
         OR jsonb_typeof(NEW.payload::jsonb -> 'host') IS DISTINCT FROM 'string'
         OR ((NEW.payload::jsonb ->> 'host') IN ('mac', 'contabo', 'winbox')) IS DISTINCT FROM TRUE
         OR jsonb_typeof(NEW.payload::jsonb -> 'target') IS DISTINCT FROM 'string'
         OR ((NEW.payload::jsonb ->> 'target') ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$') IS DISTINCT FROM TRUE
         OR jsonb_typeof(NEW.payload::jsonb -> 'message') IS DISTINCT FROM 'string'
         OR COALESCE(length(NEW.payload::jsonb ->> 'message'), 0) NOT BETWEEN 1 AND 4000 THEN
        RAISE EXCEPTION 'org_coo coo_agy_request send payload must have keys action, by_session, host, target, message (1-4000 chars)';
      END IF;
      RETURN NEW;
    END IF;
    RAISE EXCEPTION 'org_coo coo_agy_request action must be list or send';
  END IF;
  IF NEW.kind = 'coo_letter_request' THEN
    IF NEW.task_id IS NOT NULL OR NEW.actor IS DISTINCT FROM 'coo_gate' THEN
      RAISE EXCEPTION 'org_coo coo_letter_request must have task_id NULL and actor coo_gate';
    END IF;
    IF NEW.payload IS NULL
       OR jsonb_typeof(NEW.payload::jsonb) IS DISTINCT FROM 'object'
       OR ARRAY(SELECT k FROM jsonb_object_keys(NEW.payload::jsonb) AS k ORDER BY k)
          IS DISTINCT FROM ARRAY['by_session', 'kind', 'message', 'role', 'subject']
       OR jsonb_typeof(NEW.payload::jsonb -> 'by_session') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'by_session'), 0) NOT BETWEEN 1 AND 64
       OR jsonb_typeof(NEW.payload::jsonb -> 'role') IS DISTINCT FROM 'string'
       OR ((NEW.payload::jsonb ->> 'role') IN ('cto', 'cmo', 'cgo', 'cfo', 'cawo', 'project_manager')) IS DISTINCT FROM TRUE
       OR jsonb_typeof(NEW.payload::jsonb -> 'kind') IS DISTINCT FROM 'string'
       OR ((NEW.payload::jsonb ->> 'kind') IN ('question', 'blocker', 'report', 'fyi')) IS DISTINCT FROM TRUE
       OR jsonb_typeof(NEW.payload::jsonb -> 'subject') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'subject'), 0) NOT BETWEEN 1 AND 120
       OR jsonb_typeof(NEW.payload::jsonb -> 'message') IS DISTINCT FROM 'string'
       OR COALESCE(length(NEW.payload::jsonb ->> 'message'), 0) NOT BETWEEN 1 AND 2000 THEN
      RAISE EXCEPTION 'org_coo coo_letter_request payload must have keys by_session (1-64 chars), role (cto/cmo/cgo/cfo/project_manager), kind (question/blocker/report/fyi), subject (1-120 chars), message (1-2000 chars)';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.kind NOT IN ('task_created', 'coo_delegate_request', 'coo_close_request') THEN
    RAISE EXCEPTION 'org_coo may not write event kind %', NEW.kind;
  END IF;
  IF NEW.task_id IS NULL OR NOT EXISTS (
       SELECT 1 FROM public.tasks t WHERE t.id = NEW.task_id AND t.owner_role = 'coo') THEN
    RAISE EXCEPTION 'org_coo may only write events of coo tasks';
  END IF;
  RETURN NEW;
END
$fn$;
