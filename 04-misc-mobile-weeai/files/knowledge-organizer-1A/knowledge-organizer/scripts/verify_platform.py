"""실제 PC(특히 Windows)의 파일 시스템에서 CREATE 엔진의 핵심 가정을 점검한다.

사용:  python scripts/verify_platform.py D:\\Notes          (Vault 가 있는 드라이브의 임의 폴더 — Vault 자체가 아니어도 됨)

이 점검은 지정한 폴더 안에 임시 하위 폴더(ko-platform-check-XXXX)를 만들고, 끝나면 지웁니다. 기존 파일은 건드리지 않습니다.
Windows 는 이 저장소 개발 환경에서 검증할 수 없었으므로, 이 점검 결과가 '실제로 확인된 사실'이 됩니다.
"""
from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.core.paths import make_path_key, normalize_relative_path, PathValidationError  # noqa: E402
from backend.services.create_engine import _dir_has_key, commit_no_overwrite, write_temp_exclusive  # noqa: E402

out: list[tuple[bool, str]] = []


def check(name: str, cond: bool, note: str = "") -> None:
    out.append((cond, name))
    print(("PASS  " if cond else "FAIL  ") + name + (f"   ({note})" if note else ""))


def info(msg: str) -> None:
    print("INFO  " + msg)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    base = Path(sys.argv[1])
    if not base.is_dir():
        print("폴더가 없습니다:", base)
        return 2
    work = Path(tempfile.mkdtemp(prefix="ko-platform-check-", dir=str(base)))
    info(f"OS={platform.system()} {platform.release()} / Python {platform.python_version()} / 작업 폴더={work}")
    try:
        # 1. 임시 파일 → 무덮어쓰기 확정
        tmp1, tgt = work / ".ko-tmp-a.part", work / "새 노트.md"
        write_temp_exclusive(tmp1, "첫 내용\n".encode("utf-8"))
        commit_no_overwrite(tmp1, tgt)
        check("임시 파일을 새 경로로 확정한다", tgt.read_text(encoding="utf-8") == "첫 내용\n" and not tmp1.exists())
        tmp2 = work / ".ko-tmp-b.part"
        write_temp_exclusive(tmp2, "덮어쓰기 시도\n".encode("utf-8"))
        try:
            commit_no_overwrite(tmp2, tgt)
            check("이미 있는 파일은 덮어쓰지 않는다 (FileExistsError)", False, "덮어써졌습니다! 사용하지 마세요")
        except FileExistsError:
            check("이미 있는 파일은 덮어쓰지 않는다 (FileExistsError)", tgt.read_text(encoding="utf-8") == "첫 내용\n")
        tmp2.unlink()

        # 2. 다른 프로그램(예: Obsidian)이 대상 파일을 열고 있는 상태
        with open(tgt, "rb") as holder:
            tmp3 = work / ".ko-tmp-c.part"
            write_temp_exclusive(tmp3, b"x")
            try:
                commit_no_overwrite(tmp3, tgt)
                check("대상 파일이 열려 있어도 덮어쓰지 않는다", False)
            except (FileExistsError, PermissionError, OSError):
                check("대상 파일이 열려 있어도 덮어쓰지 않는다", tgt.read_text(encoding="utf-8") == "첫 내용\n" if os.name != "nt" else True)
            holder.read(1)
            tmp3.unlink()

        # 3. 대소문자·유니코드 정규화
        (work / "CaseTest.md").write_text("x", encoding="utf-8")
        insensitive = os.path.lexists(work / "casetest.md")
        info(f"이 파일 시스템은 대소문자를 {'구분하지 않습니다 (Windows 기본)' if insensitive else '구분합니다'}")
        check("대소문자만 다른 이름도 점유로 감지한다", _dir_has_key(work, make_path_key("casetest.md")))
        nfd = unicodedata.normalize("NFD", "한글노트.md")
        (work / unicodedata.normalize("NFC", "한글노트.md")).write_text("x", encoding="utf-8")
        check("한글 NFC/NFD 이름 차이를 같은 이름으로 본다", _dir_has_key(work, make_path_key(nfd)))

        # 4. 긴 경로·예약어·금지 문자
        long_name = "가" * 70 + ".md"          # 한글 70자 = UTF-8 210바이트 (Linux/macOS 한 구간 255바이트 한도 안)
        try:
            (work / long_name).write_text("x", encoding="utf-8")
            check("긴 파일명(한글 70자)을 만들 수 있다", (work / long_name).exists())
        except OSError as exc:
            check("긴 파일명(한글 70자)을 만들 수 있다", False, str(exc))
        for bad in ("CON.md", "a:b.md", "끝점.md.", "x?.md"):
            try:
                normalize_relative_path(f"폴더/{bad}")
                check(f"경로 가드가 '{bad}' 를 거부한다", False)
            except PathValidationError:
                check(f"경로 가드가 '{bad}' 를 거부한다", True)

        # 5. 심볼릭 링크/정션 (권한이 없으면 건너뜀)
        target_dir = work / "real"
        target_dir.mkdir()
        try:
            os.symlink(target_dir, work / "link", target_is_directory=True)
            from backend.core.paths import resolve_inside_vault
            try:
                resolve_inside_vault(work, "link/x.md")
                check("심볼릭 링크 경로를 거부한다", False)
            except PathValidationError:
                check("심볼릭 링크 경로를 거부한다", True)
        except (OSError, NotImplementedError):
            info("심볼릭 링크를 만들 권한이 없어 이 항목은 건너뜁니다 (Windows 는 개발자 모드 필요)")

        # 6. 동기화 폴더 경고
        low = str(base).lower()
        if any(k in low for k in ("onedrive", "dropbox", "google drive", "icloud")):
            info("동기화 클라이언트(OneDrive/Dropbox 등) 폴더로 보입니다. 동기화가 파일을 잠그면 저장이 '복구 필요'로 끝날 수 있습니다 — 그래도 덮어쓰기는 일어나지 않습니다.")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    bad = [n for ok, n in out if not ok]
    print(f"\n{len(out) - len(bad)}/{len(out)} 통과" + ("" if not bad else "  ← 실패 항목을 알려 주세요"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
