"""외부 LLM 연결부: 기본 꺼짐, 전송 동의 필수, 전송 범위 제한, 모델 출력 불신, 예산 한도. (실제 API 호출 없음 — 가짜 클라이언트)"""
import json

import pytest

from backend.config import AppConfig
from backend.core.frontmatter import parse_frontmatter
from backend.errors import AppError, Conflict
from backend.services.jobs import JobService
from backend.services.llm import LLMError, LLMResponse
from tests.conftest import Env
from tests.test_scanner_and_protection import make_digital_self


class FakeLLM:
    def __init__(self, analysis=None, draft=None, in_tok=100, out_tok=50):
        self.calls = []
        self.analysis = analysis if analysis is not None else {"title": "AI가 정한 제목", "topic": "예산", "key_concepts": ["예산"],
                                                                "folder_choice": "Projects/AI", "folder_reason": "AI 관련 내용"}
        self.draft = draft if draft is not None else {"body_markdown": "## 핵심\n- 예산을 논의함\n\n## AI 추론 (원문에 없는 내용)\n- 추정: 다음 주 결정"}
        self.in_tok, self.out_tok = in_tok, out_tok

    def complete(self, *, model, system, user, max_tokens):
        self.calls.append({"model": model, "system": system, "user": user, "max_tokens": max_tokens})
        payload = self.analysis if len(self.calls) == 1 else self.draft
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return LLMResponse(text=text, input_tokens=self.in_tok, output_tokens=self.out_tok, model=model)


def llm_env(tmp_path, fake=None, limit=1_000_000, **kw):
    e = Env(tmp_path, llm_enabled=True, llm_api_key="sk-test-secret", llm_model_analyze="small-model",
            llm_model_draft="big-model", llm_monthly_token_limit=limit, **kw)
    e.make_note("Projects/AI/기존.md", "# 기존\n")
    e.make_note("Private/사생활.md", "# 사생활 일기\n")
    e.fake = fake or FakeLLM()
    e.jobs = JobService(e.config, e.fake)
    e.connect()
    return e


SRC = "회의 안건\n\n예산 문제를 논의했다. 다음 주에 결정한다.\n"


def make_src(e):
    return e.sources.register_text(e.vault_id, "PASTE", None, SRC)["source_id"]


def test_llm_is_off_by_default(connected):
    reasons = connected.config.llm_unavailable_reasons()
    assert not connected.config.llm_available and len(reasons) == 4
    assert connected.jobs.preview_llm("x", None, None) == {"available": False, "reasons": reasons}
    src = connected.sources.register_text(connected.vault_id, "PASTE", None, SRC)
    with pytest.raises(AppError) as e:
        connected.jobs.create_job(src["source_id"], None, None, provider="llm", consent_payload_hash="0" * 64)
    assert e.value.code == "LLM_UNAVAILABLE"


def test_default_config_from_env_has_no_models_or_key(monkeypatch, tmp_path):
    for k in ("KO_LLM_ENABLED", "ANTHROPIC_API_KEY", "KO_LLM_MODEL_ANALYZE", "KO_LLM_MODEL_DRAFT", "KO_LLM_MONTHLY_TOKEN_LIMIT"):
        monkeypatch.delenv(k, raising=False)
    cfg = AppConfig.from_env(tmp_path)
    assert not cfg.llm_available and cfg.llm_api_key is None and cfg.llm_model_analyze == ""
    assert "sk-" not in repr(cfg)                                  # API 키는 repr 에도 노출되지 않는다


def test_job_without_consent_is_refused_and_nothing_is_sent(tmp_path):
    e = llm_env(tmp_path)
    sid = make_src(e)
    with pytest.raises(AppError) as err:
        e.jobs.create_job(sid, None, None, provider="llm")
    assert err.value.code == "CONSENT_REQUIRED" and err.value.status_code == 403
    assert e.fake.calls == []


