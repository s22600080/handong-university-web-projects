"""설계서 §9 수용 테스트 중 다른 파일에서 직접 다루지 않은 항목 + 프런트엔드 정적 가드 + 마스터 프롬프트 호환 검사."""
import json
from pathlib import Path
import re

import pytest
from fastapi.testclient import TestClient

from backend.core import states
from backend.core.frontmatter import parse_frontmatter
from backend.errors import AppError, Conflict
from tests.conftest import ROOT, snapshot
from tests.test_api import Api, BASE
from tests.test_llm_consent import FakeLLM


# ------------------------------------------------------------------ P1A-19
def test_p1a19_no_save_after_vault_disconnect(connected):
    rid = connected.new_result()
    before = snapshot(connected.vault)
    connected.vaults.disconnect(connected.vault_id)
    with pytest.raises(Conflict) as e:
        connected.approve(rid)
    assert e.value.code == "VAULT_NOT_READY" and snapshot(connected.vault) == before
    with pytest.raises(Conflict):
        connected.vaults.scan(connected.vault_id)


def test_disconnect_and_status_over_http(tmp_path):
    api = Api(tmp_path)
    api.connect()
    assert api.get("/api/vaults").json()["vaults"][0]["status"] == "CONNECTED"
    assert api.get(f"/api/vaults/{api.vault_id}/status").json()["status"] == "CONNECTED"
    assert api.post("/api/vaults/disconnect").json()["status"] == "DISCONNECTED"
    r = api.post("/api/sources", {"raw_text": "내용"})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "VAULT_NOT_READY"
    assert api.get("/api/vaults/other-id/status").status_code == 404


def test_reindex_is_readonly(tmp_path):
    api = Api(tmp_path)
    api.connect()
    before = snapshot(api.vault)
    (api.vault / "Inbox" / "새로.md").write_text("# 새로\n", encoding="utf-8")
    before = snapshot(api.vault)
    r = api.post("/api/system/reindex")
    assert r.status_code == 200 and r.json()["document_count"] == 2 and snapshot(api.vault) == before


# ------------------------------------------------------------------ P1A-21
@pytest.mark.parametrize("evil", ["../밖.md", "A/../../밖.md", "/etc/cron.d/x.md", "C:/Windows/x.md", "..\\밖.md", "Inbox/../../밖.md"])
def test_p1a21_traversal_paths_cannot_be_approved(connected, evil):
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], evil, cur["markdown_content"])
    assert rev["status"] == "EDITED" and rev["validation_status"] == "FAILED"
    before = snapshot(connected.vault.parent)
    with pytest.raises(Exception):
        connected.engine.approve(rid, rev["revision_id"], evil, rev["content_hash"], "k")
    assert snapshot(connected.vault.parent) == before


def test_p1a21_symlinked_folder_cannot_be_target(connected):
    import os
    outside = connected.tmp / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, connected.vault / "Inbox" / "link")
    except (OSError, NotImplementedError):
        pytest.skip("symlink 불가")
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], "Inbox/link/탈출.md", cur["markdown_content"])
    with pytest.raises(AppError) as e:
        connected.engine.approve(rid, rev["revision_id"], "Inbox/link/탈출.md", rev["content_hash"], "k")
    assert e.value.code == "PATH_SYMLINK" and not list(outside.iterdir())


# ------------------------------------------------------------------ P1A-22
def test_p1a22_api_key_never_exposed(tmp_path):
    secret = "sk-ant-THIS-MUST-NEVER-LEAK-123"
    fake = FakeLLM()
    api = Api(tmp_path, llm=fake, llm_enabled=True, llm_api_key=secret, llm_model_analyze="a", llm_model_draft="b", llm_monthly_token_limit=10**7)
    api.connect()
    sid = api.post("/api/sources", {"raw_text": "회의 안건\n\n예산 논의했다.\n"}).json()["source_id"]
    pv = api.post("/api/jobs/preview", {"source_id": sid}).json()
    job_id, _ = api.run_paste("회의 안건\n\n예산 논의했다.\n", provider="llm", consent_payload_hash=pv["payload_hash"])
    bodies = [api.c.get("/").text, api.get("/api/system/overview").text, api.get("/api/usage").text, api.get("/api/jobs").text,
              api.get(f"/api/jobs/{job_id}").text, json.dumps(pv), api.c.get("/api/system/health").text, api.get("/api/history").text]
    for f in (ROOT / "frontend").iterdir():
        bodies.append(f.read_text(encoding="utf-8"))
    assert not any(secret in b for b in bodies)
    assert secret not in repr(api.config) and secret not in json.dumps(fake.calls)         # 프롬프트에도 키가 섞이지 않는다


