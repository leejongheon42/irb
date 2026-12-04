from __future__ import annotations

import io
import re
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import select

from irb_automation.ai import client as ai_client
from irb_automation.mvp.models import MvpUpload, MvpUploadPart
from irb_automation.qc.category_scores import score_run
from irb_automation.qc.checks import criteria
from irb_automation.qc.models import QCRun
from irb_automation.submission.validate import validate_upload
from irb_automation.timeutil import now

from .conftest import PASSWORD, make_pdf
from .test_submission import docx_bytes


def _token(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^\"]+)"', html)
    assert match
    return match[1]


def _login(client: TestClient, username: str = "researcher") -> str:
    login = client.get("/login")
    result = client.post("/login", data={"username": username, "password": PASSWORD, "csrf_token": _token(login.text)},
                         follow_redirects=False)
    assert result.status_code == 303 and result.headers["location"] == "/mvp"
    assert client.get("/", follow_redirects=False).headers["location"] == "/mvp"
    return _token(client.get("/mvp").text)


@pytest.fixture
def client(app, settings):
    settings.mvp_mode = True
    settings.pipeline_sync = True
    settings.ai_review_enabled = False
    with TestClient(app) as client:
        yield client


def _upload(client: TestClient, token: str, *files: tuple[str, bytes]):
    response = client.post("/mvp/files", data={"csrf_token": token}, files=[("files", file) for file in files],
                           headers={"Accept": "application/json"})
    assert response.status_code == 200, response.text
    return response.json()


def test_five_uploads_persist_and_review_with_consistent_scorecard(client):
    token = _login(client)
    files = [("연구계획서.txt", "연구 제목: 진료기록 후향적 연구\n연구 방법: 후향적 관찰 연구".encode()),
             ("data.csv", b"year,count\n2026,10"), ("scan.pdf", make_pdf()), ("신청서.docx", docx_bytes()),
             ("image.png", b"\x89PNG\r\n\x1a\n")]
    uploaded = _upload(client, token, *files)
    assert [(row["name"], row["status"]) for row in uploaded] == [(name, "ok") for name, _ in files]
    refreshed = client.get("/mvp").text
    assert all(name in refreshed for name, _ in files)
    assert 'class="sidebar"' not in refreshed and 'aria-current="step"' in refreshed

    started = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False)
    assert started.status_code == 303
    review_url = started.headers["location"]
    result = client.get(f"/api{review_url}").json()
    review = client.get(review_url)
    assert result == {"status": "done", "stage": "채점 완료", "score": int(re.search(r'<strong>(\d+)</strong>', review.text)[1]),
                      "verdict": "FAIL"}
    assert review.text.count("<meter ") == 5 and "AI 심층 분석 없이 채점됨" in review.text
    assert f'action="{review_url}/retry"' in review.text and "같은 서류로 다시 심사" in review.text
    assert 'href="/mvp">새 서류 심사하기</a>' in review.text
    scorecard = client.get(f"{review_url}/scores")
    assert scorecard.status_code == 200 and re.search(rf'<td>{result["score"]}</td>\s*<td data-severity="critical"', scorecard.text)
    assert 'data-view-panel="chart"' in scorecard.text and 'id="finding-doc"' in scorecard.text
    rules = client.get(f"{review_url}/scores?tab=criteria")
    assert rules.status_code == 200
    for name in ("critical", "major", "minor"):
        assert f"{name.title()} · {criteria()['scoring'][name]}점" in rules.text


def test_only_pending_owner_can_delete_and_binary_is_removed(client, db):
    token = _login(client)
    row, = _upload(client, token, ("report.txt", b"Research report"))
    path = Path(db.get(MvpUpload, row["id"]).path)
    assert path.is_file()
    admin_token = _login(client, "admin")
    route = f"/mvp/files/{row['id']}/delete"
    assert client.post(route, data={"csrf_token": admin_token}).status_code == 404
    assert path.is_file()

    token = _login(client)
    assert client.post(route, data={"csrf_token": token}, follow_redirects=False).status_code == 303
    assert not path.exists()
    assert row["name"] not in client.get("/mvp").text


