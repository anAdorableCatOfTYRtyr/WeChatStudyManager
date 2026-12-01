import re
from collections.abc import Collection

from config.keyword_library import KEYWORD_PACKS
from config.ruc_curriculum import RUC_COURSES
from core.archive_routes import course_names
from core.keywords import normalized_body


def compare_course_text(text: str, *, courses: Collection[str] | None = None) -> dict[str, list[str]]:
    """Return courses ranked by distinct title, course-code and topic matches."""
    sample = normalized_body(text)
    if not sample:
        return {}

    matches = {}
    scores = {}
    for name, pack in KEYWORD_PACKS.items():
        if name == "通用文件名" or (courses is not None and name not in courses):
            continue
        codes = {code for _, code in RUC_COURSES.get(name, ())}
        weighted_terms = {term: 1 for term in pack.get("body", ())}
        weighted_terms.update(dict.fromkeys(pack.get("filename", ()), 3))
        weighted_terms.update(dict.fromkeys(sorted(course_identity_terms(name)), 5))
        weighted_terms.update(dict.fromkeys(codes, 20))

        ranked = sorted(weighted_terms, key=lambda term: (-weighted_terms[term], -len(term)))
        evidence = {}
        for term in ranked:
            token = normalized_body(term)
            if any(token in hit for hit in evidence):
                continue
            pattern = re.escape(token)
            if token[0].isascii() and token[0].isalnum():
                pattern = r"(?<![a-z0-9])" + pattern
            if token[-1].isascii() and token[-1].isalnum():
                pattern += r"(?![a-z0-9])"
            if re.search(pattern, sample):
                evidence[token] = term

        if evidence:
            matches[name] = list(evidence.values())
            scores[name] = sum(weighted_terms[term] for term in evidence.values())
    return {name: matches[name] for name in sorted(matches, key=lambda name: -scores[name])}


def course_identity_terms(course: str) -> set[str]:
    terms = {course, *(term for pair in RUC_COURSES.get(course, ()) for term in pair)}
    if course == "大学英语":
        terms.update(("大学英语四级", "英语四级", "CET-4", "CET4", "CET 4", "College English Test Band 4"))
    return terms


def identify_courses(label: str) -> list[str]:
    identified = {}
    for course, words in compare_course_text(label).items():
        identities = {normalized_body(term) for term in course_identity_terms(course)}
        exact_words = [normalized_body(word) for word in words if normalized_body(word) in identities]
        if exact_words:
            identified[course] = exact_words
    all_matches = [term for words in identified.values() for term in words]
    courses = [
        course for course, words in identified.items()
        if any(not any(word != other and word in other for other in all_matches) for word in words)
    ]
    return courses or course_names(label)



def initial_keyword_course(group: str, folder_name: str) -> str | None:
    courses = identify_courses(group) or identify_courses(folder_name)
    return courses[0] if len(courses) == 1 else None
