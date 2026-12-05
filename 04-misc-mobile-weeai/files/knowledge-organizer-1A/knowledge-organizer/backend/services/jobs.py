"""Job 생성, 파이프라인 실행, 재시도·취소·재분석.

저장 전에는 Vault 에 어떤 파일도 만들지 않는다. 파이프라인은 DB 에 '초안'만 기록한다.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
import uuid

from backend.config import AppConfig
from backend.core import states
from backend.core.clock import utc_now
from backend.core.frontmatter import normalize_markdown
from backend.core.paths import make_path_key
from backend.core.validator import validate_markdown_draft
from backend.db import database as db
from backend.errors import AppError, Conflict, InvalidState, NotFound
from backend.services import usage
from backend.services.vault import effective_ai_excluded
from backend.services.drafting import (
    DraftContext, FolderCandidate, HeuristicProvider, SimilarDoc, assemble_markdown, find_similar, safe_filename,
)
from backend.services.llm import (
    AnalyzePayload, LLMClient, LLMDraftProvider, LLMError, build_analyze_payload, estimate_tokens,
)

log = logging.getLogger("ko.jobs")


class _Cancelled(Exception):
    pass


def _similar_warning(similar: list[SimilarDoc]) -> list[str]:
    if not similar:
        return []
    names = ", ".join(d.path for d in similar[:3])
    return [f"SIMILAR_DOCS: 유사한 기존 문서 후보가 있습니다 ({names}). 중복 생성인지 확인하세요."]


class JobService:
    def __init__(self, config: AppConfig, llm_client: LLMClient | None = None):
        self.config = config
        self.db_path = config.db_path
        self.llm_client = llm_client

    # ------------------------------------------------------------ 컨텍스트
    def _build_context(self, conn, vault_id: str, source, title_hint: str | None, target_folder_id: str | None, for_llm: bool):
        rows = conn.execute("SELECT folder_id, path, ai_excluded FROM folders WHERE vault_id = ? AND is_deleted = 0 ORDER BY path", (vault_id,)).fetchall()
        excluded = effective_ai_excluded(conn, vault_id)
        folders = [FolderCandidate(r["folder_id"], r["path"], r["folder_id"] in excluded) for r in rows]
        if target_folder_id and not any(f.folder_id == target_folder_id for f in folders):
            raise NotFound("선택한 대상 폴더를 찾을 수 없습니다. Vault 를 다시 스캔하세요.", code="FOLDER_NOT_FOUND")
        similar = find_similar(conn, vault_id, source["normalized_text"], excluded_folder_ids=excluded if for_llm else None)
        return DraftContext(source_text=source["normalized_text"], source_hash=source["content_hash"], title_hint=title_hint,
                            folders=folders, target_folder_id=target_folder_id, similar=similar, for_llm=for_llm)

    def _titles_by_folder(self, conn, vault_id: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for r in conn.execute("SELECT folder_id, title FROM documents WHERE vault_id = ? AND status = 'ACTIVE' AND folder_id IS NOT NULL", (vault_id,)):
            out.setdefault(r["folder_id"], []).append(r["title"])
        return out

    def _require_vault(self, conn, vault_id: str):
        v = conn.execute("SELECT * FROM vaults WHERE vault_id = ?", (vault_id,)).fetchone()
        if not v:
            raise NotFound("Vault 를 찾을 수 없습니다.", code="VAULT_NOT_FOUND")
        if v["status"] != "CONNECTED":
            raise Conflict("Vault 가 연결되어 있지 않습니다.", code="VAULT_NOT_READY")
        return v

    def _load_source(self, conn, source_id: str):
        s = conn.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        if not s:
            raise NotFound("원본 자료를 찾을 수 없습니다.", code="SOURCE_NOT_FOUND")
        return s

    # ------------------------------------------------------------ LLM 미리보기·동의
    def preview_llm(self, source_id: str, title_hint: str | None, target_folder_id: str | None) -> dict:
        reasons = self.config.llm_unavailable_reasons()
        if self.llm_client is None and not reasons:
            reasons = ["LLM 클라이언트가 준비되지 않았습니다."]
        if reasons:
            return {"available": False, "reasons": reasons}
        with db.session(self.db_path) as conn:
            src = self._load_source(conn, source_id)
            vault = self._require_vault(conn, src["vault_id"])
            if len(src["normalized_text"]) > self.config.llm_max_source_chars:
                raise AppError(f"원문이 {self.config.llm_max_source_chars:,}자를 넘어 외부 LLM 으로 보낼 수 없습니다. "
                               "나누어 입력하거나 규칙 기반 엔진을 사용하세요.", code="LLM_SOURCE_TOO_LARGE")
            ctx = self._build_context(conn, vault["vault_id"], src, title_hint, target_folder_id, for_llm=True)
            payload = build_analyze_payload(ctx)
            est = estimate_tokens(len(src["normalized_text"]))
            summary = usage.usage_summary(conn, self.config.llm_monthly_token_limit)
        return {
            "available": True, "payload_hash": payload.hash(), "payload_bytes": payload.total_bytes,
            "system_prompt": payload.system, "user_payload": payload.user,
            "folders_sent": payload.folders_sent, "docs_sent": payload.docs_sent,
            "models": {"analyze": self.config.llm_model_analyze, "draft": self.config.llm_model_draft},
            "estimate": est, "usage": summary,
            "notice": ("원문 전체가 외부 LLM 제공자에게 두 번(분석·초안) 전송됩니다. 기존 노트의 본문은 전송하지 않으며, "
                       "표시된 폴더 경로와 유사 문서의 제목·경로만 함께 전송됩니다. Digital Self 보호 폴더는 포함되지 않습니다."),
        }

    def _make_consent(self, conn, vault_id: str, source, title_hint, target_folder_id, consent_hash: str | None) -> str:
        reasons = self.config.llm_unavailable_reasons()
        if reasons or self.llm_client is None:
            raise AppError("외부 LLM 을 사용할 수 없습니다: " + " ".join(reasons or ["클라이언트 없음"]), code="LLM_UNAVAILABLE")
        if not consent_hash:
            raise AppError("외부 전송 동의가 필요합니다. 미리보기를 확인하고 payload 해시에 동의하세요.", code="CONSENT_REQUIRED", status_code=403)
        if len(source["normalized_text"]) > self.config.llm_max_source_chars:
            raise AppError("원문이 너무 길어 외부 LLM 으로 보낼 수 없습니다.", code="LLM_SOURCE_TOO_LARGE")
        ctx = self._build_context(conn, vault_id, source, title_hint, target_folder_id, for_llm=True)
        payload = build_analyze_payload(ctx)
        if payload.hash() != consent_hash:
            raise Conflict("미리보기 이후 전송 내용이 바뀌었습니다(폴더·문서 목록 변경 등). 미리보기를 다시 확인하세요.", code="CONSENT_MISMATCH")
        self._check_budget(conn, len(source["normalized_text"]))
        cid = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO llm_consents(consent_id, vault_id, source_id, payload_hash, payload_json, payload_bytes, folders_sent, docs_sent, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (cid, vault_id, source["source_id"], payload.hash(), payload.as_json(), payload.total_bytes,
             json.dumps(payload.folders_sent, ensure_ascii=False), json.dumps(payload.docs_sent, ensure_ascii=False), utc_now()))
        return cid

    def _check_budget(self, conn, source_chars: int) -> None:
        est = estimate_tokens(source_chars)
        used = usage.month_total_tokens(conn)
        if used + est["total_high"] > self.config.llm_monthly_token_limit:
            raise Conflict(f"월 토큰 한도를 넘을 수 있어 시작하지 않습니다 (사용 {used:,} + 예상 최대 {est['total_high']:,} > 한도 "
                           f"{self.config.llm_monthly_token_limit:,}).", code="LLM_BUDGET_EXCEEDED")

    # ------------------------------------------------------------ Job 생성
    def create_job(self, source_id: str, title_hint: str | None, target_folder_id: str | None,
                   provider: str = "heuristic", consent_payload_hash: str | None = None) -> dict:
        if provider not in ("heuristic", "llm"):
            raise AppError("provider 는 heuristic 또는 llm 이어야 합니다.", code="INVALID_PROVIDER")
        now = utc_now()
        job_id = str(uuid.uuid4())
        with db.session(self.db_path) as conn:
            src = self._load_source(conn, source_id)
            vault = self._require_vault(conn, src["vault_id"])
            if target_folder_id:
                if not conn.execute("SELECT 1 FROM folders WHERE folder_id = ? AND vault_id = ? AND is_deleted = 0", (target_folder_id, vault["vault_id"])).fetchone():
                    raise NotFound("선택한 대상 폴더를 찾을 수 없습니다.", code="FOLDER_NOT_FOUND")
            with db.tx(conn):
                consent_id = None
                if provider == "llm":
                    consent_id = self._make_consent(conn, vault["vault_id"], src, title_hint, target_folder_id, consent_payload_hash)
                conn.execute(
                    """INSERT INTO jobs(job_id, source_id, vault_id, status, current_stage, progress, provider, title_hint, target_folder_id,
                                        consent_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (job_id, source_id, vault["vault_id"], states.JOB_UPLOADED, "Queued", 0, provider,
                     (title_hint or None), target_folder_id, consent_id, now, now))
                states._record(conn, "job", job_id, None, states.JOB_UPLOADED, "작업 생성")
        return {"job_id": job_id, "status": states.JOB_UPLOADED, "progress": 0, "provider": provider}

    # ------------------------------------------------------------ 실행
    def run_job(self, job_id: str, reanalyze_result_id: str | None = None) -> None:
        try:
            self._run(job_id, reanalyze_result_id)
        except _Cancelled:
            return
        except (AppError, LLMError) as exc:
            self._fail(job_id, getattr(exc, "code", "PIPELINE_ERROR"), getattr(exc, "message", str(exc)), reanalyze_result_id)
        except Exception as exc:  # noqa: BLE001 - 예상 밖 오류도 Job 을 FAILED 로 남긴다
            log.exception("pipeline error job=%s", job_id)
            self._fail(job_id, "PIPELINE_ERROR", f"예상하지 못한 오류({type(exc).__name__})가 발생했습니다.", reanalyze_result_id)

    def _fail(self, job_id: str, code: str, message: str, reanalyze_result_id: str | None) -> None:
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                row = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if not row or row["status"] == states.JOB_CANCELLED:
                    return
                if reanalyze_result_id:
                    states.record_job_error(conn, job_id, code, message[:500])
                    states.recompute_job_status(conn, job_id)
                else:
                    states.set_job_base_status(conn, job_id, states.JOB_FAILED, error_code=code, error_message=message[:500])

    def _check_cancel(self, conn, job_id: str) -> None:
        row = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row or row["status"] == states.JOB_CANCELLED:
            raise _Cancelled()

    def _stage(self, job_id: str, stage: str, progress: int) -> None:
        with db.session(self.db_path) as conn:
            self._check_cancel(conn, job_id)
            with db.tx(conn):
                states.record_job_stage(conn, job_id, stage, progress)

    def _run(self, job_id: str, reanalyze_result_id: str | None) -> None:
        with db.session(self.db_path) as conn:
            job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not job:
                raise NotFound("작업을 찾을 수 없습니다.")
            if not reanalyze_result_id:
                if job["status"] != states.JOB_UPLOADED:
                    raise InvalidState("대기 중인 작업만 실행할 수 있습니다.", code="INVALID_JOB_STATE")
                with db.tx(conn):
                    states.set_job_base_status(conn, job_id, states.JOB_ANALYZING, stage="Input Processing", progress=10)
            else:
                with db.tx(conn):
                    states.record_job_stage(conn, job_id, "Input Processing", 10)
                    states.record_job_error(conn, job_id, None, None)
            src = self._load_source(conn, job["source_id"])
            vault = self._require_vault(conn, job["vault_id"])
            for_llm = job["provider"] == "llm"
            ctx = self._build_context(conn, vault["vault_id"], src, job["title_hint"], job["target_folder_id"], for_llm)
            titles = None if for_llm else self._titles_by_folder(conn, vault["vault_id"])
            consent = None
            if for_llm:
                consent = conn.execute("SELECT payload_json, payload_hash FROM llm_consents WHERE consent_id = ?", (job["consent_id"],)).fetchone()
                if not consent:
                    raise AppError("전송 동의 기록이 없어 외부 LLM 으로 보낼 수 없습니다.", code="CONSENT_REQUIRED", status_code=403)
                self._check_budget(conn, len(src["normalized_text"]))
            root = Path(vault["root_path"])

        self._stage(job_id, "Content Understanding", 30)
        if for_llm:
            assert self.llm_client is not None
            def sink(stage: str, resp) -> None:
                with db.session(self.db_path) as c:
                    with db.tx(c):
                        usage.record_usage(c, job_id, stage, resp.model, resp.input_tokens, resp.output_tokens)
                        states.record_job_stage(c, job_id, "Classification" if stage == "analyze" else "Structuring", 50 if stage == "analyze" else 80)
            provider = LLMDraftProvider(self.llm_client, self.config.llm_model_analyze, self.config.llm_model_draft, sink)

            def check_cancel() -> None:
                with db.session(self.db_path) as c:
                    self._check_cancel(c, job_id)
            out = provider.generate(ctx, consent["payload_json"], check_cancel=check_cancel)
        else:
            out = HeuristicProvider().generate(ctx, titles)
        self._stage(job_id, "Validation", 95)

        created_at = utc_now()
        markdown = normalize_markdown(assemble_markdown(out, ctx, created_at))
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                self._check_cancel(conn, job_id)
                wanted = safe_filename(out.title)
                rel = self._unique_path(conn, vault["vault_id"], root, out.folder_path, wanted)
                warnings = _similar_warning(ctx.similar)
                if not rel.endswith("/" + wanted) and rel != wanted:
                    warnings.append("NAME_ADJUSTED: 같은 이름의 문서가 이미 있어 제안 경로에 번호를 붙였습니다. 저장 시에는 자동으로 이름을 바꾸지 않으며, 경로가 충돌하면 저장하지 않고 알려 드립니다.")
                outcome = validate_markdown_draft(rel, markdown, protected_top_dirs=self.config.protected_top_dirs, extra_warnings=warnings)
                basis = {"engine": out.engine, "folder_basis": out.folder_basis, "analysis": out.analysis,
                         "similar": [{"path": d.path, "title": d.title} for d in ctx.similar]}
                self._store_ai_revision(conn, job_id, reanalyze_result_id, rel, markdown, out.engine, outcome, basis)

    def _store_ai_revision(self, conn, job_id: str, result_id: str | None, rel: str, markdown: str, engine: str, outcome, basis: dict) -> None:
        from backend.core.hashing import sha256_text
        now = utc_now()
        rev_id = str(uuid.uuid4())
        chash = sha256_text(markdown)
        if result_id is None:
            result_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO analysis_results(result_id, job_id, result_type, status, target_path, validation_status,
                                                validation_errors, warnings, basis, created_at, updated_at)
                   VALUES (?,?, 'CREATE', 'GENERATED', ?, ?, ?, ?, ?, ?, ?)""",
                (result_id, job_id, outcome.normalized_path, outcome.status, json.dumps(outcome.errors, ensure_ascii=False),
                 json.dumps(outcome.warnings, ensure_ascii=False), json.dumps(basis, ensure_ascii=False), now, now))
            states.create_result_state(conn, result_id)
            parent, no = None, 1
        else:
            cur = conn.execute("SELECT status, current_revision_id FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
            if not cur:
                raise NotFound("결과를 찾을 수 없습니다.")
            if cur["status"] != states.NEEDS_REANALYSIS:
                raise InvalidState("재분석 대기 상태의 결과만 재분석할 수 있습니다.", code="INVALID_STATE")
            parent = cur["current_revision_id"]
            no = conn.execute("SELECT COALESCE(MAX(revision_no), 0) + 1 FROM result_revisions WHERE result_id = ?", (result_id,)).fetchone()[0]
            states.transition_result(conn, result_id, states.GENERATED, "재분석 결과 반영")
        conn.execute(
            """INSERT INTO result_revisions(revision_id, result_id, revision_no, parent_revision_id, author_type, engine, proposed_path,
                                            markdown_content, content_hash, created_at) VALUES (?,?,?,?, 'AI', ?,?,?,?,?)""",
            (rev_id, result_id, no, parent, engine, outcome.normalized_path, markdown, chash, now))
        conn.execute(
            """UPDATE analysis_results SET current_revision_id = ?, target_path = ?, validation_status = ?, validation_errors = ?,
                      warnings = ?, basis = ?, updated_at = ? WHERE result_id = ?""",
            (rev_id, outcome.normalized_path, outcome.status, json.dumps(outcome.errors, ensure_ascii=False),
             json.dumps(outcome.warnings, ensure_ascii=False), json.dumps(basis, ensure_ascii=False), now, result_id))
        if outcome.passed:
            states.transition_result(conn, result_id, states.REVIEW_REQUIRED, "초안 검증 통과")
        else:
            states.recompute_job_status(conn, job_id)

    @staticmethod
    def _unique_path(conn, vault_id: str, root: Path, folder_path: str, filename: str) -> str:
        """이미 있는 문서와 겹치지 않는 제안 경로. (승인 시점에 다시 검사하므로 여기서는 편의용)"""
        stem, ext = filename[:-3], filename[-3:]
        for n in range(1, 100):
            name = f"{stem}{'' if n == 1 else f' ({n})'}{ext}"
            rel = f"{folder_path}/{name}" if folder_path else name
            key = make_path_key(rel)
            if conn.execute("SELECT 1 FROM documents WHERE vault_id = ? AND path_key = ? AND status = 'ACTIVE'", (vault_id, key)).fetchone():
                continue
            try:
                if (root / rel).exists():
                    continue
            except OSError:
                pass
            return rel
        return f"{folder_path}/{stem} ({uuid.uuid4().hex[:6]}){ext}" if folder_path else f"{stem} ({uuid.uuid4().hex[:6]}){ext}"

    # ------------------------------------------------------------ 취소·재시도·재분석
    def cancel(self, job_id: str) -> dict:
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                row = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if not row:
                    raise NotFound("작업을 찾을 수 없습니다.")
                if row["status"] not in (states.JOB_UPLOADED, states.JOB_ANALYZING):
                    raise InvalidState("대기 중이거나 분석 중인 작업만 취소할 수 있습니다.", code="INVALID_JOB_STATE")
                states.set_job_base_status(conn, job_id, states.JOB_CANCELLED, stage="Cancelled")
        return {"job_id": job_id, "status": states.JOB_CANCELLED}

    def retry(self, job_id: str) -> dict:
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                row = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if not row:
                    raise NotFound("작업을 찾을 수 없습니다.")
                if row["status"] != states.JOB_FAILED:
                    raise InvalidState("실패한 작업만 다시 시도할 수 있습니다.", code="INVALID_JOB_STATE")
                states.set_job_base_status(conn, job_id, states.JOB_UPLOADED, stage="Queued", progress=0)
        return {"job_id": job_id, "status": states.JOB_UPLOADED}

    def reanalyze(self, result_id: str, title_hint: str | None, target_folder_id: str | None,
                  provider: str = "heuristic", consent_payload_hash: str | None = None) -> dict:
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                res = conn.execute("SELECT status, job_id FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
                if not res:
                    raise NotFound("결과를 찾을 수 없습니다.")
                job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (res["job_id"],)).fetchone()
                src = self._load_source(conn, job["source_id"])
                vault = self._require_vault(conn, job["vault_id"])
                if res["status"] != states.NEEDS_REANALYSIS:
                    if states.NEEDS_REANALYSIS not in states.RESULT_TRANSITIONS.get(res["status"], frozenset()):
                        raise InvalidState(f"{res['status']} 상태에서는 재분석할 수 없습니다.", code="INVALID_STATE")
                if provider not in ("heuristic", "llm"):
                    raise AppError("provider 는 heuristic 또는 llm 이어야 합니다.", code="INVALID_PROVIDER")
                if target_folder_id and not conn.execute("SELECT 1 FROM folders WHERE folder_id = ? AND vault_id = ? AND is_deleted = 0",
                                                         (target_folder_id, vault["vault_id"])).fetchone():
                    raise NotFound("선택한 대상 폴더를 찾을 수 없습니다.", code="FOLDER_NOT_FOUND")
                consent_id = None
                if provider == "llm":
                    consent_id = self._make_consent(conn, vault["vault_id"], src, title_hint, target_folder_id, consent_payload_hash)
                if res["status"] != states.NEEDS_REANALYSIS:
                    states.transition_result(conn, result_id, states.NEEDS_REANALYSIS, "사용자 재분석 요청")
                conn.execute("UPDATE jobs SET provider = ?, title_hint = ?, target_folder_id = ?, consent_id = ?, updated_at = ? WHERE job_id = ?",
                             (provider, title_hint or None, target_folder_id, consent_id, utc_now(), job["job_id"]))
        return {"job_id": job["job_id"], "result_id": result_id, "status": states.NEEDS_REANALYSIS}

    def mark_interrupted(self) -> int:
        """서버가 비정상 종료되어 멈춘 Job 을 FAILED(INTERRUPTED)로 표시한다. 사용자가 다시 시도할 수 있다."""
        n = 0
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                rows = conn.execute("SELECT job_id FROM jobs WHERE status IN (?, ?)", (states.JOB_UPLOADED, states.JOB_ANALYZING)).fetchall()
                for r in rows:
                    states.set_job_base_status(conn, r["job_id"], states.JOB_FAILED, error_code="INTERRUPTED",
                                               error_message="서버가 다시 시작되어 작업이 중단되었습니다. 다시 시도하세요.")
                    n += 1
        return n

    # ------------------------------------------------------------ 조회
    def get_job(self, job_id: str) -> dict:
        with db.session(self.db_path) as conn:
            row = conn.execute("""SELECT j.*, s.filename, s.input_type, length(s.normalized_text) AS char_count
                                  FROM jobs j JOIN sources s ON s.source_id = j.source_id WHERE j.job_id = ?""", (job_id,)).fetchone()
            if not row:
                raise NotFound("작업을 찾을 수 없습니다.")
            d = dict(row)
            d.pop("consent_id", None)
            return d

    def list_jobs(self, limit: int = 50) -> list[dict]:
        with db.session(self.db_path) as conn:
            rows = conn.execute("""SELECT j.job_id, j.status, j.current_stage, j.progress, j.provider, j.error_code, j.error_message,
                                          j.created_at, j.updated_at, s.filename, s.input_type, length(s.normalized_text) AS char_count,
                                          (SELECT r.result_id FROM analysis_results r WHERE r.job_id = j.job_id ORDER BY r.created_at LIMIT 1) AS result_id
                                   FROM jobs j JOIN sources s ON s.source_id = j.source_id ORDER BY j.created_at DESC LIMIT ?""",
                                 (max(1, min(limit, 200)),)).fetchall()
            return [dict(r) for r in rows]