# ------------------------------------------------------------------ P1A-24
def test_p1a24_partial_decisions_are_independent_and_match_job_table(connected):
    env = connected
    rid = env.new_result("세 가지 결과 글\n\n내용이다.\n")
    conn = env.conn()
    job_id = conn.execute("SELECT job_id FROM analysis_results WHERE result_id = ?", (rid,)).fetchone()[0]
    conn.close()
    # 같은 Job 에 결과 2개를 더 만든다(1-A 파이프라인은 Job 당 1개지만, 모델은 다건을 지원해야 한다)
    from backend.core.validator import validate_markdown_draft
    from backend.core.hashing import sha256_text
    ids = [rid]
    for n in (2, 3):
        md = f"---\ntitle: 결과 {n}\nko_generated_by: knowledge-organizer\n---\n# 결과 {n}\n- 내용 {n}\n"
        conn = env.conn()
        from backend.db import database as db
        with db.tx(conn):
            before = {r[0] for r in conn.execute("SELECT result_id FROM analysis_results")}
            env.jobs._store_ai_revision(conn, job_id, None, f"Inbox/결과{n}.md", md, "test",
                                        validate_markdown_draft(f"Inbox/결과{n}.md", md), {})
            ids.append(({r[0] for r in conn.execute("SELECT result_id FROM analysis_results")} - before).pop())
        conn.close()
    a, b, c = ids
    status = lambda: env.jobs.get_job(job_id)["status"]
    assert status() == "AWAITING_APPROVAL"
    env.approve(a, "ka")
    assert status() == "AWAITING_APPROVAL"                                   # 나머지 둘이 아직 대기
    env.results.reject(b)
    assert status() == "AWAITING_APPROVAL"
    env.results.defer(c)
    assert status() == "ON_HOLD"                                             # 승인 1 + 거절 1 + 보류 1
    assert [env.results.get(x)["status"] for x in ids] == ["SAVED", "REJECTED", "DEFERRED"]
    assert (env.vault / "Inbox/결과2.md").exists() is False and (env.vault / "Inbox/결과3.md").exists() is False
    env.results.resume(c)
    cur = env.results.get(c)["current_revision"]
    env.engine.approve(c, cur["revision_id"], cur["proposed_path"], cur["content_hash"], "kc")
    assert status() == "COMPLETED"


# ------------------------------------------------------------------ 프런트엔드 정적 가드
def test_frontend_has_no_dangerous_sinks_and_no_inline_code():
    js = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "localStorage", "sessionStorage"):
        assert sink not in js, sink
    assert not re.search(r"<script(?![^>]*\bsrc=)", html) and "onclick=" not in html.lower() and "style=" not in html.lower()
    assert "http://" not in js and "https://" not in js and "//cdn" not in html          # 외부 리소스 없음(완전 오프라인 동작)


def test_index_static_and_csp(tmp_path):
    api = Api(tmp_path)
    r = api.c.get("/")
    assert r.status_code == 200 and api.token in r.text and "__SESSION_TOKEN__" not in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"] and "unsafe-inline" not in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert api.c.get("/static/app.js").status_code == 200 and api.c.get("/static/app.css").status_code == 200
    assert api.c.get("/", headers={"Host": "evil.com"}).status_code == 403          # 리바인딩된 호스트는 토큰이 박힌 페이지를 받지 못한다
    assert api.c.get("/static/../backend/main.py").status_code in (404, 400)        # 정적 경로 탈출 차단


# ------------------------------------------------------------------ 마스터 프롬프트(Digital Self) 호환
DS_KEYS = {"id", "type", "model_type", "status", "approval_status", "implementation_status", "source_refs", "related_models",
           "valid_from", "valid_until", "confidence", "evidence_refs", "version"}


def test_generated_notes_never_use_digital_self_frontmatter_keys(connected):
    rid = connected.new_result()
    fm = parse_frontmatter(connected.results.get(rid)["current_revision"]["markdown_content"]).data
    assert not (set(fm) & DS_KEYS), set(fm) & DS_KEYS
    assert all(k in ("title", "tags") or k.startswith("ko_") for k in fm)


def test_organizer_never_writes_outside_new_note_and_logs(connected):
    """전체 흐름 후 Vault 의 변화는 '새 노트 1개'뿐이다. DB·로그·백업은 Vault 밖에 있다."""
    before = snapshot(connected.vault)
    rid = connected.new_result()
    connected.approve(rid)
    from backend.services.backup import backup_database
    backup_database(connected.config)
    after = snapshot(connected.vault)
    assert len(set(after) - set(before)) == 1 and not (set(before) - set(after))
    assert not str(connected.config.data_dir.resolve()).startswith(str(connected.vault.resolve()))


def test_no_bulk_approve_exists():
    """마스터 프롬프트 §12: 일괄 승인은 사용자가 명시적으로 선택할 때만 — 1-A 는 일괄 승인 기능 자체를 두지 않는다."""
    src = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "backend").rglob("*.py"))
    js = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
    assert not re.search(r"approve[-_ ]?all|bulk[-_ ]?approve|auto[-_ ]?approve", src + js, re.I)