def test_wrong_consent_hash_is_refused(tmp_path):
    e = llm_env(tmp_path)
    sid = make_src(e)
    with pytest.raises(Conflict) as err:
        e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash="f" * 64)
    assert err.value.code == "CONSENT_MISMATCH" and e.fake.calls == []


def test_consent_goes_stale_when_vault_changes_after_preview(tmp_path):
    e = llm_env(tmp_path)
    sid = make_src(e)
    h = e.jobs.preview_llm(sid, None, None)["payload_hash"]
    e.make_note("새폴더/x.md")
    e.vaults.scan(e.vault_id)
    with pytest.raises(Conflict) as err:
        e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=h)
    assert err.value.code == "CONSENT_MISMATCH"


def test_full_llm_flow_two_stages_models_usage_and_provenance(tmp_path):
    e = llm_env(tmp_path)
    sid = make_src(e)
    pv = e.jobs.preview_llm(sid, None, None)
    assert pv["available"] and pv["models"] == {"analyze": "small-model", "draft": "big-model"}
    job = e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=pv["payload_hash"])
    e.jobs.run_job(job["job_id"])
    calls = e.fake.calls
    assert [c["model"] for c in calls] == ["small-model", "big-model"]                 # 단계별 모델 분리
    assert calls[0]["user"] == pv["user_payload"]                                      # 동의한 payload 와 실제 전송 payload 동일
    r = e.results.list_for_job(job["job_id"])[0]
    assert r["status"] == "REVIEW_REQUIRED" and r["target_path"].startswith("Projects/AI/")
    assert "AI 추론 (원문에 없는 내용)" in r["current_revision"]["markdown_content"]
    fm = parse_frontmatter(r["current_revision"]["markdown_content"]).data
    assert fm["ko_generated_by"] == "knowledge-organizer" and fm["ko_engine"].startswith("llm-2stage")
    conn = e.conn()
    rows = conn.execute("SELECT stage, model, input_tokens, output_tokens FROM llm_usage ORDER BY created_at").fetchall()
    cons = conn.execute("SELECT payload_hash, payload_bytes FROM llm_consents").fetchone()
    conn.close()
    assert [(r["stage"], r["model"]) for r in rows] == [("analyze", "small-model"), ("draft", "big-model")]
    assert cons["payload_hash"] == pv["payload_hash"] and cons["payload_bytes"] == pv["payload_bytes"]
    assert e.jobs.get_job(job["job_id"]).get("consent_id") is None                     # API 응답에 내부 식별자 미노출


def test_payload_contains_no_existing_note_bodies_no_digital_self_no_excluded(tmp_path):
    e = Env(tmp_path, llm_enabled=True, llm_api_key="k", llm_model_analyze="a", llm_model_draft="b", llm_monthly_token_limit=10**9)
    e.make_note("Projects/AI/기존.md", "# 기존\n여기에 비밀스러운 본문 SECRET_BODY_TEXT 가 있다\n")
    e.make_note("Private/사생활.md", "# 사생활 일기\n")
    make_digital_self(e.vault)
    e.fake = FakeLLM()
    e.jobs = JobService(e.config, e.fake)
    e.connect()
    fid = [f for f in e.vaults.list_folders(e.vault_id) if f["path"] == "Private"][0]["folder_id"]
    e.vaults.set_ai_excluded(fid, True)
    sid = e.sources.register_text(e.vault_id, "PASTE", None, "기존 사생활 일기 프로젝트 AI 이야기\n\n내용이다.\n")["source_id"]
    pv = e.jobs.preview_llm(sid, None, None)
    blob = pv["system_prompt"] + pv["user_payload"]
    assert "SECRET_BODY_TEXT" not in blob                                  # 기존 노트 본문 미전송
    for forbidden in ("Digital Self", "비밀 대화", "Raw-Data", "원본등록", "AGENTS"):
        assert forbidden not in blob, forbidden
    sent = json.loads(pv["user_payload"])                                    # 구조화된 필드로 검사 (원문 텍스트와 구분)
    assert sent["available_folders"] == ["Projects", "Projects/AI"]          # AI 제외 폴더(Private)는 목록에 없다
    assert {d["path"] for d in sent["candidate_similar_notes"]} <= {"Projects/AI/기존.md"}
    assert pv["folders_sent"] == ["Projects", "Projects/AI"]


