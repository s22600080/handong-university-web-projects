from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.config import AppConfig                      # noqa: E402
from backend.db import database as db                     # noqa: E402
from backend.services.create_engine import CreateEngine  # noqa: E402
from backend.services.jobs import JobService              # noqa: E402
from backend.services.recovery import RecoveryService     # noqa: E402
from backend.services.results import ResultService        # noqa: E402
from backend.services.sources import SourceService        # noqa: E402
from backend.services.vault import VaultService           # noqa: E402


class SimulatedCrash(BaseException):
    """프로세스가 중간에 죽는 것을 흉내 낸다. BaseException 이라 엔진의 except Exception 에 잡히지 않는다."""


def snapshot(root: Path) -> dict[str, str]:
    """Vault 의 모든 파일 경로 → 해시. 쓰기 금지 검증에 쓴다."""
    snap: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            snap[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return snap


class Env:
    def __init__(self, tmp: Path, **cfg_kw):
        self.tmp = tmp
        self.vault = tmp / "MyVault"
        self.vault.mkdir()
        self.project = tmp / "ko_project"
        self.project.mkdir()
        self.config = AppConfig(project_root=self.project, data_dir=tmp / "ko_data", port=8000, **cfg_kw)
        db.init_db(self.config.db_path)
        self.vaults = VaultService(self.config)
        self.sources = SourceService(self.config)
        self.results = ResultService(self.config)
        self.fault = None
        self.engine = CreateEngine(self.config, lambda stage: self.fault(stage) if self.fault else None)
        self.recovery = RecoveryService(self.config, self.engine)
        self.jobs = JobService(self.config, None)
        self.vault_id = None

    def make_note(self, rel: str, text: str = "# 노트\n본문\n") -> Path:
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def connect(self) -> dict:
        info = self.vaults.connect("테스트", str(self.vault))
        self.vault_id = info["vault_id"]
        return info

    def new_result(self, text: str = "회의 안건\n\n오늘 예산 문제를 논의했다.\n- 일정 조율\n", title_hint: str | None = None,
                   folder_id: str | None = None) -> str:
        src = self.sources.register_text(self.vault_id, "PASTE", None, text)
        job = self.jobs.create_job(src["source_id"], title_hint, folder_id)
        self.jobs.run_job(job["job_id"])
        res = self.results.list_for_job(job["job_id"])
        assert len(res) == 1, res
        return res[0]["result_id"]

    def approve(self, result_id: str, key: str = "k1") -> dict:
        r = self.results.get(result_id)
        cur = r["current_revision"]
        return self.engine.approve(result_id, cur["revision_id"], cur["proposed_path"], cur["content_hash"], key)

    def conn(self):
        return db.connect(self.config.db_path)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def connected(env):
    env.make_note("Projects/AI/기존노트.md", "---\ntitle: 기존 노트\n---\n# 기존 노트\n내용\n")
    env.make_note("Inbox/메모.md", "# 메모\n")
    env.connect()
    return env
