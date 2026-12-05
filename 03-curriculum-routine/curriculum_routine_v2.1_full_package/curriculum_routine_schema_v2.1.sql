-- 커리큘럼 루틴 PostgreSQL 스키마 v2.1 (구현 확정 기준본)
-- 규칙: 시각은 timestamptz(UTC), 서비스 날짜는 사용자 시간대 기준 service_date 로 별도 저장.
-- 모든 변경 가능 테이블은 version / updated_at / deleted_at 를 가진다(동기화·낙관적 락).

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- ───────── 공통 ENUM ─────────
CREATE TYPE slot_status      AS ENUM ('PLANNED','CONFIRMED','IN_PROGRESS','PENDING_TRIAGE','DONE','MISSED','CANCELLED','BLOCKED');
CREATE TYPE slot_type        AS ENUM ('STUDY','REVIEW','STARTER','DEADLINE');
CREATE TYPE cancel_reason    AS ENUM ('USER_PASS','REST_DAY','REPLAN','USER_DELETE','REVIEW_MASTERED');
CREATE TYPE exec_result      AS ENUM ('COMPLETE','PARTIAL','FAILED');
CREATE TYPE difficulty       AS ENUM ('EASY','NORMAL','HARD');
CREATE TYPE user_mode        AS ENUM ('NORMAL','LOW_ENERGY','RECOVERY');
CREATE TYPE session_status   AS ENUM ('RUNNING','PAUSED','COMPLETED','ABANDONED');
CREATE TYPE review_status    AS ENUM ('PLANNED','DONE','CANCELLED','POSTPONED','PAUSED','DEFERRED_RECOVERY');
CREATE TYPE mastery_status   AS ENUM ('LEARNING','MASTERED','ON_HOLD');
CREATE TYPE ledger_type      AS ENUM ('EARN','DEFENSE','REST_DAY','SPEND_ADVANCE','REVERT','ADJUST');
CREATE TYPE constraint_level AS ENUM ('HARD','SOFT');
CREATE TYPE constraint_kind  AS ENUM ('COST','FORMAT','LANGUAGE','ACCESS','PLATFORM','TOPIC','DURATION','DIFFICULTY');
CREATE TYPE constraint_scope AS ENUM ('GLOBAL','CURRICULUM','UNIT');
CREATE TYPE check_result     AS ENUM ('PASS','FAIL','UNKNOWN');
CREATE TYPE verify_status    AS ENUM ('UNVERIFIED','VERIFIED','BROKEN','RESTRICTED');
CREATE TYPE proposal_status  AS ENUM ('DRAFT','PENDING_REVIEW','APPROVED','APPLIED','REJECTED','EXPIRED','STALE','FAILED');
CREATE TYPE operation_type   AS ENUM ('CREATE_SLOT','MOVE_SLOT','RESCHEDULE_SLOT','REPLACE_RESOURCE','DELETE_SLOT','CANCEL_SLOT','UPDATE_CURRICULUM','UPDATE_CONSTRAINT','CHANGE_MODE');

-- ───────── 1. 사용자 · 설정 · 알림 토큰 ─────────
CREATE TABLE users (
  user_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email             text UNIQUE,
  auth_provider     text NOT NULL DEFAULT 'EMAIL',
  password_hash     text,
  email_verified_at timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  deleted_at        timestamptz
);

CREATE TABLE user_sessions (
  auth_session_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  device_label    text,
  refresh_hash    text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  expires_at      timestamptz NOT NULL,
  revoked_at      timestamptz
);

