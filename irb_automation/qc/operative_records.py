"""Check tabular permissions, outcome labels, and participant-facing disclosures."""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Final

from .consent_disclosures import has_injury_coverage
from .operative_consistency import operative_mismatch
from .study_consistency import Citation

if TYPE_CHECKING:
    from .checks import QCDoc

_BANK_TITLE: Final = re.compile(r"인체유래물\s*은행.{0,16}(?:제공|분양).{0,12}(?:심의|승인|회신)")
_DENIED_CODES: Final = re.compile(r"코드\s+([A-Z0-9]+(?:\s*(?:와|과|및|,|/)\s*[A-Z0-9]+)*)\s*(?:는|을|를)?\s*제외")
_CONSENT_COLUMN: Final = re.compile(r"(?:은행\s*)?동의\s*(?:상태|코드)")
_INCLUSION_COLUMN: Final = re.compile(r"(?:운영상\s*)?(?:처리|포함\s*여부|선정\s*상태)")
_COLLECTS: Final = re.compile(r"(?:분석용\s*)?(?:CRF|증례기록서|수집\s*항목)(?:에(?:는)?|은|는|[:：]).{0,90}만\s*(?:기록|수집|저장)")
_STAFF_ID: Final = re.compile(r"(?:사내\s*)?(?:직원|사원|인사)\s*(?:번호|ID)|사번", re.I)
_PRIMARY: Final = re.compile(r"(?:일차|1차)\s*평가\s*(?:변수|지표)")
_DOWNGRADED: Final = re.compile(r"^\s*(?P<metric>[가-힣A-Za-z][가-힣A-Za-z ]{1,30}?)\s*(?:변화량|변화값|점수)(?:은|는)\s*(?:이차|2차)\s*(?:항목|평가|지표)")
_COST_OWNER: Final = re.compile(r"(?:진료비|치료비).{0,32}(?:연구비|기관|보험).{0,15}(?:부담|지급|지원)")
_CLAIMS: Final = re.compile(r"(?:보상|배상)\s*(?:요청|신청|청구).{0,45}(?:검토|접수|심사|담당)")
_COST_GUIDANCE: Final = re.compile(r"(?:진료|치료).{0,20}(?:연결|제공).{0,26}비용\s*처리.{0,18}안내")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _bank_codes(docs: Sequence[QCDoc], quotes: Mapping[str, Sequence[str]]) -> Iterator[dict]:
    exclusions = [Citation(doc, quote) for doc in docs if _BANK_TITLE.search(doc.text[:220])
                  for quote in quotes[doc.key] if _DENIED_CODES.search(quote)]
    if len(exclusions) != 1:
        return
    authority = exclusions[0]
    matched_codes = _DENIED_CODES.search(authority.quote)
    if matched_codes is None:
        return
    denied = set(re.findall(r"[A-Z0-9]+", matched_codes[1]))
    for doc in docs:
        columns: tuple[int, int] | None = None
        for line in doc.text.splitlines():
            if "|" not in line:
                columns = None
                continue
            cells = _cells(line)
            consent = next((i for i, cell in enumerate(cells) if _CONSENT_COLUMN.fullmatch(cell)), None)
            include = next((i for i, cell in enumerate(cells) if _INCLUSION_COLUMN.fullmatch(cell)), None)
            if consent is not None and include is not None:
                columns = consent, include
            elif (columns and len(cells) > max(columns) and cells[columns[0]] in denied
                  and cells[columns[1]] in {"포함", "선정", "사용", "수령"}):
                yield operative_mismatch(
                    "SPECIMEN_PERMISSION_CODE", "은행이 제외한 동의 코드가 이용 대상으로 표시됩니다",
                    f"은행이 제외한 동의 코드({', '.join(sorted(denied))})의 해당 행을 수령·분석 대상에서 빼십시오.",
                    "E04", "동의 경로", [Citation(doc, line.strip()), authority],
                )
                break


def _staff_identifier(plan: QCDoc, doc: QCDoc, reference: Sequence[str]) -> Iterator[dict]:
    limited = next((q for q in reference if _COLLECTS.search(q) and not _STAFF_ID.search(q)), "")
    if not limited or any(_STAFF_ID.search(q) for q in reference):
        return
    for line in doc.text.splitlines():
        cells = _cells(line)
        if len(cells) >= 3 and any(_STAFF_ID.fullmatch(cell) for cell in cells):
            yield operative_mismatch(
                "CRF_STAFF_IDENTIFIER", "계획의 수집 범위에 없는 직원번호가 증례기록서에 있습니다",
                "직원번호의 열과 기입값을 제거하고 승인된 연구번호를 사용하십시오.",
                "E06", "개인정보·이용·제공", [Citation(doc, line.strip()), Citation(plan, limited)],
            )
            return


def _endpoint(plan: QCDoc, doc: QCDoc, reference: Sequence[str], observed: Sequence[str]) -> Iterator[dict]:
    for quote in observed:
        match = _DOWNGRADED.search(quote)
        if not match:
            continue
        metric = match["metric"].strip()
        escaped = re.escape(metric)
        scoped = re.compile(rf"{escaped}(?:(?!이차|2차).){{0,40}}{_PRIMARY.pattern}"
                            rf"|{_PRIMARY.pattern}(?:(?!이차|2차).){{0,25}}{escaped}")
        authority = next((q for q in reference if scoped.search(q)), "")
        if authority:
            yield operative_mismatch(
                "CRF_ENDPOINT_PRIORITY", "증례기록서의 일차·이차 결과 우선순위가 계획과 다릅니다",
                f"'{metric}'의 변화값을 일차 평가변수로 표시하고 이차 평가변수는 계획서 정의와 맞추십시오.",
                "E05", "수행 절차·검체", [Citation(doc, quote), Citation(plan, authority)],
            )


def _injury(doc: QCDoc, policies: Sequence[QCDoc], quotes: Mapping[str, Sequence[str]]) -> Iterator[dict]:
    if has_injury_coverage(doc.text):
        return
    observed = next((q for q in quotes[doc.key] if _COST_GUIDANCE.search(q)), "")
    if not observed:
        return
    for policy in policies:
        cost = next((q for q in quotes[policy.key] if _COST_OWNER.search(q)), "")
        claim = next((q for q in quotes[policy.key] if _CLAIMS.search(q)), "")
        if cost and claim:
            yield operative_mismatch(
                "INJURY_DISCLOSURE", "설명문에 손상 진료비 부담 주체와 보상 신청 절차가 빠졌습니다",
                "손상 대응 문서에 정한 진료비 부담 주체와 독립 담당자의 보상 신청·검토 방법을 설명문에 명시하십시오.",
                "E08", "비용·보상", [Citation(doc, observed), Citation(policy, cost), Citation(policy, claim)],
            )
            return


def record_findings(plan: QCDoc, docs: Sequence[QCDoc], quotes: Mapping[str, Sequence[str]]) -> Iterator[dict]:
    """Evaluate named fields and rows without comparing neighboring fields or historical values."""
    yield from _bank_codes(docs, quotes)
    reference = quotes[plan.key]
    policies = [doc for doc in docs if doc.doc_type == "budget"]
    for doc in docs:
        if doc.doc_type == "crf":
            yield from _staff_identifier(plan, doc, reference)
            yield from _endpoint(plan, doc, reference, quotes[doc.key])
        if doc.doc_type == "consent_form":
            yield from _injury(doc, policies, quotes)
