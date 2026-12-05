"""FastAPI 계층. 비즈니스 로직은 services/ 에 있고 여기서는 요청 검증·권한·응답 변환만 한다."""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.config import AppConfig
from backend.core import states
from backend.db import database as db
from backend.errors import AppError, NotFound, PhaseNotSupported
from backend.security import LocalSessionSecurity
from backend.services import usage
from backend.services.backup import backup_database
from backend.services.create_engine import CreateEngine, FaultHook
from backend.services.jobs import JobService
from backend.services.llm import AnthropicHTTPClient, LLMClient
from backend.services.recovery import RecoveryService
from backend.services.results import ResultService
from backend.services.sources import SourceService
from backend.services.vault import VaultService

PROJECT_ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("ko.api")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


# ------------------------------------------------------------------ 요청 모델
class VaultConnectPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    root_path: str = Field(..., min_length=1, max_length=1000)


class SourceCreatePayload(BaseModel):
    input_type: str = Field("PASTE", pattern="^PASTE$")
    filename: str | None = Field(default=None, max_length=200)
    raw_text: str = Field(..., min_length=1)


class PreviewPayload(BaseModel):
    source_id: str = Field(..., min_length=1)
    title_hint: str | None = Field(default=None, max_length=100)
    target_folder_id: str | None = None


class JobCreatePayload(PreviewPayload):
    provider: str = Field("heuristic", pattern="^(heuristic|llm)$")
    consent_payload_hash: str | None = Field(default=None, min_length=64, max_length=64)


class ReanalyzePayload(BaseModel):
    title_hint: str | None = Field(default=None, max_length=100)
    target_folder_id: str | None = None
    provider: str = Field("heuristic", pattern="^(heuristic|llm)$")
    consent_payload_hash: str | None = Field(default=None, min_length=64, max_length=64)


class RevisionPayload(BaseModel):
    base_revision_id: str = Field(..., min_length=1)
    proposed_path: str = Field(..., min_length=1, max_length=400)
    markdown_content: str = Field(..., min_length=1)


class ApprovePayload(BaseModel):
    revision_id: str = Field(..., min_length=1)
    approved_path: str = Field(..., min_length=1, max_length=400)
    revision_hash: str = Field(..., min_length=64, max_length=64)