@pytest.mark.parametrize("size_mb", [5, 8])
def test_large_file_parts_reassemble_once_for_the_uploading_user(client, db, size_mb):
    token = _login(client)
    name = "검증.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_attachment("data.bin", b" " * (size_mb * 1024 * 1024))
    stream = io.BytesIO()
    writer.write(stream)
    content = stream.getvalue()
    page = client.get("/mvp").text
    split = int(re.search(r'data-part-bytes="(\d+)"', page)[1])
    assert 0 < split <= 4 * 1024 * 1024

    def post(part, index, token, transfer=None):
        fields = {"csrf_token": token, "index": index, "size": len(content), "relative_path": f"심사/서류/{name}"}
        if transfer:
            fields["transfer"] = transfer
        return client.post("/mvp/files/parts", data=fields, files={"part": (name, part)})

    first = post(content[:split], 0, token)
    assert first.status_code == 200
    transfer = first.json()["transfer"]
    assert name not in client.get("/mvp").text
    other = _login(client, "admin")
    assert post(content[split:2 * split], 1, other, transfer).status_code == 409
    token = _login(client)
    last_index = (len(content) - 1) // split
    tail = content[last_index * split:]
    if last_index > 1:
        assert post(tail, last_index, token, transfer).status_code == 409
    for index in range(1, last_index):
        chunk = content[index * split:(index + 1) * split]
        assert post(chunk, index, token, transfer).json() == {"transfer": transfer}
    assert post(tail[:-1], last_index, token, transfer).status_code == 400
    last = post(tail, last_index, token, transfer)
    assert last.status_code == 200
    row, = last.json()
    assert (row["name"], row["size"], row["status"]) == (name, len(content), "ok")
    assert row["relative_path"] == f"심사/서류/{name}"
    assert Path(db.get(MvpUpload, row["id"]).path).read_bytes() == content
    assert post(tail, last_index, token, transfer).status_code == 409
    assert db.scalar(select(MvpUploadPart)) is None


def test_folder_files_with_same_name_keep_their_paths(client):
    token = _login(client)
    names = ["서류/A/계획서.txt", "서류/B/계획서.txt"]
    ids = []
    for path in names:
        response = client.post("/mvp/files", data={"csrf_token": token, "relative_path": path},
                               files={"files": ("계획서.txt", b"draft")}, headers={"Accept": "application/json"})
        row, = response.json()
        assert (row["status"], row["name"], row["relative_path"]) == ("ok", "계획서.txt", path)
        ids.append(row["id"])
    assert ids[0] != ids[1]
    page = client.get("/mvp").text
    assert all(path in page for path in names)


def test_incomplete_pdf_upload_enforces_limits_and_expires(client, settings, db):
    from irb_automation.mvp.service import purge_expired_parts
    from irb_automation.web.routes_mvp import PART_BYTES

    token = _login(client)
    settings.max_upload_mb = 4
    fields = {"csrf_token": token, "size": PART_BYTES + 1, "index": 0}
    files = {"part": ("scan.pdf", b"%" * PART_BYTES)}
    url = "/mvp/files/parts"
    assert client.post(url, data={**fields, "csrf_token": ""}, files=files).status_code == 403
    assert client.post(url, data={**fields, "size": 4 * 1024 * 1024 + 1}, files=files).status_code == 413
    assert client.post(url, data=fields, files=files).status_code == 200
    part = db.scalars(select(MvpUploadPart)).one()
    part.expires_at = now() - timedelta(seconds=1)
    db.commit()
    tail = {**fields, "index": 1, "transfer": part.transfer}
    assert client.post(url, data=tail, files={"part": ("scan.pdf", b"x")}).status_code == 409
    purge_expired_parts(db)
    db.commit()
    assert db.scalar(select(MvpUploadPart)) is None
    assert db.scalar(select(MvpUpload)) is None