def test_app_code_never_names_digital_self_internals():
    """프로그램 코드가 Digital Self 내부 문서(원본·개인모델 등)를 직접 읽는 경로를 갖지 않는다. 이름은 보호 목록·구조 표식에서만 쓴다."""
    allowed = {"paths.py", "config.py"}
    for p in (ROOT / "backend").rglob("*.py"):
        if p.name in allowed:
            continue
        text = p.read_text(encoding="utf-8")
        for token in ("Raw-Data", "Personal-Model", "AGENTS.md", "원본데이터", "개인모델"):
            assert token not in text, f"{p.name} 가 {token} 를 직접 언급"


# ------------------------------------------------------------------ 안전 검사·리비전 불러오기·대시보드
def test_precheck_is_readonly_and_reports_each_check(connected):
    rid = connected.new_result()
    before = snapshot(connected.vault)
    pc = connected.engine.precheck(rid)
    assert pc["ok"] and {c["key"] for c in pc["checks"]} == {"state", "hash", "validation", "vault", "path", "free"}
    assert snapshot(connected.vault) == before
    conn = connected.conn()
    assert conn.execute("SELECT COUNT(*) FROM operation_journal").fetchone()[0] == 0           # 상태·저널 변화 없음
    conn.close()
    target = connected.results.get(rid)["target_path"]
    (connected.vault / target).write_text("점유", encoding="utf-8")
    pc2 = connected.engine.precheck(rid)
    assert not pc2["ok"] and [c for c in pc2["checks"] if c["key"] == "free"][0]["ok"] is False


def test_precheck_flags_protected_and_missing_folder(connected):
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    connected.results.create_revision(rid, cur["revision_id"], "없는/노트.md", cur["markdown_content"])
    pc = connected.engine.precheck(rid)
    path_check = [c for c in pc["checks"] if c["key"] == "path"][0]
    assert not pc["ok"] and not path_check["ok"] and "폴더가 없습니다" in path_check["detail"]


def test_revision_restore_creates_new_revision_and_keeps_history(tmp_path):
    api = Api(tmp_path)
    api.connect()
    job_id, _ = api.run_paste("되돌리기 글\n\n원래 내용이다.\n")
    res = api.get(f"/api/jobs/{job_id}/results").json()["results"][0]
    v1 = res["current_revision"]
    v2 = api.post(f"/api/results/{res['result_id']}/revisions", {"base_revision_id": v1["revision_id"], "proposed_path": v1["proposed_path"],
                                                                 "markdown_content": v1["markdown_content"] + "\n- 잘못 추가한 줄\n"}).json()
    old = api.get(f"/api/results/{res['result_id']}/revisions/{v1['revision_id']}").json()
    assert old["markdown_content"] == v1["markdown_content"] and old["revision_no"] == 1
    v3 = api.post(f"/api/results/{res['result_id']}/revisions", {"base_revision_id": v2["revision_id"], "proposed_path": old["proposed_path"],
                                                                 "markdown_content": old["markdown_content"]}).json()
    assert v3["revision_no"] == 3 and v3["content_hash"] == v1["content_hash"]                 # 되돌리기도 새 리비전
    revs = api.get(f"/api/results/{res['result_id']}").json()["revisions"]
    assert [r["revision_no"] for r in revs] == [1, 2, 3]
    assert api.get(f"/api/results/{res['result_id']}/revisions/nope").status_code == 404


def test_dashboard_stats_and_precheck_over_http(tmp_path):
    api = Api(tmp_path)
    api.connect()
    job_id, _ = api.run_paste("대시보드 글\n\n내용이다.\n")
    res = api.get(f"/api/jobs/{job_id}/results").json()["results"][0]
    pc = api.get(f"/api/results/{res['result_id']}/precheck").json()
    assert pc["ok"] is True
    cur = res["current_revision"]
    api.post(f"/api/results/{res['result_id']}/approve", {"revision_id": cur["revision_id"], "approved_path": cur["proposed_path"],
                                                          "revision_hash": cur["content_hash"]}, headers={"Idempotency-Key": "d1"})
    o = api.get("/api/system/overview").json()
    assert o["today_inputs"] == 1 and o["recent_saved"][0]["target_path"] == cur["proposed_path"]


def test_name_adjusted_warning_when_proposal_collides(connected):
    connected.make_note("Inbox/회의.md", "# 회의\n")
    connected.vaults.scan(connected.vault_id)
    folder = [f for f in connected.vaults.list_folders(connected.vault_id) if f["path"] == "Inbox"][0]
    rid = connected.new_result("회의\n\n내용이다.\n", title_hint="회의", folder_id=folder["folder_id"])
    r = connected.results.get(rid)
    assert r["target_path"] == "Inbox/회의 (2).md" and any("NAME_ADJUSTED" in w for w in r["warnings"])


def test_folder_alternatives_are_listed(env):
    env.make_note("연구/AI/a.md", "# AI 연구\n")
    env.make_note("연구/학습/b.md", "# 학습 메모\n")
    env.make_note("요리/c.md", "# 레시피\n")
    env.connect()
    rid = env.new_result("AI 학습 연구 정리\n\nAI 학습 연구 내용이다.\n")
    basis = env.results.get(rid)["basis"]["folder_basis"]
    assert any(b.startswith("대안 폴더:") for b in basis), basis
    assert not any("요리" in b for b in basis)
