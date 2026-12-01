import ctypes
import hashlib
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from archive_backlog import SUPPORTED, RegisteredArchiveMatcher, digest
from config.settings import PROJECT_ROOT
from core.library_reclassify import ArchiveIndex
from core.subcategory import Decision, safe_folder
from database.groups import load_groups
from database.subcategory import RouteStore
from watch_downloads import is_unchanged, snapshot


def existing_directory(path: Path) -> Path:
    folder = path.resolve(strict=True)
    if not folder.is_dir():
        raise ValueError(f"请选择一个现有的文件夹 · {folder}")
    return folder


def configured_directory(filename: str, project: Path = PROJECT_ROOT) -> Path | None:
    try:
        value = (project / filename).read_text(encoding="utf-16").strip()
    except FileNotFoundError:
        return None
    return existing_directory(Path(value)) if value else None


def check_overlap(source: Path, destination: Path):
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError("微信下载目录和资料库目录不能重叠。")


def watch_paths(project: Path = PROJECT_ROOT, source: Path | None = None) -> tuple[Path, Path]:
    destination = configured_directory("watch-destination.txt", project)
    source = configured_directory("watch-source.txt", project) if source is None else existing_directory(source)
    if source is None or destination is None:
        raise ValueError("请在「目录设置」中选择微信下载目录和资料库目录。")
    check_overlap(source, destination)
    return source, destination


def write_watch_directory(path: Path, filename: str, project: Path):
    project.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-16", dir=project, delete=False) as file:
        temporary = Path(file.name)
        file.write(str(path) + "\n")
    try:
        temporary.replace(project / filename)
    finally:
        temporary.unlink(missing_ok=True)


def save_watch_source(source: Path, project: Path = PROJECT_ROOT) -> None:
    source, _ = watch_paths(project, source)
    write_watch_directory(source, "watch-source.txt", project)


def save_watch_destination(destination: Path, project: Path = PROJECT_ROOT) -> None:
    destination = existing_directory(destination)
    try:
        source = configured_directory("watch-source.txt", project)
    except (FileNotFoundError, UnicodeError, ValueError):
        source = None
    if source is not None:
        check_overlap(source, destination)
    write_watch_directory(destination, "watch-destination.txt", project)


class ImportHistory:
    def __init__(self, database: Path):
        self.database = database

    def connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.database)

    def start(self, root: Path) -> tuple[int, set]:
        with closing(self.connect()) as connection, connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS auto_watch (
                    root TEXT PRIMARY KEY, started_ns INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auto_imports (
                    id INTEGER PRIMARY KEY,
                    root TEXT NOT NULL, relative TEXT NOT NULL,
                    size INTEGER NOT NULL, modified_ns INTEGER NOT NULL, birth_ns INTEGER NOT NULL,
                    group_name TEXT, target TEXT, sha256 TEXT,
                    status TEXT NOT NULL, detail TEXT NOT NULL,
                    processed_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                    UNIQUE(root, relative, size, modified_ns, birth_ns)
                );
            """)
            connection.execute(
                "INSERT OR IGNORE INTO auto_watch VALUES (?, ?)", (str(root), time.time_ns()),
            )
            cutoff, = connection.execute(
                "SELECT started_ns FROM auto_watch WHERE root=?", (str(root),),
            ).fetchone()
            seen = set(connection.execute(
                "SELECT relative, size, modified_ns, birth_ns FROM auto_imports WHERE root=?",
                (str(root),),
            ))
            return cutoff, seen

    def record(self, root, key, suggestion, target, fingerprint, status, detail):
        group = suggestion.groups[0] if len(suggestion.groups) == 1 else None
        with closing(self.connect()) as connection, connection:
            connection.execute(
                """INSERT OR IGNORE INTO auto_imports
                (root, relative, size, modified_ns, birth_ns, group_name, target, sha256, status, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(root), *key, group, str(target) if target else None, fingerprint, status, detail),
            )

    def recent(self):
        if not self.database.is_file():
            return []
        with closing(sqlite3.connect(f"{self.database.as_uri()}?mode=ro", uri=True)) as connection:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auto_imports'",
            ).fetchone()
            if table is None:
                return []
            return connection.execute(
                """SELECT processed_at, relative, status, group_name, root, target, detail
                FROM auto_imports ORDER BY id DESC LIMIT 100""",
            ).fetchall()