def test_final_review_withdraws_cited_rule_error_and_keeps_real_mismatch_on_rerun(client, settings, db, monkeypatch):
    token = _login(client)
    plan = "연구명 | 성인 수면 연구\n목표 규모는 80명이다.\n"
    period = "수행 계획 | 2027년 1월 1일부터 2027년 6월 30일까지"
    application = f"연구명 | 성인 수면 연구\n규모 | 90명\n{period}\n"
    _upload(client, token, ("연구계획서.txt", plan.encode()), ("심의신청서.txt", application.encode()))
    url = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]
    run_id = int(url.rsplit("/", 1)[1])
    first = db.get(QCRun, run_id)
    assert any(issue["code"] == "REQ_APPLICATION_PERIOD" and str(issue["id"]) in first.counts["deductions"]
               for issue in first.issues)

    settings.ai_review_enabled = True
    settings.ai_provider = "openrouter"
    settings.openrouter_api_key = "test-key"

    def review(**request):
        if request["purpose"] == "서류 품질 점검":
            return {"issues": [], "summary": ""}
        reviews = []
        for line in request["content"][-1]["text"].splitlines():
            match = re.match(r"- index (\d+) \|", line)
            if not match:
                continue
            if "필수 기재사항 누락: 연구 기간 | 문서 번호: [1]" in line:
                reviews.append({"index": int(match[1]), "verdict": "false_positive", "reason": "신청서에 전체 기간이 있습니다.",
                                "locations": [{"doc_index": 1, "quote": period}]})
            elif "연구대상자 수 불일치" in line:
                reviews.append({"index": int(match[1]), "verdict": "false_positive", "reason": "인원은 같습니다.",
                                "locations": [{"doc_index": 0, "quote": plan.strip()},
                                              {"doc_index": 1, "quote": application.strip()}]})
            else:
                reviews.append({"index": int(match[1]), "verdict": "valid", "reason": "규칙 지적을 확인했습니다.", "locations": []})
        return {"reviews": reviews}

    monkeypatch.setattr(ai_client, "structured_call", review)
    retry = client.post(f"{url}/retry", data={"csrf_token": token}, follow_redirects=False)
    assert retry.status_code == 303 and retry.headers["location"] == url
    db.refresh(first)
    withdrawn, = [issue for issue in first.issues if issue["code"] == "REQ_APPLICATION_PERIOD"]
    mismatch, = [issue for issue in first.issues if issue["code"] == "CROSS_SUBJECTS"]
    assert withdrawn["review"] == "dismissed" and str(withdrawn["id"]) not in first.counts["deductions"]
    assert str(mismatch["id"]) in first.counts["deductions"] and mismatch["ai_review"]["verdict"] == "uncertain"
    assert len(mismatch["ai_review"]["locations"]) == 2
    scorecard = client.get(f"{url}/scores").text
    assert "AI 재검토로 철회한 지적" in scorecard and "신청서에 전체 기간이 있습니다." in scorecard


def test_rejected_uploads_cannot_start_review(client, settings):
    settings.max_upload_mb = 1
    token = _login(client)
    invalid = _upload(client, token, ("bundle.zip", b"zip"), ("data.txt", b"a" * (1024 * 1024 + 1)))
    assert [(item["status"], "ZIP" in item["message"], "초과" in item["message"]) for item in invalid] == [
        ("rejected", True, False), ("rejected", False, True),
    ]
    denied = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False)
    assert denied.status_code == 303 and denied.headers["location"] == "/mvp"
    cleared = client.post("/mvp/files/clear", data={"csrf_token": token})
    assert all(item["name"] not in cleared.text for item in invalid)


def test_unreadable_document_has_no_score_and_is_private(client):
    token = _login(client)
    blank = PdfWriter()
    blank.add_blank_page(width=400, height=600)
    with io.BytesIO() as buffer:
        blank.write(buffer)
        row, = _upload(client, token, ("scan.pdf", buffer.getvalue()))
    assert row["status"] == "ok" and "본문을 읽지 못함" in row["message"]
    run = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]
    assert client.get(f"/api{run}").json()["score"] is None
    assert "채점 불가" in client.get(run).text

    _login(client, "admin")
    assert client.get(run).status_code == 404
    assert client.get(f"/api{run}").status_code == 404
    assert client.get(f"{run}/scores").status_code == 404