CREATE TABLE user_push_tokens (
  token_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  platform     text NOT NULL CHECK (platform IN ('WEB_PUSH','IOS','ANDROID')),
  push_token   text NOT NULL UNIQUE,
  device_label text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE user_settings (
  user_id                  uuid PRIMARY KEY REFERENCES users ON DELETE CASCADE,
  timezone                 text NOT NULL DEFAULT 'Asia/Seoul',
  day_boundary_time        time NOT NULL DEFAULT '04:00',
  current_mode             user_mode NOT NULL DEFAULT 'NORMAL',
  low_energy_date          date,
  recovery_declined_until  date,
  default_auto_start_timer boolean NOT NULL DEFAULT false,
  sleep_start              time NOT NULL DEFAULT '00:00',
  sleep_end                time NOT NULL DEFAULT '06:00',
  notification_settings    jsonb NOT NULL DEFAULT '{}',
  ai_daily_quota           int NOT NULL DEFAULT 20,
  save_balance_cap_minutes int NOT NULL DEFAULT 240,
  auto_missed_enabled      boolean NOT NULL DEFAULT false,
  auto_missed_hours        int NOT NULL DEFAULT 24,
  break_minutes            int NOT NULL DEFAULT 10,
  max_block_minutes        int NOT NULL DEFAULT 50,
  created_at               timestamptz NOT NULL DEFAULT now(),
  updated_at               timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE day_availability (
  user_id           uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  weekday           smallint NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  window_start      time NOT NULL,
  window_end        time NOT NULL,
  daily_cap_minutes int NOT NULL CHECK (daily_cap_minutes BETWEEN 30 AND 480),
  max_block_minutes int NOT NULL DEFAULT 50,
  min_block_minutes int NOT NULL DEFAULT 10,
  break_minutes     int NOT NULL DEFAULT 10,
  PRIMARY KEY (user_id, weekday),
  CHECK (window_end > window_start)
);

CREATE TABLE rule_sets (
  rule_set_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  version         int NOT NULL,
  effective_from  timestamptz NOT NULL,
  effective_until timestamptz,
  status          text NOT NULL DEFAULT 'ACTIVE'
);
CREATE TABLE rule_parameters (
  parameter_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  rule_set_id     uuid NOT NULL REFERENCES rule_sets ON DELETE CASCADE,
  parameter_key   text NOT NULL,
  parameter_value text NOT NULL,
  data_type       text NOT NULL,
  UNIQUE (rule_set_id, parameter_key)
);

-- ───────── 2. 일정 · 커리큘럼 ─────────
CREATE TABLE fixed_blocks (
  fixed_block_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id        uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  title          text NOT NULL,
  kind           text NOT NULL DEFAULT 'FIXED',
  start_time     time NOT NULL,
  end_time       time NOT NULL,
  weekdays       smallint[] NOT NULL,
  valid_from     date,
  valid_until    date,
  is_protected   boolean NOT NULL DEFAULT true,
  version        int NOT NULL DEFAULT 1,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  deleted_at     timestamptz,
  CHECK (end_time <> start_time)
);
CREATE TABLE fixed_block_exceptions (
  fixed_block_id uuid NOT NULL REFERENCES fixed_blocks ON DELETE CASCADE,
  service_date   date NOT NULL,
  PRIMARY KEY (fixed_block_id, service_date)
);

CREATE TABLE curricula (
  curriculum_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  name                  text NOT NULL,
  color                 text,
  target_end_date       date,
  forecast_end_date     date,
  actual_end_date       date,
  template_id           uuid,
  version               int NOT NULL DEFAULT 1,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  deleted_at            timestamptz,
  save_earn_cap_minutes int NOT NULL DEFAULT 240,
  UNIQUE (curriculum_id, user_id)
);

CREATE TABLE segments (
  segment_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  curriculum_id uuid NOT NULL,
  FOREIGN KEY (curriculum_id, user_id) REFERENCES curricula (curriculum_id, user_id) ON DELETE CASCADE,
  UNIQUE (segment_id, user_id),
  title         text NOT NULL,
  is_default    boolean NOT NULL DEFAULT false,
  position      int NOT NULL DEFAULT 0,
  version       int NOT NULL DEFAULT 1,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  deleted_at    timestamptz
);

CREATE TABLE segment_dependencies (
  predecessor_id uuid NOT NULL REFERENCES segments ON DELETE CASCADE,
  successor_id   uuid NOT NULL REFERENCES segments ON DELETE CASCADE,
  kind           text NOT NULL DEFAULT 'FINISH_TO_START',
  PRIMARY KEY (predecessor_id, successor_id),
  CHECK (predecessor_id <> successor_id)
);

CREATE TABLE tasks (
  task_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  segment_id        uuid NOT NULL,
  user_id           uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  FOREIGN KEY (segment_id, user_id) REFERENCES segments (segment_id, user_id) ON DELETE CASCADE,
  UNIQUE (task_id, user_id),
  title             text NOT NULL,
  position          int NOT NULL DEFAULT 0,
  total_minutes     int NOT NULL CHECK (total_minutes >= 10),
  chunk_minutes     int NOT NULL DEFAULT 30 CHECK (chunk_minutes >= 10),
  remaining_minutes int NOT NULL CHECK (remaining_minutes >= 0),
  backlog_state     text NOT NULL DEFAULT 'ACTIVE' CHECK (backlog_state IN ('ACTIVE','ARCHIVED_RECOVERY')),
  deadline_date     date,
  version           int NOT NULL DEFAULT 1,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  deleted_at        timestamptz,
  CHECK (remaining_minutes <= total_minutes)
);

CREATE TABLE slots (
  slot_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id           uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  task_id           uuid,
  segment_id        uuid,
  FOREIGN KEY (task_id, user_id) REFERENCES tasks (task_id, user_id),
  FOREIGN KEY (segment_id, user_id) REFERENCES segments (segment_id, user_id),
  UNIQUE (slot_id, user_id),
  service_date      date NOT NULL,
  start_at          timestamptz NOT NULL,
  end_at            timestamptz NOT NULL,
  planned_minutes   int NOT NULL CHECK (planned_minutes > 0),
  slot_type         slot_type NOT NULL DEFAULT 'STUDY',
  status            slot_status NOT NULL DEFAULT 'PLANNED',
  cancel_reason     cancel_reason,
  is_user_confirmed boolean NOT NULL DEFAULT false,
  is_auto_generated boolean NOT NULL DEFAULT true,
  retry_count       smallint NOT NULL DEFAULT 0,
  origin_slot_id    uuid REFERENCES slots,
  version           int NOT NULL DEFAULT 1,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  deleted_at        timestamptz,
  CHECK (end_at > start_at)
);
CREATE INDEX slots_user_day ON slots (user_id, service_date) WHERE deleted_at IS NULL;

ALTER TABLE slots ADD CONSTRAINT slots_no_overlap
  EXCLUDE USING gist (user_id WITH =, tstzrange(start_at, end_at) WITH &&)
  WHERE (status NOT IN ('CANCELLED','MISSED') AND deleted_at IS NULL);

CREATE TABLE slot_transitions (
  from_status slot_status NOT NULL,
  to_status   slot_status NOT NULL,
  event       text NOT NULL,
  PRIMARY KEY (from_status, to_status, event)
);
INSERT INTO slot_transitions VALUES
 ('PLANNED','CONFIRMED','USER_CONFIRM'),
 ('CONFIRMED','PLANNED','USER_UNCONFIRM'),
 ('PLANNED','IN_PROGRESS','SESSION_START'),
 ('CONFIRMED','IN_PROGRESS','SESSION_START'),
 ('IN_PROGRESS','PLANNED','SESSION_CANCEL'),
 ('IN_PROGRESS','DONE','RESULT_COMPLETE'),
 ('PLANNED','DONE','RESULT_COMPLETE'),
 ('PLANNED','DONE','RESULT_PARTIAL'),
 ('PLANNED','MISSED','RESULT_FAILED'),
 ('PLANNED','PENDING_TRIAGE','DAY_ROLLOVER'),
 ('CONFIRMED','PENDING_TRIAGE','DAY_ROLLOVER'),
 ('PENDING_TRIAGE','PLANNED','TRIAGE_MOVE'),
 ('PENDING_TRIAGE','CANCELLED','TRIAGE_PASS'),
 ('PENDING_TRIAGE','MISSED','TRIAGE_AUTO_MISSED'),
 ('PENDING_TRIAGE','DONE','RESULT_COMPLETE'),
 ('PLANNED','CANCELLED','PASS_OR_REST_DAY'),
 ('PLANNED','BLOCKED','RESOURCE_BROKEN'),
 ('BLOCKED','PLANNED','RESOURCE_REPLACED'),
 ('DONE','PLANNED','RECORD_REVERT'),
 ('MISSED','PLANNED','RECORD_REVERT'),
 ('CANCELLED','PLANNED','UNDO_CANCEL'),
 ('PENDING_TRIAGE','PLANNED','RECORD_REVERT');

-- ───────── 3. 실행 · 기록 ─────────
CREATE TABLE execution_sessions (
  session_id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id               uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  slot_id               uuid NOT NULL,
  FOREIGN KEY (slot_id, user_id) REFERENCES slots (slot_id, user_id),
  device_id             text,
  status                session_status NOT NULL DEFAULT 'RUNNING',
  started_at            timestamptz NOT NULL DEFAULT now(),
  ended_at              timestamptz,
  wall_clock_seconds    int NOT NULL DEFAULT 0,
  user_reported_minutes int,
  version               int NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX one_active_session ON execution_sessions (user_id) WHERE status IN ('RUNNING','PAUSED');

CREATE TABLE session_events (
  event_id    bigserial PRIMARY KEY,
  session_id  uuid NOT NULL REFERENCES execution_sessions ON DELETE CASCADE,
  event_type  text NOT NULL CHECK (event_type IN ('START','PAUSE','RESUME','END','ABANDON','TAKEOVER')),
  occurred_at timestamptz NOT NULL DEFAULT now(),
  device_id   text
);

CREATE TABLE execution_logs (
  execution_log_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slot_id              uuid NOT NULL,
  user_id              uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  FOREIGN KEY (slot_id, user_id) REFERENCES slots (slot_id, user_id),
  session_id           uuid REFERENCES execution_sessions,
  completion_ratio     numeric(4,2) NOT NULL CHECK (completion_ratio BETWEEN 0 AND 1),
  actual_minutes       int NOT NULL CHECK (actual_minutes >= 0),
  result               exec_result NOT NULL,
  perceived_difficulty difficulty,
  memo                 text,
  idempotency_key      text NOT NULL,
  reverted_at          timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, idempotency_key)
);
CREATE UNIQUE INDEX one_live_log_per_slot ON execution_logs (slot_id) WHERE reverted_at IS NULL;

-- ───────── 4. 복습 ─────────
CREATE TABLE review_links (
  review_id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id                 uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  segment_id              uuid NOT NULL REFERENCES segments,
  source_execution_log_id uuid NOT NULL REFERENCES execution_logs,
  parent_review_id        uuid REFERENCES review_links,
  slot_id                 uuid REFERENCES slots,
  review_sequence         int NOT NULL,
  review_type             text NOT NULL DEFAULT 'SCHEDULED' CHECK (review_type IN ('SCHEDULED','HARD_EXTRA')),
  interval_days           int NOT NULL,
  planned_minutes         int NOT NULL,
  due_at                  timestamptz NOT NULL,
  status                  review_status NOT NULL DEFAULT 'PLANNED',
  UNIQUE (source_execution_log_id, review_sequence, review_type)
);
CREATE TABLE segment_review_states (
  segment_id       uuid PRIMARY KEY REFERENCES segments ON DELETE CASCADE,
  mastery_status   mastery_status NOT NULL DEFAULT 'LEARNING',
  hard_extra_count int NOT NULL DEFAULT 0 CHECK (hard_extra_count <= 2),
  last_reviewed_at timestamptz,
  next_review_at   timestamptz
);

-- ───────── 5. 세이브 · 회복 · 하루 마감 · 공식 휴식일 ─────────
CREATE TABLE save_ledger (
  ledger_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  curriculum_id   uuid REFERENCES curricula,
  transaction_type ledger_type NOT NULL,
  amount_minutes  int NOT NULL CHECK (amount_minutes <> 0),
  related_slot_id uuid REFERENCES slots,
  related_log_id  uuid REFERENCES execution_logs,
  idempotency_key text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, idempotency_key)
);
CREATE VIEW save_balance AS
  SELECT user_id, COALESCE(sum(amount_minutes),0) AS balance_minutes,
         floor(COALESCE(sum(amount_minutes),0)/30.0)::int AS tickets,
         COALESCE(sum(amount_minutes),0) % 30 AS gauge_minutes
  FROM save_ledger GROUP BY user_id;

CREATE TABLE save_defense_applications (
  defense_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  slot_id    uuid NOT NULL UNIQUE,
  FOREIGN KEY (slot_id, user_id) REFERENCES slots (slot_id, user_id),
  ledger_id  uuid NOT NULL REFERENCES save_ledger,
  applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE recovery_sessions (
  recovery_session_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id             uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  trigger_type        text NOT NULL CHECK (trigger_type IN ('MISSED_2D','MISSED_3D','INACTIVE_14D','USER_CHOICE')),
  step                smallint NOT NULL DEFAULT 1 CHECK (step BETWEEN 1 AND 3),
  started_at          timestamptz NOT NULL DEFAULT now(),
  ended_at            timestamptz,
  status              text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('PROPOSED','ACTIVE','COMPLETED','DECLINED'))
);
CREATE UNIQUE INDEX one_active_recovery ON recovery_sessions (user_id) WHERE status = 'ACTIVE';

CREATE TABLE daily_shutdowns (
  shutdown_id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id                 uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  service_date            date NOT NULL,
  shutdown_at             timestamptz NOT NULL DEFAULT now(),
  total_completed_minutes int NOT NULL DEFAULT 0,
  completed_slot_count    int NOT NULL DEFAULT 0,
  pending_triage_count    int NOT NULL DEFAULT 0,
  status                  text NOT NULL DEFAULT 'DONE',
  UNIQUE (user_id, service_date)
);

CREATE TABLE rest_days (
  user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  service_date date NOT NULL,
  cost_minutes int NOT NULL CHECK (cost_minutes IN (60,90,120)),
  ledger_id    uuid NOT NULL REFERENCES save_ledger,
  cancelled_at timestamptz,
  PRIMARY KEY (user_id, service_date)
);

-- ───────── 6. 자료 · 제약 조건 ─────────
CREATE TABLE resources (
  resource_id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  title               text NOT NULL,
  resource_type       text NOT NULL,
  canonical_url       text CHECK (canonical_url IS NULL OR canonical_url ~* '^https://'),
  action_url          text CHECK (action_url IS NULL OR action_url ~* '^https://'),
  fallback_url        text CHECK (fallback_url IS NULL OR fallback_url ~* '^https://'),
  platform            text,
  source_type         text NOT NULL DEFAULT 'MANUAL' CHECK (source_type IN ('USER_PLAYLIST','AI_CURATED','MANUAL','CATALOG')),
  duration_seconds    int,
  language            text,
  subtitle_languages  text[],
  access_type         text,
  requires_login      boolean,
  embeddable          boolean,
  verification_status verify_status NOT NULL DEFAULT 'UNVERIFIED',
  last_verified_at    timestamptz
);
CREATE TABLE user_resources (
  user_id                 uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  resource_id             uuid NOT NULL REFERENCES resources ON DELETE CASCADE,
  memo                    text,
  resume_position_seconds int,
  rating                  smallint,
  is_hidden               boolean NOT NULL DEFAULT false,
  PRIMARY KEY (user_id, resource_id)
);
CREATE TABLE resource_collections (
  collection_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  source_url      text NOT NULL CHECK (source_url ~* '^https://'),
  title           text,
  fetched_at      timestamptz,
  source_revision text
);
CREATE TABLE resource_collection_items (
  collection_id uuid NOT NULL REFERENCES resource_collections ON DELETE CASCADE,
  resource_id   uuid NOT NULL REFERENCES resources,
  position      int NOT NULL,
  PRIMARY KEY (collection_id, resource_id)
);
CREATE TABLE unit_resources (
  segment_id   uuid NOT NULL REFERENCES segments ON DELETE CASCADE,
  resource_id  uuid NOT NULL REFERENCES resources,
  mapping      text NOT NULL DEFAULT '1:1' CHECK (mapping IN ('1:1','N:1','1:N','TIME_SPLIT')),
  from_seconds int,
  to_seconds   int,
  position     int NOT NULL DEFAULT 0,
  PRIMARY KEY (segment_id, resource_id, position)
);
CREATE TABLE slot_resources (
  slot_id     uuid NOT NULL REFERENCES slots ON DELETE CASCADE,
  resource_id uuid NOT NULL REFERENCES resources,
  position    int NOT NULL DEFAULT 0,
  is_default  boolean NOT NULL DEFAULT false,
  PRIMARY KEY (slot_id, resource_id)
);
CREATE TABLE resource_progress (
  user_id          uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  resource_id      uuid NOT NULL REFERENCES resources,
  position_seconds int NOT NULL,
  source           text NOT NULL DEFAULT 'MANUAL',
  updated_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, resource_id)
);
CREATE TABLE resource_verification_logs (
  log_id      bigserial PRIMARY KEY,
  resource_id uuid NOT NULL REFERENCES resources ON DELETE CASCADE,
  status      verify_status NOT NULL,
  detail      text,
  checked_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE user_constraints (
  constraint_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id       uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  kind          constraint_kind NOT NULL,
  level         constraint_level NOT NULL,
  scope         constraint_scope NOT NULL DEFAULT 'GLOBAL',
  curriculum_id uuid REFERENCES curricula,
  segment_id    uuid REFERENCES segments,
  params        jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  deleted_at    timestamptz
);
CREATE TABLE constraint_check_results (
  resource_id   uuid NOT NULL REFERENCES resources ON DELETE CASCADE,
  constraint_id uuid NOT NULL REFERENCES user_constraints ON DELETE CASCADE,
  result        check_result NOT NULL,
  checked_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (resource_id, constraint_id)
);

-- ───────── 7. AI · 변경 관리 · 동기화 · 알림 · 템플릿 ─────────
CREATE TABLE plan_revisions (
  revision_id  bigserial PRIMARY KEY,
  user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  actor        text NOT NULL CHECK (actor IN ('USER','ENGINE','AI_APPROVED','RECOVERY','SYSTEM')),
  summary      text,
  before_state jsonb,
  after_state  jsonb,
  reverted_by  bigint REFERENCES plan_revisions,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ai_conversations (
  conversation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ai_messages (
  message_id      bigserial PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES ai_conversations ON DELETE CASCADE,
  role            text NOT NULL,
  content         text NOT NULL,
  input_tokens    int,
  output_tokens   int,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ai_change_requests (
  request_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  conversation_id uuid REFERENCES ai_conversations,
  request_text    text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ai_change_proposals (
  proposal_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  request_id       uuid REFERENCES ai_change_requests,
  user_id          uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  base_revision_id bigint NOT NULL REFERENCES plan_revisions,
  status           proposal_status NOT NULL DEFAULT 'DRAFT',
  expires_at       timestamptz NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  approved_at      timestamptz,
  applied_at       timestamptz
);
CREATE TABLE ai_change_operations (
  operation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  proposal_id  uuid NOT NULL REFERENCES ai_change_proposals ON DELETE CASCADE,
  op_type      operation_type NOT NULL,
  target_id    uuid,
  before_value jsonb,
  after_value  jsonb,
  reason       text,
  is_selected  boolean NOT NULL DEFAULT true
);

CREATE TABLE sync_operations (
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  idempotency_key text NOT NULL,
  device_id       text,
  op_type         text NOT NULL,
  payload         jsonb NOT NULL,
  base_version    int,
  status          text NOT NULL DEFAULT 'APPLIED' CHECK (status IN ('APPLIED','CONFLICT','REJECTED')),
  created_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, idempotency_key)
);
CREATE TABLE notifications (
  notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id         uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  kind            text NOT NULL,
  payload         jsonb,
  scheduled_at    timestamptz NOT NULL,
  sent_at         timestamptz,
  acted_at        timestamptz
);
CREATE TABLE automation_events (
  event_id   bigserial PRIMARY KEY,
  user_id    uuid NOT NULL REFERENCES users ON DELETE CASCADE,
  kind       text NOT NULL,
  detail     jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE curriculum_templates (
  template_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name        text NOT NULL,
  description text,
  structure   jsonb NOT NULL
);

-- ───────── 8. 자정 넘김 고정 일정 분할 조회 함수 (v2.1 신규) ─────────
CREATE OR REPLACE FUNCTION get_effective_fixed_blocks(p_user_id uuid, p_service_date date)
RETURNS TABLE (
  fixed_block_id uuid,
  title text,
  kind text,
  seg_start time,
  seg_end time,
  is_protected boolean
) LANGUAGE sql STABLE AS $$
  -- 1. 당일 시작하는 일반 일정 (end_time > start_time) 및 자정 넘김 전반부 (end_time < start_time -> start_time ~ 23:59:59)
  SELECT f.fixed_block_id, f.title, f.kind,
         f.start_time AS seg_start,
         CASE WHEN f.end_time > f.start_time THEN f.end_time ELSE '23:59:59'::time END AS seg_end,
         f.is_protected
  FROM fixed_blocks f
  WHERE f.user_id = p_user_id AND f.deleted_at IS NULL
    AND EXTRACT(DOW FROM p_service_date)::smallint = ANY(f.weekdays)
    AND (f.valid_from IS NULL OR p_service_date >= f.valid_from)
    AND (f.valid_until IS NULL OR p_service_date <= f.valid_until)
    AND NOT EXISTS (SELECT 1 FROM fixed_block_exceptions e WHERE e.fixed_block_id = f.fixed_block_id AND e.service_date = p_service_date)
  UNION ALL
  -- 2. 전날 시작해 자정을 넘겨 당일 새벽에 끝나는 일정 (end_time < start_time -> 00:00:00 ~ end_time)
  SELECT f.fixed_block_id, f.title, f.kind,
         '00:00:00'::time AS seg_start,
         f.end_time AS seg_end,
         f.is_protected
  FROM fixed_blocks f
  WHERE f.user_id = p_user_id AND f.deleted_at IS NULL
    AND f.end_time < f.start_time
    AND EXTRACT(DOW FROM (p_service_date - 1))::smallint = ANY(f.weekdays)
    AND (f.valid_from IS NULL OR (p_service_date - 1) >= f.valid_from)
    AND (f.valid_until IS NULL OR (p_service_date - 1) <= f.valid_until)
    AND NOT EXISTS (SELECT 1 FROM fixed_block_exceptions e WHERE e.fixed_block_id = f.fixed_block_id AND e.service_date = (p_service_date - 1))
$$;

-- ───────── 9. DB 무결성 트리거 ─────────
CREATE FUNCTION enforce_slot_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
       SELECT 1 FROM slot_transitions t WHERE t.from_status = OLD.status AND t.to_status = NEW.status) THEN
    RAISE EXCEPTION 'slot %: % -> % 전이는 허용되지 않습니다', OLD.slot_id, OLD.status, NEW.status USING ERRCODE = '23514';
  END IF;
  NEW.version := OLD.version + 1;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER slots_transition BEFORE UPDATE ON slots FOR EACH ROW EXECUTE FUNCTION enforce_slot_transition();

CREATE FUNCTION enforce_save_balance() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE bal int;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended(NEW.user_id::text, 0));
  SELECT COALESCE(sum(amount_minutes),0) INTO bal FROM save_ledger WHERE user_id = NEW.user_id;
  IF bal + NEW.amount_minutes < 0 THEN
    RAISE EXCEPTION '세이브 잔액이 부족합니다 (잔액 %, 요청 %)', bal, NEW.amount_minutes USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER save_ledger_balance BEFORE INSERT ON save_ledger FOR EACH ROW EXECUTE FUNCTION enforce_save_balance();

CREATE FUNCTION forbid_ledger_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'save_ledger 는 수정/삭제할 수 없습니다. 보정 거래를 추가하세요'; END $$;
CREATE TRIGGER save_ledger_immutable BEFORE UPDATE OR DELETE ON save_ledger FOR EACH ROW EXECUTE FUNCTION forbid_ledger_change();

CREATE FUNCTION forbid_dependency_cycle() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (
    WITH RECURSIVE up(id) AS (
      SELECT NEW.predecessor_id
      UNION
      SELECT d.predecessor_id FROM segment_dependencies d JOIN up ON d.successor_id = up.id
    ) SELECT 1 FROM up WHERE id = NEW.successor_id
  ) THEN
    RAISE EXCEPTION '선후 관계 순환이 생깁니다' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER segment_dependencies_dag BEFORE INSERT OR UPDATE ON segment_dependencies FOR EACH ROW EXECUTE FUNCTION forbid_dependency_cycle();
