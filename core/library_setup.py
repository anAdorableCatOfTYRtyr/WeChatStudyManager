import sqlite3

from config.settings import GROUP_DATABASE, PROJECT_ROOT
from core.automatic_archive import check_overlap, configured_directory
from core.course_search import initial_keyword_course
from core.subcategory import safe_folder
from database.library_keywords import LibraryKeywords, save_library_keywords
from database.sources import SourceStore, overlaps


def new_library_path(parent, name):
    parent = parent.expanduser().resolve(strict=True)
    folder = safe_folder(parent, name)
    if folder == parent or folder.parent != parent:
        raise ValueError("请输入一个新资料库文件夹的名称。")
    if folder.exists():
        raise ValueError("该目录已存在，可通过「选择目录」使用它。")
    return folder


def initial_library_keywords(name, course=None):
    if course is None:
        course = initial_keyword_course(name, "")
    return LibraryKeywords.from_course(course) if course else None


def create_library(parent, name, course=None, *, database=GROUP_DATABASE, project=PROJECT_ROOT):
    folder = new_library_path(parent, name)
    keywords = initial_library_keywords(folder.name, course)
    try:
        wechat = configured_directory("watch-source.txt", project)
    except (FileNotFoundError, ValueError):
        wechat = None
    if wechat is not None:
        check_overlap(wechat, folder)
    for source in SourceStore(database).list():
        if overlaps(source.root, folder):
            raise ValueError(f"资料库与已登记来源「{source.name}」的目录重叠。")
    folder.mkdir()
    try:
        save_library_keywords(folder, database, keywords)
    except (OSError, sqlite3.Error):
        try:
            folder.rmdir()
        except OSError:
            pass
        raise
    return folder, keywords