def test_ai_provider_failure_still_returns_rule_score(client, settings, monkeypatch, db):
    settings.ai_review_enabled = True
    settings.ai_provider = "openrouter"
    settings.openrouter_api_key = "test-key"

    def unavailable(**_request):
        raise ai_client.AIUnavailable("Test provider unavailable")

    monkeypatch.setattr(ai_client, "structured_call", unavailable)
    token = _login(client)
    _upload(client, token, ("memo.txt", b"Synthetic study memo for deterministic rule scoring."))
    review = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]

    result = client.get(f"/api{review}").json()
    assert result["status"] == "done" and isinstance(result["score"], int)
    assert "AI 심층 분석 없이 채점됨" in client.get(review).text
    assert db.get(QCRun, int(review.rsplit("/", 1)[1])).phases["2"]["status"] == "failed"


def test_stalled_review_becomes_failed_and_can_retry_same_files(client, db, users):
    token = _login(client)
    upload, = _upload(client, token, ("report.txt", b"Research report"))
    run = QCRun(created_by=users["researcher"].id, status="running", mvp_attempt="prior-attempt",
                stage_updated_at=now())
    db.add(run)
    db.flush()
    db.get(MvpUpload, upload["id"]).run_id = run.id
    db.commit()
    url = f"/mvp/review/{run.id}"
    active = client.get(url).text
    assert "새 서류 심사하기" in active and f'action="{url}/retry"' not in active
    run.stage_updated_at = now() - timedelta(minutes=11)
    db.commit()
    assert client.get(f"/api{url}").json()["status"] == "failed"
    assert f'action="{url}/retry"' in client.get(url).text

    retry = client.post(f"{url}/retry", data={"csrf_token": token}, follow_redirects=False)
    assert retry.headers["location"] == url
    assert client.get(f"/api{url}").json()["status"] == "done"
    db.expire_all()
    assert db.scalar(select(MvpUpload.run_id).where(MvpUpload.id == upload["id"])) == run.id


def test_scoring_caps_area_and_counts_verified_highest_severity_once():
    def issue(i: int, category: str, severity: str, **values):
        return {"id": i, "category": category, "severity": severity, "doc": "d1", **values}

    run = QCRun(docs=[{"key": "d1", "chars": 100}], issues=[
        issue(1, "version", "minor", group="shared"),
        issue(2, "version", "critical", group="shared"),
        issue(3, "numbers", "major", review="confirmed"),
        issue(4, "cross", "critical", confidence="ai_unverified"),
        issue(5, "typo", "minor", confidence="ai_verified"),
        issue(6, "placeholder", "major", result="needs_check"),
        issue(7, "regulatory", "critical", advice=True),
        issue(8, "required", "critical", merged_into=2),
    ])
    score_run(run)
    areas = run.counts["areas"]
    assert [(area["score"], area["issue_ids"]) for area in areas.values()] == [
        (35, []), (25, []), (20, []), (0, [2, 3]), (8, [5]),
    ]
    assert run.score == sum(area["score"] for area in areas.values()) == 88
    assert run.counts["documents"]["d1"]["deduction"] == 12
    assert run.verdict == "FAIL"


@pytest.mark.parametrize(("name", "entries", "data"), [
    ("slides.pptx", {"[Content_Types].xml": "", "ppt/presentation.xml": ""}, b""),
    ("document.odt", {"mimetype": "application/vnd.oasis.opendocument.text", "content.xml": ""}, b""),
    ("document.rtf", {}, b"{\\rtf1 Sample document}"),
])
def test_office_formats_require_matching_signatures(name, entries, data):
    if entries:
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            for filename, content in entries.items():
                archive.writestr(filename, content)
        data = buffer.getvalue()
    assert validate_upload(name, data).ok
    assert not validate_upload(name, b"not an office document").ok


