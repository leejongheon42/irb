"""Compare dated and quantified procedures using their own triggering event."""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Final

from .facts import _DATE, date_ranges, parse_date
from .operative_consistency import operative_mismatch
from .study_consistency import Citation

if TYPE_CHECKING:
    from .checks import QCDoc

_WITHDRAWAL: Final = re.compile(r"철회.{0,40}설문\s*예정일")
_WITHDRAWAL_DAYS: Final = re.compile(r"설문\s*예정일(?:\s*다음\s*날)?(?:로)?부터\s*(\d+)\s*일")
_DAYS: Final = re.compile(r"(\d+)\s*일")
_AUDIO: Final = re.compile(r"(?:원음|녹음\s*파일)을?.{0,52}면담.{0,14}\d+\s*일.{0,10}(?:삭제|파기|보관)")
_SELECTION_EVENT: Final = re.compile(r"검사.{0,12}(?:결과.{0,7})?확정(?:일|된)")
_SELECTION_CONTEXT: Final = re.compile(r"대상|적격|선정|환자|포함\s*기준")
_DAY_RANGE: Final = re.compile(r"(?<!\d)(\d+)\s*[~∼–-]\s*(\d+)\s*일")
_RESULT_CHECK: Final = re.compile(r"확인\s*(?:기록|여부)")
_VALIDITY: Final = re.compile(r"제공\s*유효기간")
_EXPIRATION: Final = re.compile(
    rf"(?:제공\s*유효기간[^.\d\n]{{0,16}}?만료일[^.\d\n]{{0,8}}{_DATE})"
    rf"|{_DATE}\s*(?:까지|로\s*만료)"
)
_STUDY_END: Final = re.compile(rf"연구\s*종료\s*(?:예정\s*)?일[^.\d\n]{{0,8}}{_DATE}")
_RETURN: Final = re.compile(r"(?:검체|잔여분).{0,65}(?:은행에\s*)?반납(?:한다|합니다)")
_LOCK: Final = re.compile(r"분석\s*잠금")
_STOP: Final = re.compile(r"(?:사용\s*중지|철회).{0,10}(?:요청|접수)")
_ROW_ID: Final = re.compile(r"(?<![\w-])[A-Za-z][A-Za-z0-9]*[-_]\d+(?!\d)")


def _dates(quote: str) -> list[date]:
    return [parsed for match in re.finditer(_DATE, quote) if (parsed := parse_date(*match.groups()))]


def _match_quote(pattern: re.Pattern[str], quotes: Sequence[str]) -> str:
    return next((quote for quote in quotes if pattern.search(quote)), "")


