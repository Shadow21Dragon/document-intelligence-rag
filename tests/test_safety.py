"""Safety tests recovered from Claude's M1 transcript (step-1 increment).

Adaptation note: Claude's version imported ``pdf`` from ``tests.helpers``,
which depended on ``docint.doctor.sample_pdf_bytes`` — doctor is a later
milestone, so this increment uses a local reportlab helper instead. Test
logic and assertions are otherwise unchanged. POSIX-only tests are marked
and skip explicitly on Windows.
"""

import io
import os
import stat

import pytest

from docint.errors import DocintError
from docint.safety import (
    Limits,
    read_pdf,
    resolve_input_file,
    resolve_workspace,
    safe_name,
    validate_collection,
    validate_doc_id,
)

GOOD_ID = "1a628c873da4a001"

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX file semantics")


def pdf(*pages: str) -> bytes:
    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate

    buf = io.BytesIO()
    styles = getSampleStyleSheet()
    story = []
    for i, text in enumerate(pages):
        story.append(Paragraph(text.replace("\n", "<br/>"), styles["Normal"]))
        if i < len(pages) - 1:
            story.append(PageBreak())
    SimpleDocTemplate(buf, pagesize=LETTER).build(story)
    return buf.getvalue()


MALICIOUS_IDS = [
    "../evil",
    "..",
    ".",
    "a/b",
    "..\\evil",
    "../../etc/passwd",
    "/etc/passwd",
    "~root",
    "$HOME",
    "A" * 16,
    "g" * 16,
    "1a628c873da4a00",
    "1a628c873da4a0011",
    "",
    " " * 16,
    "1a628c873da4a00\x00",
    "1a628c873da4a001\n",
    "\n1a628c873da4a001",
    "１２３４５６７８９０１２３４５６",  # full-width digits
    "1a628c873da4a001; DROP TABLE documents",
    "1a628c873da4a001' OR '1'='1",
    "%2e%2e%2fevil",
    "1a628c873da4a001/../..",
    None,
    123,
    ["1a628c873da4a001"],
    b"1a628c873da4a001",
]


def test_valid_doc_id_accepted():
    assert validate_doc_id(GOOD_ID) == GOOD_ID


@pytest.mark.parametrize("bad", MALICIOUS_IDS, ids=[repr(x)[:30] for x in MALICIOUS_IDS])
def test_malicious_doc_ids_rejected(bad):
    with pytest.raises(DocintError) as ei:
        validate_doc_id(bad)
    assert ei.value.code == "INVALID_ARGUMENT"
    assert len(ei.value.message) < 200  # hostile input is not echoed back at length


@pytest.mark.parametrize("bad", ["", "../x", ".hidden", "a b", "x" * 65, "a/b", "é", "-x", None, 5])
def test_bad_collection_names_rejected(bad):
    with pytest.raises(DocintError):
        validate_collection(bad)


def test_good_collection_names():
    for ok in ["default", "q3-reports", "a.b_c", "X" * 64]:
        assert validate_collection(ok) == ok


def test_safe_name_strips_control_characters():
    assert safe_name("a\nb\x00c\u2028d.pdf") == "a?b?c?d.pdf"
    assert len(safe_name("x" * 1000)) == 200


def test_resolve_missing_nul_and_long_paths(tmp_path):
    with pytest.raises(DocintError) as e:
        resolve_input_file(str(tmp_path / "nope.pdf"))
    assert e.value.code == "FILE_NOT_FOUND"
    with pytest.raises(DocintError) as e:
        resolve_input_file("a\x00b.pdf")
    assert e.value.code == "INVALID_ARGUMENT"
    with pytest.raises(DocintError) as e:
        resolve_input_file("x" * 5000)
    assert e.value.code == "INVALID_ARGUMENT"
    with pytest.raises(DocintError):
        resolve_input_file("")


def test_directory_is_not_a_pdf(tmp_path):
    d = tmp_path / "looks-like.pdf"
    d.mkdir()
    with pytest.raises(DocintError) as e:
        resolve_input_file(str(d))
    assert e.value.code == "NOT_A_PDF"


