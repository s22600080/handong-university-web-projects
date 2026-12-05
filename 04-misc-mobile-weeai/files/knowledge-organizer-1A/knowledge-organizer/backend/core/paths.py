"""경로 가드.

사용자·AI가 제안한 경로는 절대 그대로 파일 시스템 경로로 결합하지 않는다.
모든 쓰기 대상은 이 모듈을 통과해야 한다.

Digital Self 보호:
  - Vault 최상위의 보호 폴더 이름(기본 "Digital Self")은 읽기·색인·쓰기·AI 전송 모두 금지.
  - 폴더 이름을 바꿔도 구조 표식(0-원본데이터-Raw-Data 등 2개 이상)이 있으면 Digital Self 루트로 간주.
"""
from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Iterable

TEMP_PREFIX = ".ko-tmp-"
MAX_SEGMENT_LEN = 120
MAX_SEGMENT_BYTES = 240          # Linux/macOS 는 한 구간 255 바이트(UTF-8) 제한 — 한글은 글자당 3바이트
MAX_REL_PATH_LEN = 200

_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_FORBIDDEN = set('<>:"|?*')

# Digital Self 루트 구조 표식 (마스터 프롬프트 5장의 폴더 구조)
DIGITAL_SELF_MARKERS = (
    "0-원본데이터-Raw-Data",
    "1-증거-Evidence",
    "2-개인모델-Personal-Model",
    "5-설계문서-Documentation",
)
DEFAULT_PROTECTED_TOP_DIRS = ("Digital Self",)


class PathValidationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def normalize_relative_path(raw: str) -> str:
    if not isinstance(raw, str):
        raise PathValidationError("PATH_INVALID", "경로는 문자열이어야 합니다.")
    s = _nfc(raw.strip()).replace("\\", "/")
    if not s:
        raise PathValidationError("PATH_EMPTY", "경로가 비어 있습니다.")
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        raise PathValidationError("PATH_ABSOLUTE", "절대 경로는 사용할 수 없습니다. Vault 기준 상대 경로만 허용합니다.")
    segments = s.split("/")
    for seg in segments:
        if seg == "":
            raise PathValidationError("PATH_EMPTY_SEGMENT", "경로에 빈 구간(//)이 있습니다.")
        if seg in (".", ".."):
            raise PathValidationError("PATH_TRAVERSAL", "'.' 또는 '..' 구간은 사용할 수 없습니다.")
        if seg.startswith("."):
            raise PathValidationError("PATH_HIDDEN_SEGMENT", f"'.'으로 시작하는 숨김 이름은 사용할 수 없습니다: {seg}")
        if any(ch in _FORBIDDEN for ch in seg) or any(ord(ch) < 32 for ch in seg):
            raise PathValidationError("PATH_FORBIDDEN_CHAR", f"Windows에서 사용할 수 없는 문자가 있습니다: {seg}")
        if seg.endswith(".") or seg.endswith(" "):
            raise PathValidationError("PATH_TRAILING_DOT_SPACE", f"이름이 점 또는 공백으로 끝날 수 없습니다: {seg}")
        if seg.split(".")[0].strip().upper() in _RESERVED:
            raise PathValidationError("PATH_RESERVED_NAME", f"Windows 예약 장치명입니다: {seg}")
        if len(seg) > MAX_SEGMENT_LEN or len(seg.encode("utf-8")) > MAX_SEGMENT_BYTES:
            raise PathValidationError("PATH_SEGMENT_TOO_LONG",
                                      f"한 구간이 너무 깁니다 (최대 {MAX_SEGMENT_LEN}자 / {MAX_SEGMENT_BYTES}바이트, 한글은 글자당 3바이트).")
    out = "/".join(segments)
    if len(out) > MAX_REL_PATH_LEN:
        raise PathValidationError("PATH_TOO_LONG", f"경로가 {MAX_REL_PATH_LEN}자를 넘습니다.")
    return out


def make_path_key(rel: str) -> str:
    """대소문자·유니코드 정규화·구분자를 통일한 비교용 키."""
    return _nfc(rel).replace("\\", "/").strip("/").casefold()


def _is_link(p: Path) -> bool:
    try:
        if p.is_symlink():
            return True
        isj = getattr(os.path, "isjunction", None)
        return bool(isj and isj(p))
    except OSError:
        return True


