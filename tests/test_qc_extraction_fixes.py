"""실제 서류 문장에서 발견된 규칙 기반 추출 오류의 회귀 테스트."""
from __future__ import annotations

import pytest

from irb_automation.qc.consent_disclosures import _COVERAGE
from irb_automation.qc.facts import extract, invalid_dates, version_from_filename


@pytest.mark.parametrize(("name", "version"), [
    ("ICF_v3_2026-11-15.docx", "3"),          # 날짜의 '_2026'을 버전 일부로 읽지 않는다
    ("동의서_v1.0_20250301.docx", "1"),
    ("HPV 16형_동의서.docx", None),           # 'HPV'의 V는 버전 표시가 아니다
    ("RSV_2025_동의서.docx", None),
    ("ICF_v3.0.docx", "3"),
    ("Protocol_V2.1.docx", "2.1"),
    ("ICFv3.0.docx", "3"),
    ("계획서_버전1.2.hwp", "1.2"),
    ("ICF_Ver.3.docx", "3"),
])
def test_version_from_filename(name, version):
    assert version_from_filename(name) == version


def _facts(text: str) -> set[tuple[str, str]]:
    return {(fact.key, fact.value) for fact in extract(text)}


def test_pi_is_not_taken_from_an_ordinary_sentence():
    assert not any(key == "pi" for key, _ in _facts("연구책임자는 모든 자료를 잠금 장치에 보관한다."))
    assert ("pi", "홍길동") in _facts("연구책임자: 홍길동")
    assert ("pi", "홍길동") in _facts("연구책임자는 홍길동 교수이다.")


def test_per_person_amount_is_not_the_number_of_participants():
    assert not any(key == "subjects" for key, _ in _facts("참여자 1명당 교통비 3만원을 드립니다."))
    assert ("subjects", "1500") in _facts("연구대상자 수: 총 1,500명")


def test_study_numbers_are_not_invalid_dates():
    assert invalid_dates("IRB 번호 2025-12-345") == []
    assert invalid_dates("방문일 2025.02.30") == ["2025.02.30"]


def test_durations_written_in_different_units_compare_equal():
    assert ("duration", "1년") in _facts("관찰 기간은 12개월")
    assert ("duration", "2주") in _facts("투약 기간은 14일")
    assert not any(key == "duration" for key, _ in _facts("참여 기간: 2025년 3월 1일부터"))


def test_retention_with_minimum_wording_and_comma_doses():
    assert ("retention", "2") in _facts("자료는 2년 이상 보관 후 폐기합니다.")
    assert ("dosage", "2회/1000mg") in _facts("1일 2회 1,000mg 경구 복용")


def test_compensation_by_institution_rules_counts_as_disclosed():
    assert _COVERAGE.search("연구와 관련된 손상이 발생하면 규정에 따라 보상합니다.")