def test_dotdot_path_resolves_to_canonical_file(tmp_path):
    (tmp_path / "sub").mkdir()
    f = tmp_path / "a.pdf"
    f.write_bytes(pdf("hello world text"))
    got = resolve_input_file(str(tmp_path / "sub" / ".." / "a.pdf"))
    assert got == f.resolve()


@posix_only
def test_symlink_refused_unless_opted_in(tmp_path):
    real = tmp_path / "real.pdf"
    real.write_bytes(pdf("hello world text"))
    link = tmp_path / "link.pdf"
    link.symlink_to(real)
    with pytest.raises(DocintError) as e:
        resolve_input_file(str(link))
    assert e.value.code == "UNSAFE_PATH"
    assert resolve_input_file(str(link), follow_symlinks=True) == real.resolve()


@posix_only
def test_dangling_symlink_and_symlink_to_sensitive_file(tmp_path):
    link = tmp_path / "passwd.pdf"
    link.symlink_to("/etc/passwd")
    with pytest.raises(DocintError) as e:
        resolve_input_file(str(link))
    assert e.value.code == "UNSAFE_PATH"
    # even when opted in, content must still pass the %PDF- check and is never indexed
    path = resolve_input_file(str(link), follow_symlinks=True)
    with pytest.raises(DocintError) as e:
        read_pdf(path, Limits(), follow_symlinks=True)
    assert e.value.code == "NOT_A_PDF"


@posix_only
def test_special_files_refused(tmp_path):
    fifo = tmp_path / "pipe.pdf"
    os.mkfifo(fifo)
    with pytest.raises(DocintError) as e:
        resolve_input_file(str(fifo))
    assert e.value.code == "UNSAFE_PATH"
    for dev in ("/dev/null", "/dev/zero"):
        with pytest.raises(DocintError) as e:
            resolve_input_file(dev)
        assert e.value.code == "UNSAFE_PATH"
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)


@posix_only
def test_read_pdf_refuses_symlink_swapped_in_after_validation(tmp_path):
    f = tmp_path / "a.pdf"
    f.write_bytes(pdf("hello world text"))
    path = resolve_input_file(str(f))
    f.unlink()
    f.symlink_to("/etc/hostname")
    with pytest.raises(DocintError) as e:
        read_pdf(path, Limits())  # O_NOFOLLOW: the swapped-in link is not followed
    assert e.value.code == "UNSAFE_PATH"


def test_read_pdf_size_empty_header_rules(tmp_path):
    f = tmp_path / "a.pdf"
    f.write_bytes(pdf("hello world text"))
    data, sha = read_pdf(f, Limits())
    assert len(sha) == 64 and data.startswith(b"%PDF-")
    with pytest.raises(DocintError) as e:
        read_pdf(f, Limits(max_file_bytes=100))
    assert e.value.code == "FILE_TOO_LARGE"
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    with pytest.raises(DocintError) as e:
        read_pdf(empty, Limits())
    assert e.value.code == "EMPTY_PDF"
    late = tmp_path / "late.pdf"
    late.write_bytes(b"x" * 2000 + b"%PDF-1.4 ...")
    with pytest.raises(DocintError) as e:
        read_pdf(late, Limits())
    assert e.value.code == "NOT_A_PDF"
    early = tmp_path / "early.pdf"
    early.write_bytes(b"junk\n" + pdf("hello world text"))
    assert read_pdf(early, Limits())[0]  # header within the first 1024 bytes is accepted


def test_workspace_path_rules(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve_workspace(None) == tmp_path / ".docint"
    assert resolve_workspace("rel/ws") == tmp_path / "rel" / "ws"
    for bad in ["/", os.path.expanduser("~")]:
        with pytest.raises(DocintError) as e:
            resolve_workspace(bad)
        assert e.value.code == "WORKSPACE_ERROR"
    with pytest.raises(DocintError):
        resolve_workspace("a\x00b")


@posix_only
def test_symlinked_workspace_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "ws"
    link.symlink_to(real)
    with pytest.raises(DocintError) as e:
        resolve_workspace(str(link))
    assert e.value.code == "WORKSPACE_ERROR"