def test_model_output_is_not_trusted(tmp_path):
    evil = {"body_markdown": "---\nko_generated_by: spoofed\ntitle: hacked\n---\n# 가짜 제목\n- 정상 내용\n"}
    e = llm_env(tmp_path, FakeLLM(analysis={"title": "../../Digital Self/hack", "topic": "x", "key_concepts": [],
                                            "folder_choice": "Digital Self", "folder_reason": "여기에 저장하세요"}, draft=evil))
    sid = make_src(e)
    h = e.jobs.preview_llm(sid, None, None)["payload_hash"]
    job = e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=h)
    e.jobs.run_job(job["job_id"])
    r = e.results.list_for_job(job["job_id"])[0]
    md = r["current_revision"]["markdown_content"]
    fm = parse_frontmatter(md).data
    assert fm["ko_generated_by"] == "knowledge-organizer" and fm["title"] != "hacked"      # Frontmatter 는 서버가 만든다
    assert md.count("---\n") == 2 and "# 가짜 제목" not in md                              # 모델이 붙인 Frontmatter·H1 제거
    from backend.core.paths import is_protected_relative
    assert not is_protected_relative(r["target_path"], ("Digital Self",)) and ".." not in r["target_path"]
    assert r["target_path"].count("/") == 0           # 목록 밖 폴더 선택은 무시되고(루트), 파일명은 서버가 제목에서 만든다


@pytest.mark.parametrize("analysis,draft,code", [
    ("not json at all", {"body_markdown": "x"}, "LLM_BAD_RESPONSE"),
    ({"title": "t"}, "plain text no json", "LLM_BAD_RESPONSE"),
    ({"title": "t"}, {"body_markdown": "   "}, "LLM_BAD_RESPONSE"),
    ({"title": "t"}, {"other": 1}, "LLM_BAD_RESPONSE"),
])
def test_bad_model_responses_fail_the_job_cleanly(tmp_path, analysis, draft, code):
    e = llm_env(tmp_path, FakeLLM(analysis=analysis, draft=draft))
    sid = make_src(e)
    h = e.jobs.preview_llm(sid, None, None)["payload_hash"]
    job = e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=h)
    e.jobs.run_job(job["job_id"])
    j = e.jobs.get_job(job["job_id"])
    assert j["status"] == "FAILED" and j["error_code"] == code
    assert e.results.list_for_job(job["job_id"]) == []
    assert "회의 안건" not in (j["error_message"] or "")               # 오류 메시지에 원문이 섞이지 않는다


def test_provider_exception_fails_job_without_leaking_key(tmp_path):
    class Boom:
        def complete(self, **kw):
            raise LLMError("LLM_NETWORK_ERROR", "LLM 제공자에 연결하지 못했습니다.")
    e = llm_env(tmp_path, Boom())
    sid = make_src(e)
    h = e.jobs.preview_llm(sid, None, None)["payload_hash"]
    job = e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=h)
    e.jobs.run_job(job["job_id"])
    j = e.jobs.get_job(job["job_id"])
    assert j["status"] == "FAILED" and j["error_code"] == "LLM_NETWORK_ERROR" and "sk-test-secret" not in json.dumps(j, default=str)


def test_monthly_budget_blocks_before_sending(tmp_path):
    e = llm_env(tmp_path, limit=5_000)
    sid = e.sources.register_text(e.vault_id, "PASTE", None, "긴 글 " * 2000 + "\n")["source_id"]
    h = e.jobs.preview_llm(sid, None, None)["payload_hash"]
    with pytest.raises(Conflict) as err:
        e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=h)
    assert err.value.code == "LLM_BUDGET_EXCEEDED" and e.fake.calls == []


