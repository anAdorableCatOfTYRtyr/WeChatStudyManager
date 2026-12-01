import argparse
import hashlib
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from unicodedata import normalize

from core.algebra_review import FOLDERS, assess
from core.archive_routes import deepest_matching_folder
from core.course_search import compare_course_text, course_identity_terms, identify_courses
from core.keywords import matching_body_keywords, normalized, normalized_body
from core.library_reclassify import ArchiveIndex, document_sample, type_hint
from core.subcategory import Decision, classify, norm, score_text
from core.parser import BODY_EXTENSIONS
from database.group_settings import load_keywords
from database.groups import load_groups
from database.library_keywords import load_library_keywords
from database.subcategory import RouteStore
from watch_downloads import copy_confirmed, snapshot, suggest_target


SUPPORTED = {
    ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".txt",
    ".zip", ".rar", ".7z", ".c", ".cpp", ".hpp", ".png", ".jpg", ".jpeg", ".html", ".mp3", ".m4a", ".wav",
}


def digest(path: Path) -> bytes:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").digest()


def backlog_target(path: Path, destination: Path) -> Path | None:
    target = suggest_target(path, destination)
    folder = target.parent
    if folder == destination:
        return None
    refined = deepest_matching_folder(path, folder, destination)
    if refined is not None:
        return refined / path.name
    if folder.name == "高等代数" and path.suffix.lower() == ".pdf":
        _, category, _ = assess(path)
        if category not in FOLDERS:
            return None
        folder /= FOLDERS[category]
        refined = deepest_matching_folder(path, folder, destination)
        if refined is not None:
            return refined / path.name
    return None


def run(source: Path, destination: Path, apply: bool) -> int:
    counts = Counter()
    existing = snapshot(destination)
    names = {path.name.casefold() for path in existing}
    by_size = {}
    for path, (size, _) in existing.items():
        by_size.setdefault(size, []).append(path)
    digests = {}
    planned_names = set()
    planned_digests = set()

    for path, signature in sorted(snapshot(source).items()):
        if path.suffix.lower() not in SUPPORTED:
            counts["待人工核对"] += 1
            continue
        try:
            target = backlog_target(path, destination)
            if target is None:
                counts["待人工核对"] += 1
                continue
            fingerprint = digest(path)
            same_size = by_size.get(signature[0], ())
            for previous in same_size:
                if previous not in digests:
                    digests[previous] = digest(previous)
            if fingerprint in planned_digests or any(digests[item] == fingerprint for item in same_size):
                counts["内容已存在"] += 1
                continue
            key = target.name.casefold()
            if key in names or key in planned_names or target.exists():
                counts["同名待核对"] += 1
                continue
            if apply:
                if not path.resolve(strict=True).is_relative_to(source):
                    raise OSError("来源路径已离开微信目录")
                if not target.parent.resolve(strict=True).is_relative_to(destination):
                    raise OSError("目标路径已离开资料库")
                result = copy_confirmed(path, target, signature, destination, expected=fingerprint.hex(),
                                        source_root=source)
                target = result.path
            planned_names.add(key)
            planned_digests.add(fingerprint)
            counts["已复制" if apply else "计划复制"] += 1
            print(f"{'已复制' if apply else '建议'}：{path.relative_to(source)} → {target.relative_to(destination)}")
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            counts["处理失败"] += 1
            print(f"处理失败：{path.name}（{error}）")
    print("汇总：" + "，".join(f"{name} {count}" for name, count in counts.items()))
    return int(bool(counts["处理失败"]))


