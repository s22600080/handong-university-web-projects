"""HTTP 계층 테스트(FastAPI TestClient). 서비스 계층 테스트가 이미 보장한 것을 HTTP 경계에서 다시 확인하고,
세션·Host·Origin·오류 형식·차단된 엔드포인트·전체 흐름을 검증한다."""
import json
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.main import create_app
from backend.services.backup import backup_database, select_backups_to_delete
from tests.conftest import ROOT, snapshot
from tests.test_llm_consent import FakeLLM
from tests.test_scanner_and_protection import make_digital_self

BASE = "http://127.0.0.1:8000"


class Api:
    def __init__(self, tmp_path: Path, llm=None, **cfg):
        self.tmp = tmp_path
        self.vault = tmp_path / "MyVault"
        (self.vault / "Projects" / "AI").mkdir(parents=True)
        (self.vault / "Inbox").mkdir()
        (self.vault / "Projects/AI/기존.md").write_text("# 기존 노트\n", encoding="utf-8")
        self.config = AppConfig(project_root=ROOT, data_dir=tmp_path / "data", port=8000, **cfg)
        self.app = create_app(self.config, llm_client=llm)
        self.c = TestClient(self.app, base_url=BASE, raise_server_exceptions=False)
        self.token = self.app.state.security.session_token

    def h(self, **extra):
        return {"X-Session-Token": self.token, **extra}

    def get(self, url, **kw):
        return self.c.get(url, headers=self.h(), **kw)

    def post(self, url, json_body=None, headers=None, **kw):
        return self.c.post(url, json=json_body, headers=self.h(**(headers or {})), **kw)

    def connect(self):
        r = self.post("/api/vaults/connect", {"name": "t", "root_path": str(self.vault)})
        assert r.status_code == 200, r.text
        self.vault_id = r.json()["vault_id"]
        return r.json()

    def run_paste(self, text, **job_kw):
        s = self.post("/api/sources", {"raw_text": text})
        assert s.status_code == 201, s.text
        j = self.post("/api/jobs", {"source_id": s.json()["source_id"], **job_kw})
        assert j.status_code == 202, j.text
        job_id = j.json()["job_id"]
        for _ in range(100):                             # TestClient 는 BackgroundTask 를 응답 직후 끝낸다
            job = self.get(f"/api/jobs/{job_id}").json()
            if job["status"] not in ("UPLOADED", "ANALYZING"):
                break
            time.sleep(0.02)
        return job_id, job


@pytest.fixture
def api(tmp_path):
    return Api(tmp_path)


def test_session_token_host_and_origin_checks(api):
    assert api.c.get("/api/system/overview").status_code == 401
    assert api.c.get("/api/system/overview", headers={"X-Session-Token": "wrong"}).status_code == 401
    assert api.get("/api/system/overview").status_code == 200
    r = api.c.get("/api/system/health", headers={"Host": "evil.example.com"})                # DNS 리바인딩
    assert r.status_code == 403 and r.json()["detail"]["code"] == "INVALID_HOST"
    r = api.c.post("/api/system/backup", headers=api.h(Origin="http://evil.example.com"))     # 교차 출처
    assert r.status_code == 403 and r.json()["detail"]["code"] == "INVALID_ORIGIN"
    assert api.c.get("/api/system/health", headers={"Origin": BASE}).status_code == 200
    assert api.c.get("/api/system/health", headers={"Host": "localhost:8000"}).status_code == 200


def test_docs_and_openapi_are_disabled(api):
    for p in ("/docs", "/redoc", "/openapi.json"):
        assert api.c.get(p).status_code == 404


def test_health_does_not_expose_paths_and_security_headers(api):
    api.connect()
    r = api.c.get("/api/system/health")
    assert str(api.vault) not in r.text and r.json()["vault"]["status"] == "CONNECTED"
    assert r.headers["x-content-type-options"] == "nosniff" and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"


def test_error_shapes(api):
    r = api.post("/api/sources", {"raw_text": ""})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "INVALID_REQUEST" and "message" in r.json()["detail"]
    api.connect()
    r = api.post("/api/sources", {"raw_text": "   \n  "})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "EMPTY_TEXT"
    assert api.get("/api/jobs/nope").json()["detail"]["code"] == "NOT_FOUND"