def test_running_review_in_this_process_is_not_expired(client, db, users, monkeypatch):
    from irb_automation.mvp import service

    _login(client)
    run = QCRun(created_by=users["researcher"].id, status="running", mvp_attempt="live", stage="AI 심층 분석 중",
                stage_updated_at=now() - timedelta(minutes=30))
    db.add(run)
    db.commit()
    monkeypatch.setattr(service, "_running", {run.id})
    assert client.get(f"/api/mvp/review/{run.id}").json()["status"] == "running"
    monkeypatch.setattr(service, "_running", set())
    assert client.get(f"/api/mvp/review/{run.id}").json()["status"] == "failed"


def test_unscored_findings_are_listed_for_manual_check(client, settings, monkeypatch):
    settings.ai_review_enabled = True
    settings.ai_provider = "openrouter"
    settings.openrouter_api_key = "test-key"
    monkeypatch.setattr(ai_client, "structured_call", lambda **_request: {"summary": "검토 요약 문장", "issues": [
        {"doc_index": 0, "severity": "major", "category": "context", "title": "인용이 원문에 없는 지적",
         "rule_id": "M10", "flag": "서술 모순", "evidence": "문서에 없는 문장입니다.", "locations": []},
        {"doc_index": 0, "severity": "major", "category": "context", "title": "원문으로 확인된 지적",
         "rule_id": "M10", "flag": "서술 모순", "evidence": "대상자는 익명으로 처리한다.", "locations": []},
    ]})
    token = _login(client)
    _upload(client, token, ("memo.txt", "대상자는 익명으로 처리한다. 대상자의 등록번호를 수집한다.".encode()))
    review = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]

    page = client.get(review).text
    assert "AI 심층 분석 포함" in page and "AI 심층 분석 없이 채점됨" not in page
    scores = client.get(f"{review}/scores").text
    assert "확인 필요 항목" in scores and "인용이 원문에 없는 지적" in scores and "원문 인용 미확인" in scores
    assert "검토 요약 문장" in scores
    verified = re.search(r'data-status="deduction">(감점 \d+점)</span>\s*<strong>원문으로 확인된 지적</strong>\s*</div>\s*'
                         r'<p class="small muted">([^<]+)', scores)
    assert verified and "AI 지적" in verified[2]


