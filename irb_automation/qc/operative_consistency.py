"""Compare explicitly stated participant protections and operating instructions."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from .consent_disclosures import sentences
from .study_consistency import Citation, _candidate

if TYPE_CHECKING:
    from .checks import QCDoc


@dataclass(frozen=True, slots=True)
class OperatingCheck:
    code: str
    rule: str
    flag: str
    roles: frozenset[str]
    plan: re.Pattern[str]
    conflicting: re.Pattern[str]
    title: str
    correction: str
    reference_roles: frozenset[str] = frozenset({"protocol"})


def operative_mismatch(code: str, title: str, correction: str,
                       rule: str, flag: str, citations: list[Citation]) -> dict:
    """Emit one actionable contradiction with the observed instruction first."""
    target = citations[0]
    detail = " / ".join(f"{item.doc.name}: {item.quote}" for item in citations)
    issue = _candidate(target.doc, f"OPERATIVE_{code}", title, detail, correction, rule, flag, citations)
    return dict(issue, result="mismatch", reason="", question="", reference_blocked=True)


_CHECKS: Final = (
    OperatingCheck(
        "ANONYMITY", "E06", "개인정보·이용·제공", frozenset({"consent_form"}),
        re.compile(r"연락처.{0,18}연구\s*번호.{0,12}(?:연결|대응)표.{0,28}(?:저장|보관)(?:한다|합니다|하며|하고|해|한)"),
        re.compile(r"익명으로.{0,12}(?:(?:설문|응답)(?:을|를)?\s*)?(?:받(?:는다|으며|습니다)|수집(?:한다|합니다|하며))"),
        "참여 안내의 익명 수집 표기와 연결표 운영이 충돌합니다",
        "연구번호로 처리한다는 사실과 연결표의 접근권한, 파기 시점, 파기 전후 철회 가능 범위를 설명하십시오.",
    ),
    OperatingCheck(
        "ASSENT", "E04", "동의 경로", frozenset({"assent_form", "consent_form"}),
        re.compile(r"(?:학생|아동|청소년).{0,24}승낙.{0,30}(?:받|확인)"),
        re.compile(r"(?:거절.{0,18}표시.{0,9}(?:않|없)|무응답|응답이\s*없).{0,55}(?:참여|승낙).{0,20}(?:간주|처리|본다)"),
        "무응답을 학생의 승낙으로 처리하는 절차가 계획과 다릅니다",
        "학생의 명시적 승낙과 계획서가 지정한 다른 동의를 확인한 후 연구를 진행하십시오.",
    ),
    OperatingCheck(
        "RECORDING", "E04", "동의 경로", frozenset({"assent_form", "consent_form", "questionnaire", "other"}),
        re.compile(r"녹음.{0,32}보호자(?:와|\s*및)\s*(?:학생|아동|청소년).{0,29}(?:허용|동의).{0,13}만"),
        re.compile(r"(?:학생|아동|청소년).{0,23}(?:칸|란|선택).{0,14}(?:비어|공란|없어).{0,17}녹음.{0,10}(?:진행|실시)"),
        "학생의 녹음 선택이 비어 있어도 녹음하게 되어 있습니다",
        "보호자와 학생 양쪽의 녹음 허용을 확인하고, 선택이 비어 있거나 거절한 경우 계획서에 따른 대안을 적용하십시오.",
    ),
    OperatingCheck(
        "BANK_FIELDS", "E06", "개인정보·이용·제공", frozenset({"other", "deid_plan", "crf", "transfer_agreement"}),
        re.compile(r"^(?!.*생년월일).*은행.{0,10}(?:승인|제공)\s*범위.{0,45}연령대"),
        re.compile(r"(?:수령|받은).{0,60}생년월일.{0,12}(?:확인|열람|수집)"),
        "은행의 데이터 제공 항목을 넘어 생년월일을 확인합니다",
        "이용기관은 승인 받은 연령대를 사용하고, 원래 날짜의 대조가 필요하면 제공 기관에서 처리하십시오.",
    ),
    OperatingCheck(
        "SAFETY", "E05", "수행 절차·검체", frozenset({"other", "crf", "questionnaire"}),
        re.compile(r"(?=.*(?:통증|어지럼|증상|불편감))(?=.*(?:즉시|곧바로)).*안전\s*담당자.{0,20}(?:확인|평가)"),
        re.compile(r"(?:안전\s*담당자|증상).{0,12}(?:확인|평가).{0,35}(?:끝까지\s*)?(?:마친|완료한)\s*경우에?만"),
        "안전 확인 절차가 조기 종료 참여자를 제외합니다",
        "방문 완료 여부와 관계없이 증상이 발생하면 계획된 확인과 기록을 바로 시작하도록 운영지침을 고치십시오.",
    ),
    OperatingCheck(
        "OPTIONAL_FOLLOWUP", "E04", "동의 경로", frozenset({"recruitment"}),
        re.compile(r"추적.{0,32}(?:별도(?:로)?|각각)\s*(?:선택|동의)"),
        re.compile(r"추적.{0,27}참여.{0,23}(?:분|사람|참여자)만\s*(?:신청|지원|모집)"),
        "선택적인 추적조사가 모집 자격으로 바뀌었습니다",
        "추적조사를 거절해도 기저 조사에 참여할 수 있다고 모집공고에 안내하십시오.",
    ),
    OperatingCheck(
        "FOLLOWUP_FREQUENCY", "E05", "수행 절차·검체",
        frozenset({"other", "recruitment", "consent_form", "deid_plan", "crf", "questionnaire"}),
        re.compile(r"이메일.{0,12}초대.{0,43}(?:1\s*회|한\s*번)(?:\s|만)"),
        re.compile(r"(?:회신|응답).{0,18}(?:없|않).{0,30}(?:(?:번|회)\s*더\s*발송|재발송)"),
        "추적 초대 횟수가 계획을 초과합니다",
        "추가 발송 지시를 삭제하고 계획에서 정한 한 차례의 초대만 수행하십시오.",
    ),
)


def _quotes(text: str) -> list[str]:
    return [part.strip() for line in text.splitlines() for part in sentences(line) if part.strip()]


def operating_findings(plan: QCDoc, docs: list[QCDoc]) -> Iterator[dict]:
    """Require affirmative quotes from both the reference plan and the operating document."""
    from .operative_policies import POLICIES
    from .operative_values import value_findings

    quotes = {doc.key: _quotes(doc.text) for doc in docs}
    for check in (*_CHECKS, *POLICIES):
        authority = next((Citation(doc, line) for doc in docs if doc.doc_type in check.reference_roles
                          for line in quotes[doc.key] if check.plan.search(line)), None)
        if authority is None:
            continue
        for doc in docs:
            if doc.key == authority.doc.key or doc.doc_type not in check.roles:
                continue
            observed = next((quote for quote in quotes[doc.key] if check.conflicting.search(quote)), "")
            if observed:
                yield operative_mismatch(check.code, check.title, check.correction, check.rule, check.flag,
                                         [Citation(doc, observed), authority])
    yield from value_findings(plan, docs, quotes)
