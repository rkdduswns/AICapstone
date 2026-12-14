"""명시된 인용 번호만 사용해 선택한 근거의 답변 강조 범위를 계산한다."""

import re

# 이중 괄호·이스케이프·앞자리 0·Unicode 숫자는 표시용 인용 번호로 해석하지 않는다.
_CITATION = re.compile(r"(?<![\\\[])\[([1-9][0-9]*(?:[ \t]*,[ \t]*[1-9][0-9]*)*)\](?!\])")
_NUMBER = re.compile(r"[0-9]+")
_SENTENCE_BREAK = re.compile(r'''[.!?。！？]["'”’」』)\]]*[ \t]+(?=\S)''')


def citation_spans(text: str, citation_number: int, evidence_count: int) -> list[tuple[int, int]]:
    """단독 인용은 문장까지, 공동 인용은 선택한 번호만 Python 문자 위치로 반환한다.

    여러 문장 끝에 `[1][2]` 또는 `[1, 2]`가 있으면 어느 문장을 뒷받침하는지
    구분할 수 없다. 원문에 실제로 있는 번호의 위치만 사용한다.
    문장 경계는 마침표·물음표·느낌표 뒤 공백이며, 줄 경계는 넘지 않는다.
    본문을 고치거나 인용 없는 문장의 출처를 의미로 추측하지 않는다.
    Qt 커서에 사용할 때에는 반환한 Python 위치를 UTF-16 위치로 변환해야 한다.
    """
    if (not isinstance(text, str) or not text
            or type(citation_number) is not int or type(evidence_count) is not int
            or not 1 <= citation_number <= evidence_count):
        return []

    # 번호 문자열을 그대로 비교해 [1]을 [10]으로 잘못 매칭하지 않는다.
    # 답변에 매우 긴 숫자가 있어도 int 변환 제한 때문에 화면이 실패하지 않는다.
    selected = str(citation_number)
    clusters: list[list[re.Match[str]]] = []
    for match in _CITATION.finditer(text):
        if clusters and not text[clusters[-1][-1].end():match.start()].strip(" \t"):
            clusters[-1].append(match)
        else:
            clusters.append([match])

    spans = []
    previous_end = 0
    for group in clusters:
        first = group[0]
        start, end = first.start(), group[-1].end()
        if len(group) > 1 or "," in first.group(1):
            for marker in group:
                if marker.group(1) == selected:
                    spans.append(marker.span())
                elif "," in marker.group(1):
                    # 하나의 괄호를 공유하면 다른 근거의 번호까지 칠하지 않는다.
                    spans.extend(n.span() for n in _NUMBER.finditer(text, *marker.span(1))
                                 if n.group() == selected)
        elif first.group(1) == selected:
            lower_bound = max(text.rfind("\n", 0, start) + 1, previous_end)
            preceding = text[lower_bound:start].rstrip()
            sentence_start = lower_bound
            for boundary in _SENTENCE_BREAK.finditer(preceding):
                sentence_start = lower_bound + boundary.end()
            while sentence_start < start and text[sentence_start].isspace():
                sentence_start += 1
            spans.append((sentence_start, end))
        # 다른 근거의 인용도 경계로 두어 이전 답변 부분까지 다시 강조하지 않는다.
        previous_end = end
    return spans
