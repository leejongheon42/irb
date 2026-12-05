"""제출 묶음 전체에서 같은 항목을 가리키는 수치·서술이 서류마다 다른지 대조한다.

1) 수치 정렬: 서류별로 '숫자+단위'를 뽑아 앞뒤 문맥이 같은 항목끼리 묶고, 값이 다르면 불일치로 보고한다.
   같은 값을 다르게 쓴 경우(3년=36개월, 2주=14일, 10,000원=1만원, 300명=300 명)는 같은 값으로 정규화한다.
2) 서술 대비: 해외 이전·미고지 수집·참여 강요·동의 취득 방식·눈가림 해제·재동의처럼 숫자가 아닌 불일치를
   서술 유형(긍정/부정/방식)으로 분류해, 서류 사이에 유형이 다르면 후보로 올린다.
모든 지적은 원문 문장을 그대로 인용하며 사람 확인이 필요한 후보로 남는다.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .rules import flag_meta

if TYPE_CHECKING:
    from .checks import QCDoc

_BREAK = re.compile(r"(?<=[.!?。])\s+|\n+")
_DATE = re.compile(r"\d{4}\s*(?:[.\-/]|년)\s*\d{1,2}\s*(?:[.\-/]|월)\s*\d{1,2}\s*일?|\d{1,2}\s*월\s*\d{1,2}\s*일")
_NEGATION = re.compile(r"않|없|아니|금지|불가|못\s*한|하지\s*아니|지\s*않")
_CONSENT_NAME = re.compile(r"설명문|동의서|동의\s*및|승낙서")


def _consent(doc: QCDoc) -> bool:
    return doc.doc_type == "consent_form" or bool(_CONSENT_NAME.search(doc.name))


def _title(doc: QCDoc) -> str:
    return next((line.strip() for line in doc.text.splitlines() if line.strip()), "")


def _sentences(doc: QCDoc) -> list[str]:
    lines = doc.text.splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is not None and len(lines[first].strip()) < 60 and not re.search(r"[.!?다요]$", lines[first].strip()):
        lines = lines[first + 1:]
    return [s.strip() for s in _BREAK.split("\n".join(lines)) if s.strip()]


def _clip(text: str, limit: int = 220) -> str:
    return text if len(text) <= limit else text[:limit]


# ------------------------------------------------------------------ 수치 정렬
_NUM = r"\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?"
_FREQ = re.compile(r"(?P<per>주|하루|매일|1일|일|월)\s*(?P<n>\d+)\s*회")
_QTY = re.compile(
    rf"(?P<num>{_NUM})\s*(?P<unit>만\s*원|원|명|건|곳|점|세|%|분|시간|일|주|개월|달|년|회)(?![가-힣]*\d)"
    r"(?P<post>\s*(?:이상|이하|미만|초과|이내|까지))?"
)
_DAYS = {"분": 1 / 1440, "시간": 1 / 24, "일": 1, "주": 7, "개월": 30.4375, "달": 30.4375, "년": 365.25}
_PRE = re.compile(r"변경\s*전|승인\s*당시|승인\s*받은|기존|종전|이전|현재\s*승인")
_POST = re.compile(r"변경\s*후|증원\s*후|개정|변경\s*요청")
_ARCHIVE_DOC = re.compile(r"변경\s*전|보관본|이전\s*(?:승인|버전)|구\s*버전")
_STOP = re.compile(r"[\s\W_]+")


@dataclass(slots=True)
class Qty:
    doc: QCDoc
    sentence: str
    snippet: str
    unit: str
    key: str  # 비교 단위(슬롯)
    value: float
    shown: str
    qual: str
    left: set[str]
    right: set[str]
    slot: bool = False


def _bigrams(text: str) -> set[str]:
    clean = _STOP.sub("", re.sub(r"\d+", "", text))
    return {clean[i:i + 2] for i in range(len(clean) - 1)}


def _dice(a: set[str], b: set[str]) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


_DURATION_ANCHORS = (
    ("착용", "wear"), ("복용", "dose"), ("투여", "dose"), ("투약", "dose"), ("운동", "program"), ("프로그램", "program"),
    ("일기", "diary"), ("추적", "followup"), ("관찰", "followup"), ("설문", "survey"), ("응답", "survey"),
    ("모집", "recruit"), ("측정", "measure"),
)


def _duration_slot(post: str, left: str, right: str) -> str:
    """'N일 동안/간 ○○' 또는 '○○ 기간은 N일'처럼 활동 기간을 직접 말하는 경우의 항목."""
    if re.match(r"\s*(?:동안|간)", right) or re.search(r"기간\s*(?:은|는|이|:)?\s*$", left):
        probe = right[:16] if re.match(r"\s*(?:동안|간)", right) else left[-10:]
        found = [(probe.find(word), name) for word, name in _DURATION_ANCHORS if word in probe]
        if found:
            return "duration:" + min(found)[1]
    return ""


def _slot_of(unit: str, post: str, sentence: str, left: str, right: str) -> str:
    """문맥 유사도와 관계없이 서류 사이에 직접 대조할 항목(대상자 수·사례비·연령 등)."""
    if unit == "명" and re.search(r"모집|대상|참여|목표|인원|산모|환자|어르신|학생|간호사|성인|규모", sentence) \
            and not re.search(r"^\s*(?:이상|이하|미만|당|씩|중|이내|마다|넘|에게|은|는|도|과\s|와\s)|각\s*$", right[:4] + "\x00" + left[-3:])\
            and not re.search(r"분석|탈락|보험|가입|연구원|전문가", sentence):
        return "subjects"
    if unit == "명" and re.search(r"보험", sentence) and re.search(r"인원|가입", sentence):
        return "insured"
    if unit == "건" and re.search(r"영상|X-?ray|자료|사례|기록|대상|판독", sentence):
        return "records"
    if unit in _DAYS:
        slot = _duration_slot(post, left, right)
        if slot:
            return slot
    if unit == "곳" and re.search(r"총\s*$", left[-4:] + ""):
        return "sites"
    if unit == "세" and post in ("이상", "이하", "까지", "미만"):
        return "age_min" if post == "이상" else "age_max"
    if unit == "점":
        label = re.findall(r"[A-Za-z]{2,}|가산점", left[-14:])
        return f"score:{label[-1].lower()}" if label else ""
    if unit in ("원", "만원"):
        if re.search(r"사례비|상품권|지급|드립|받는다|보상|참여\s*대가|원\s*상당", sentence) \
                and not re.search(r"한도|예산|총액|연구비|청구|검사비|운영비|치료비|손해|배상", sentence):
            cue = left[-10:]
            kind = ("per" if re.search(r"(?:당|마다|각)\s*(?:방문|회|설문)?\s*[을를은는이가에서]*\s*(?:\S{0,6})?$", cue) or "각 " in cue
                    else "total" if re.search(r"최대|총|합계|모두|전체", cue) else "add" if "추가" in (cue + right[:6]) else "base")
            return "reward:" + kind
        return ""
    if unit == "분" and (re.search(r"소요\s*시간\s*(?:은|는|이)?\s*(?:약\s*)?$", left[-10:])
                         or (re.match(r"\s*동안", right) and re.search(r"접속|참여|온라인|실험|과제", sentence))) \
            and not re.search(r"대체|회당|읽기|방문|항목|문항|충전|일기", sentence):
        return "session_minutes"
    if unit in ("시간", "일") and post == "이내" and re.search(r"보고|연락|통보|회신|전화", sentence):
        what = "report" if "보고" in sentence else "contact"
        return f"deadline:{what}"
    return ""


_FULL_DATE = re.compile(r"(\d{4})\s*(?:[.\-/]|년)\s*(\d{1,2})\s*(?:[.\-/]|월)\s*(\d{1,2})\s*일?")


def _end_dates(doc: QCDoc, sentence: str, archive: bool) -> Iterator[Qty]:
    """연구 종료일·연장 기한처럼 새 종료 시점을 말하는 문장의 날짜."""
    if not re.search(r"연구\s*종료|종료일|연장|전체\s*기간", sentence) or re.search(r"보관|폐기|파기|조회|삭제|확인\s*기록|승인\s*만료", sentence):
        return
    from datetime import date

    dates = []
    for m in _FULL_DATE.finditer(sentence):
        try:
            dates.append((m, date(int(m[1]), int(m[2]), int(m[3]))))
        except ValueError:
            continue
    if not dates:
        return
    chosen: list[tuple[re.Match, "date", str]] = []
    if len(dates) >= 2 and re.search(r"에서", sentence[dates[0][0].end():dates[1][0].start()]):
        chosen = [(dates[0][0], dates[0][1], "pre"), (dates[-1][0], dates[-1][1], "post")]
    elif len(dates) == 1 or not re.search(r"부터", sentence):
        m, d = dates[-1]
        near = sentence[max(0, m.start() - 10):m.start()]
        chosen = [(m, d, "pre" if archive or _PRE.search(near) else "")]
    for m, d, qual in chosen:
        yield Qty(doc, sentence, m[0].strip(), "날짜", "날짜|end", float(d.toordinal()), m[0].strip(), qual, set(), set(), True)


def _quantities(doc: QCDoc) -> Iterator[Qty]:
    archive = bool(_ARCHIVE_DOC.search(_title(doc)))
    for sentence in _sentences(doc):
        yield from _end_dates(doc, sentence, archive)
        masked = _DATE.sub(lambda m: " " * len(m.group(0)), sentence)
        taken: list[tuple[int, int]] = []
        found: list[tuple[re.Match, str, float, str]] = []
        for m in _FREQ.finditer(masked):
            unit = "회/일" if m["per"] in ("하루", "매일", "1일", "일") else "회/" + m["per"]
            found.append((m, unit, float(m["n"]), f"{m['per']} {m['n']}회"))
            taken.append(m.span())
        for m in _QTY.finditer(masked):
            if any(s <= m.start() < e or s < m.end() <= e for s, e in taken):
                continue
            number = float(m["num"].replace(",", ""))
            unit = m["unit"].replace(" ", "")
            if unit in _DAYS:
                if re.search(r"(?:^|[^가-힣])만\s*$", masked[max(0, m.start() - 2):m.start()]) and unit == "년":
                    continue
                found.append((m, "기간" if unit not in ("분", "시간") else "시간", number * _DAYS[unit], m[0].strip()))
            elif unit in ("원", "만원"):
                found.append((m, "원", number * (10000 if unit == "만원" else 1), m[0].strip()))
            elif unit == "%":
                continue
            else:
                found.append((m, unit, number, m[0].strip()))
        for m, unit, value, shown in found:
            left, right = masked[:m.start()], masked[m.end():]
            post = (m.groupdict().get("post") or "").strip()
            slot = _slot_of(m.groupdict().get("unit", "").replace(" ", "") if unit in ("기간", "시간", "원") else unit, post, sentence, left, right)
            if not slot and unit in ("기간", "시간") and re.search(r"보관|보존|폐기|파기", right[:10] + left[-6:]):
                continue  # 보관기간은 별도 교차 점검(CROSS_RETENTION)이 대상별로 비교한다.
            if unit == "원" and not slot:
                continue
            clause_left = re.split(r"[,，;]|이며|이고|으며", left)[-1]
            seg = re.split(r"\d[\d,.]*\s*[가-힣]{0,2}\s*(?:에서|→|->)", left)[-1]  # '100명에서 150명'의 150은 앞 값의 꼬리표를 잇지 않는다.
            near = seg[-10:] if "기존 승인" not in seg and "승인 당시" not in seg else seg[-24:]
            qual = "pre" if archive or _PRE.search(near) else "post" if _POST.search(near) else ""
            if unit in ("명", "기간") and re.search(r"변경\s*전과\s*(?:같이|동일)", near):
                qual = "post"
            key = f"slot|{slot}" if slot else f"{unit}|{post}"
            yield Qty(doc, sentence, m[0].strip(), unit, key, value, shown, qual,
                      _bigrams(clause_left[-14:]), _bigrams(right[:12].split("，")[0]), bool(slot))


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= 0.005 * max(abs(a), abs(b), 1e-9) if max(abs(a), abs(b)) < 100000 else a == b


def _compatible(a: Qty, b: Qty) -> bool:
    if a.key != b.key:
        return False
    if a.qual != b.qual and "pre" in (a.qual, b.qual):
        return False
    return True


def _linked(a: Qty, b: Qty) -> bool:
    if not _compatible(a, b):
        return False
    if a.slot:
        return True
    return 0.5 * _dice(a.left, b.left) + 0.5 * _dice(a.right, b.right) >= 0.42 and _dice(a.left, b.left) >= 0.3


@dataclass(slots=True)
class _Cluster:
    items: list[Qty] = field(default_factory=list)


_LABELS = {
    "subjects": ("대상자 수", "E02", "대상자 수"),
    "insured": ("보험 가입 인원", "E08", "비용·보상"),
    "records": ("대상 자료 건수", "E02", "대상자 수"),
    "sites": ("외부 제공 기관 수", "E06", "개인정보·이용·제공"),
    "age_min": ("연령 하한", "E03", "선정·제외 기준"),
    "age_max": ("연령 상한", "E03", "선정·제외 기준"),
    "reward:base": ("사례비·보상 금액", "E08", "비용·보상"),
    "reward:per": ("회당 사례비 금액", "E08", "비용·보상"),
    "reward:total": ("사례비 상한(총액)", "E08", "비용·보상"),
    "reward:add": ("추가 사례비 금액", "E08", "비용·보상"),
    "session_minutes": ("1회 소요 시간", "M09", "반복 수치 불일치"),
}


def _label(sample: Qty) -> tuple[str, str, str]:
    slot = sample.key.split("|")[1] if sample.slot else ""
    if slot in _LABELS:
        return _LABELS[slot]
    if slot.startswith("score:"):
        return (f"{slot[6:].upper()} 기준 점수", "E03", "선정·제외 기준")
    if slot.startswith("deadline:"):
        return ("보고·연락 기한", "M05", "기간 길이 불일치")
    if slot == "end":
        return ("연구 종료일", "M05", "기간 날짜 불일치")
    if slot.startswith("duration:"):
        return ("연구 활동 기간", "M05", "기간 길이 불일치")
    if sample.unit == "시간":
        return ("소요 시간", "M09", "반복 수치 불일치")
    if sample.unit == "기간":
        return ("기간 길이", "M05", "기간 길이 불일치")
    if sample.unit.startswith("회/"):
        return ("횟수(빈도)", "M09", "반복 수치 불일치")
    return (f"{sample.unit} 수치", "M09", "반복 수치 불일치")


def _location(q: Qty) -> dict:
    return {"doc": q.doc.key, "name": q.doc.name, "quote": _clip(q.sentence), "value": q.shown,
            "norm": f"{q.value:g}", "unique": True}


def _issue(code: str, title: str, severity: str, rule: str, flag: str, locations: list[dict], detail: str,
           suggestion: str, group: str, *, result: str = "mismatch", reason: str = "") -> dict:
    from .checks import _issue as make

    first = locations[0]
    cross = len({loc["doc"] for loc in locations}) > 1
    issue = make(severity, "cross" if cross else "context", title, evidence=first["quote"], detail=detail,
                 suggestion=suggestion, code=code)
    issue.update(doc=first["doc"] if not cross else None, doc_name=first["name"] if not cross else "",
                 rule_id=rule, flags=[flag], locations=locations, within="cross" if cross else "doc", result=result,
                 reason=reason, group=group, question="어느 문서의 내용을 기준으로 사용할까요?", targets=[])
    return issue


def numeric_findings(docs: list[QCDoc]) -> Iterator[dict]:
    items = [q for doc in docs for q in _quantities(doc)]
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            if a.doc.key != b.doc.key and _linked(a, b):
                parent[find(i)] = find(j)
    clusters: dict[int, list[Qty]] = defaultdict(list)
    for i, q in enumerate(items):
        clusters[find(i)].append(q)
    for members in clusters.values():
        docs_in = {q.doc.key for q in members}
        if len(docs_in) < 2:
            continue
        values: list[float] = []
        for q in members:
            if not any(_same(q.value, v) for v in values):
                values.append(q.value)
        if len(values) < 2:
            continue
        if not members[0].slot:
            # 문맥만으로 묶은 군집은 한 서류가 여러 값을 갖는 경우(일정 표 등)를 제외한다.
            per_doc = defaultdict(list)
            for q in members:
                per_doc[q.doc.key].append(q.value)
            if any(len({round(v, 3) for v in vs}) > 1 for vs in per_doc.values()):
                continue
        label, rule, flag = _label(members[0])
        by_value = defaultdict(list)
        for q in members:
            by_value[next(v for v in values if _same(q.value, v))].append(q)
        majority = max(by_value.values(), key=len)
        ordered = [*majority[:1], *(q for vs in by_value.values() if vs is not majority for q in vs[:2])]
        seen = {id(q) for q in ordered}
        ordered += [q for q in members if id(q) not in seen][:2]
        locations = [_location(q) for q in ordered]
        shown = " / ".join(dict.fromkeys(f"{q.doc.name}: {q.shown}" for q in ordered))
        slot = members[0].key.removeprefix("slot|")
        yield _issue("SLOT_" + re.sub(r"\W+", "_", slot).upper().strip("_"), f"{label} 불일치", "major", rule, flag,
                     locations, shown, "서류별 값이 같은 대상을 가리키는지 확인하고 기준 값으로 통일하십시오.",
                     "|".join((rule, "slot", slot, *sorted(f"{v:g}" for v in values))))


# ------------------------------------------------------------------ 서술 대비
Sentence = tuple["QCDoc", str]


def _hits(docs: list[QCDoc], pattern: re.Pattern[str], *, negated: bool | None = None,
          skip: re.Pattern[str] | None = None) -> list[Sentence]:
    out = []
    for doc in docs:
        for sentence in _sentences(doc):
            if pattern.search(sentence) and not (skip and skip.search(sentence)):
                if negated is None or bool(_NEGATION.search(sentence)) == negated:
                    out.append((doc, sentence))
    return out


def _loc(doc: QCDoc, sentence: str) -> dict:
    return {"doc": doc.key, "name": doc.name, "quote": _clip(sentence), "value": "", "norm": "", "unique": True}


def _narrative(code: str, title: str, rule: str, flag: str, picks: list[Sentence], detail: str, suggestion: str,
               severity: str | None = None) -> dict:
    locations, seen = [], set()
    for doc, sentence in picks:
        if (doc.key, sentence) not in seen:
            seen.add((doc.key, sentence))
            locations.append(_loc(doc, sentence))
    sev = severity or flag_meta(rule, flag).get("severity") or "major"
    return _issue(code, title, sev, rule, flag, locations[:5], detail, suggestion,
                  "|".join((rule, code, *sorted({loc["doc"] for loc in locations}))), result="mismatch")


def _first_per_doc(hits: list[Sentence]) -> list[Sentence]:
    out: dict[str, Sentence] = {}
    for doc, sentence in hits:
        out.setdefault(doc.key, (doc, sentence))
    return list(out.values())


_OVERSEAS = re.compile(r"(?:해외|국외)")
_OVERSEAS_FLOW = re.compile(r"서버|클라우드|위탁|수탁|전송|이전|보낸|보내|제공|저장|처리")


def _overseas(docs: list[QCDoc]) -> Iterator[dict]:
    affirm = [h for h in _hits(docs, _OVERSEAS, negated=False) if _OVERSEAS_FLOW.search(h[1])]
    if not affirm:
        return
    denied = _hits(docs, re.compile(r"(?:해외|국외)[^.]{0,20}(?:않|없)|국내[^.]{0,25}(?:에서만|에만|만\s)"))
    affirm_docs = {d.key for d, _ in affirm}
    silent = [d for d in docs if d.key not in affirm_docs and (_consent(d) or d.doc_type in ("protocol", "application"))]
    if denied or silent:
        yield _narrative("NARR_OVERSEAS_TRANSFER", "해외(국외) 이전·위탁이 다른 서류에 고지되지 않았거나 서로 다릅니다", "E06",
                         "개인정보·이용·제공", _first_per_doc(affirm)[:1] + _first_per_doc(denied)[:3],
                         "한 서류에는 해외 서버·기관 이용이 적혀 있으나 다른 서류는 이를 알리지 않거나 국내에서만 처리한다고 적었습니다.",
                         "국외 이전 사실과 수탁기관을 계획서·신청서·설명문에 모두 적거나, 실제 처리 방식에 맞게 서류를 통일하십시오.")


_SENSITIVE_TERMS = (
    ("위치정보(GPS)", re.compile(r"GPS|위치\s*정보")),
    ("가족력", re.compile(r"가족력")),
    ("거주 지역·주소", re.compile(r"거주\s*지역|거주지|주소")),
    ("주민등록번호", re.compile(r"주민\s*등록\s*번호")),
)
_COLLECT_VERB = re.compile(r"수집|추출|기록|확인|켜짐|포함|저장|사용|열람|변수")


def _undisclosed(docs: list[QCDoc]) -> Iterator[dict]:
    if len(docs) < 3:
        return
    for label, pattern in _SENSITIVE_TERMS:
        owners = {}
        for doc in docs:
            hit = next((s for s in _sentences(doc) if pattern.search(s) and not _NEGATION.search(s)
                        and _COLLECT_VERB.search(s)), None)
            if hit:
                owners[doc.key] = (doc, hit)
        mentioned = {d.key for d in docs if pattern.search(d.text)}
        if len(owners) == 1 and len(mentioned) == 1:
            doc, sentence = next(iter(owners.values()))
            yield _narrative("NARR_UNDISCLOSED_ITEM", f"다른 서류에 없는 수집 항목: {label}", "E06", "개인정보·이용·제공",
                             [(doc, sentence)], f"'{label}'는 이 서류에만 수집 항목으로 적혀 있고 계획서·신청서·설명문에는 없습니다.",
                             "계획에 없는 수집이면 삭제하고, 필요한 수집이면 계획서·신청서·설명문에 목적과 함께 추가하십시오.")


_RECORDING = re.compile(r"(?:녹음|녹화)[을를]?\s*(?:한다|합니다|하며|하고|해)|영상[을를]?\s*촬영|촬영해|동영상")


def _recording(docs: list[QCDoc]) -> Iterator[dict]:
    optional = re.compile(r"X-?ray|흉부|CT|MRI|DICOM|영상\s*(?:자료|파일)|허용|원치|원하|선택|때에만|경우|동의한|[☐☑□■]")
    affirm = _hits(docs, _RECORDING, negated=False, skip=optional)
    denied = _hits(docs, re.compile(r"(?:촬영|녹음|녹화)(?:과|와|및|,)?\s*(?:촬영|녹음|녹화)?[을를은는]?\s*(?:하지\s*않|않는다|않습니다)"), skip=re.compile(r"[☐☑□■]|허용|원치|원하"))
    if affirm and denied:
        yield _narrative("NARR_RECORDING", "촬영·녹음 여부가 서류마다 다릅니다", "E06", "개인정보·이용·제공",
                         _first_per_doc(affirm)[:1] + _first_per_doc(denied)[:2],
                         "한 서류는 영상 촬영·녹음을 하는 것으로, 다른 서류는 하지 않는 것으로 적었습니다.",
                         "촬영·녹음을 하려면 계획서와 동의서에 목적·보관·별도 동의를 적고, 하지 않으면 해당 문장을 삭제하십시오.")


_NOPART = re.compile(r"참여하지\s*않(?:으면|을\s*경우|는\s*경우|는\s*학생|는\s*사람)[^.]{0,30}(?:제한|불이익|어려|받을\s*수\s*없|제외|배제|감점)")
_NOPART_OK = re.compile(r"불이익[이은]?\s*(?:없|받지)|영향이?\s*(?:없|아무)|제한되지\s*않|제한하지\s*않|제공한다|제공합니다|대체")
_REQUIRED = re.compile(r"(?:가산점|학점|점수|보상|이수)[^.]{0,20}(?:참여|응시)[^.]{0,10}(?:필수|반드시)|(?:참여|응시)[^.]{0,6}(?:은|는|가)?\s*필수")
_WITHDRAW_PENALTY = re.compile(r"철회[^.]{0,14}(?:시|하면|할\s*경우|하는\s*경우|한\s*경우)[^.]{0,30}(?:지급하지\s*않|지급되지\s*않|불이익|박탈|환수)")
_INDUCE = re.compile(r"우선\s*(?:예약|진료|배정|입원|수술|접수)|진료[^.]{0,8}(?:혜택|우대)")


def _coercion(docs: list[QCDoc]) -> Iterator[dict]:
    rules = (
        ("NARR_NONPARTICIPATION_PENALTY", "불참 시 이용 제한·불이익을 암시하는 문구", _NOPART, _NOPART_OK,
         "참여하지 않으면 불이익이 있는 것처럼 읽혀 자발적 참여를 해칠 수 있습니다.", "불참해도 불이익이 없다는 문구로 바꾸십시오."),
        ("NARR_PARTICIPATION_REQUIRED", "참여가 필수인 것처럼 안내하는 문구", _REQUIRED, re.compile(r"선택|대체|않아도|아니"),
         "보상·학점을 받으려면 참여가 필수라고 안내해 참여 강요로 읽힐 수 있습니다.", "대체 방법을 안내하고 참여가 자발적임을 적으십시오."),
        ("NARR_WITHDRAW_PENALTY", "철회 시 불이익을 주는 문구", _WITHDRAW_PENALTY, re.compile(r"불이익[이은]?\s*없"),
         "철회하면 보상을 주지 않는 등 불이익이 있어 철회의 자유와 충돌합니다.", "참여한 만큼 비례해 보상하는 등 불이익 없는 문구로 바꾸십시오."),
        ("NARR_TREATMENT_INDUCEMENT", "참여 대가로 진료상 혜택을 암시하는 문구", _INDUCE, re.compile(r"무관|관계없|영향이?\s*없"),
         "참여하면 진료 예약 등에서 유리한 것처럼 읽혀 부당한 영향이 될 수 있습니다.", "진료와 무관함을 적고 혜택 문구를 삭제하십시오."),
    )
    for code, title, pattern, ok, detail, suggestion in rules:
        for doc in docs:
            if doc.doc_type == "protocol" and code != "NARR_WITHDRAW_PENALTY":
                continue
            hit = next((s for s in _sentences(doc) if pattern.search(s) and not ok.search(s)), None)
            if hit:
                yield _narrative(code, title, "M06", "권리 설명 모순", [(doc, hit)], detail, suggestion, "critical")


_STAFF = re.compile(r"(?:사회복지사|요양보호사|시설\s*직원|요양원\s*직원|병동\s*간호사|담당\s*간호사|부서장|지도\s*교수|담당\s*교수)")


def _consent_by_staff(docs: list[QCDoc]) -> Iterator[dict]:
    hits = [h for h in _hits(docs, re.compile(r"동의서?[^.]{0,12}(?:수령|취득|획득|받)|(?:수령|취득|획득)"))
            if _STAFF.search(h[1]) and not re.search(r"아니라|않|관여하지|제외", h[1]) and re.search(r"동의", h[1])]
    direct = _hits(docs, re.compile(r"연구팀이\s*직접|직접\s*받"))
    if hits and direct:
        yield _narrative("NARR_CONSENT_BY_STAFF", "동의서를 연구팀이 아닌 시설·소속 직원이 받는 것으로 적혀 있습니다", "E04", "동의 경로",
                         hits[:1] + direct[:1], "다른 서류는 연구팀이 직접 동의를 받는다고 하나 이 서류는 직원이 대신 받는다고 적었습니다.",
                         "취약한 대상자의 동의는 연구팀이 직접 받도록 절차를 통일하십시오.", "critical")


def _confidentiality(docs: list[QCDoc]) -> Iterator[dict]:
    absolute = _hits(docs, re.compile(r"어떤\s*경우에도[^.]{0,25}(?:비밀|보호|기밀)|(?:비밀|기밀)[^.]{0,15}절대"))
    exception = _hits(docs, re.compile(r"(?:비밀|기밀)[^.]{0,20}(?:지만|다만)[^.]{0,40}(?:생명|위험|응급|신고|법)"))
    if absolute and exception:
        yield _narrative("NARR_CONFIDENTIALITY_EXCEPTION", "비밀보장의 예외가 설명문에 알려지지 않았습니다", "M06", "조건·예외 모순",
                         absolute[:1] + exception[:2], "계획서에는 생명 위험 시 연락처를 쓰는 예외가 있으나 설명문은 어떤 경우에도 비밀이라고만 적었습니다.",
                         "설명문에 비밀보장의 예외와 위험 응답 시 연락 방식을 추가하십시오.", "critical")


def _blinding(docs: list[QCDoc]) -> Iterator[dict]:
    reveal = _hits(docs, re.compile(r"(?:언제든|원하시면|요청하시면|요청하면)[^.]{0,20}(?:어느\s*(?:군|약)|배정\s*군|무슨\s*약)[^.]{0,12}(?:알려|공개|안내)"))
    blinded = _hits(docs, re.compile(r"눈가림[^.]{0,20}(?:해제|응급)"), skip=re.compile(r"않"))
    if reveal and blinded:
        yield _narrative("NARR_BLINDING_BREAK", "이중눈가림 규정과 충돌하는 배정 군 공개 문구", "M10", "조건·예외 모순",
                         reveal[:1] + blinded[:1], "설명문은 원하면 언제든 배정 군을 알려 준다고 하나 계획서는 응급 시에만 눈가림을 해제합니다.",
                         "종료 후 또는 응급 시에만 알려 준다는 문구로 바꾸십시오.", "critical")


def _reconsent(docs: list[QCDoc]) -> Iterator[dict]:
    negative = _hits(docs, re.compile(r"(?:재동의|별도\s*동의|추가\s*동의)[^.]{0,12}(?:필요하지\s*않|필요\s*없|불필요|받지\s*않)|추가\s*절차가\s*없"))
    positive = _hits(docs, re.compile(r"(?:재동의(?:서)?|확인\s*서명)[^.]{0,30}(?:받|획득|필요하다|필요합니다)"), skip=_NEGATION)
    if negative and positive:
        yield _narrative("NARR_RECONSENT", "기존 참여자 재동의 필요 여부가 서류마다 다릅니다", "E04", "동의 경로",
                         negative[:1] + _first_per_doc(positive)[:2], "일부 서류는 재동의를 받는다고, 이 서류는 필요하지 않다고 적었습니다.",
                         "변경 내용이 동의 문구를 바꾸므로 재동의 여부를 하나로 통일하십시오.", "critical")


def _return_of_results(docs: list[QCDoc]) -> Iterator[dict]:
    topic = re.compile(r"(?:유전|분석|검사)\s*결과|결과[를은]?\s*(?:알려|회신|통보)|발견되면")
    verb = re.compile(r"회신|알려|통보|안내|공개")
    sentences_ = [(d, s) for d in docs for s in _sentences(d) if topic.search(s) and verb.search(s)]
    no = [h for h in sentences_ if re.search(r"(?:회신|통보|알려|공개)[^.]{0,6}(?:하지\s*않|않)", h[1])]
    yes = [h for h in sentences_ if h not in no and re.search(r"알려\s*드립니다|회신합니다|통보합니다|알려\s*드리", h[1])]
    if no and yes:
        yield _narrative("NARR_RESULT_RETURN", "분석 결과 회신 여부가 서류마다 다릅니다", "M06", "권리 설명 모순",
                         yes[:1] + _first_per_doc(no)[:2], "일부 서류는 결과를 회신하지 않는다고, 다른 서류는 알려 준다고 적었습니다.",
                         "결과 회신 정책을 정하고 모든 서류에 같게 적으십시오.", "critical")


def _retention_forever(docs: list[QCDoc]) -> Iterator[dict]:
    forever = _hits(docs, re.compile(r"영구\s*(?:히\s*)?보관|기한\s*없이\s*보관"), negated=False)
    limited = _hits(docs, re.compile(r"\d+\s*년[^.]{0,6}(?:보관|보존)|(?:보관|보존)[^.]{0,10}\d+\s*년"))
    if forever and limited:
        yield _narrative("NARR_RETENTION_FOREVER", "보관기간이 영구와 기한 보관으로 서로 다릅니다", "E07", "보관·폐기",
                         forever[:1] + _first_per_doc(limited)[:2], "한 서류는 영구 보관, 다른 서류는 연구 종료 후 정해진 기간 보관으로 적었습니다.",
                         "보관기간을 하나로 통일하십시오.", "major")


def _withdrawal_effect(docs: list[QCDoc]) -> Iterator[dict]:
    withdraw = [(d, s) for d in docs for s in _sentences(d) if re.search(r"철회", s)]
    delete_all = [h for h in withdraw if re.search(r"(?:모두|전부|전체)[^.]{0,8}(?:삭제|폐기|파기)", h[1]) and "익명화" not in h[1]]
    keep = [h for h in withdraw if re.search(r"익명화[^.]{0,20}(?:사용|이용|활용)|계속\s*(?:사용|이용)", h[1])]
    if delete_all and keep:
        yield _narrative("NARR_WITHDRAWAL_EFFECT", "동의 철회 후 자료 처리 방식이 서류마다 다릅니다", "M06", "권리 설명 모순",
                         delete_all[:1] + _first_per_doc(keep)[:2], "일부 서류는 철회 시 모두 삭제, 다른 서류는 익명화 후 계속 사용한다고 적었습니다.",
                         "철회 후 처리 방식을 하나로 정하고 모든 서류에 같게 적으십시오.", "major")


def _cost_bearer(docs: list[QCDoc]) -> Iterator[dict]:
    cost = [(d, s) for d in docs for s in _sentences(d) if re.search(r"치료\s*비|보상", s) and re.search(r"부담", s)]
    study = [h for h in cost if re.search(r"연구비|연구팀|의뢰자|연구자|보험", h[1])]
    own = [h for h in cost if re.search(r"본인|참여자|보호자|요양원|병원\s*(?:이|이나)|환자", h[1]) and h not in study]
    own += [h for h in study if re.search(r"본인\s*(?:또는|이나)|요양원이", h[1])]
    study = [h for h in study if h not in own]
    if study and own:
        yield _narrative("NARR_COST_BEARER", "연구 관련 손상 치료비 부담 주체가 서류마다 다릅니다", "E08", "비용·보상",
                         own[:1] + _first_per_doc(study)[:2], "일부 서류는 연구비로, 다른 서류는 본인 또는 시설이 부담한다고 적었습니다.",
                         "손상 치료비는 연구비·보험으로 부담하도록 통일하십시오.", "critical")


def _funding(docs: list[QCDoc]) -> Iterator[dict]:
    own = _hits(docs, re.compile(r"연구비[^.]{0,20}(?:자체|충당)|외부\s*지원[^.]{0,6}(?:없|않)"))
    sponsored = _hits(docs, re.compile(r"(?:제약사|기업|의뢰자|재단|회사)[^.]{0,20}연구비[^.]{0,10}(?:지원|받)|연구비[^.]{0,14}(?:제약사|기업|재단)[^.]{0,10}(?:지원|받)"),
                      skip=re.compile(r"없|않"))
    if own and sponsored:
        yield _narrative("NARR_FUNDING_SOURCE", "연구비 출처(이해상충)가 서류마다 다릅니다", "E08", "비용·보상",
                         sponsored[:1] + _first_per_doc(own)[:2], "일부 서류는 외부 기업 연구비 지원, 다른 서류는 자체 연구비로 적었습니다.",
                         "연구비 출처를 통일하고 외부 지원이면 이해상충 정보를 설명문에 추가하십시오.", "major")


def _data_transfer(docs: list[QCDoc]) -> Iterator[dict]:
    sent = _hits(docs, re.compile(r"(?:기업|외부|업체|의뢰자)\s*(?:서버|클라우드)[^.]{0,6}(?:전송|이전|제공|보낸)|(?:영상|파일)[^.]{0,12}(?:기업|외부)[^.]{0,8}(?:전송|이전)"), negated=False)
    access_only = _hits(docs, re.compile(r"(?:제공하지\s*않고|내려받|반출할\s*수\s*없|접속해?\s*분석만|접속\s*분석만)"))
    if sent and access_only:
        yield _narrative("NARR_DATA_TRANSFER", "외부 기관에 자료를 주는 방식이 서류마다 다릅니다", "E06", "개인정보·이용·제공",
                         sent[:1] + _first_per_doc(access_only)[:2], "일부 서류는 영상 파일을 기업 서버로 전송, 다른 서류는 폐쇄 서버 접속 분석만 허용한다고 적었습니다.",
                         "제공 방식을 하나로 정하고 서류를 통일하십시오.", "critical")


def _identifiers(docs: list[QCDoc]) -> Iterator[dict]:
    kept = _hits(docs, re.compile(r"(?:등록번호|식별정보|이름|주민등록번호|연락처|DICOM\s*헤더)[^.]{0,30}(?:그대로\s*유지|유지한다|삭제하지\s*않|남긴다|남겨)"), negated=False)
    removed = _hits(docs, re.compile(r"(?:식별정보|등록번호|이름|연락처)[^.]{0,30}(?:모두\s*(?:제거|삭제)|전혀\s*포함되지\s*않)"))
    if kept and removed:
        yield _narrative("NARR_IDENTIFIER_KEPT", "식별정보를 유지한다는 서류와 모두 제거한다는 서류가 충돌합니다", "E06", "개인정보·이용·제공",
                         kept[:1] + _first_per_doc(removed)[:2], "일부 서류는 식별정보를 남긴다고, 다른 서류는 모두 제거했다고 적었습니다.",
                         "실제 처리와 맞게 통일하고 면제 사유서의 근거 문장을 확인하십시오.", "critical")


def _disclosure(docs: list[QCDoc]) -> Iterator[dict]:
    full = _hits(docs, re.compile(r"모든\s*목적[^.]{0,12}(?:알려|설명|공개)"), negated=False)
    partial = _hits(docs, re.compile(r"일부\s*(?:목적|정보)[^.]{0,20}(?:알리지|숨기|밝히지)|부분\s*비공개"))
    if full and partial:
        yield _narrative("NARR_PARTIAL_DISCLOSURE", "실험 목적을 모두 알린다는 설명문과 일부 비공개 계획이 충돌합니다", "M06", "권리 설명 모순",
                         full[:1] + _first_per_doc(partial)[:2], "설명문은 모든 목적을 알린다고 하나 계획서는 일부 목적을 알리지 않는다고 적었습니다.",
                         "설명문에 일부 비공개와 사후 설명 계획을 명시하십시오.", "critical")


def _debrief_timing(docs: list[QCDoc]) -> Iterator[dict]:
    topic = [(d, s) for d in docs for s in _sentences(d) if "사후 설명" in s]
    immediate = [h for h in topic if re.search(r"즉시|직후|바로|그 자리", h[1])]
    delayed = [h for h in topic if re.search(r"\d+\s*(?:일|주|개월)\s*(?:뒤|후)|이메일로\s*발송", h[1]) and h not in immediate]
    if immediate and delayed:
        yield _narrative("NARR_DEBRIEF_TIMING", "사후 설명 시점이 서류마다 다릅니다", "M10", "조건·예외 모순",
                         delayed[:1] + _first_per_doc(immediate)[:2], "일부 서류는 실험 직후 즉시, 다른 서류는 2주 뒤 이메일로 사후 설명을 한다고 적었습니다.",
                         "사후 설명 시점을 하나로 통일하십시오.", "major")


def _payment_condition(docs: list[QCDoc]) -> Iterator[dict]:
    pay = [(d, s) for d in docs for s in _sentences(d) if re.search(r"사례비|지급", s) and re.search(r"\d[\d,]*\s*원", s)]
    conditional = [h for h in pay if re.search(r"\d+\s*%\s*(?:이상|이하|미만)", h[1])]
    free = [h for h in pay if re.search(r"참여만\s*하면|참여하기만\s*하면|참여자\s*모두", h[1])]
    if conditional and free:
        yield _narrative("NARR_PAYMENT_CONDITION", "사례비 지급 조건이 서류마다 다릅니다", "E08", "비용·보상",
                         free[:1] + _first_per_doc(conditional)[:2], "공고는 참여만 하면 지급한다고 하나 계획서·설명문은 작성률 기준을 충족해야 지급한다고 적었습니다.",
                         "지급 조건(작성률 기준 등)을 모든 서류에 같게 적으십시오.", "major")


def _mismatch_insured(docs: list[QCDoc]) -> Iterator[dict]:  # 보험 인원은 수치 정렬에서 대상자 수와 따로 비교
    items = [q for d in docs for q in _quantities(d)]
    subjects = [q for q in items if q.key == "slot|subjects" and q.qual != "pre"]
    insured = [q for q in items if q.key == "slot|insured"]
    if not subjects or not insured:
        return
    counts = defaultdict(int)
    for q in subjects:
        counts[q.value] += 1
    target = max(counts, key=lambda v: counts[v])
    for q in insured:
        if q.qual != "pre" and not _same(q.value, target) or (q.qual == "pre" and "변경 전과" in q.sentence and not _same(q.value, target)):
            ref = next(s for s in subjects if _same(s.value, target))
            yield _issue("SLOT_INSURED_VS_SUBJECTS", "보험 가입 인원이 대상자 수와 다릅니다", "major", "E08", "비용·보상",
                         [_location(q), _location(ref)], f"{q.doc.name}: 보험 {q.shown} / {ref.doc.name}: 대상자 {ref.shown}",
                         "보험 가입 인원을 승인된 대상자 수에 맞추십시오.", f"E08|insured|{q.doc.key}|{q.value:g}|{target:g}")


_PROJECT_VERSION = re.compile(r"(?:과제\s*번호|승인\s*번호|IRB\s*No\.?)\s*[A-Za-z0-9\-]+\s*[·|/,]\s*[vV]\s*(\d+(?:\.\d+)*)")


def _project_version(docs: list[QCDoc]) -> Iterator[dict]:
    versions: dict[str, tuple[QCDoc, str, str]] = {}
    for doc in docs:
        head = "\n".join(doc.text.splitlines()[:4])
        m = _PROJECT_VERSION.search(head)
        if m and not _ARCHIVE_DOC.search(_title(doc)):
            versions[doc.key] = (doc, m[1], m[0])
    if len(versions) < 3:
        return
    counts = defaultdict(int)
    for _, v, _ in versions.values():
        counts[v] += 1
    top = max(counts, key=lambda v: counts[v])
    if counts[top] < 3:
        return
    ref = next(item for item in versions.values() if item[1] == top)
    for doc, version, raw in versions.values():
        if version != top:
            locations = [{"doc": doc.key, "name": doc.name, "quote": raw, "value": f"v{version}", "norm": version, "unique": True},
                         {"doc": ref[0].key, "name": ref[0].name, "quote": ref[2], "value": f"v{top}", "norm": top, "unique": True}]
            yield _issue("SLOT_PROJECT_VERSION", "같은 제출 묶음 안에서 문서 버전이 서로 다릅니다", "major", "M01", "문서 내부 버전 불일치",
                         locations, f"{doc.name}: v{version} / 나머지 서류: v{top}",
                         "개정본 서류의 버전 표기를 같은 개정 버전으로 맞추십시오.", f"M01|project_version|{doc.key}|{version}|{top}")


_NARRATIVE: tuple[Callable[[list[QCDoc]], Iterator[dict]], ...] = (
    _overseas, _undisclosed, _recording, _coercion, _consent_by_staff, _confidentiality, _blinding, _reconsent,
    _return_of_results, _retention_forever, _withdrawal_effect, _cost_bearer, _funding, _data_transfer,
    _identifiers, _disclosure, _debrief_timing, _payment_condition, _mismatch_insured, _project_version,
)


def _consent_gap(docs: list[QCDoc]) -> Iterator[dict]:
    """계획서·신청서·CRF 여러 곳에 적힌 의무기록 열람이 설명문에는 빠진 경우."""
    consents = [d for d in docs if _consent(d)]
    if not consents:
        return
    pattern = re.compile(r"의무기록[^.]{0,20}(?:열람|확인|조회|옮겨|검토)|(?:열람|조회)[^.]{0,12}의무기록")
    owners = [(d, next(s for s in _sentences(d) if pattern.search(s))) for d in docs if not _consent(d) and pattern.search(d.text)]
    if len(owners) >= 2:
        for consent in consents:
            if not pattern.search(consent.text) and not re.search(r"의무기록|진료기록|병원\s*기록", consent.text):
                yield _narrative("NARR_CONSENT_OMITS_RECORD_REVIEW", "설명문에 의무기록 열람이 고지되지 않았습니다", "E06", "개인정보·이용·제공",
                                 [(consent, _sentences(consent)[0] if _sentences(consent) else "")] + owners[:2],
                                 "계획서·신청서·기록서는 의무기록을 열람한다고 적었으나 설명문의 수집 정보에는 언급이 없습니다.",
                                 "설명문의 수집 정보에 의무기록 열람 사실과 범위를 추가하십시오.", "critical")


def bundle_findings(docs: list[QCDoc], existing: list[dict] | None = None) -> list[dict]:
    """수치 정렬과 서술 대비 후보. existing의 같은 값 불일치는 중복 보고하지 않는다."""
    if len(docs) < 2:
        return []
    found = [*numeric_findings(docs)]
    for check in (*_NARRATIVE, _consent_gap):
        found.extend(check(docs))
    known = [i for i in (existing or []) if i.get("category") == "cross" and i.get("locations")]
    out = []
    for issue in found:
        keys = {(loc["doc"], re.sub(r"\D", "", loc.get("value") or "")) for loc in issue["locations"] if re.search(r"\d", loc.get("value") or "")}
        if keys and any(keys <= {(loc["doc"], re.sub(r"\D", "", loc.get("value") or "")) for loc in k["locations"]} for k in known):
            continue
        out.append(issue)
    return out