def _withdrawal(plan: QCDoc, doc: QCDoc, reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    expected = [(quote, int(days[1])) for quote in reference if _WITHDRAWAL.search(quote)
                and (days := _WITHDRAWAL_DAYS.search(quote))]
    if not expected:
        return
    plan_quote, days = expected[0]
    for quote in observed:
        if not _WITHDRAWAL.search(quote):
            continue
        stated = _WITHDRAWAL_DAYS.search(quote)
        deadline = int(stated[1]) if stated else 0 if re.search(r"설문\s*예정일까지", quote) else None
        if deadline is not None and deadline < days:
            yield operative_mismatch(
                "WITHDRAWAL_DEADLINE", "참여자 안내의 철회·삭제 요청 기한이 계획보다 짧습니다",
                f"철회와 자료 삭제 요청 기한을 설문 예정일로부터 {days}일 이내로 바로잡으십시오.",
                "E04", "동의 경로", [Citation(doc, quote), Citation(plan, plan_quote)],
            )
            return


def _audio(plan: QCDoc, doc: QCDoc, reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    plan_quote = _match_quote(_AUDIO, reference)
    actual_quote = _match_quote(_AUDIO, observed)
    if not plan_quote or not actual_quote:
        return
    planned = _DAYS.findall(plan_quote)
    actual = _DAYS.findall(actual_quote)
    if len(planned) == len(actual) == 1 and int(actual[0]) > int(planned[0]):
        yield operative_mismatch(
            "AUDIO_DEADLINE", "원음 보관 한도가 계획보다 깁니다",
            f"원음의 폐기 절차를 계획에 맞추고 면담 후 {planned[0]}일을 넘겨 보관하지 마십시오.",
            "E07", "보관·폐기", [Citation(doc, actual_quote), Citation(plan, plan_quote)],
        )


def _eligibility(plan: QCDoc, doc: QCDoc, reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    def eligible(quotes: Sequence[str]) -> dict[tuple[date, date], str]:
        return {(start, end): quote for quote in quotes if _SELECTION_EVENT.search(quote)
                and _SELECTION_CONTEXT.search(quote) and not re.search(r"조회\s*(?:종료일|기간)", quote)
                for start, end, _, _ in date_ranges(quote) if start and end and start <= end}

    planned, actual = eligible(reference), eligible(observed)
    if len(planned) == len(actual) == 1 and planned.keys() != actual.keys():
        (start, end), plan_quote = next(iter(planned.items()))
        yield operative_mismatch(
            "TEST_ELIGIBILITY_DATES", "적격 검사 확정 기간이 계획과 신청서에서 다릅니다",
            f"대상 선정 기간을 {start}~{end}로 맞추고 결과 확인 기록의 조회 종료일은 별도로 표기하십시오.",
            "E03", "선정·제외 기준", [Citation(doc, next(iter(actual.values()))), Citation(plan, plan_quote)],
        )


def _observation_window(plan: QCDoc, doc: QCDoc,
                        reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    planned = [(quote, hit) for quote in reference if _RESULT_CHECK.search(quote)
               and re.search(r"일차\s*결과|결과\s*확정", quote) and (hit := _DAY_RANGE.search(quote))]
    actual = [(quote, hit) for quote in observed if _RESULT_CHECK.search(quote) and (hit := _DAY_RANGE.search(quote))]
    if len(planned) != 1 or len(actual) != 1:
        return
    plan_quote, expected = planned[0]
    observed_quote, stated = actual[0]
    low, high = map(int, expected.groups())
    if (low, high) != tuple(map(int, stated.groups())):
        yield operative_mismatch(
            "RESULT_OBSERVATION_WINDOW", "결과 확인의 날짜 범위가 추출 명세에서 달라졌습니다",
            f"{low}~{high}일 사이 확인만 집계하고, 관찰창 안 확인이 없을 때 결과를 0, 일수를 공란으로 두십시오.",
            "E05", "수행 절차·검체", [Citation(doc, observed_quote), Citation(plan, plan_quote)],
        )


def _bank_return(plan: QCDoc, doc: QCDoc, reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    rule_quote = next((q for q in reference if _VALIDITY.search(q) and re.search(r"먼저|이른", q) and _RETURN.search(q)), "")
    if not rule_quote:
        return
    limits = [(quote, dates[0]) for quote in reference if _VALIDITY.search(quote)
              and (match := _EXPIRATION.search(quote)) and len(dates := _dates(match[0])) == 1]
    if len(limits) != 1:
        return
    source, limit = limits[0]
    end_dates = [(quote, dates[0]) for quote in reference if (match := _STUDY_END.search(quote))
                 and len(dates := _dates(match[0])) == 1]
    if len(end_dates) == 1 and end_dates[0][1] < limit:
        source, limit = end_dates[0]
    for quote in observed:
        if _RETURN.search(quote) and len(return_dates := _dates(quote)) == 1 and return_dates[0] > limit:
            yield operative_mismatch(
                "SPECIMEN_RETURN_DATE", "잔여 검체 반납 예정일이 제공 기한보다 늦습니다",
                f"확인된 반납 기준일인 {limit}까지 은행에 반납하도록 정정하십시오.",
                "E07", "보관·폐기", [Citation(doc, quote), Citation(plan, rule_quote), Citation(plan, source)],
            )
            return


def _bank_withdrawal(plan: QCDoc, doc: QCDoc, reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    plan_quote = next((q for q in reference if _LOCK.search(q) and _STOP.search(q) and "제외" in q), "")
    lock = [(q, d[0]) for q in reference if _LOCK.search(q) and len(d := _dates(q)) == 1]
    if not plan_quote or len(lock) != 1:
        return
    lock_quote, lock_date = lock[0]
    affected = {record[0]: q for q in observed if _STOP.search(q) and (record := _ROW_ID.search(q))
                and len(d := _dates(q)) == 1 and d[0] < lock_date}
    for quote in observed:
        row = _ROW_ID.search(quote)
        if (row and row[0] in affected
                and re.search(r"(?:최종\s*)?(?:집계|분석)에\s*포함(?:한다|합니다)", quote)):
            yield operative_mismatch(
                "WITHDRAWN_SPECIMEN_ROW", "잠금 전 사용중지를 요청한 검체의 행이 집계에 남습니다",
                "해당 행을 집계에서 제외하고 자료 처리와 잔여 검체 반납을 각각 기록하십시오.",
                "E04", "동의 경로", [Citation(doc, quote), Citation(doc, affected[row[0]]),
                                  Citation(plan, plan_quote), Citation(plan, lock_quote)],
            )


def value_findings(plan: QCDoc, docs: Sequence[QCDoc], quotes: Mapping[str, Sequence[str]]) -> Iterator[dict]:
    """Route comparisons only to documents that assert the matching measure or procedure."""
    from .operative_records import record_findings

    reference = quotes[plan.key]
    for doc in docs:
        if doc.key == plan.key:
            continue
        observed = quotes[doc.key]
        if doc.doc_type == "application":
            yield from _eligibility(plan, doc, reference, observed)
        if doc.doc_type in {"consent_form", "assent_form"}:
            yield from _withdrawal(plan, doc, reference, observed)
        if doc.doc_type in {"other", "crf", "questionnaire", "deid_plan"}:
            yield from _audio(plan, doc, reference, observed)
        if doc.doc_type in {"crf", "deid_plan", "other", "transfer_agreement"}:
            yield from _observation_window(plan, doc, reference, observed)
        if doc.doc_type in {"other", "final_report", "deid_plan", "crf", "transfer_agreement"}:
            yield from _bank_return(plan, doc, reference, observed)
            yield from _bank_withdrawal(plan, doc, reference, observed)
    yield from record_findings(plan, docs, quotes)
