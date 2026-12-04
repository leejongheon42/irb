import pytest

from irb_automation.qc.checks import QCDoc, check_version, run_rules


@pytest.mark.parametrize(
    ("role", "plan", "conflict", "corrected", "code"),
    [
        (
            "consent_form",
            "연락처와 연구번호의 연결표는 잠금 폴더에 보관한다.",
            "응답을 익명으로 수집합니다.",
            "응답에는 연구번호를 부여합니다.",
            "OPERATIVE_ANONYMITY",
        ),
        (
            "assent_form",
            "참여 전에 학생의 서면 승낙을 확인한다.",
            "학생의 거절 의사 표시가 없으면 참여로 간주한다.",
            "학생이 서면으로 승낙한 경우에만 참여합니다.",
            "OPERATIVE_ASSENT",
        ),
        (
            "assent_form",
            "녹음은 보호자와 아동이 별도로 허용한 때에만 한다.",
            "아동의 녹음 선택 칸이 공란이어도 녹음을 실시한다.",
            "아동의 녹음 선택 칸이 공란이면 필기로 기록한다.",
            "OPERATIVE_RECORDING",
        ),
        (
            "crf",
            "은행 승인 범위는 검체와 기증 당시의 연령대입니다.",
            "수령한 보조 파일에서 생년월일을 열람한다.",
            "수령한 보조 파일에서 연령대를 확인한다.",
            "OPERATIVE_BANK_FIELDS",
        ),
        (
            "other",
            "불편감이나 어지럼이 생기면 안전담당자가 즉시 상태를 확인한다.",
            "안전담당자 확인은 방문을 끝까지 마친 경우에만 실시한다.",
            "안전담당자는 증상이 생긴 참여자를 확인하고 곧바로 기록한다.",
            "OPERATIVE_SAFETY",
        ),
        (
            "recruitment",
            "추적 설문 동의는 기저 조사와 별도로 선택한다.",
            "추적 설문에도 참여할 수 있는 분만 신청해 주세요.",
            "추적 설문 참여는 자유롭게 결정할 수 있습니다.",
            "OPERATIVE_OPTIONAL_FOLLOWUP",
        ),
        (
            "other",
            "추적 설문 이메일 초대는 1회 보낸다.",
            "첫 초대를 보내고 회신이 없으면 한 번 더 발송한다.",
            "첫 초대를 보낸 뒤 회신이 없으면 발송을 마무리한다.",
            "OPERATIVE_FOLLOWUP_FREQUENCY",
        ),
    ],
)
def test_compares_explicit_operating_terms_with_the_plan(role, plan, conflict, corrected, code):
    protocol = QCDoc("p", "계획서.txt", "protocol", plan)
    candidate = QCDoc("c", "부속자료.txt", role, conflict)

    findings, _ = run_rules([protocol, candidate], None)
    finding, = [issue for issue in findings if issue["code"] == code]

    assert finding["result"] == "mismatch"
    assert {loc["doc"]: loc["quote"] for loc in finding["locations"]} == {"p": plan, "c": conflict}

    updated, _ = run_rules([protocol, QCDoc("c", candidate.name, role, corrected)], None)
    assert all(issue["code"] != code for issue in updated)


def test_retention_matches_the_record_type_before_comparing_years():
    documents = [
        QCDoc("p", "계획서.txt", "protocol", "가명 분석 파일은 예정 종료일 2028.08.14부터 3년간 보관한다."),
        QCDoc("s", "관리지침.txt", "deid_plan", "분석용 파일을 연구 종료 후 5년 보관한다. 이메일 목록은 연구 종료 후 1년 보관한다."),
    ]

    findings, _ = run_rules(documents, None)

    issue, = [it for it in findings if it["code"] == "CROSS_RETENTION"]
    assert {loc["doc"]: loc["norm"] for loc in issue["locations"]} == {"p": "3", "s": "5"}
    assert not any(it["code"] == "RETENTION_SHORT" for it in findings)


@pytest.mark.parametrize(
    ("role", "name"), [("application", "연구계획 변경심의 신청서"), ("amendment_table", "변경 전후 대비표")],
)
def test_amendment_version_references_are_separate_from_the_cover(role, name):
    text = f"{name}\n현재 버전 v2.0\n\n1절 이전 승인 요약\n기존 v1.0과 개정 v2.0을 비교한다."

    same = check_version(QCDoc("d", f"{name}_v2.0.txt", role, text))
    changed = check_version(QCDoc("d", f"{name}_v3.0.txt", role, text))

    assert same == []
    assert [issue["code"] for issue in changed] == ["VERSION_MISMATCH"]
