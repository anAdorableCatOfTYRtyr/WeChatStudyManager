import re
from unicodedata import normalize


def normalized(value: str) -> str:
    return normalize("NFKC", value).casefold()


def normalized_body(text: str) -> str:
    value = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", normalized(text))
    return " ".join(value.split())


def matching_body_keywords(text: str, terms: list[str]) -> list[str]:
    value = normalized_body(text)
    return [term for term in terms if (needle := normalized_body(term)) and needle in value]


def clean_keywords(lines: str) -> list[str]:
    """Keep user spelling and order while removing equivalent keywords."""
    terms = {}
    for line in lines.splitlines():
        term = line.strip()
        if term:
            terms.setdefault(normalized(term), term)
    return list(terms.values())


def matching_keywords(text: str, terms: list[str]) -> list[str]:
    value = normalized(text)
    return [term for term in terms if normalized(term) in value]



def filename_suggestions(stem: str, existing: list[str]) -> list[str]:
    """Extract a reusable filename keyword or descriptive title phrases."""
    value = normalize("NFKC", stem).strip()
    value = re.sub(r"\s*\(\d+\)\s*$", "", value)
    numbered = re.fullmatch(
        r"(note|手写|讲义|笔记|课件|作业|答案|试卷)(?:[\s_-]*\d+)?",
        value, re.IGNORECASE,
    )
    topic = re.fullmatch(r"专题[\s_-]*([一二三四五六七八九十零〇\d]+)", value)
    if numbered or topic:
        keyword = numbered[1].casefold() if numbered else "专题" + topic[1]
        return [] if matching_keywords(keyword, existing) else [keyword]
    value = re.sub(r"^\s*(?:\d+[._-])*\d+\s*(?:[._-]+\s*)?(?=[^\d])", "", value)
    value = re.sub(r"^\s*(?:第|专题)[一二三四五六七八九十\d]+[章节讲]?\s*[:：、.\-]*\s*", "", value)
    generic = {"课件", "讲义", "笔记", "手写", "作业", "答案", "试卷", "复习资料", "资料", "专题", "note"}
    result = []
    for phrase in re.split(r"[_:：;；|、]+|\s{2,}", value):
        phrase = re.sub(r"(?:完整答案与解析|课件|讲义|作业答案|笔记|参考题|试卷)$", "", phrase).strip(" .-")
        if not 3 <= len(phrase) <= 32 or not re.search(r"[\u4e00-\u9fffA-Za-z]", phrase):
            continue
        if normalized(phrase) not in generic and not matching_keywords(phrase, existing + result):
            result.append(phrase)
    return result[:5]
