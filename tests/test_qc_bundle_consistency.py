"""제출 묶음 전체의 수치·서술 불일치 대조(bundle_consistency) 회귀 시험. 문장은 교육용 가상 자료다."""
from __future__ import annotations

from irb_automation.qc.bundle_consistency import bundle_findings
from irb_automation.qc.checks import QCDoc


def _docs(*bodies: tuple[str, str]) -> list[QCDoc]:
    return [QCDoc(f"d{i}", name, "consent_form" if "설명문" in name else "other", f"{name}\n\n{body}")
            for i, (name, body) in enumerate(bodies, start=1)]


def _codes(findings: list[dict]) -> set[str]:
    return {f["code"] for f in findings}


def test_equivalent_notations_are_not_reported() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "자료는 연구 종료 후 3년 보관한다. 설문은 2주 안에 제출한다. 사례비는 10,000원이다. 대상은 간호사 300명이다. 모집 기간은 4주이다."),
        ("신청서", "자료는 연구 종료 후 36개월 보관한다. 설문은 14일 안에 제출한다. 사례비는 1만원이다. 대상은 간호사 300 명이다. 모집 기간은 28일이다."),
        ("설명문", "자료는 연구 종료 후 3년 보관한다. 대상은 간호사 300명이다."),
    ))
    assert findings == []


def test_numeric_conflicts_are_aligned_across_documents() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "참여자는 기기를 14일 동안 착용한다. 사례비 30,000원을 지급한다. 대상은 성인 80명이다."),
        ("신청서", "목표 인원은 성인 80명이다. 사례비 30,000원을 받는다."),
        ("설명문", "기기를 21일 동안 착용하십시오. 사례비 50,000원을 드립니다. 선착순 100명을 모집합니다."),
    ))
    titles = {f["title"] for f in findings}
    assert {"연구 활동 기간 불일치", "사례비·보상 금액 불일치", "대상자 수 불일치"} <= titles
    subjects = next(f for f in findings if f["title"] == "대상자 수 불일치")
    assert {loc["doc"] for loc in subjects["locations"]} == {"d1", "d3"} or {"d3"} <= {loc["doc"] for loc in subjects["locations"]}
    assert all(f["result"] == "mismatch" for f in findings)


def test_before_after_values_in_an_amendment_are_not_a_conflict() -> None:
    findings = bundle_findings(_docs(
        ("신청서", "대상자를 승인 당시 100명에서 150명으로 증원한다."),
        ("대비표", "대상자 수는 변경 전 100명에서 변경 후 150명으로 바뀐다."),
        ("설명문", "총 150명이 참여한다."),
    ))
    assert "SLOT_SUBJECTS" not in _codes(findings)


def test_overseas_transfer_missing_from_other_documents_is_reported() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "모든 자료는 국내 연구소 서버에만 저장한다."),
        ("명세", "원자료는 제조사의 해외 클라우드 서버로 먼저 전송되어 저장된다."),
        ("설명문", "자료는 국내 연구소 서버에만 저장합니다."),
    ))
    assert "NARR_OVERSEAS_TRANSFER" in _codes(findings)


def test_coercive_wording_and_consent_by_staff_are_reported() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "동의는 연구팀이 직접 받는다. 참여하지 않아도 시설 이용에 영향이 없다."),
        ("지침", "서명한 동의서의 수령은 요양원 사회복지사가 대신 진행한다."),
        ("공고", "참여하지 않으면 다른 여가 프로그램 이용이 제한될 수 있습니다. 참여하면 산모 외래 진료 우선 예약을 도와 드립니다."),
    ))
    assert {"NARR_CONSENT_BY_STAFF", "NARR_NONPARTICIPATION_PENALTY", "NARR_TREATMENT_INDUCEMENT"} <= _codes(findings)


def test_consistent_bundle_has_no_findings() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "대상은 성인 60명이다. 연구 종료 후 3년 보관한다. 철회하면 남은 검체는 폐기한다."),
        ("신청서", "대상자는 성인 60명이다. 연구 종료 후 3년 보관한다."),
        ("설명문", "약 60명이 참여합니다. 연구 종료 후 3년 보관합니다. 철회하시면 남은 검체는 폐기합니다."),
    ))
    assert findings == []


def test_project_version_mismatch_inside_a_bundle() -> None:
    header = "과제번호 EDU-IRB-20 · {v} · 교육용 모의자료"
    findings = bundle_findings(_docs(
        ("계획서", header.format(v="v2.0")), ("신청서", header.format(v="v2.0")),
        ("대비표", header.format(v="v2.0")), ("설명문", header.format(v="v1.1")),
    ))
    assert "SLOT_PROJECT_VERSION" in _codes(findings)


def test_per_visit_and_maximum_amounts_are_different_items() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "제출한 설문 1회당 10,000원을 지급하며 최대 20,000원이다."),
        ("공고", "두 차례 설문을 모두 제출하면 20,000원을 드립니다."),
        ("설명문", "설문 1회당 10,000원을 지급합니다."),
    ))
    assert findings == []


def test_optional_recording_is_not_a_contradiction() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "음성녹음은 보호자와 학생이 별도로 허용한 때에만 한다. 녹음을 원치 않으면 연구원이 손으로 기록한다."),
        ("동의서", "음성녹음 ☐ 허용 ☐ 허용하지 않음"),
        ("공고", "면담은 약 30분이다."),
    ))
    assert "NARR_RECORDING" not in _codes(findings)


def test_unrelated_dates_and_short_durations_are_not_compared() -> None:
    findings = bundle_findings(_docs(
        ("계획서", "마지막 대상자의 확인 기록 조회 종료일은 2026.01.07이다. 설문 후 28일째 추적 설문을 한다."),
        ("신청서", "연구 종료 후 5년 보관하며 예정 폐기일은 2032.12.31이다. 추적 설문은 약 10분이다."),
        ("설명문", "28일째 약 10분 설문을 한 번 더 할 수 있습니다."),
    ))
    assert findings == []
