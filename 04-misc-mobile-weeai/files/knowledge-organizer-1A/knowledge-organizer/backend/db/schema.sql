-- Knowledge Organizer 1-A 스키마. 이 DB는 보조 인덱스·작업 이력 저장소이며 지식의 원본이 아니다.
-- 지식의 원본은 Obsidian Vault의 Markdown 파일이다.

CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vaults (
  vault_id        TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  root_path       TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('SCANNING','CONNECTED','DISCONNECTED')),
  last_scanned_at TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS folders (
  folder_id   TEXT PRIMARY KEY,
  vault_id    TEXT NOT NULL REFERENCES vaults(vault_id),
  parent_id   TEXT,
  name        TEXT NOT NULL,
  path        TEXT NOT NULL,
  path_key    TEXT NOT NULL,
  ai_excluded INTEGER NOT NULL DEFAULT 0 CHECK (ai_excluded IN (0,1)),
  doc_count   INTEGER NOT NULL DEFAULT 0,
  is_deleted  INTEGER NOT NULL DEFAULT 0,
  indexed_at  TEXT NOT NULL,
  UNIQUE (vault_id, path_key)
);

CREATE TABLE IF NOT EXISTS documents (
  document_id    TEXT PRIMARY KEY,
  vault_id       TEXT NOT NULL REFERENCES vaults(vault_id),
  folder_id      TEXT REFERENCES folders(folder_id),
  frontmatter_id TEXT,                       -- UNIQUE 아님: 노트 복제로 중복될 수 있다 (id_conflict 로 표시)
  id_conflict    INTEGER NOT NULL DEFAULT 0,
  title          TEXT NOT NULL,
  path           TEXT NOT NULL,
  path_key       TEXT NOT NULL,
  content_hash   TEXT NOT NULL,
  file_size      INTEGER NOT NULL,
  modified_ns    INTEGER NOT NULL,
  modified_at    TEXT NOT NULL,
  indexed_at     TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','MISSING')),
  UNIQUE (vault_id, path_key)
);
CREATE INDEX IF NOT EXISTS idx_documents_vault_status ON documents(vault_id, status);
CREATE INDEX IF NOT EXISTS idx_documents_fmid ON documents(frontmatter_id);

CREATE TABLE IF NOT EXISTS sources (
  source_id       TEXT PRIMARY KEY,
  vault_id        TEXT NOT NULL REFERENCES vaults(vault_id),
  input_type      TEXT NOT NULL CHECK (input_type IN ('TXT','PASTE')),
  filename        TEXT,
  raw_text        TEXT NOT NULL,
  normalized_text TEXT NOT NULL,
  content_hash    TEXT NOT NULL,
  encoding        TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'STORED',
  created_at      TEXT NOT NULL,
  UNIQUE (vault_id, content_hash)
);