def test_scorecard_separates_criteria_and_highlights_verified_pdf_lines(client, db, settings, monkeypatch):
    settings.ai_review_enabled = True
    settings.ai_provider = "openrouter"
    settings.openrouter_api_key = "test-key"
    sample_size = "All eligible patients are included. Target: 1,500."
    size_followup = "The number reflects the planned enrollment window."
    timing = "Eligibility applies within the study period."
    repeated = "Study protocol"
    pdf = io.BytesIO()
    document = Canvas(pdf)
    document.drawString(72, 760, repeated)
    document.showPage()
    document.drawString(72, 760, repeated)
    for y, line in ((740, sample_size), (724, size_followup)):
        x = 72
        for word in line.split():
            document.drawString(x, y, word)
            x += document.stringWidth(word + " ")
    document.drawString(72, 698, timing)
    document.save()
    monkeypatch.setattr(ai_client, "structured_call", lambda **_request: {"summary": "", "issues": [
        {"doc_index": 0, "severity": "major", "category": "context", "title": "대상자 수 산출 근거 미흡",
         "rule_id": "E02", "flag": "대상자 수", "detail": "목표 수와 전수 조사 기준의 관계를 설명해 주세요.",
         "evidence": f"{sample_size} {size_followup}"},
        {"doc_index": 0, "severity": "major", "category": "context", "title": "자료 수집 기간 표현 불명확",
         "rule_id": "M05", "flag": "기간 구분 오류", "detail": "자료 수집 기간과 연구 수행 기간을 구분해 주세요.",
         "evidence": timing},
        {"doc_index": 0, "severity": "minor", "category": "context", "title": "제목 구체화",
         "rule_id": "M10", "flag": "설명 불명확", "question": "제목이 연구 유형을 드러내는지 확인해 주세요.",
         "evidence": repeated},
    ]})
    token = _login(client)
    _upload(client, token, ("protocol.pdf", pdf.getvalue()))
    url = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]
    scores = client.get(f"{url}/scores").text
    size_card = re.search(r'<strong>대상자 수 산출 근거 미흡</strong>(.*?)</li>', scores, re.S)[1]
    time_card = re.search(r'<strong>자료 수집 기간 표현 불명확</strong>(.*?)</li>', scores, re.S)[1]
    assert "E02 · 대상자 수" in size_card and "· 2–3번째 줄" in size_card and sample_size in size_card
    assert "M05 · 기간 구분 오류" in time_card and "· 4번째 줄" in time_card and timing in time_card
    assert "2페이지" in size_card and "2페이지" in time_card
    notes = scores.split('id="notes-heading"', 1)[1].split("</section>", 1)[0]
    assert "제목이 연구 유형을 드러내는지 확인해 주세요." in notes
    assert "같은 문구가 여러 곳에 있어 위치를 특정할 수 없습니다." in notes and ".png" not in notes

    image_url = re.search(r'src="([^"]+\.png)\?preview=true"', size_card)[1]
    viewer_url = re.search(r'<a href="(/mvp/review/[^"]+/viewer\?[^"]+)" data-document-viewer target="irb-document-viewer"><img',
                           size_card)[1].replace("&amp;", "&")
    viewer = client.get(viewer_url)
    assert viewer.status_code == 200 and f'src="{image_url}"' in viewer.text and "대상자 수 산출 근거 미흡" in viewer.text
    assert "2페이지로 이동" in viewer.text
    document_url = re.search(r'href="([^"?]+/documents/d1)\?p=2#page=2"', viewer.text)[1]
    document = client.get(document_url)
    assert document.headers["content-type"] == "application/pdf" and document.headers["x-frame-options"] == "SAMEORIGIN"
    image_response = client.get(image_url)
    assert image_response.status_code == 200
    assert image_response.headers["cache-control"] == "private, no-store"
    preview_response = client.get(f"{image_url}?preview=true")
    with Image.open(io.BytesIO(image_response.content)) as image, Image.open(io.BytesIO(preview_response.content)) as preview:
        for baseline in (740, 724):
            row = image.height - 2 * (baseline + 4)
            reds = [x for x in range(image.width) if image.getpixel((x, row)) == (208, 0, 32)]
            assert len(reds) == 4 and min(reds) >= 135
        between = image.height - 2 * 736
        assert all(image.getpixel((x, between)) != (208, 0, 32) for x in range(image.width))
        colors = preview.getcolors(preview.width * preview.height)
        assert preview.height < image.height // 2 and any(color == (208, 0, 32) for _, color in colors)

    run = db.get(QCRun, int(url.rsplit("/", 1)[1]))
    run.counts = {key: value for key, value in run.counts.items() if key != "source_locations"}
    db.commit()
    assert "2–3번째 줄" in client.get(f"{url}/scores").text
    assert client.get(image_url).content == image_response.content

    _login(client, "admin")
    assert client.get(image_url).status_code == 404


def test_local_env_file_fills_only_unset_variables(tmp_path, monkeypatch):
    from irb_automation.config import load_env_file

    env = tmp_path / ".env"
    env.write_text("# comment\nIRB_AI_ENABLED=true\nOPENROUTER_API_KEY='file-key'\nIRB_AI_PROVIDER=openrouter\n", encoding="utf-8")
    import os

    fake = {"IRB_AI_PROVIDER": "anthropic"}
    monkeypatch.setattr(os, "environ", fake)
    assert load_env_file(env)
    assert fake == {"IRB_AI_ENABLED": "true", "OPENROUTER_API_KEY": "file-key", "IRB_AI_PROVIDER": "anthropic"}
    assert not load_env_file(tmp_path / "missing.env")


SAMPLES = Path(__file__).resolve().parent.parent / "samples" / "mvp_demo"