def compact_filename(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", normalized(text))


@dataclass(frozen=True)
class ArchiveSuggestion:
    groups: tuple[str, ...]
    target: Path | None
    reason: str
    body_failed: bool
    decision: Decision | None = None

    @property
    def folder_uncertain(self):
        return self.target is None or (
            self.decision is not None and self.decision.status in {"待细分", "待确认"}
        )


class RegisteredArchiveMatcher:
    def __init__(self, groups: dict[str, Path], destination: Path, *, store=None, use_library_keywords=False):
        self.groups = groups
        self.destination = destination
        self.store = RouteStore() if store is None else store
        self.library_keywords = load_library_keywords(destination, self.store.database) if use_library_keywords else None
        self.policies = {name: self.store.policy(name) for name in groups}
        self.filename_terms = {
            name: [value for term in load_keywords(name) if (value := compact_filename(term))]
            for name in groups
        }
        self.body_terms = {name: terms for name in groups if (terms := load_keywords(name, field="body"))}
        self.course_groups = {}
        for group, folder in groups.items():
            for course in identify_courses(group) or identify_courses(folder.name):
                self.course_groups.setdefault(course, []).append(group)

    def library_matches(self, text: str) -> dict[str, list[str]]:
        result = {}
        for course, words in compare_course_text(text, courses=self.course_groups).items():
            identities = {normalized_body(term) for term in course_identity_terms(course)}
            if len(words) < 2 and not any(normalized_body(word) in identities for word in words):
                continue
            for name in self.course_groups[course]:
                result.setdefault(name, []).extend(words)
        return result

    def course_rule_hits(self, filename, sample=""):
        texts = {"filename": norm(filename), "title": norm("\n".join(sample.splitlines()[:4])), "body": norm(sample[:20000])}
        result = {}
        for group, policy in self.policies.items():
            for rule in policy.rules:
                if rule.purpose != "course" or not rule.enabled or any(
                    norm(word) in texts["filename"] or norm(word) in texts["title"] for word in rule.excludes
                ):
                    continue
                scopes = tuple((key, 1, value) for key, value in texts.items() if rule.field in {key, "any"})
                evidence = [word for word in rule.aliases if score_text(word, scopes)[0]]
                if rule.pattern and any(re.search(rule.pattern, value[:600], re.I) for _, _, value in scopes):
                    evidence.append(rule.pattern)
                if evidence:
                    result.setdefault(group, []).extend(evidence)
        return result

    def suggest(self, path: Path) -> ArchiveSuggestion:
        filename = compact_filename(path.name)
        routed_folder = suggest_target(path, self.destination).parent
        matches = {
            name for name, folder in self.groups.items()
            if any(term in filename for term in self.filename_terms[name])
            or (routed_folder != self.destination and folder != self.destination
                and routed_folder.is_relative_to(folder))
        }
        library = self.library_matches(path.stem)
        matches.update(library)
        explicit = self.course_rule_hits(path.name)
        matches.update(explicit)

        body_failed = False
        body_evidence = {}
        sample, body_state = "", "未读取"
        if not matches and (
            self.body_terms or self.course_groups
            or any(rule.purpose == "course" for policy in self.policies.values() for rule in policy.rules)
        ) and path.suffix.lower() in BODY_EXTENSIONS:
            sample, body_state = document_sample(path)
            body_failed = body_state == "正文无法读取"
            body_evidence = {
                name: hits for name, words in self.body_terms.items()
                if (hits := matching_body_keywords(sample, words))
            }
            library = self.library_matches(sample)
            matches.update(body_evidence)
            matches.update(library)
            explicit = self.course_rule_hits(path.name, sample)
            matches.update(explicit)

        proposed = None
        decision = None
        if len(matches) == 1:
            name, = matches
            folder = self.groups[name]
            policy = self.policies[name]
            decision = classify(
                path, name, folder, policy, sample, body_state=body_state,
                type_hint=type_hint(path, name, folder, policy.preview_body) if body_state != "未读取" else "",
            )
            if body_state == "未读取" and decision.status != "已细分" and policy.preview_body:
                sample, body_state = document_sample(path)
                body_failed = body_state == "正文无法读取"
                decision = classify(
                    path, name, folder, policy, sample, body_state=body_state,
                    type_hint=type_hint(path, name, folder, policy.preview_body),
                )
            proposed = folder / decision.relative / path.name

        ordered = tuple(name for name in self.groups if name in matches)
        reason = decision.describe() if decision else "请选择课程目录，或跳过。"
        if len(ordered) > 1:
            reason = "同时匹配多个群，请选择目录或跳过：" + "、".join(ordered)
        for title, evidence in (("正文关键词命中", body_evidence), ("课程词库命中", library), ("课程自定义规则", explicit)):
            if evidence:
                hits = "；".join(f"{name}（{'、'.join(dict.fromkeys(words[:5]))}）" for name, words in evidence.items())
                reason += f"\n{title}：{hits}"
        pack = self.library_keywords
        if not ordered and pack is not None:
            hits = [word for word in pack.filename if (term := compact_filename(word)) and term in filename]
            if not hits and pack.body and path.suffix.lower() in BODY_EXTENSIONS:
                if body_state == "未读取":
                    sample, body_state = document_sample(path)
                    body_failed = body_state == "正文无法读取"
                hits = matching_body_keywords(sample, pack.body)
            if hits:
                reason = f"命中资料库「{pack.course}」关键词 · {'、'.join(hits[:5])}"
                proposed = self.destination / path.name
        return ArchiveSuggestion(ordered, proposed, reason, body_failed, decision)


def review(
    source: Path, destination: Path, *,
    first: str | None = None, limit: int | None = None, keyword: str = "",
    recent_days: int | None = None, qt: bool = False, registered_only: bool = False, include_unmatched=False,
) -> int:
    from core.download_archive import DownloadPlan, archive_groups, commit_download

    if qt:
        from ui.qt_archive_dialog import StopReview, confirm_archive, retry_locked_file, show_move_error
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
    else:
        from ui.archive_dialog import StopReview, confirm_archive, show_move_error

    existing = {}
    for path, (size, _) in snapshot(destination).items():
        existing.setdefault(size, []).append(path)
    cache = {}
    queue = []
    duplicates = errors = 0
    source_files = snapshot(source)
    keyword = normalize("NFKC", keyword).strip().casefold()
    if keyword:
        source_files = {
            path: signature for path, signature in source_files.items()
            if keyword in normalize("NFKC", path.name).casefold()
        }
        print(f"文件名匹配 {len(source_files)} 个：{keyword}", flush=True)
    groups = archive_groups(load_groups(), destination) if registered_only else {}
    if registered_only and not groups and not include_unmatched:
        print("请先在主界面登记学习群。")
        return 0
    matcher = RegisteredArchiveMatcher(groups, destination) if registered_only else None
    route_store = RouteStore()
    index = ArchiveIndex(destination)
    body_failures = 0
    cutoff = time.time() - recent_days * 86400 if recent_days is not None else None
    recent_count = 0
    for path, signature in sorted(source_files.items()):
        if path.suffix.lower() not in SUPPORTED:
            continue
        try:
            if cutoff is not None:
                info = path.stat()
                downloaded_at = getattr(info, "st_birthtime", info.st_mtime)
                if downloaded_at < cutoff:
                    continue
                recent_count += 1
            suggestion = None
            if matcher is not None:
                if not path.resolve(strict=True).is_relative_to(source):
                    continue
                suggestion = matcher.suggest(path)
                body_failures += suggestion.body_failed
                if not suggestion.groups and not include_unmatched:
                    continue
            fingerprint = digest(path)
            peers = existing.get(signature[0], ())
            for peer in peers:
                if peer not in cache:
                    cache[peer] = digest(peer)
            if any(cache[peer] == fingerprint for peer in peers):
                duplicates += 1
                continue
            proposed = suggestion.target if suggestion else backlog_target(path, destination)
            reason = (
                suggestion.reason if suggestion else
                "已给出建议目录，请核对。" if proposed else "请选择课程目录，或跳过。"
            )
            queue.append((path, signature, fingerprint, proposed, reason, suggestion))
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            errors += 1
            print(f"无法检查：{path.name}（{error}）")

    if recent_days is not None:
        print(f"近 {recent_days} 天匹配 {recent_count} 个受支持的文件。", flush=True)
    if first:
        queue.sort(key=lambda item: item[0].name.casefold() != first.casefold())
    print(f"扫描 {len(source_files)} 个文件，跳过 {duplicates} 个内容已归档的文件，待确认 {len(queue)} 个。", flush=True)
    if body_failures:
        print(f"{body_failures} 份文件无法读取正文，已跳过正文匹配。", flush=True)
    copied = skipped = 0
    for path, signature, fingerprint, proposed, reason, suggestion in queue[:limit]:
        if any(cache.get(peer) == fingerprint for peer in existing.get(signature[0], ())):
            duplicates += 1
            continue
        try:
            suggested_folder = proposed.parent if proposed else destination
            while not qt and suggested_folder != destination and not suggested_folder.is_dir():
                suggested_folder = suggested_folder.parent
            target = confirm_archive(
                path, path.relative_to(source), destination,
                suggested_folder,
                True, None, reason,
                allow_stop=True, require_choice=proposed is None,
                **({"folder_uncertain": suggestion.folder_uncertain if suggestion else proposed is None,
                    "preview_only": True} if qt else {}),
            )
        except StopReview:
            break
        except (OSError, ValueError, RuntimeError) as error:
            errors += 1
            show_move_error(error)
            continue
        if target is None:
            skipped += 1
            continue
        while True:
            try:
                if not path.resolve(strict=True).is_relative_to(source):
                    raise OSError("来源路径已离开微信目录。")
                plan = DownloadPlan(path, signature, fingerprint.hex(),
                                    suggestion or ArchiveSuggestion((), target, reason, False))
                result, _, _ = commit_download(plan, target, destination, groups, route_store, index,
                                               create_parents=True, origin=source, origin_kind="微信下载目录")
                target = result.path
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                if qt and getattr(error, "winerror", None) in {32, 33}:
                    if retry_locked_file(path.name):
                        continue
                    skipped += 1
                else:
                    errors += 1
                    show_move_error(error)
                break
            try:
                if digest(target) != fingerprint:
                    raise OSError("复制后校验值不一致。")
                existing.setdefault(signature[0], []).append(target)
                cache[target] = fingerprint
                copied += int(result.created)
                duplicates += int(not result.created)
                if qt:
                    from ui.keyword_suggestions import offer_archive_keywords

                    offer_archive_keywords(target)
            except OSError as error:
                errors += 1
                show_move_error(error)
            break
    print(f"确认复制 {copied}，复用 {duplicates}，跳过 {skipped}，失败 {errors}。", flush=True)
    return int(bool(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description="预览或整理微信目录内此前已下载的学习资料。")
    parser.add_argument("source", type=Path)
    parser.add_argument("--registered-groups", action="store_true")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--apply", action="store_true", help="复制符合规则的文件并保留原件。")
    parser.add_argument("--review", action="store_true", help="逐个弹窗确认存量文件。")
    parser.add_argument("--find", help="仅核对文件名包含指定关键词的文件。")
    parser.add_argument("--first", help="优先弹出指定文件名。")
    parser.add_argument("--qt", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--recent-days", type=int, help="仅核对最近指定天数内下载的文件。")
    parser.add_argument("--limit", type=int, help="最多显示多少个候选。")
    args = parser.parse_args()
    if args.apply and args.review:
        parser.error("--apply 和 --review 不能同时使用。")
    if args.find is not None and (not args.review or not args.find.strip()):
        parser.error("--find 需要与 --review 一起使用，并输入非空关键词。")
    if args.recent_days is not None and (not args.review or args.recent_days < 1):
        parser.error("--recent-days 需要与 --review 一起使用，且天数必须大于零。")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit 必须大于零。")
    destination = args.destination.resolve(strict=True)
    if args.registered_groups and not args.review:
        parser.error("--registered-groups 需要与 --review 一起使用。")
    source = args.source.resolve(strict=True)
    if not source.is_dir() or not destination.is_dir() or source.is_relative_to(destination) or destination.is_relative_to(source):
        parser.error("来源和目标必须是互不重叠的现有文件夹。")
    if args.review:
        return review(
            source, destination, first=args.first, limit=args.limit,
            keyword=args.find or "", recent_days=args.recent_days, qt=args.qt, registered_only=args.registered_groups,
        )
    return run(source, destination, args.apply)


if __name__ == "__main__":
    raise SystemExit(main())







