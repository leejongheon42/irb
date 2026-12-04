import pytest

from irb_automation.qc.checks import QCDoc, run_rules


@pytest.mark.parametrize(
    ("role", "reference", "observed", "compliant", "code"),
    [
        pytest.param(
            "recruitment",
            "소속 부서에 개인 신청 정보를 제공하지 않는다.",
            "신청자 명단을 직속 관리자에게 보냅니다.",
            "신청자 명단은 연구팀이 관리합니다.",
            "RECRUITMENT_SUPERVISOR",
            id="supervisor-visibility",
        ),
        pytest.param(
            "crf",
            "전자 설문에서 IP 주소를 수집하지 않는다.",
            "접속 관리 도구에서 IP 주소를 저장한다.",
            "접속 관리 도구에서 IP 주소를 저장하지 않는다.",
            "PLATFORM_IP",
            id="network-metadata",
        ),
        pytest.param(
            "consent_form",
            "철회 요청은 마지막 설문 예정일로부터 9일 이내에 받는다.",
            "철회는 마지막 설문 예정일까지 요청할 수 있습니다.",
            "철회는 마지막 설문 예정일로부터 9일 이내에 요청할 수 있습니다.",
            "WITHDRAWAL_DEADLINE",
            id="withdrawal-cutoff",
        ),
        pytest.param(
            "questionnaire",
            "녹음 파일은 면담 후 30일 안에 삭제한다.",
            "녹음 파일을 면담 후 45일 동안 보관한다.",
            "녹음 파일을 면담 후 30일 안에 삭제한다.",
            "AUDIO_DEADLINE",
            id="recording-retention",
        ),
        pytest.param(
            "application",
            "2040.02.01~2040.02.29에 검사 결과가 확정된 환자를 등록한다. 이후 자료 조회 기간은 2040.03.10까지다.",
            "대상 검사 확정일 2040.02.01~2040.03.10.",
            "대상 검사 확정일 2040.02.01~2040.02.29. 자료 조회 기간은 2040.03.10까지다.",
            "TEST_ELIGIBILITY_DATES",
            id="selection-vs-lookup",
        ),
        pytest.param(
            "crf",
            "일차 결과는 결과 확정 후 2~8일에 환자 확인 기록이 있는지로 판단한다.",
            "0~8일 동안 확인 기록이 있으면 1로 기입한다.",
            "2~8일 동안 확인 기록이 있으면 1로 기입한다.",
            "RESULT_OBSERVATION_WINDOW",
            id="observation-window",
        ),
        pytest.param(
            "other",
            "제공 유효기간과 연구 종료일 중 이른 날까지 잔여 검체는 은행에 반납한다. "
            "제공 유효기간은 2040.01.01부터 2040.06.01까지이고 연구 종료일은 2040.09.15다.",
            "검체 잔여분을 2040.09.15에 은행에 반납한다.",
            "검체 잔여분을 2040.06.01에 은행에 반납한다.",
            "SPECIMEN_RETURN_DATE",
            id="return-cutoff",
        ),
        pytest.param(
            "other",
            "사용 중지 요청은 분석 잠금 전에 확인해 대상 행을 제외한다. 분석 잠금은 2040.07.10이다.",
            "2040.07.09에 BIO-12의 사용 중지를 요청받았다. BIO-12 행은 최종 집계에 포함한다.",
            "2040.07.09에 BIO-12의 사용 중지를 요청받았다. BIO-13 행은 최종 집계에 포함한다.",
            "WITHDRAWN_SPECIMEN_ROW",
            id="withdrawal-same-record",
        ),
        pytest.param(
            "crf",
            "분석용 CRF에는 연구번호, 간격, 스스로 보고한 불편 점수만 수집한다.",
            "| 연구번호 | 간격 | 사번 |\n| R2 | 3 | X97 |",
            "| 연구번호 | 간격 | 불편 점수 |\n| R2 | 3 | 4 |",
            "CRF_STAFF_IDENTIFIER",
            id="unlisted-identifier",
        ),
        pytest.param(
            "crf",
            "방문 후 손목 통증 점수 차이를 일차 평가 지표로 사용한다.",
            "손목 통증 변화량은 이차 평가 지표다.",
            "손목 통증 변화량은 일차 평가 지표다.",
            "CRF_ENDPOINT_PRIORITY",
            id="endpoint-priority",
        ),
        pytest.param(
            "consent_form",
            "각 방문 시작 시 30,000원을 지급한다.",
            "두 방문을 모두 완료한 참여자에게 60,000원을 드립니다.",
            "각 방문을 시작할 때 30,000원을 지급합니다.",
            "VISIT_PAYMENT_CONDITION",
            id="payment-eligibility",
        ),
        pytest.param(
            "deid_plan",
            "자료이용 승인이 확인된 뒤 기록 추출을 시작한다.",
            "기관 승인 전에 원기록을 시험 추출한다.",
            "승인 전에는 합성 자료를 사용하고 승인 후에는 원기록을 추출한다.",
            "PREAPPROVAL_RECORDS",
            id="approval-and-synthetic-data",
        ),
    ],
)
def test_compares_declared_procedure_and_corrected_counterpart(
    role: str, reference: str, observed: str, compliant: str, code: str,
) -> None:
    plan = QCDoc("p", "계획서.txt", "protocol", reference)
    submitted = QCDoc("o", "현장문서.txt", role, observed)

    findings, _ = run_rules([plan, submitted], None)
    corrected, _ = run_rules([plan, QCDoc("o", submitted.name, role, compliant)], None)

    finding, = [issue for issue in findings if issue["code"] == f"OPERATIVE_{code}"]
    assert finding["result"] == "mismatch"
    assert {item["doc"] for item in finding["locations"]} == {"p", "o"}
    assert not any(issue["code"] == finding["code"] for issue in corrected)


