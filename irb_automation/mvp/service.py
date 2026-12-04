"""Store a user's uploads and review them with the QC engine after commit."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, event, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from .. import filestore, metrics
from ..ai import client as ai
from ..config import get_settings
from ..database import SessionLocal
from ..engine.ruleset import get_ruleset
from ..models import User
from ..qc import category_scores
from ..qc import service as qc
from ..qc.models import QCRun
from ..qc.pattern_store import active_classification
from ..submission.guess import guess_doc_type
from ..submission.validate import ALLOWED_EXT, validate_upload
from ..timeutil import now
from .models import MvpUpload, MvpUploadPart

log = logging.getLogger(__name__)
ALLOWED_UPLOADS = ALLOWED_EXT - {".zip"}
UNREADABLE = "본문을 읽지 못함"
QUEUED = "심사 대기 중"
ACTIVE = ("queued", "running")
STALE_AFTER = timedelta(minutes=10)
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="irb-mvp")
# 이 프로세스에서 지금 돌고 있는 심사. AI 호출은 한 단계에서 10분 넘게 걸릴 수 있어 시간만으로 중단을 판정하지 않는다.
_running: set[int] = set()
# 이 프로세스의 작업 대기열에 들어가 아직 시작하지 않은 심사(run_id, attempt). 작업자가 모두 바쁠 때 대기 시간이
# STALE_AFTER를 넘어도 중단된 심사로 처리하지 않는다.
_queued: set[tuple[int, str]] = set()
_running_lock = threading.Lock()


class ReviewUnavailable(Exception):
    """There are no reviewable files or the requested retry is unavailable."""


class SupersededReview(Exception):
    """The worker no longer owns this attempt."""


def pending(user_id: int) -> tuple[ColumnElement[bool], ...]:
    return (MvpUpload.user_id == user_id, MvpUpload.run_id.is_(None))


def purge_expired_parts(db: Session) -> None:
    db.execute(delete(MvpUploadPart).where(MvpUploadPart.expires_at <= now()))


def save_upload(db: Session, user_id: int, name: str, raw: bytes, size: int, paths: list[Path]) -> MvpUpload:
    settings = get_settings()
    result = validate_upload(name, raw, max_bytes=settings.max_upload_mb * 1024 * 1024,
                             allowed_ext=ALLOWED_UPLOADS, size=size)
    row = MvpUpload(user_id=user_id, name=(result.filename or "이름 없는 파일")[:255], size=result.size,
                    fmt=result.ext.removeprefix(".")[:12], status="ok" if result.ok else "rejected")
    messages = result.warnings if result.ok else result.errors
    if result.ext == ".zip":
        messages.append("ZIP 파일을 풀어 서류를 개별로 올려 주세요.")
    if result.ok:
        doc = qc._read_doc("", result.filename, raw, "other")
        guess = guess_doc_type(result.filename, extracted_text=doc.text, patterns=active_classification(db))
        row.doc_type = guess.doc_type if guess.confidence >= 0.5 else "other"
        row.doc_type_label = get_ruleset().label("document_types", row.doc_type)
        if not doc.text.strip():
            messages.append("심사 중 AI OCR로 본문 인식 시도" if doc.fmt in ("pdf", "png", "jpeg") and ai.ai_enabled()
                            else UNREADABLE)
        folder = settings.data_dir / "mvp" / str(user_id)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{uuid4().hex}_{result.safe_name}"
        paths.append(path)
        filestore.write(path, raw, db)  # PostgreSQL 사용 시 DB에도 보관(재배포 후 복원)
        row.path = str(path)
    row.message = " · ".join(messages)
    db.add(row)
    return row


def remove_pending(db: Session, user_id: int, file_id: int | None = None) -> bool:
    filters = pending(user_id)
    if file_id is not None:
        filters += (MvpUpload.id == file_id,)
    paths = db.scalars(delete(MvpUpload).where(*filters).returning(MvpUpload.path)).all()
    filestore.remove([path for path in paths if path], db)
    db.commit()
    for path in filter(None, paths):
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            log.exception("Failed to remove a stored MVP file")
    return bool(paths)


def _dispatch(db: Session, run_id: int, attempt: str) -> None:
    if get_settings().pipeline_sync:
        db.commit()
        _review(run_id, attempt)
        db.expire_all()
        return

    from ..ai import tier

    review = tier.carry(_review)  # 요청한 계정의 AI 등급을 백그라운드 스레드로 넘긴다.

    def after_commit(_session: Session) -> None:
        with _running_lock:
            _queued.add((run_id, attempt))
        _executor.submit(review, run_id, attempt)

    event.listen(db, "after_commit", after_commit, once=True)
    db.commit()


def start_review(db: Session, user: User) -> int:
    attempt = uuid4().hex
    run = QCRun(created_by=user.id, status="queued", stage=QUEUED, mvp_attempt=attempt, stage_updated_at=now())
    db.add(run)
    db.flush()
    # The write claims the files atomically against removal or another start request.
    names = db.scalars(update(MvpUpload).where(*pending(user.id), MvpUpload.status == "ok")
                       .values(run_id=run.id).returning(MvpUpload.name)).all()
    if not names:
        db.rollback()
        raise ReviewUnavailable("심사할 수 있는 서류를 먼저 올려 주세요.")
    run.title = ", ".join(names)[:200]
    run_id = run.id
    _dispatch(db, run_id, attempt)
    return run_id


def retry_review(db: Session, run_id: int, user_id: int) -> None:
    attempt = uuid4().hex
    claimed = db.scalar(update(QCRun).where(QCRun.id == run_id, QCRun.created_by == user_id,
                       QCRun.mvp_attempt.is_not(None), QCRun.status.in_(("done", "failed")))
                       .values(mvp_attempt=attempt, status="queued", stage=QUEUED, error="", stage_updated_at=now())
                       .returning(QCRun.id))
    if claimed is None:
        raise ReviewUnavailable("진행 중인 심사는 완료 후 다시 실행할 수 있습니다.")
    _dispatch(db, run_id, attempt)


def expire_stalled(db: Session, user_id: int, run_id: int | None = None) -> None:
    stale = update(QCRun).where(QCRun.created_by == user_id, QCRun.mvp_attempt.is_not(None),
                               QCRun.status.in_(ACTIVE), QCRun.stage_updated_at < now() - STALE_AFTER)
    if run_id is not None:
        stale = stale.where(QCRun.id == run_id)
    with _running_lock:
        alive = tuple({*_running, *(queued_id for queued_id, _ in _queued)})
    if alive:
        stale = stale.where(QCRun.id.not_in(alive))
    db.execute(stale.values(status="failed", stage="", error="심사가 중단되었습니다. 다시 심사해 주세요."))
    db.commit()


def _advance(db: Session, run_id: int, attempt: str, previous: str, status: str, stage: str) -> None:
    with db.no_autoflush:
        changed = db.scalar(update(QCRun).where(QCRun.id == run_id, QCRun.mvp_attempt == attempt,
                            QCRun.status == previous).values(status=status, stage=stage, stage_updated_at=now())
                            .returning(QCRun.id))
    if changed is None:
        raise SupersededReview
    db.commit()


def _review(run_id: int, attempt: str) -> None:
    with _running_lock:
        _queued.discard((run_id, attempt))
        _running.add(run_id)
    try:
        _run_review(run_id, attempt)
    finally:
        with _running_lock:
            _running.discard(run_id)


def _run_review(run_id: int, attempt: str) -> None:
    with metrics.review_scope(run_id) as scope:
        _timed_review(run_id, attempt, scope)


def _timings(queue_s: float, started: float, marks: list[tuple[str, float]], ended: float) -> dict:
    """Seconds spent waiting in the queue, in total, and in each stage label in order."""
    stages = [{"label": label, "seconds": round(end - begin, 2)}
              for (label, begin), (_next, end) in zip(marks, [*marks[1:], ("", ended)], strict=True)]
    return {"queue_s": round(queue_s, 1), "total_s": round(ended - started, 2), "stages": stages}


def _timed_review(run_id: int, attempt: str, scope: metrics.Scope) -> None:
    started = time.monotonic()
    marks: list[tuple[str, float]] = [("서류 읽는 중", started)]
    try:
        with SessionLocal() as db:
            queued_at = db.scalar(select(QCRun.stage_updated_at).where(QCRun.id == run_id))
            queue_s = max(0.0, (now() - queued_at).total_seconds()) if queued_at else 0.0
            _advance(db, run_id, attempt, "queued", "running", "서류 읽는 중")
            run = db.scalars(select(QCRun).where(QCRun.id == run_id)).one()
            run.started_at = now()
            user = db.scalars(select(User).where(User.id == run.created_by)).one()
            scope.user_id = user.id
            files = db.scalars(select(MvpUpload).where(MvpUpload.run_id == run_id).order_by(MvpUpload.id)).all()
            use_ai = ai.ai_enabled()
            docs = []
            store = {}
            patterns = active_classification(db)
            for index, file in enumerate(files, start=1):
                key = f"d{index}"
                store[key] = file.path
                doc = qc._read_doc(key, file.name, filestore.read_bytes(file.path), file.doc_type, allow_ai_ocr=use_ai)
                guess = guess_doc_type(file.name, extracted_text=doc.text, patterns=patterns)
                if guess.confidence >= 0.5:
                    doc.doc_type = guess.doc_type
                docs.append(doc)

            def stage(label: str) -> None:
                marks.append((label, time.monotonic()))
                _advance(db, run_id, attempt, "running", "running", label)

            qc.run(db, user, docs, qr=run, use_ai=True, store=store, on_stage=stage, score_run=category_scores.score_run)
            from .evidence import findings_evidence

            stage("원문 위치 확인 중")
            run.counts = {**run.counts, "source_locations": findings_evidence(run)}
            run.finished_at = now()
            run.timings = _timings(queue_s, started, marks, time.monotonic())
            _advance(db, run_id, attempt, "running", "done", "채점 완료")
    except SupersededReview:
        log.info("MVP review %s no longer owns its attempt", run_id)
    except Exception:  # Background job boundary: failures must reach the status endpoint.
        log.exception("MVP review %s failed", run_id)
        with SessionLocal() as db:
            db.execute(update(QCRun).where(QCRun.id == run_id, QCRun.mvp_attempt == attempt, QCRun.status.in_(ACTIVE))
                       .values(status="failed", stage="", finished_at=now(),
                               timings={"total_s": round(time.monotonic() - started, 2), "failed_at": marks[-1][0]},
                               error="서류 심사 중 오류가 발생했습니다. 다시 심사해 주세요."))
            db.commit()
