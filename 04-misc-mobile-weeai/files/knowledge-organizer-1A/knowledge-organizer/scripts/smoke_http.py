"""실행 중인 서버(run.bat / python run.py)를 대상으로 하는 HTTP 점검. 표준 라이브러리만 사용한다.

  python scripts/smoke_http.py                       # 보안 헤더·세션·Host/Origin 점검 (Vault 를 건드리지 않음)
  python scripts/smoke_http.py --vault D:\\Notes\\MyVault   # + 초안 생성까지 수행하고 Vault 가 그대로인지 확인한 뒤 결과를 거절 처리

주의: --vault 점검은 입력 1건과 Job 1건을 이 프로그램의 DB 에 남깁니다(결과는 '거절'로 정리). Vault 의 파일은 만들지 않습니다.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import re
import sys
import time
import urllib.parse

results: list[tuple[bool, str]] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    results.append((bool(cond), name))
    print(("PASS  " if cond else "FAIL  ") + name + (f"   [{extra}]" if (extra and not cond) else ""))


def request(base: str, method: str, path: str, *, headers=None, body=None):
    u = urllib.parse.urlparse(base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=30)
    h = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    raw = r.read().decode("utf-8", errors="replace")
    hdrs = {k.lower(): v for k, v in r.getheaders()}
    conn.close()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = raw
    return r.status, parsed, hdrs


def snapshot(root: Path) -> dict[str, str]:
    snap = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            snap[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--vault", help="Vault 폴더 경로(선택). 지정하면 초안 생성까지 점검한다.")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    origin = base

    st, html, hdrs = request(base, "GET", "/")
    check("GET / 200", st == 200)
    m = re.search(r'name="ko-session-token" content="([^"]+)"', html if isinstance(html, str) else "")
    token = m.group(1) if m else ""
    check("세션 토큰이 페이지에 들어 있다", len(token) >= 30)
    csp = hdrs.get("content-security-policy", "")
    check("CSP: script-src 'self' 이고 unsafe-inline 없음", "script-src 'self'" in csp and "unsafe-inline" not in csp)
    check("Cache-Control: no-store", hdrs.get("cache-control") == "no-store")

    st, health, _ = request(base, "GET", "/api/system/health")
    check("health 200", st == 200 and health.get("status") == "ok")
    check("health 가 경로를 노출하지 않는다", "\\" not in json.dumps(health) and "/" not in json.dumps(health.get("vault") or {}).replace("last_scanned_at", ""))
    st, _, _ = request(base, "GET", "/api/system/overview")
    check("토큰 없이 API 호출은 401", st == 401)
    st, _, _ = request(base, "GET", "/api/system/overview", headers={"X-Session-Token": "wrong"})
    check("틀린 토큰은 401", st == 401)
    st, body, _ = request(base, "GET", "/api/system/health", headers={"Host": "evil.example.com"})
    check("낯선 Host 헤더는 403 (DNS 리바인딩 방어)", st == 403, str(body))
    st, body, _ = request(base, "POST", "/api/system/backup", headers={"X-Session-Token": token, "Origin": "http://evil.example.com"})
    check("낯선 Origin 은 403 (교차 출처 요청 방어)", st == 403, str(body))
    for p in ("/docs", "/openapi.json"):
        st, _, _ = request(base, "GET", p)
        check(f"{p} 는 비활성", st == 404)

    H = {"X-Session-Token": token, "Origin": origin}
    st, ov, _ = request(base, "GET", "/api/system/overview", headers=H)
    check("overview 200", st == 200)
    if st == 200:
        print("   보호 폴더:", ov.get("protected_top_dirs"), "| 외부 LLM:", "사용 가능" if ov["llm"]["available"] else "꺼짐", "| 복구 대기:", ov.get("pending_recovery"))
        check("보호 폴더에 Digital Self 가 있다", "Digital Self" in ov.get("protected_top_dirs", []))
    for method, path in (("PUT", "/api/documents/x"), ("DELETE", "/api/documents/x"), ("POST", "/api/documents/x/move")):
        st, body, _ = request(base, method, path, headers=H, body={} if method == "POST" else None)
        check(f"{method} {path} → 501 PHASE_NOT_SUPPORTED", st == 501 and body["detail"]["code"] == "PHASE_NOT_SUPPORTED")

    if a.vault:
        root = Path(a.vault)
        st, c, _ = request(base, "POST", "/api/vaults/connect", headers=H, body={"name": root.name, "root_path": str(root)})
        check("Vault 연결·스캔", st == 200, str(c))
        if st == 200:
            print("   스캔:", {k: c[k] for k in ("folder_count", "document_count", "id_conflict_count", "protected_skipped")})
            before = snapshot(root)
            st, s, _ = request(base, "POST", "/api/sources", headers=H, body={"raw_text": f"점검용 입력 {time.time()}\n\n이 입력은 점검 후 거절됩니다.\n"})
            check("원본 등록", st == 201, str(s))
            st, j, _ = request(base, "POST", "/api/jobs", headers=H, body={"source_id": s["source_id"]})
            check("Job 생성", st == 202, str(j))
            job = {}
            for _ in range(100):
                _, job, _ = request(base, "GET", f"/api/jobs/{j['job_id']}", headers=H)
                if job["status"] not in ("UPLOADED", "ANALYZING"):
                    break
                time.sleep(0.2)
            check("초안이 만들어지고 승인 대기 상태가 된다", job.get("status") == "AWAITING_APPROVAL", str(job))
            check("승인 전에는 Vault 가 한 바이트도 바뀌지 않았다", snapshot(root) == before)
            _, res, _ = request(base, "GET", f"/api/jobs/{j['job_id']}/results", headers=H)
            rid = res["results"][0]["result_id"]
            print("   제안 경로:", res["results"][0]["target_path"])
            _, pc, _ = request(base, "GET", f"/api/results/{rid}/precheck", headers=H)
            check("안전 검사 통과", pc.get("ok") is True, json.dumps(pc, ensure_ascii=False))
            st, _, _ = request(base, "POST", f"/api/results/{rid}/reject", headers=H, body={"note": "smoke test"})
            check("점검 결과를 거절로 정리", st == 200)
            check("거절 후에도 Vault 는 그대로", snapshot(root) == before)

    bad = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(bad)}/{len(results)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