def test_bank_denial_uses_labeled_table_columns_and_explicit_inclusion() -> None:
    plan = QCDoc("p", "계획서.txt", "protocol", "은행에서 동의 범위를 확인한 검체만 이용한다.")
    approval = QCDoc("a", "회신.txt", "other", "인체유래물은행 제공 승인 회신\n코드 X와 Z는 제외한다.")
    receipt = QCDoc("t", "검체 현황.txt", "crf",
                    "운영상 처리 | 연구번호 | 동의 코드\n포함 | H-1 | X\n제외 | H-2 | Z\n포함 | H-3 | A")

    findings, _ = run_rules([plan, approval, receipt], None)

    issue, = [item for item in findings if item["code"] == "OPERATIVE_SPECIMEN_PERMISSION_CODE"]
    assert issue["locations"][0]["quote"] == "포함 | H-1 | X"
    assert issue["locations"][1]["doc"] == "a"


def test_injury_disclosure_uses_cost_and_compensation_terms_from_budget() -> None:
    plan = QCDoc("p", "계획서.txt", "protocol", "연구 관련 손상 대응은 별도 절차를 따른다.")
    policy = QCDoc("b", "예산.txt", "budget",
                   "손상의 치료비는 연구비가 부담한다. 보상 신청은 독립 담당자가 접수한다.")
    consent = QCDoc("c", "동의서.txt", "consent_form",
                    "필요한 진료를 연결하고 비용 처리 방법을 안내한다.")

    findings, _ = run_rules([plan, policy, consent], None)

    issue, = [item for item in findings if item["code"] == "OPERATIVE_INJURY_DISCLOSURE"]
    assert {item["doc"] for item in issue["locations"]} == {"c", "b"}
    assert all(item["code"] != "REQ_CONSENT_FORM_COMPENSATION" for item in findings)


def test_amendment_requires_approval_even_if_no_date_is_yet_assigned() -> None:
    plan = QCDoc("p", "개정계획서.txt", "protocol", "새 설문 화면을 배포한다.")
    application = QCDoc("a", "변경신청서.txt", "application", "변경 승인 통지의 시행 가능일부터 적용한다.")
    guide = QCDoc("o", "운영절차.txt", "other", "변경 접수 직후 개정 공고를 게시한다.")

    findings, _ = run_rules([plan, application, guide], None)

    issue, = [item for item in findings if item["code"] == "OPERATIVE_AMENDMENT_EFFECTIVE_DATE"]
    assert {item["doc"] for item in issue["locations"]} == {"a", "o"}
