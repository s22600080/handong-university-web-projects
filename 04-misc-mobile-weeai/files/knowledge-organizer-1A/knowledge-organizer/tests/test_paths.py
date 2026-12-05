import os
import pytest

from backend.core.paths import (
    PathValidationError, assert_not_protected, is_digital_self_root, make_path_key, normalize_relative_path,
    resolve_inside_vault, resolve_temp_inside_vault, temp_relative_path,
)


@pytest.mark.parametrize("raw,expected", [
    ("a/b.md", "a/b.md"),
    ("a\\b\\c.md", "a/b/c.md"),
    ("  노트/한글 파일.md  ", "노트/한글 파일.md"),
])
def test_normalize_ok(raw, expected):
    assert normalize_relative_path(raw) == expected


@pytest.mark.parametrize("raw,code", [
    ("", "PATH_EMPTY"),
    ("/etc/passwd", "PATH_ABSOLUTE"),
    ("C:/Windows/x.md", "PATH_ABSOLUTE"),
    ("C:\\x.md", "PATH_ABSOLUTE"),
    ("a/../../x.md", "PATH_TRAVERSAL"),
    ("../x.md", "PATH_TRAVERSAL"),
    ("a//b.md", "PATH_EMPTY_SEGMENT"),
    ("a/.hidden/x.md", "PATH_HIDDEN_SEGMENT"),
    ("a/b:c.md", "PATH_FORBIDDEN_CHAR"),
    ("a/b?.md", "PATH_FORBIDDEN_CHAR"),
    ("a/b./x.md", "PATH_TRAILING_DOT_SPACE"),
    ("CON/x.md", "PATH_RESERVED_NAME"),
    ("a/nul.md", "PATH_RESERVED_NAME"),
    ("a/" + "가" * 121 + ".md", "PATH_SEGMENT_TOO_LONG"),
    ("a/" + "가" * 81 + ".md", "PATH_SEGMENT_TOO_LONG"),         # 글자 수는 적지만 UTF-8 로 243+3 바이트
    ("/".join(["가나다라마바사아자차"] * 30) + ".md", "PATH_TOO_LONG"),
])
def test_normalize_rejects(raw, code):
    with pytest.raises(PathValidationError) as e:
        normalize_relative_path(raw)
    assert e.value.code == code


def test_segment_byte_limit_boundary():
    assert normalize_relative_path("a/" + "가" * 79 + ".md").endswith(".md")        # 237+3=240 바이트: 허용
    with pytest.raises(PathValidationError):
        normalize_relative_path("a/" + "가" * 80 + ".md")                            # 240+3=243 바이트: 거부


def test_path_key_is_case_and_unicode_insensitive():
    import unicodedata
    nfd = unicodedata.normalize("NFD", "한글/Note.md")
    assert make_path_key(nfd) == make_path_key("한글/note.MD")


def test_protected_by_name_case_insensitive(tmp_path):
    (tmp_path / "x").mkdir()
    for rel in ("Digital Self/a.md", "digital self/a.md", "DIGITAL SELF/sub/a.md"):
        with pytest.raises(PathValidationError) as e:
            assert_not_protected(tmp_path, rel, ("Digital Self",))
        assert e.value.code == "PATH_PROTECTED"
    assert_not_protected(tmp_path, "Digital Selfie/a.md", ("Digital Self",))   # 접두사만 같은 다른 폴더는 허용


def test_protected_by_structure_even_if_renamed(tmp_path):
    ds = tmp_path / "내 디지털 자아"
    (ds / "0-원본데이터-Raw-Data").mkdir(parents=True)
    (ds / "2-개인모델-Personal-Model").mkdir()
    assert is_digital_self_root(ds)
    with pytest.raises(PathValidationError) as e:
        assert_not_protected(tmp_path, "내 디지털 자아/new.md", ("Digital Self",))
    assert e.value.code == "PATH_PROTECTED"
    # 표식이 하나뿐이면 일반 폴더
    one = tmp_path / "other"
    (one / "0-원본데이터-Raw-Data").mkdir(parents=True)
    assert not is_digital_self_root(one)


def test_resolve_blocks_symlink_escape(tmp_path):
    vault = tmp_path / "v"
    outside = tmp_path / "outside"
    vault.mkdir()
    outside.mkdir()
    try:
        os.symlink(outside, vault / "link")
    except (OSError, NotImplementedError):
        pytest.skip("symlink 생성 불가")
    with pytest.raises(PathValidationError) as e:
        resolve_inside_vault(vault, "link/x.md")
    assert e.value.code == "PATH_SYMLINK"


def test_resolve_ok_for_new_file(tmp_path):
    (tmp_path / "A").mkdir()
    p = resolve_inside_vault(tmp_path, "A/new.md")
    assert p == tmp_path.resolve() / "A" / "new.md"


def test_temp_path_rules(tmp_path):
    (tmp_path / "A").mkdir()
    op = "12345678-1234-1234-1234-123456789abc"
    rel = temp_relative_path("A/x.md", op)
    assert resolve_temp_inside_vault(tmp_path, rel).name == f".ko-tmp-{op}.part"
    for bad in ("A/evil.md", "A/.ko-tmp-x.part", "../.ko-tmp-" + op + ".part"):
        with pytest.raises(PathValidationError):
            resolve_temp_inside_vault(tmp_path, bad)