CREATE TABLE IF NOT EXISTS jobs (
  job_id           TEXT PRIMARY KEY,
  source_id        TEXT NOT NULL REFERENCES sources(source_id),
  vault_id         TEXT NOT NULL REFERENCES vaults(vault_id),
  status           TEXT NOT NULL,
  current_stage    TEXT,
  progress         INTEGER NOT NULL DEFAULT 0,
  provider         TEXT NOT NULL DEFAULT 'heuristic' CHECK (provider IN ('heuristic','llm')),
  title_hint       TEXT,
  target_folder_id TEXT,
  consent_id       TEXT,
  error_code       TEXT,
  error_message    TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  completed_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS analysis_results (
  result_id           TEXT PRIMARY KEY,
  job_id              TEXT NOT NULL REFERENCES jobs(job_id),
  result_type         TEXT NOT NULL DEFAULT 'CREATE' CHECK (result_type = 'CREATE'),
  status              TEXT NOT NULL,
  current_revision_id TEXT,                 -- 순환 참조를 피하려고 FK 를 걸지 않는다
  target_path         TEXT NOT NULL DEFAULT '',
  validation_status   TEXT,
  validation_errors   TEXT NOT NULL DEFAULT '[]',
  warnings            TEXT NOT NULL DEFAULT '[]',
  basis               TEXT NOT NULL DEFAULT '{}',
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_results_job ON analysis_results(job_id, status);

CREATE TABLE IF NOT EXISTS result_revisions (
  revision_id        TEXT PRIMARY KEY,
  result_id          TEXT NOT NULL REFERENCES analysis_results(result_id),
  revision_no        INTEGER NOT NULL,
  parent_revision_id TEXT,
  author_type        TEXT NOT NULL CHECK (author_type IN ('AI','USER')),
  engine             TEXT NOT NULL,
  proposed_path      TEXT NOT NULL,
  markdown_content   TEXT NOT NULL,
  content_hash       TEXT NOT NULL,
  created_at         TEXT NOT NULL,
  UNIQUE (result_id, revision_no)
);

CREATE TABLE IF NOT EXISTS approval_records (
  approval_id           TEXT PRIMARY KEY,
  result_id             TEXT NOT NULL REFERENCES analysis_results(result_id),
  revision_id           TEXT NOT NULL REFERENCES result_revisions(revision_id),
  action                TEXT NOT NULL CHECK (action IN ('APPROVE','REJECT','DEFER')),
  approved_path         TEXT,
  approved_content_hash TEXT,
  note                  TEXT,
  created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS operation_journal (
  operation_id      TEXT PRIMARY KEY,
  result_id         TEXT NOT NULL REFERENCES analysis_results(result_id),
  revision_id       TEXT NOT NULL REFERENCES result_revisions(revision_id),
  approval_id       TEXT NOT NULL REFERENCES approval_records(approval_id),
  vault_id          TEXT NOT NULL REFERENCES vaults(vault_id),
  operation_type    TEXT NOT NULL DEFAULT 'CREATE' CHECK (operation_type = 'CREATE'),
  status            TEXT NOT NULL CHECK (status IN
    ('PREPARED','TEMP_WRITTEN','TARGET_VALIDATED','FILE_COMMITTED','DB_COMMITTED',
     'COMPLETED','SAVE_FAILED','NEEDS_RECOVERY','ABORTED')),
  target_path       TEXT NOT NULL,
  target_path_key   TEXT NOT NULL,
  temp_path         TEXT NOT NULL,           -- Vault 기준 상대 경로
  expected_new_hash TEXT NOT NULL,
  actual_file_hash  TEXT,
  error_code        TEXT,
  error_message     TEXT,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);
-- 같은 대상 경로, 같은 결과에 활성 저널은 하나만 존재할 수 있다.
CREATE UNIQUE INDEX IF NOT EXISTS uq_journal_active_target ON operation_journal(vault_id, target_path_key)
  WHERE status IN ('PREPARED','TEMP_WRITTEN','TARGET_VALIDATED','FILE_COMMITTED','DB_COMMITTED','NEEDS_RECOVERY');
CREATE UNIQUE INDEX IF NOT EXISTS uq_journal_active_result ON operation_journal(result_id)
  WHERE status IN ('PREPARED','TEMP_WRITTEN','TARGET_VALIDATED','FILE_COMMITTED','DB_COMMITTED','NEEDS_RECOVERY');

CREATE TABLE IF NOT EXISTS idempotency_keys (
  key          TEXT PRIMARY KEY,
  request_hash TEXT NOT NULL,
  operation_id TEXT NOT NULL REFERENCES operation_journal(operation_id),
  created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS operation_logs (
  log_id       TEXT PRIMARY KEY,
  operation_id TEXT NOT NULL,
  stage        TEXT NOT NULL,
  level        TEXT NOT NULL DEFAULT 'INFO',
  message      TEXT NOT NULL,
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oplogs_op ON operation_logs(operation_id, created_at);

-- 모든 상태 전이의 감사 기록 (states.py 의 전이 함수만 기록한다)
CREATE TABLE IF NOT EXISTS status_history (
  history_id  INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_type TEXT NOT NULL,
  entity_id   TEXT NOT NULL,
  from_status TEXT,
  to_status   TEXT NOT NULL,
  reason      TEXT,
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_entity ON status_history(entity_type, entity_id);

-- 외부 LLM 전송 동의. 동의한 payload 의 해시·크기·전송 대상 목록을 남긴다.
CREATE TABLE IF NOT EXISTS llm_consents (
  consent_id    TEXT PRIMARY KEY,
  vault_id      TEXT NOT NULL,
  source_id     TEXT NOT NULL,
  payload_hash  TEXT NOT NULL,
  payload_json  TEXT NOT NULL,
  payload_bytes INTEGER NOT NULL,
  folders_sent  TEXT NOT NULL,
  docs_sent     TEXT NOT NULL,
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage (
  usage_id      TEXT PRIMARY KEY,
  job_id        TEXT NOT NULL,
  stage         TEXT NOT NULL,
  model         TEXT NOT NULL,
  input_tokens  INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  created_at    TEXT NOT NULL
);

-- 불변성 보장: 리비전과 승인 기록은 수정·삭제할 수 없다.
CREATE TRIGGER IF NOT EXISTS trg_revisions_no_update BEFORE UPDATE ON result_revisions
BEGIN SELECT RAISE(ABORT, 'result_revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_revisions_no_delete BEFORE DELETE ON result_revisions
BEGIN SELECT RAISE(ABORT, 'result_revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_approvals_no_update BEFORE UPDATE ON approval_records
BEGIN SELECT RAISE(ABORT, 'approval_records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_approvals_no_delete BEFORE DELETE ON approval_records
BEGIN SELECT RAISE(ABORT, 'approval_records are immutable'); END;