def is_digital_self_root(path: Path) -> bool:
    """폴더 구조 표식이 2개 이상이면 Digital Self 루트로 간주."""
    try:
        hits = sum(1 for m in DIGITAL_SELF_MARKERS if (path / m).is_dir())
    except OSError:
        return False
    return hits >= 2


def protected_keys(protected_top_dirs: Iterable[str]) -> set[str]:
    return {make_path_key(x) for x in protected_top_dirs if x}


def is_protected_relative(rel: str, protected_top_dirs: Iterable[str]) -> bool:
    keys = protected_keys(protected_top_dirs)
    first = _nfc(rel).replace("\\", "/").strip("/").split("/")[0]
    return make_path_key(first) in keys


def assert_not_protected(root: Path, rel: str, protected_top_dirs: Iterable[str]) -> None:
    """쓰기 대상이 보호 폴더(이름 기준 + 구조 표식 기준) 안이면 거부."""
    if is_protected_relative(rel, protected_top_dirs):
        raise PathValidationError("PATH_PROTECTED", "Digital Self 보호 폴더에는 쓸 수 없습니다.")
    cur = root
    for seg in rel.split("/")[:-1]:
        cur = cur / seg
        if is_digital_self_root(cur):
            raise PathValidationError("PATH_PROTECTED", "Digital Self 구조가 감지된 폴더에는 쓸 수 없습니다.")


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_inside_vault(root: Path, rel: str) -> Path:
    """상대 경로를 Vault 내부의 실제 경로로 변환. 이탈·심볼릭 링크·정션을 차단한다.

    마지막 구간(파일)은 존재하지 않아도 된다. 부모 폴더는 이미 존재해야 하는지 여부는 호출자가 판단한다.
    """
    rel_n = normalize_relative_path(rel)
    try:
        root_res = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise PathValidationError("VAULT_ROOT_UNAVAILABLE", "Vault 루트에 접근할 수 없습니다.") from exc
    cur = root_res
    segs = rel_n.split("/")
    for seg in segs[:-1]:
        cur = cur / seg
        if _is_link(cur):
            raise PathValidationError("PATH_SYMLINK", f"심볼릭 링크/정션을 통과하는 경로는 사용할 수 없습니다: {seg}")
        if cur.exists() and not cur.is_dir():
            raise PathValidationError("PATH_PARENT_NOT_DIR", f"폴더가 아닌 항목이 경로 중간에 있습니다: {seg}")
    final = cur / segs[-1]
    if _is_link(final):
        raise PathValidationError("PATH_SYMLINK", "대상이 심볼릭 링크입니다.")
    parent_res = cur.resolve(strict=False)
    if not _is_within(parent_res, root_res):
        raise PathValidationError("PATH_OUTSIDE_VAULT", "Vault 루트 밖으로 나가는 경로입니다.")
    return final


def temp_relative_path(target_rel: str, operation_id: str) -> str:
    parent = target_rel.rsplit("/", 1)[0] if "/" in target_rel else ""
    name = f"{TEMP_PREFIX}{operation_id}.part"
    return f"{parent}/{name}" if parent else name


_TEMP_NAME_RE = re.compile(r"^" + re.escape(TEMP_PREFIX) + r"[0-9a-fA-F-]{36}\.part$")


def resolve_temp_inside_vault(root: Path, temp_rel: str) -> Path:
    """저널에 기록된 임시 파일 경로 검증. 이름 규칙·Vault 내부·링크 아님을 모두 만족해야 한다."""
    rel = _nfc(temp_rel).replace("\\", "/")
    parent, _, name = rel.rpartition("/")
    if not _TEMP_NAME_RE.match(name):
        raise PathValidationError("TEMP_NAME_INVALID", "임시 파일 이름이 규칙과 다릅니다.")
    probe = f"{parent}/placeholder.md" if parent else "placeholder.md"
    base = resolve_inside_vault(root, probe)  # 부모 구간 검증 재사용
    temp = base.parent / name
    if _is_link(temp):
        raise PathValidationError("PATH_SYMLINK", "임시 파일이 심볼릭 링크입니다.")
    return temp