def test_clean_sample_set_has_no_false_alarms_for_matching_values_or_submitted_files(client, db):
    token = _login(client)
    folder = SAMPLES / "01_양호_제출세트"
    _upload(client, token, *[(path.name, path.read_bytes()) for path in sorted(folder.iterdir()) if path.is_file()])
    review_url = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]
    assert client.get(f"/api{review_url}").json()["verdict"] == "PASS"
    run = db.get(QCRun, int(review_url.rsplit("/", 1)[1]))
    titles = [issue["title"] for issue in run.issues]
    # 두 문서의 값이 같은 기간은 '확인 필요'로 묻지 않는다.
    assert not any("기간 확인 필요" in title for title in titles), titles
    # 이미 올린 교육이수증의 제출 여부를 다시 묻지 않는다.
    assert "연구윤리 교육이수증 제출 여부 확인" not in titles
    # 약물 투여 연구에는 심의면제 신청 근거를 묻지 않는다.
    assert "심의면제 신청 근거 제출 여부 확인" not in titles


def test_abandoned_part_transfers_are_capped_per_user(client, db):
    from irb_automation.web.routes_mvp import MAX_OPEN_TRANSFERS, PART_BYTES

    token = _login(client)
    size = PART_BYTES + 10
    for _ in range(MAX_OPEN_TRANSFERS + 3):
        started = client.post("/mvp/files/parts", data={"csrf_token": token, "index": 0, "size": size},
                              files={"part": ("큰파일.pdf", b"x" * PART_BYTES)})
        assert started.status_code == 200
    transfers = set(db.scalars(select(MvpUploadPart.transfer)).all())
    assert len(transfers) == MAX_OPEN_TRANSFERS
    # 가장 최근 전송은 이어서 완료할 수 있다.
    assert started.json()["transfer"] in transfers


def test_unreadable_document_in_a_good_bundle_blocks_pass_and_is_listed(client, db):
    token = _login(client)
    folder = SAMPLES / "01_양호_제출세트"
    files = [(path.name, path.read_bytes()) for path in sorted(folder.iterdir()) if path.suffix == ".docx"]
    blank = PdfWriter()
    blank.add_blank_page(width=400, height=600)
    with io.BytesIO() as buffer:
        blank.write(buffer)
        _upload(client, token, *files, ("스캔_동의서.pdf", buffer.getvalue()))
    review_url = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]
    status = client.get(f"/api{review_url}").json()
    assert status["verdict"] != "PASS"
    run = db.get(QCRun, int(review_url.rsplit("/", 1)[1]))
    unreadable = {doc["key"] for doc in run.docs if not doc["chars"]}
    assert unreadable and any(issue["doc"] in unreadable for issue in run.issues if issue["id"] in run.counts["notes"])


def test_review_waiting_in_this_process_queue_is_not_expired(client, db, users, monkeypatch):
    from irb_automation.mvp import service

    run = QCRun(created_by=users["researcher"].id, status="queued", stage=service.QUEUED, mvp_attempt="a1",
                stage_updated_at=now() - service.STALE_AFTER - timedelta(minutes=1))
    db.add(run)
    db.commit()
    monkeypatch.setattr(service, "_queued", {(run.id, "a1")})
    service.expire_stalled(db, users["researcher"].id)
    db.refresh(run)
    assert run.status == "queued"
    monkeypatch.setattr(service, "_queued", set())
    service.expire_stalled(db, users["researcher"].id)
    db.refresh(run)
    assert run.status == "failed"


def test_defective_sample_set_counts_one_dosing_difference_once(client, db):
    token = _login(client)
    folder = SAMPLES / "02_결함_제출세트"
    _upload(client, token, *[(path.name, path.read_bytes()) for path in sorted(folder.iterdir()) if path.is_file()])
    review_url = client.post("/mvp/review", data={"csrf_token": token}, follow_redirects=False).headers["location"]
    run = db.get(QCRun, int(review_url.rsplit("/", 1)[1]))
    deducted = {issue["code"] for issue in run.issues if str(issue["id"]) in run.counts["deductions"]}
    assert run.verdict == "FAIL"
    assert {"CROSS_DOSAGE", "CROSS_VISITS", "VERSION_MISMATCH"} <= deducted
    assert "CROSS_DOSE_FREQ" not in deducted
