import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from config.settings import PROJECT_ROOT
from core.automatic_archive import configured_directory
from core.library_reclassify import hash_file
from database.groups import load_group_states
from database.sources import SourceStore


PROFILE_FILES = ("watch-source.txt", "watch-destination.txt", "data/groups.sqlite3")
MANIFEST = "manifest.json"
MAX_PROFILE_BYTES = 512 * 1024 * 1024


def database_issues(database):
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        return [state for (state,) in connection.execute("PRAGMA quick_check") if state != "ok"]


def check_profile(project=PROJECT_ROOT, database=None):
    database = project / PROFILE_FILES[-1] if database is None else database
    report = {"sqlite": sqlite3.sqlite_version, "fts5": False, "directories": {}, "groups": {},
              "sources": {}, "issues": []}
    issues = report["issues"]
    with closing(sqlite3.connect(":memory:")) as connection:
        try:
            connection.execute("CREATE VIRTUAL TABLE probe USING fts5(value, tokenize='trigram')")
            report["fts5"] = True
        except sqlite3.Error as error:
            issues.append(f"全文索引不可用 · {error}")
    for key, name in (("archive", "watch-destination.txt"), ("wechat", "watch-source.txt")):
        try:
            folder = configured_directory(name, project)
            report["directories"][key] = str(folder) if folder is not None else None
        except (OSError, ValueError) as error:
            issues.append(f"目录无法使用 · {name} · {error}")
    if not database.exists():
        return report
    try:
        failures = database_issues(database)
    except (OSError, sqlite3.Error) as error:
        failures = [str(error)]
    if failures:
        issues.extend(f"数据库检查 · {state}" for state in failures)
        return report
    try:
        for name, (folder, state) in load_group_states(database).items():
            report["groups"][name] = {"folder": str(folder), "state": state}
            if state == "active" and not folder.is_dir():
                issues.append(f"学习群目录不可用 · {name}")
    except (OSError, sqlite3.Error, ValueError, TypeError) as error:
        issues.append(f"学习群设置无法读取 · {error}")
    try:
        for source in SourceStore(database).list():
            report["sources"][source.name] = {"folder": str(source.root), "enabled": source.enabled}
            if source.enabled and (not source.root.is_dir() or source.root.resolve() != source.root):
                issues.append(f"资料来源目录不可用或已重定向 · {source.name}")
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError) as error:
        issues.append(f"资料来源设置无法读取 · {error}")
    return report


def backup_profile(target, project=PROJECT_ROOT, database=None):
    database = project / PROFILE_FILES[-1] if database is None else database
    target = target.expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise ValueError("请选择尚不存在的备份文件名。")
    with TemporaryDirectory(prefix=".wsm-backup-", dir=target.parent) as temporary:
        staging = Path(temporary)
        sources = {}
        for name in PROFILE_FILES[:2]:
            path = project / name
            if path.is_file():
                saved = staging / name
                shutil.copyfile(path, saved)
                sources[name] = saved
        if database.is_file():
            saved = staging / "profile.sqlite3"
            with (
                closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as original,
                closing(sqlite3.connect(saved)) as copy,
            ):
                original.backup(copy)
            if database_issues(saved):
                raise ValueError("当前 SQLite 数据库无法通过一致性检查。")
            sources[PROFILE_FILES[-1]] = saved
        if not sources:
            raise ValueError("当前配置没有可备份的数据。")
        if sum(path.stat().st_size for path in sources.values()) > MAX_PROFILE_BYTES:
            raise ValueError("配置备份超过 512 MB。")
        metadata = {"version": 1, "sha256": {name: hash_file(path) for name, path in sources.items()}}
        package = staging / "profile.zip"
        with ZipFile(package, "x", compression=ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST, json.dumps(metadata, ensure_ascii=False))
            for name, path in sources.items():
                archive.write(path, name)
        if os.name == "nt":
            package.rename(target)
        else:
            os.link(package, target)
    return list(sources)


def restore_profile(package, target):
    package = package.expanduser().resolve(strict=True)
    target = target.expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise ValueError("请选择一个尚不存在的恢复目录。")
    with ZipFile(package) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or MANIFEST not in names or set(names) - {MANIFEST, *PROFILE_FILES}:
            raise ValueError("配置备份的文件清单无效。")
        payload_bytes = sum(info.file_size for info in archive.infolist() if info.filename != MANIFEST)
        if archive.getinfo(MANIFEST).file_size > 4096 or payload_bytes > MAX_PROFILE_BYTES:
            raise ValueError("配置备份超过允许体积。")
        metadata = json.loads(archive.read(MANIFEST))
        if not isinstance(metadata, dict):
            raise ValueError("配置备份的说明文件无效。")
        checksums = metadata.get("sha256")
        if metadata.get("version") != 1 or not isinstance(checksums, dict) or not checksums:
            raise ValueError("配置备份版本或校验清单无效。")
        if set(checksums) != set(names) - {MANIFEST}:
            raise ValueError("配置备份版本或校验清单无效。")
        with TemporaryDirectory(prefix=".wsm-restore-", dir=target.parent) as temporary:
            staged = Path(temporary) / "profile"
            staged.mkdir()
            for name, checksum in checksums.items():
                output = staged / name
                output.parent.mkdir(exist_ok=True)
                with archive.open(name) as source, output.open("xb") as file:
                    shutil.copyfileobj(source, file)
                if hash_file(output) != checksum:
                    raise ValueError(f"配置文件的 SHA-256 校验失败 · {name}")
            database = staged / PROFILE_FILES[-1]
            if database.is_file() and database_issues(database):
                raise ValueError("备份中的 SQLite 数据库无法通过一致性检查。")
            staged.rename(target)
    return list(checksums)
