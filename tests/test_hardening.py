from __future__ import annotations

import io
import os
import zipfile

from irb_automation.config import Settings
from irb_automation.submission.validate import validate_upload


def test_placeholder_session_and_pseudonym_keys_are_replaced(tmp_path, monkeypatch):
    monkeypatch.setenv("IRB_SECRET_KEY", "change-me")
    monkeypatch.setenv("IRB_PSEUDONYM_SECRET", "change-me-too")
    settings = Settings(data_dir=tmp_path)
    assert settings.secret_key != "change-me" and len(settings.secret_key) >= 32
    assert settings.pseudonym_secret != "change-me-too" and len(settings.pseudonym_secret) >= 32


def test_strong_configured_key_is_kept(tmp_path, monkeypatch):
    key = "k" * 48
    monkeypatch.setenv("IRB_SECRET_KEY", key)
    assert Settings(data_dir=tmp_path).secret_key == key


def test_docx_with_one_highly_compressed_entry_is_rejected_even_when_padded():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", b"A" * (30 * 1024 * 1024))
        # 압축하지 않은 무작위 채움으로 전체 압축률을 낮춰도 항목별 검사에 걸려야 한다.
        zf.writestr("pad.bin", os.urandom(400_000), compress_type=zipfile.ZIP_STORED)
    result = validate_upload("bomb.docx", buf.getvalue(), max_bytes=50 * 1024 * 1024)
    assert not result.ok and result.info.get("zip_bomb")


def test_scanned_document_of_a_disallowed_type_is_not_sent_for_ai_ocr(settings, monkeypatch):
    from pypdf import PdfWriter

    from irb_automation.docproc import text as docproc_text
    from irb_automation.qc.service import _read_doc

    def refuse(*args, **kwargs):
        raise AssertionError("원본이 AI로 전송됐습니다")

    monkeypatch.setattr(docproc_text, "_ai_ocr", refuse)
    monkeypatch.setattr(docproc_text, "_openrouter_pdf_ocr", refuse)
    settings.ai_doc_types_allowed = ("protocol",)
    blank = PdfWriter()
    blank.add_blank_page(width=400, height=600)
    buffer = io.BytesIO()
    blank.write(buffer)
    doc = _read_doc("d1", "서명_동의서.pdf", buffer.getvalue(), "consent_form", allow_ai_ocr=True)
    assert doc.text == "" and any("AI 문서 인식을 하지 않았습니다" in warning for warning in doc.warnings)


def test_ai_rebuttal_of_a_cross_document_mismatch_must_quote_the_compared_values():
    from irb_automation.qc.ai_verify import _rebuttal_skips_observed_values

    issue = {"within": "cross", "result": "mismatch",
             "locations": [{"doc": "d1", "value": "120명"}, {"doc": "d2", "value": "100명"}]}
    unrelated = [{"doc": "d1", "quote": "본 연구는 다기관 연구이다"}, {"doc": "d2", "quote": "본 연구는 다기관 연구이다"}]
    grounded = [{"doc": "d1", "quote": "전체 대상자 120 명 중 본원"}, {"doc": "d2", "quote": "본원 대상자 100명"}]
    assert _rebuttal_skips_observed_values(issue, unrelated)
    assert not _rebuttal_skips_observed_values(issue, grounded)