def test_unexpected_error_hides_internals(api, monkeypatch):
    from backend.services import vault as v
    monkeypatch.setattr(v.VaultService, "current", lambda self: (_ for _ in ()).throw(RuntimeError("SECRET_INTERNAL /etc/x")))
    r = api.c.get("/api/system/health")
    assert r.status_code == 500 and "SECRET_INTERNAL" not in r.text and r.json()["detail"]["code"] == "INTERNAL_ERROR"


def test_connect_errors_over_http(api):
    ds = make_digital_self(api.tmp)
    r = api.post("/api/vaults/connect", {"name": "x", "root_path": str(ds)})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "VAULT_IS_DIGITAL_SELF"
    r = api.post("/api/vaults/connect", {"name": "x", "root_path": str(api.tmp / "없는폴더")})
    assert r.json()["detail"]["code"] == "VAULT_PATH_NOT_FOUND"
    r = api.post("/api/vaults/connect", {"name": "x", "root_path": str(ROOT)})                # 프로그램 폴더 자체
    assert r.json()["detail"]["code"] in ("PROJECT_INSIDE_VAULT",)


def test_input_requires_connected_vault(api):
    r = api.post("/api/sources", {"raw_text": "내용"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "VAULT_NOT_READY"


def test_full_flow_over_http(api):
    api.connect()
    before = snapshot(api.vault)
    job_id, job = api.run_paste("프로젝트 AI 회의록\n\n예산 논의\n- 인건비\n- 일정\n")
    assert job["status"] == "AWAITING_APPROVAL" and job["progress"] == 100
    assert snapshot(api.vault) == before                                   # 승인 전에는 Vault 무변경
    res = api.get(f"/api/jobs/{job_id}/results").json()["results"][0]
    cur = res["current_revision"]
    assert res["status"] == "REVIEW_REQUIRED" and cur["proposed_path"].startswith("Projects/AI/")

    # 편집(검증 실패 → EDITED) → 수정 → 통과
    bad = api.post(f"/api/results/{res['result_id']}/revisions",
                   {"base_revision_id": cur["revision_id"], "proposed_path": "Inbox/a.txt", "markdown_content": cur["markdown_content"]})
    assert bad.status_code == 201 and bad.json()["status"] == "EDITED" and bad.json()["validation_status"] == "FAILED"
    good = api.post(f"/api/results/{res['result_id']}/revisions",
                    {"base_revision_id": bad.json()["revision_id"], "proposed_path": "Inbox/회의록.md",
                     "markdown_content": cur["markdown_content"] + "\n- 사용자 추가\n"}).json()
    assert good["status"] == "REVIEW_REQUIRED"

    body = {"revision_id": good["revision_id"], "approved_path": "Inbox/회의록.md", "revision_hash": good["content_hash"]}
    no_key = api.post(f"/api/results/{res['result_id']}/approve", body)
    assert no_key.status_code == 400 and no_key.json()["detail"]["code"] == "MISSING_IDEMPOTENCY_KEY"
    key = str(uuid.uuid4())
    ok = api.post(f"/api/results/{res['result_id']}/approve", body, headers={"Idempotency-Key": key})
    assert ok.status_code == 200 and ok.json()["result_status"] == "SAVED", ok.text
    replay = api.post(f"/api/results/{res['result_id']}/approve", body, headers={"Idempotency-Key": key})
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    f = api.vault / "Inbox/회의록.md"
    assert f.is_file() and "- 사용자 추가" in f.read_text(encoding="utf-8")
    op = api.get(f"/api/operations/{ok.json()['operation_id']}").json()
    assert op["operation"]["status"] == "COMPLETED" and [l["stage"] for l in op["logs"]][-1] == "COMPLETED"
    assert api.get(f"/api/jobs/{job_id}").json()["status"] == "COMPLETED"
    hist = api.get("/api/history").json()
    assert any(a["action"] == "APPROVE" for a in hist["approvals"])
    docs = api.get("/api/documents", params={"vault_id": api.vault_id, "q": "회의록"}).json()["documents"]
    assert docs and docs[0]["path"] == "Inbox/회의록.md"


def test_txt_upload_utf8_and_cp949_and_rejections(api):
    api.connect()
    up = lambda name, data: api.c.post("/api/sources/upload-txt", files={"file": (name, data)}, headers=api.h())
    a = up("메모.txt", "한글 UTF-8 메모\n내용이다.".encode("utf-8"))
    b = up("윈도우.txt", "윈도우 메모장 한글\n내용이다.".encode("cp949"))
    assert a.status_code == 201 and a.json()["encoding"] == "utf-8"
    assert b.status_code == 201 and b.json()["encoding"] == "cp949"
    assert up("x.md", b"abc").json()["detail"]["code"] == "UNSUPPORTED_FILE_TYPE"
    assert up("y.txt", b"\xff\xfe\x00\x00bad").status_code == 400
    assert up("e.txt", b"").json()["detail"]["code"] == "EMPTY_TEXT"
    again = up("메모2.txt", "한글 UTF-8 메모\n내용이다.".encode("utf-8")).json()
    assert again["is_duplicate"] is True and again["source_id"] == a.json()["source_id"]


def test_blocked_1b_endpoints_return_501(api):
    api.connect()
    for method, url in (("put", "/api/documents/x"), ("patch", "/api/documents/x"), ("delete", "/api/documents/x"),
                        ("post", "/api/documents/x/move"), ("post", "/api/documents/x/restore"),
                        ("post", "/api/conflicts/abc"), ("get", "/api/conflicts/abc")):
        r = getattr(api.c, method)(url, headers=api.h())
        assert r.status_code == 501 and r.json()["detail"]["code"] == "PHASE_NOT_SUPPORTED", (method, url)


def test_reject_defer_resume_cancel_retry_over_http(api):
    api.connect()
    job_id, _ = api.run_paste("거절할 글\n\n내용 하나이다.\n")
    rid = api.get(f"/api/jobs/{job_id}/results").json()["results"][0]["result_id"]
    assert api.post(f"/api/results/{rid}/defer", {"note": "나중에"}).json()["status"] == "DEFERRED"
    assert api.get(f"/api/jobs/{job_id}").json()["status"] == "ON_HOLD"
    assert api.post(f"/api/results/{rid}/resume").json()["status"] == "REVIEW_REQUIRED"
    assert api.post(f"/api/results/{rid}/reject", {"note": "필요 없음"}).json()["status"] == "REJECTED"
    assert api.get(f"/api/jobs/{job_id}").json()["status"] == "COMPLETED"
    r = api.post(f"/api/results/{rid}/reject", {})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "INVALID_TRANSITION"
    assert api.post(f"/api/jobs/{job_id}/cancel").status_code == 409
    assert api.post(f"/api/jobs/{job_id}/retry").status_code == 409


def test_reanalyze_over_http(api):
    api.connect()
    job_id, _ = api.run_paste("재분석 글\n\n내용이다.\n")
    rid = api.get(f"/api/jobs/{job_id}/results").json()["results"][0]["result_id"]
    r = api.post(f"/api/results/{rid}/reanalyze", {"title_hint": "새 제목"})
    assert r.status_code == 202
    res = api.get(f"/api/results/{rid}").json()
    assert res["status"] == "REVIEW_REQUIRED" and "새 제목" in res["target_path"] and res["current_revision"]["revision_no"] == 2


def test_recovery_endpoints_and_stale_conflict_over_http(api):
    api.connect()
    job_id, _ = api.run_paste("복구 글\n\n내용이다.\n")
    res = api.get(f"/api/jobs/{job_id}/results").json()["results"][0]
    cur = res["current_revision"]

    class Crash(BaseException):
        pass
    def hook(stage):
        if stage == "after_temp_journaled":
            raise Crash()
    api.app.state.engine._hook = hook
    with pytest.raises(Crash):          # 프로세스 사망은 엔진을 직접 호출해 재현한다(HTTP 계층이 BaseException 을 삼키므로)
        api.app.state.engine.approve(res["result_id"], cur["revision_id"], cur["proposed_path"], cur["content_hash"], "k")
    api.app.state.engine._hook = lambda s: None
    rec = api.get("/api/system/recovery").json()
    assert rec["pending_count"] == 1 and rec["pending"][0]["recommended_action"] == "RESUME_SAVE"
    assert api.get("/api/system/overview").json()["pending_recovery"] == 1
    out = api.post(f"/api/system/recovery/{rec['pending'][0]['operation_id']}", {"action": "AUTO_SAFE"}).json()
    assert out["result_status"] == "SAVED"
    assert api.get("/api/system/recovery").json()["pending_count"] == 0
    assert api.post("/api/system/recovery/xxx", {"action": "BAD"}).status_code == 422
    assert api.post("/api/system/recovery/xxx", {"action": "AUTO_SAFE"}).status_code == 404


def test_ai_exclusion_and_folder_listing_over_http(api):
    api.connect()
    folders = api.get("/api/folders", params={"vault_id": api.vault_id}).json()["folders"]
    assert {f["path"] for f in folders} == {"Projects", "Projects/AI", "Inbox"}
    fid = [f for f in folders if f["path"] == "Projects"][0]["folder_id"]
    assert api.post(f"/api/folders/{fid}/ai-exclusion", {"excluded": True}).json()["ai_excluded"] is True
    flags = {f["path"]: f["ai_excluded_effective"] for f in api.get("/api/folders", params={"vault_id": api.vault_id}).json()["folders"]}
    assert flags == {"Projects": True, "Projects/AI": True, "Inbox": False}


def test_digital_self_hidden_over_http(api):
    make_digital_self(api.vault)
    info = api.connect()
    assert info["protected_skipped"] == ["Digital Self"]
    folders = api.get("/api/folders", params={"vault_id": api.vault_id}).json()["folders"]
    assert not any("Digital" in f["path"] or "Raw" in f["path"] for f in folders)
    assert api.get("/api/documents", params={"vault_id": api.vault_id, "q": "비밀"}).json()["documents"] == []
    assert "Digital Self" in api.get("/api/system/overview").json()["protected_top_dirs"]


def test_llm_over_http_requires_consent(tmp_path):
    fake = FakeLLM()
    api = Api(tmp_path, llm=fake, llm_enabled=True, llm_api_key="k", llm_model_analyze="a", llm_model_draft="b", llm_monthly_token_limit=10**7)
    api.connect()
    sid = api.post("/api/sources", {"raw_text": "회의 안건\n\n예산 논의했다.\n"}).json()["source_id"]
    assert api.post("/api/jobs", {"source_id": sid, "provider": "llm"}).json()["detail"]["code"] == "CONSENT_REQUIRED"
    pv = api.post("/api/jobs/preview", {"source_id": sid}).json()
    assert pv["available"] and len(pv["payload_hash"]) == 64 and fake.calls == []
    job_id, job = api.run_paste("회의 안건\n\n예산 논의했다.\n", provider="llm", consent_payload_hash=pv["payload_hash"])
    assert job["status"] == "AWAITING_APPROVAL" and [c["model"] for c in fake.calls] == ["a", "b"]
    usage = api.get("/api/usage").json()
    assert usage["month_used_tokens"] == 300 and usage["monthly_limit"] == 10**7
    assert "k" != api.get("/api/system/overview").text      # 키가 응답에 없다
    assert "ANTHROPIC" not in api.get("/api/system/overview").text.replace("ANTHROPIC_API_KEY 환경변수가 없습니다", "")


def test_backup_endpoint_and_retention(api, tmp_path):
    api.connect()
    r = api.post("/api/system/backup")
    assert r.status_code == 200 and r.json()["integrity"] == "ok"
    assert (api.config.backup_dir / r.json()["backup_file"]).is_file()
    names = [f"organizer-202601{d:02d}-{h}0000.db" for d in range(1, 11) for h in ("08", "20")] + ["notes.txt"]
    gone = select_backups_to_delete(names, keep_days=7)
    kept = {n for n in names if n not in gone}
    assert "notes.txt" not in gone
    assert "organizer-20260110-200000.db" in kept and "organizer-20260110-080000.db" in gone      # 같은 날은 가장 최근 하나만
    assert {f"organizer-202601{d:02d}-200000.db" for d in range(4, 11)} <= kept                  # 일 단위 7개
    assert "organizer-20260103-200000.db" in kept and "organizer-20260102-200000.db" in gone     # 더 오래된 것은 주 단위 1개
    assert len([k for k in kept if k.startswith("organizer-")]) == 8