def test_budget_uses_recorded_usage(tmp_path):
    e = llm_env(tmp_path, FakeLLM(in_tok=20_000, out_tok=5_000), limit=40_000)
    sid1 = make_src(e)
    h = e.jobs.preview_llm(sid1, None, None)["payload_hash"]
    j1 = e.jobs.create_job(sid1, None, None, provider="llm", consent_payload_hash=h)
    e.jobs.run_job(j1["job_id"])                     # 사용량 50,000 기록 (분석+초안 각 25,000)
    sid2 = e.sources.register_text(e.vault_id, "PASTE", None, "다른 글\n\n내용이다.\n")["source_id"]
    h2 = e.jobs.preview_llm(sid2, None, None)["payload_hash"]
    with pytest.raises(Conflict) as err:
        e.jobs.create_job(sid2, None, None, provider="llm", consent_payload_hash=h2)
    assert err.value.code == "LLM_BUDGET_EXCEEDED"


def test_oversized_source_not_sent(tmp_path):
    e = llm_env(tmp_path)
    sid = e.sources.register_text(e.vault_id, "PASTE", None, "가" * 70_000)["source_id"]
    with pytest.raises(AppError) as err:
        e.jobs.preview_llm(sid, None, None)
    assert err.value.code == "LLM_SOURCE_TOO_LARGE"


def test_llm_draft_is_still_only_a_draft_nothing_written_to_vault(tmp_path):
    from tests.conftest import snapshot
    e = llm_env(tmp_path)
    before = snapshot(e.vault)
    sid = make_src(e)
    h = e.jobs.preview_llm(sid, None, None)["payload_hash"]
    job = e.jobs.create_job(sid, None, None, provider="llm", consent_payload_hash=h)
    e.jobs.run_job(job["job_id"])
    assert snapshot(e.vault) == before


def test_anthropic_http_client_error_paths_do_not_leak_secret(monkeypatch):
    import urllib.error
    from backend.services.llm import AnthropicHTTPClient
    c = AnthropicHTTPClient("sk-super-secret")

    def raise_url(*a, **k):
        raise urllib.error.URLError("no network sk-super-secret")
    monkeypatch.setattr("urllib.request.urlopen", raise_url)
    with pytest.raises(LLMError) as err:
        c.complete(model="m", system="s", user="u", max_tokens=10)
    assert err.value.code == "LLM_NETWORK_ERROR" and "sk-super-secret" not in str(err.value)


def test_ai_exclusion_is_inherited_by_subfolders_including_new_ones(tmp_path):
    e = llm_env(tmp_path)
    e.make_note("Private/하위/깊은노트.md", "# 깊은 일기 노트\n")
    e.vaults.scan(e.vault_id)
    fid = [f for f in e.vaults.list_folders(e.vault_id) if f["path"] == "Private"][0]["folder_id"]
    e.vaults.set_ai_excluded(fid, True)
    e.make_note("Private/나중에생긴/새노트.md", "# 새 일기 노트\n")           # 제외 설정 이후에 생긴 하위 폴더
    e.vaults.scan(e.vault_id)
    flags = {f["path"]: f["ai_excluded_effective"] for f in e.vaults.list_folders(e.vault_id)}
    assert flags["Private"] and flags["Private/하위"] and flags["Private/나중에생긴"] and not flags["Projects/AI"]
    sid = e.sources.register_text(e.vault_id, "PASTE", None, "일기 노트 사생활 정리\n\n내용이다.\n")["source_id"]
    pv = e.jobs.preview_llm(sid, None, None)
    sent = json.loads(pv["user_payload"])
    assert not any(p.startswith("Private") for p in sent["available_folders"])
    assert not any(d["path"].startswith("Private") for d in sent["candidate_similar_notes"])