class DecisionPayload(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class RecoveryPayload(BaseModel):
    action: str = Field(..., pattern="^(AUTO_SAFE|REJECT_ISOLATE)$")


class ExcludePayload(BaseModel):
    excluded: bool


def create_app(config: AppConfig | None = None, llm_client: LLMClient | None = None, fault_hook: FaultHook | None = None) -> FastAPI:
    config = config or AppConfig.from_env(PROJECT_ROOT)
    config.data_dir.mkdir(parents=True, exist_ok=True)
    db.init_db(config.db_path)
    if llm_client is None and config.llm_available and config.llm_api_key:
        llm_client = AnthropicHTTPClient(config.llm_api_key)

    security = LocalSessionSecurity(config)
    vaults = VaultService(config)
    sources = SourceService(config)
    jobs = JobService(config, llm_client)
    results = ResultService(config)
    engine = CreateEngine(config, fault_hook)
    recovery = RecoveryService(config, engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        n = jobs.mark_interrupted()
        if n:
            log.warning("중단된 작업 %d건을 FAILED(INTERRUPTED)로 표시했습니다.", n)
        yield

    app = FastAPI(title="Knowledge Organizer (1-A)", version="1.5.0-1A", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config = config
    app.state.security = security
    app.state.engine = engine

    # ---------------------------------------------------------------- 공통 처리
    @app.middleware("http")
    async def guard(request: Request, call_next):
        try:
            security.check_host_origin(request)          # 모든 요청: 루프백 Host / 동일 Origin (DNS 리바인딩·CSRF 방어)
        except AppError as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": {"code": exc.code, "message": exc.message}})
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = CSP
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(AppError)
    async def on_app_error(_: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content={"detail": {"code": exc.code, "message": exc.message, **exc.extra}})

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(_: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(x) for x in first.get("loc", []) if x != "body")
        return JSONResponse(status_code=422, content={"detail": {"code": "INVALID_REQUEST", "message": f"요청 값이 올바르지 않습니다: {where} {first.get('msg', '')}".strip()}})

    @app.exception_handler(Exception)
    async def on_unexpected(request: Request, exc: Exception):
        log.exception("unhandled error: %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": {"code": "INTERNAL_ERROR", "message": "서버 내부 오류가 발생했습니다. 로그를 확인하세요."}})

    def require_session(request: Request) -> None:
        security.verify(request)

    auth = [Depends(require_session)]

    # ---------------------------------------------------------------- 시스템
    @app.get("/api/system/health")
    def health() -> dict:
        v = vaults.current()
        return {"status": "ok", "phase": "1-A", "heuristic_engine": True, "llm_available": config.llm_available,
                "vault": {"name": v["name"], "status": v["status"], "last_scanned_at": v["last_scanned_at"]} if v else None}

    @app.get("/api/system/overview", dependencies=auth)
    def overview() -> dict:
        v = vaults.current()
        with db.session(config.db_path) as conn:
            job_counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
            result_counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM analysis_results GROUP BY status")}
            summary = usage.usage_summary(conn, config.llm_monthly_token_limit)
        return {
            "vault": v, "job_counts": job_counts, "result_counts": result_counts, **results.dashboard_stats(),
            "pending_recovery": len(recovery.inspect()),
            "protected_top_dirs": list(config.protected_top_dirs),
            "llm": {"available": config.llm_available, "reasons": config.llm_unavailable_reasons(),
                    "models": {"analyze": config.llm_model_analyze, "draft": config.llm_model_draft}, "usage": summary},
        }

    @app.get("/api/system/recovery", dependencies=auth)
    def system_recovery() -> dict:
        items = recovery.inspect()
        return {"pending_count": len(items), "pending": items}

    @app.post("/api/system/recovery/{operation_id}", dependencies=auth)
    def run_recovery(operation_id: str, payload: RecoveryPayload) -> dict:
        return recovery.execute(operation_id, payload.action)

    @app.post("/api/system/backup", dependencies=auth)
    def make_backup() -> dict:
        return backup_database(config)

    @app.get("/api/usage", dependencies=auth)
    def get_usage() -> dict:
        with db.session(config.db_path) as conn:
            return usage.usage_summary(conn, config.llm_monthly_token_limit)

    # ---------------------------------------------------------------- Vault
    @app.get("/api/vaults", dependencies=auth)
    def list_vaults() -> dict:
        v = vaults.current()
        return {"vaults": [v] if v else []}

    @app.get("/api/vaults/current", dependencies=auth)
    def current_vault() -> dict:
        return {"vault": vaults.current()}

    @app.get("/api/vaults/{vault_id}/status", dependencies=auth)
    def vault_status(vault_id: str) -> dict:
        v = vaults.current()
        if not v or v["vault_id"] != vault_id:
            raise NotFound("Vault 를 찾을 수 없습니다.")
        return {"vault_id": vault_id, "status": v["status"], "last_scanned_at": v["last_scanned_at"], "name": v["name"]}

    @app.post("/api/vaults/connect", dependencies=auth)
    def connect_vault(payload: VaultConnectPayload) -> dict:
        return vaults.connect(payload.name.strip(), payload.root_path.strip())

    @app.post("/api/vaults/{vault_id}/scan", dependencies=auth)
    def scan_vault(vault_id: str) -> dict:
        return vaults.scan(vault_id)

    @app.post("/api/vaults/disconnect", dependencies=auth)
    def disconnect_vault() -> dict:
        v = vaults.current()
        if not v:
            raise NotFound("연결된 Vault 가 없습니다.")
        return vaults.disconnect(v["vault_id"])

    @app.post("/api/system/reindex", dependencies=auth)
    def reindex() -> dict:
        """읽기 전용 전체 인덱스 재구축 (Vault 파일은 바꾸지 않는다)."""
        v = vaults.current()
        if not v:
            raise NotFound("연결된 Vault 가 없습니다.")
        return vaults.scan(v["vault_id"])

    @app.get("/api/folders", dependencies=auth)
    def list_folders(vault_id: str) -> dict:
        return {"folders": vaults.list_folders(vault_id)}

    @app.post("/api/folders/{folder_id}/ai-exclusion", dependencies=auth)
    def set_ai_exclusion(folder_id: str, payload: ExcludePayload) -> dict:
        return vaults.set_ai_excluded(folder_id, payload.excluded)

    @app.get("/api/documents", dependencies=auth)
    def search_documents(vault_id: str, q: str = "", limit: int = 50) -> dict:
        return {"documents": vaults.search_documents(vault_id, q, limit)}

    @app.get("/api/documents/{document_id}", dependencies=auth)
    def get_document(document_id: str) -> dict:
        return vaults.get_document(document_id)

    # 1-A 에서 지원하지 않는 기능은 명시적으로 막는다 (기존 문서 수정·이동·삭제·복원)
    @app.api_route("/api/documents/{document_id}", methods=["PUT", "PATCH", "DELETE"], dependencies=auth)
    def documents_modify_blocked(document_id: str):
        raise PhaseNotSupported("1-A 는 기존 문서를 수정·삭제하지 않습니다 (새 파일 생성만 지원).")

    @app.api_route("/api/documents/{document_id}/{action}", methods=["POST", "PUT", "PATCH", "DELETE"], dependencies=auth)
    def documents_action_blocked(document_id: str, action: str):
        raise PhaseNotSupported("1-A 는 문서 이동·병합·복원을 지원하지 않습니다 (1-B 이후).")

    @app.api_route("/api/conflicts/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], dependencies=auth)
    def conflicts_blocked(rest: str):
        raise PhaseNotSupported("수정·병합 충돌 처리는 1-A 범위가 아닙니다.")

    # ---------------------------------------------------------------- 원본·Job
    @app.post("/api/sources", dependencies=auth, status_code=201)
    def create_source(payload: SourceCreatePayload) -> dict:
        v = _vault_or_404()
        return sources.register_text(v["vault_id"], "PASTE", payload.filename, payload.raw_text)

    @app.post("/api/sources/upload-txt", dependencies=auth, status_code=201)
    async def upload_txt(file: UploadFile = File(...)) -> dict:
        v = _vault_or_404()
        data = await file.read(config.max_source_bytes + 1)
        return sources.register_txt_bytes(v["vault_id"], file.filename, data)

    @app.get("/api/sources/{source_id}", dependencies=auth)
    def get_source(source_id: str) -> dict:
        return sources.get(source_id)

    def _vault_or_404() -> dict:
        v = vaults.current()
        if not v or v["status"] != "CONNECTED":
            raise NotFound("연결된 Vault 가 없습니다. 먼저 Vault 를 연결하세요.", code="VAULT_NOT_READY")
        return v

    @app.post("/api/jobs/preview", dependencies=auth)
    def preview_job(payload: PreviewPayload) -> dict:
        return jobs.preview_llm(payload.source_id, payload.title_hint, payload.target_folder_id)

    @app.post("/api/jobs", dependencies=auth, status_code=202)
    def create_job(payload: JobCreatePayload, background: BackgroundTasks) -> dict:
        job = jobs.create_job(payload.source_id, payload.title_hint, payload.target_folder_id, payload.provider, payload.consent_payload_hash)
        background.add_task(jobs.run_job, job["job_id"])
        return job

    @app.get("/api/jobs", dependencies=auth)
    def list_jobs(limit: int = 50) -> dict:
        return {"jobs": jobs.list_jobs(limit)}

    @app.get("/api/jobs/{job_id}", dependencies=auth)
    def get_job(job_id: str) -> dict:
        return jobs.get_job(job_id)

    @app.post("/api/jobs/{job_id}/cancel", dependencies=auth)
    def cancel_job(job_id: str) -> dict:
        return jobs.cancel(job_id)

    @app.post("/api/jobs/{job_id}/retry", dependencies=auth, status_code=202)
    def retry_job(job_id: str, background: BackgroundTasks) -> dict:
        out = jobs.retry(job_id)
        background.add_task(jobs.run_job, job_id)
        return out

    @app.get("/api/jobs/{job_id}/results", dependencies=auth)
    def job_results(job_id: str) -> dict:
        jobs.get_job(job_id)
        return {"job_id": job_id, "results": results.list_for_job(job_id)}

    # ---------------------------------------------------------------- 결과
    @app.get("/api/results/{result_id}", dependencies=auth)
    def get_result(result_id: str) -> dict:
        return results.get(result_id)

    @app.get("/api/results/{result_id}/precheck", dependencies=auth)
    def precheck(result_id: str) -> dict:
        return engine.precheck(result_id)

    @app.get("/api/results/{result_id}/revisions/{revision_id}", dependencies=auth)
    def get_revision(result_id: str, revision_id: str) -> dict:
        return results.get_revision(result_id, revision_id)

    @app.post("/api/results/{result_id}/revisions", dependencies=auth, status_code=201)
    def create_revision(result_id: str, payload: RevisionPayload) -> dict:
        return results.create_revision(result_id, payload.base_revision_id, payload.proposed_path, payload.markdown_content)

    @app.post("/api/results/{result_id}/approve", dependencies=auth)
    def approve(result_id: str, payload: ApprovePayload, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict:
        return engine.approve(result_id, payload.revision_id, payload.approved_path, payload.revision_hash, idempotency_key)

    @app.post("/api/results/{result_id}/retry-save", dependencies=auth)
    def retry_save(result_id: str, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict:
        return engine.retry_save(result_id, idempotency_key)

    @app.post("/api/results/{result_id}/reject", dependencies=auth)
    def reject(result_id: str, payload: DecisionPayload) -> dict:
        return results.reject(result_id, payload.note)

    @app.post("/api/results/{result_id}/defer", dependencies=auth)
    def defer(result_id: str, payload: DecisionPayload) -> dict:
        return results.defer(result_id, payload.note)

    @app.post("/api/results/{result_id}/resume", dependencies=auth)
    def resume(result_id: str) -> dict:
        return results.resume(result_id)

    @app.post("/api/results/{result_id}/reanalyze", dependencies=auth, status_code=202)
    def reanalyze(result_id: str, payload: ReanalyzePayload, background: BackgroundTasks) -> dict:
        out = jobs.reanalyze(result_id, payload.title_hint, payload.target_folder_id, payload.provider, payload.consent_payload_hash)
        background.add_task(jobs.run_job, out["job_id"], result_id)
        return out

    @app.get("/api/history", dependencies=auth)
    def history(limit: int = 100) -> dict:
        return results.history(limit)

    @app.get("/api/operations/{operation_id}", dependencies=auth)
    def get_operation(operation_id: str) -> dict:
        return engine.get_operation(operation_id)

    # ---------------------------------------------------------------- 프런트엔드
    fe = config.frontend_dir
    if fe.exists():
        app.mount("/static", StaticFiles(directory=str(fe)), name="static")

        @app.get("/", response_class=HTMLResponse)
        def index() -> HTMLResponse:
            html = (fe / "index.html").read_text(encoding="utf-8")
            return HTMLResponse(html.replace("__SESSION_TOKEN__", security.session_token))

    return app