@contextmanager
def stable_reader(path: Path):
    if os.name != "nt":
        with path.open("rb") as file:
            yield file
        return

    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    )
    open_file.restype = ctypes.c_void_p
    handle = open_file(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        close_handle = kernel.CloseHandle
        close_handle.argtypes = (ctypes.c_void_p,)
        close_handle(handle)
        raise
    with os.fdopen(fd, "rb") as file:
        yield file


def copy_verified(file, source: Path, signature, target: Path, fingerprint: bytes, active, *, temporary_path=None) -> bool:
    file.seek(0)
    temporary = None
    try:
        output = (temporary_path.open("xb") if temporary_path is not None else
                  NamedTemporaryFile(prefix=".wechat-copy-", suffix=".tmp", dir=target.parent, delete=False))
        with output:
            temporary = Path(output.name)
            shutil.copyfileobj(file, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        if digest(temporary) != fingerprint or not is_unchanged(source, signature):
            raise OSError("下载内容在复制时发生变化，稍后重试。")
        if not active():
            return False
        if os.name == "nt":
            temporary.rename(target)
        else:
            os.link(temporary, target)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class ArchiveBatch:
    def __init__(self, root, destination, history, active, on_archived=None):
        self.root = root
        self.destination = destination
        self.history = history
        self.active = active
        self.on_archived = on_archived
        self.groups = {name: folder for name, folder in load_groups().items()
                       if folder.is_dir() and folder.resolve() != destination
                       and folder.resolve().is_relative_to(destination)}
        self.routes = RouteStore(history.database)
        self.matcher = RegisteredArchiveMatcher(self.groups, destination, store=self.routes)
        self.archive = None

    def process(self, source, key):
        from core.download_archive import DownloadPlan, commit_download

        signature = key[1:3]
        if not is_unchanged(source, signature) or not source.resolve(strict=True).is_relative_to(self.root):
            return False
        with stable_reader(source) as file:
            if not is_unchanged(source, signature):
                return False
            suggestion = self.matcher.suggest(source)
            if not self.active():
                return False
            sha = hashlib.file_digest(file, "sha256").hexdigest()
            if len(suggestion.groups) != 1:
                detail = (
                    "无法读取正文且文件名没有匹配学习群。" if suggestion.body_failed
                    else "没有匹配已登记的学习群。" if not suggestion.groups
                    else suggestion.reason
                )
                decision = Decision("", "待确认", detail, (), (), {"candidate_groups": suggestion.groups}, "内置-1")
                self.routes.record("", source, None, sha, "待确认", decision, origin=str(self.root), origin_kind="微信下载目录")
                self.history.record(self.root, key, suggestion, None, sha, "待核对", detail)
                return True

            group_name, = suggestion.groups
            group = self.groups[group_name].resolve(strict=True)
            decision = suggestion.decision
            if group == self.destination or not group.is_relative_to(self.destination):
                raise OSError("匹配的群目录不在整理目标内，请检查群目录设置。")
            if decision is not None and decision.status == "待确认":
                self.routes.record(group_name, source, None, sha, "待确认", decision, origin=str(self.root), origin_kind="微信下载目录")
                self.history.record(self.root, key, suggestion, None, sha, "待核对", suggestion.reason)
                return True
            relative = decision.relative if decision is not None else ""
            folder = safe_folder(group, relative)

            if self.archive is None:
                self.archive = ArchiveIndex(self.destination)
            if not self.active():
                return False
            plan = DownloadPlan(source, signature, sha, suggestion)
            result, _, _ = commit_download(
                plan, folder / source.name, self.destination, self.groups, self.routes, self.archive,
                create_parents=bool(decision and decision.may_create), origin=self.root,
                origin_kind="微信下载目录", record_as=decision.status if decision else "已细分", active=self.active,
            )
            self.history.record(self.root, key, suggestion, result.path, sha,
                                "已复制" if result.created else "已有副本", suggestion.reason)
            if result.created and self.on_archived is not None:
                self.on_archived(group_name, group, result.path)
            return True



class DownloadChanges(FileSystemEventHandler):
    def __init__(self, wake):
        self.wake = wake

    def on_any_event(self, event):
        if event.event_type in {"created", "modified", "moved", "deleted", "closed"}:
            self.wake.set()


class DownloadMonitor:
    def __init__(
        self, history: ImportHistory, notify, *, settle_seconds=3, scan_seconds=30, on_archived=None,
    ):
        self.history = history
        self.notify = notify
        self.on_archived = on_archived
        self.settle_seconds = settle_seconds
        self.scan_seconds = scan_seconds
        self.paths = None
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name="微信下载监控", daemon=True)

    def configure(self, paths):
        self.paths = paths
        self.wake.set()

    def stop(self):
        self.stopped.set()
        self.wake.set()

    def run(self):
        observer = None
        watched = None
        try:
            while True:
                self.wake.clear()
                if self.stopped.is_set():
                    break
                paths = self.paths
                if paths is None:
                    if observer is not None:
                        observer.stop()
                        observer.join()
                        observer = None
                    watched = None
                    self.wake.wait()
                    continue

                root, destination = paths[:2]
                source = paths[2] if len(paths) > 2 else None
                try:
                    if source is not None and (root.resolve(strict=True) != root or
                                               root.is_relative_to(destination) or destination.is_relative_to(root)):
                        raise ValueError("来源目录已重定向或与资料库重叠。")
                    if watched != paths:
                        from core.download_archive import recover_imports

                        recovery = recover_imports(destination, RouteStore(self.history.database))
                        if recovery["issues"]:
                            self.notify("归档恢复需要核对 · " + recovery["issues"][0])
                        if observer is not None:
                            observer.stop()
                            observer.join()
                            observer = None
                        cutoff, seen = self.history.start(root)
                        observed = {}
                        observer = self.observe(root, recursive=source is None or source.recursive)
                        watched = paths
                    delay, update = self.scan(root, destination, cutoff, seen, observed, paths)
                except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                    delay = self.scan_seconds
                    update = f"自动添加暂时无法检查：{error}"
                if not self.stopped.is_set() and self.paths == paths:
                    self.notify(update)
                self.wake.wait(delay)
        finally:
            if observer is not None:
                observer.stop()
                observer.join()

    def observe(self, root, *, recursive=True):
        watcher = Observer()
        try:
            watcher.schedule(DownloadChanges(self.wake), str(root), recursive=recursive)
            watcher.start()
        except OSError:
            # A missing filesystem notification is covered by the periodic reconciliation.
            watcher.stop()
            return None
        return watcher

    def scan(self, root, destination, cutoff, seen, observed, paths):
        def active():
            return not self.stopped.is_set() and self.paths == paths

        source = paths[2] if len(paths) > 2 else None
        current = snapshot(root, recursive=source is None or source.recursive)
        now = time.monotonic()
        pending = {}
        batch = None
        error_message = ""
        for path, signature in current.items():
            if not active():
                break
            if not (source.accepts(path) if source is not None else path.suffix.lower() in SUPPORTED):
                continue
            try:
                info = path.lstat()
                birth = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
                if max(birth, signature[1]) < cutoff:
                    continue
                key = (str(path.relative_to(root)), *signature, birth)
                if key in seen:
                    continue
                first = observed.get(key, now)
                pending[key] = first
                if now - first < self.settle_seconds:
                    continue
                if batch is None:
                    if source is None:
                        batch = ArchiveBatch(root, destination, self.history, active, self.on_archived)
                    else:
                        from core.local_sources import LocalSourceBatch

                        batch = LocalSourceBatch(source, destination, self.history, active, self.on_archived)
                if batch.process(path, key):
                    seen.add(key)
                    pending.pop(key)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                error_message = f"{path.name}：{error}"
        observed.clear()
        observed.update(pending)
        delay = (3.0 if error_message else 1.0) if pending else self.scan_seconds
        message = f"自动添加已开启 · {root}"
        if error_message:
            message = f"自动添加稍后重试 · {error_message}"
        elif pending:
            message = f"等待 {len(pending)} 个文件写入完成 · {root}"
        return delay, message







