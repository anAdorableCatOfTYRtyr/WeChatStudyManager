import re
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
from queue import Empty, SimpleQueue
from unicodedata import normalize

from archive_backlog import SUPPORTED
from core.automatic_archive import stable_reader
from core.course_search import compare_course_text, initial_keyword_course
from core.keywords import filename_suggestions, normalized
from core.parser import BODY_EXTENSIONS, extract_body_sample
from database.group_settings import load_keywords
from database.groups import load_groups
from watch_downloads import is_unchanged, snapshot


GENERIC = {
    "课件", "课堂", "讲义", "笔记", "手写", "作业", "答案", "试卷", "习题", "习题课",
    "资料", "复习资料", "复习题", "实验报告", "课程", "专题", "目录", "总结", "正文", "标题",
    "摘要", "引言", "参考文献", "练习", "练习题", "完整版", "附录", "note", "notes", "chapter",
    "文件", "文档", "材料", "下载", "未命名", "附件", "扫描件", "副本",
}
NUMBERED = r"^(?:第\s*[零〇一二三四五六七八九十百\d]+\s*[章节讲部分]|(?:\d+\.)*\d+[.)、．])\s*"
FILE_SUFFIX = r"[\s\-]*(?:课堂讲义|完整答案与解析|复习资料|作业答案|实验报告|课件|讲义|笔记|习题|试卷|练习题|答案)$"
SEPARATORS = r"[|、;；:：_]+|\s+-\s+|(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])"
TERM = re.compile(r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9 +#.\-/]{1,25}")
BODY_HEADING = re.compile(r"^\s*(?:#{1,6}\s+|" + NUMBERED[1:] + r"|(?:定义|概念|知识点|主题)\s*[:：])")
TOPIC_NUMBER = re.compile(r"(?:第)?(?:专题|章节|第)?[零〇一二三四五六七八九十百\d]+[章节讲部分]?|(?:专题|第)[零〇一二三四五六七八九十百\d]+")
DEFINITION = re.compile(r"^(?:所谓)?([^，。；：=]{2,26}?)[，,\s]*(?:是指|又称|亦称|简称)(?=.)")
FILE_NUMBER = re.compile(r"^(?:no\.?\s*)?\d+(?:[._-]\d+)*[._ -]+", re.IGNORECASE)


def phrase_terms(value: str):
    value = normalize("NFKC", value).strip()
    value = re.sub(r"\s*\((?:\d+|[修订终新版]+)\)\s*$", "", value)
    value = re.sub(NUMBERED, "", value)
    value = FILE_NUMBER.sub("", value)
    for section in re.split(SEPARATORS, value):
        section = re.sub(NUMBERED, "", section.strip())
        section = re.sub(FILE_SUFFIX, "", section).strip(" .-—")
        parts = re.split(r"(?<=[\u3400-\u9fff])(?:与|以及)(?=[\u3400-\u9fff])", section)
        for term in parts if len(parts) > 1 and all(len(part) >= 2 for part in parts) else [section]:
            if TERM.fullmatch(term) and not TOPIC_NUMBER.fullmatch(term) and normalized(term) not in GENERIC:
                yield term


def distinct_terms(candidates, existing, limit):
    seen = {normalized(term) for term in existing}
    result = []
    for item in candidates:
        key = normalized(item)
        if key not in seen:
            result.append(item)
            seen.add(key)
            if len(result) == limit:
                break
    return result


def suggestions(stem: str, sample: str, course: str | None, existing: dict) -> dict[str, list[str]]:
    file_terms = distinct_terms(
        [*phrase_terms(stem), *(term for phrase in filename_suggestions(stem, []) for term in phrase_terms(phrase))],
        existing["filename"], 8,
    )
    structured = []
    repeats = Counter()
    for line in sample.splitlines()[:600]:
        line = line.strip()
        if len(line) > 80:
            continue
        heading = BODY_HEADING.match(line)
        if heading:
            structured.extend(phrase_terms(line[heading.end():]))
        elif definition := DEFINITION.match(line):
            structured.extend(phrase_terms(definition[1]))
        else:
            repeats.update(phrase_terms(line))
        structured.extend(term for quoted in re.findall(r"《([^》]{2,26})》", line) for term in phrase_terms(quoted))
    known = compare_course_text(sample, courses={course}).get(course, []) if course else []
    body_terms = distinct_terms(
        [*structured, *known, *(word for word, count in repeats.most_common() if count >= 2)],
        existing["body"], 10,
    )
    return {"filename": file_terms, "body": body_terms}


def collect_review(store, group: str, folder: Path, path: Path, signature, *, explicit=False):
    key = (str(path.relative_to(folder)), *signature)
    current = store.existing(group, folder, key)
    if current and not (explicit and current[1] == "baseline"):
        return current[0] if current[1] == "pending" else None
    if not is_unchanged(path, signature) or not path.resolve(strict=True).is_relative_to(folder):
        raise FileNotFoundError("资料已变更，请稍后重试。")
    with stable_reader(path):
        if not is_unchanged(path, signature):
            raise FileNotFoundError("资料已变更，请稍后重试。")
        sample = ""
        if path.suffix.lower() in BODY_EXTENSIONS:
            try:
                sample = extract_body_sample(path)
            except Exception:
                # Malformed Office/PDF files can raise format-specific exceptions.
                pass
        existing = {
            field: [*load_keywords(group, field), *store.words(group, field)] if group else []
            for field in ("filename", "body")
        }
        course = initial_keyword_course(group, folder.name) if group else None
        candidates = suggestions(path.stem, sample, course, existing)
        if not is_unchanged(path, signature):
            raise FileNotFoundError("资料已变更，请稍后重试。")
    return store.record(group, folder, key, candidates)


class LibraryKeywordMonitor:
    def __init__(self, store, notify, *, archive_root=None, interval=3, settle=2):
        self.store = store
        self.notify = notify
        self.archive_root = archive_root
        self.interval = interval
        self.settle = settle
        self.archived = SimpleQueue()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name="资料候选关键词", daemon=True)
        self.watched = {}
        self.observed = {}

    def enqueue_archive(self, group, folder, path):
        self.archived.put((group, folder, path))

    def run(self):
        previous_count = None
        while not self.stopped.is_set():
            try:
                self.scan()
                self.process_archives()
                count = self.store.count()
                if count != previous_count:
                    self.notify(count)
                    previous_count = count
            except (OSError, RuntimeError, sqlite3.Error, ValueError) as error:
                self.notify(str(error))
            self.stopped.wait(self.interval)

    def scan(self):
        registered = {(group, path.resolve()) for group, path in load_groups().items() if path.is_dir()}
        assigned_paths = {path.resolve() for path in load_groups(include_inactive=True).values() if path.is_dir()}
        archive = self.archive_root() if self.archive_root is not None else None
        unassigned = archive is not None and archive != Path(archive.anchor) and all(
            not archive.is_relative_to(folder) for folder in assigned_paths
        )
        folders = registered | {("", archive)} if unassigned else registered
        self.watched = {key: seen for key, seen in self.watched.items() if key in folders}
        observed = {}
        now = time.monotonic()
        for group, folder in folders:
            if self.stopped.is_set():
                break
            try:
                current = {
                    path: stamp for path, stamp in snapshot(folder).items()
                    if path.suffix.lower() in SUPPORTED
                    and (group or not any(path.is_relative_to(home) for home in assigned_paths))
                }
            except FileNotFoundError:
                continue
            key = (group, folder)
            if key not in self.watched:
                baseline = [(str(path.relative_to(folder)), *stamp) for path, stamp in current.items()]
                self.watched[key] = self.store.watch(group, folder, baseline)
            seen = self.watched[key]
            for path, stamp in current.items():
                if self.stopped.is_set():
                    break
                source_key = (str(path.relative_to(folder)), *stamp)
                if source_key in seen:
                    continue
                candidate = (key, source_key)
                first = self.observed.get(candidate, now)
                observed[candidate] = first
                if now - first < self.settle:
                    continue
                try:
                    collect_review(self.store, group, folder, path, stamp)
                except OSError:
                    continue
                seen.add(source_key)
                observed.pop(candidate)
        self.observed = observed

    def process_archives(self):
        while not self.stopped.is_set():
            try:
                group, folder, path = self.archived.get_nowait()
            except Empty:
                return
            try:
                info = path.stat()
                collect_review(self.store, group, folder, path, (info.st_size, info.st_mtime_ns), explicit=True)
            except OSError:
                # A file in the normal directory scan can be retried after it becomes available.
                continue

    def stop(self):
        self.stopped.set()





