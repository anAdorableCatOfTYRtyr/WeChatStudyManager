"""Check and export the exact Git index snapshot."""

import argparse
import re
import subprocess
from io import BytesIO
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = {".github", "config", "core", "database", "docs", "packaging", "tests", "ui", "utils"}
TEXT_SUFFIXES = {".cmd", ".md", ".ps1", ".py", ".spec", ".txt", ".vbs", ".yaml", ".yml"}
ROOT_FILES = {".gitignore", ".gitattributes", "LICENSE", "NOTICE"}
ASSETS = {"assets/app.ico", "assets/NotoSansCJKsc-Regular.otf", "assets/NotoSansCJK-LICENSE.txt"}
REQUIRED = {".github/workflows/ci.yml", "README.md", "main.py", "cli_entry.py", "desktop_entry.py",
            "requirements-release.txt", "tests/test_cli.py", "packaging/WeChatStudyManager.spec", *ASSETS}
PRIVATE_NAMES = {"data", "logs", "release", "build", "dist", "__pycache__", ".git", ".venv",
                 "watch-source.txt", "watch-destination.txt"}
PRIVATE_CONTENT = {
    "本机用户目录": re.compile(r"(?i)\b[a-z]:[\\/]+users[\\/]+[\w.-]+"),
    "微信账户目录": re.compile(r"(?i)\b(?:xwechat_files[\\/]|wxid_[a-z0-9]{6,})"),
    "凭据格式": re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|"
                           r"AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def source_files(root):
    inventory = subprocess.run(
        ["git", "ls-files", "--stage", "-z"], cwd=root,
        check=True, capture_output=True, encoding="utf-8",
    ).stdout
    entries = {}
    issues = []
    for entry in inventory.rstrip("\0").split("\0") if inventory else ():
        metadata, relative = entry.split("\t", 1)
        mode, object_id, stage = metadata.split()
        path = PurePosixPath(relative)
        allowed = (relative in ROOT_FILES or relative in ASSETS
                   or (path.suffix.lower() in TEXT_SUFFIXES
                       and (len(path.parts) == 1 or path.parts[0] in SOURCE_DIRS)))
        if (mode not in {"100644", "100755"} or stage != "0" or not allowed
                or any(part.lower() in PRIVATE_NAMES or part.lower().startswith(".env") for part in path.parts)):
            issues.append(f"{relative} · 不在源码发布范围内")
            continue
        entries[relative] = (mode, object_id)
    issues.extend(f"{name} · 缺少发布必需文件" for name in sorted(REQUIRED - entries.keys()))
    if issues:
        raise SystemExit("\n".join(issues))
    return entries


def checked_blobs(root, entries):
    object_ids = "\n".join(object_id for mode, object_id in entries.values()) + "\n"
    result = subprocess.run(
        ["git", "--no-replace-objects", "cat-file", "--batch"], cwd=root,
        input=object_ids.encode("ascii"), check=True, capture_output=True,
    )
    stream = BytesIO(result.stdout)
    files = {}
    issues = []
    for name, (mode, object_id) in entries.items():
        header = stream.readline().split()
        if len(header) != 3 or header[:2] != [object_id.encode("ascii"), b"blob"]:
            raise SystemExit(f"{name} · 无法读取 Git 暂存对象")
        size = int(header[2])
        payload = stream.read(size)
        if len(payload) != size or stream.read(1) != b"\n":
            raise SystemExit(f"{name} · Git 暂存对象不完整")
        if name in ASSETS and not name.endswith(".txt"):
            files[name] = (mode, payload)
            continue
        try:
            content = payload.decode("utf-8-sig")
        except UnicodeDecodeError:
            issues.append(f"{name} · 暂存文件不是有效 UTF-8")
            continue
        for label, pattern in PRIVATE_CONTENT.items():
            if pattern.search(content):
                issues.append(f"{name} · 发现{label}，请人工核对")
        files[name] = (mode, payload)
    if issues:
        raise SystemExit("\n".join(issues))
    return files


def main():
    parser = argparse.ArgumentParser(description="检查 Git 暂存快照，可选择生成仅含源码的 ZIP。")
    parser.add_argument("--output", type=Path, help="新 ZIP 路径。省略时只检查。")
    args = parser.parse_args()
    files = checked_blobs(ROOT, source_files(ROOT))
    if args.output is not None:
        with ZipFile(args.output, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name, (mode, content) in sorted(files.items()):
                item = ZipInfo(f"WeChatStudyManager/{name}")
                item.create_system = 3
                item.external_attr = int(mode, 8) << 16
                archive.writestr(item, content, compress_type=ZIP_DEFLATED, compresslevel=9)
        print(args.output.resolve())
    print(f"已通过源码发布检查 · {len(files)} 个暂存文件")


if __name__ == "__main__":
    main()
