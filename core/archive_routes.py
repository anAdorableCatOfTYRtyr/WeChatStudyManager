import ntpath
import os
import re
from pathlib import Path, PureWindowsPath
from unicodedata import normalize


XIGAI_COURSE = "习近平新时代中国特色社会主义思想概论"
XIGAI_TOPICS = {
    "1": "导论",
    "2": "新时代坚持和发展中国特色社会主义",
    "3": "以中国式现代化全面推进中华民族伟大复兴",
    "4": "坚持党的全面领导与全面从严治党",
    "5": "全面深化改革开放",
    "6": "推动高质量发展与教育、科技、人才战略",
    "7": "发展全过程人民民主与全面依法治国",
    "8": "建设社会主义文化强国",
    "9": "以保障和改善民生为重点加强社会建设",
}


MATH_SECTIONS = {
    "01_课件": ("课件", "幻灯片"),
    "02_习题课与作业": ("习题", "作业", "补测", "期中", "期末", "试题", "试卷"),
    "03_教材与参考书": ("教材", "参考书"),
}
ALGEBRA_SECTIONS = ("01_讲义与课件", "02_笔记")
GENERAL_SECTIONS = ("01_课件", "02_习题课与作业", "03_笔记", "04_教材与参考书")
TOPIC_NUMERALS = "一二三四五六七八九"


def matches_xigai_topic(name: str) -> bool:
    match = re.search(r"专题\s*([1-9一二三四五六七八九])\s*[:_、-]?\s*(.+)$", name)
    if not match:
        return False
    number, title = match.groups()
    number = str(TOPIC_NUMERALS.index(number) + 1) if number in TOPIC_NUMERALS else number
    return re.sub(r"\s*\(\d+\)$", "", title).strip() == XIGAI_TOPICS[number]


def course_names(name: str) -> list[str]:
    name = normalize("NFKC", name).casefold()
    patterns = {
        XIGAI_COURSE: r"习近平新时代中国特色社会主义思想概论|习概",
        "高等数学": r"高等数学|高数",
        "高等代数": r"高等代数|高代|线性代数|线代",
        "C++": r"c\+\+",
        "2025年课件（C部分）": r"c部分|c语言|(?<![a-z0-9])c programming",
    }
    return [course for course, pattern in patterns.items() if re.search(pattern, name)]


def windows_reserved_name(name: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def group_folder_template(group_name: str) -> tuple[str, tuple[Path, ...]]:
    """Return the course folder name and relative children without touching the disk."""
    name = group_name.strip()
    if not name:
        raise ValueError("请输入微信群名。")
    matches = course_names(name)
    if len(matches) == 1:
        folder, = matches
    else:
        folder = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(". ")[:100].rstrip(". ")
        if not folder or windows_reserved_name(folder):
            folder = "学习群_" + folder

    if folder == "高等数学":
        sections = tuple(MATH_SECTIONS)
    elif folder == "高等代数":
        sections = ALGEBRA_SECTIONS
    elif folder == XIGAI_COURSE:
        return folder, tuple(
            Path("01_专题资料") / f"专题{number}_{topic}" for number, topic in XIGAI_TOPICS.items()
        )
    elif folder in {"C++", "2025年课件（C部分）"}:
        sections = ("01_课件", "02_习题课与作业", "03_实验与代码", "04_教材与参考书")
    else:
        sections = GENERAL_SECTIONS
    return folder, tuple(Path(section) for section in sections)


def suggest_folder(path: Path, destination: Path) -> Path:
    name = normalize("NFKC", path.stem).casefold()
    courses = course_names(name)
    math_slides = path.suffix.lower() in {".pdf", ".ppt", ".pptx"} and bool(
        re.fullmatch(r"(?:4[._．-]1\s*)?微分中值定理(?:\s*\(\d+\))?", name)
    )
    inferred = {
        "高等数学": math_slides,
        XIGAI_COURSE: matches_xigai_topic(name),
        "C++": path.suffix.lower() in {".cpp", ".cxx", ".cc", ".hpp"},
        "2025年课件（C部分）": path.suffix.lower() == ".c",
    }
    courses.extend(course for course, match in inferred.items() if match and course not in courses)
    if len(courses) != 1:
        return destination
    folder = destination / courses[0]
    if courses[0] == "高等数学":
        matched = [sub for sub, words in MATH_SECTIONS.items() if any(word in name for word in words)]
        if math_slides and "01_课件" not in matched:
            matched.append("01_课件")
        if len(matched) == 1:
            child = folder / matched[0]
            if usable_folder(child, destination):
                return child
    return folder if usable_folder(folder, destination) else destination


def deepest_matching_folder(
    path: Path, folder: Path, destination: Path, *, evidence: str = "",
) -> Path | None:
    """Descend only while one existing child matches the available classification evidence."""
    def compact(value):
        return re.sub(r"[\s_\-]+", "", normalize("NFKC", value).casefold())

    name = "、".join(filter(None, (compact(path.stem), compact(evidence))))
    for number, chinese in enumerate(TOPIC_NUMERALS, 1):
        name = re.sub(rf"专题{chinese}(?![一二三四五六七八九十百零〇\d])", f"专题{number}", name)
    aliases = {
        "讲义与课件": ("讲义", "课件", "幻灯片"),
        "笔记": ("笔记", "手写"),
        "专题资料": ("专题", *XIGAI_TOPICS.values()),
        "实验与代码": ("实验", "代码", "源程序"),
        "习题课与作业": ("习题", "作业", "补测", "期中", "期末", "试题", "试卷"),
        "教材与参考书": ("教材", "参考书"),
    }
    while usable_folder(folder, destination):
        children = [
            child for child in folder.iterdir()
            if usable_folder(child, destination) and child.resolve(strict=True) == child
        ]
        if not children:
            return folder
        matches = []
        for child in children:
            title = compact(re.sub(r"^\d+[._、\s-]+", "", child.name))
            topic = re.fullmatch(r"专题([1-9])(.+)", title)
            topic_match = topic and (
                re.search(rf"专题{topic[1]}(?!\d)", name)
                or (topic[1] != "1" and topic[2] in name)
            )
            code_match = title == "实验与代码" and path.suffix.lower() in {".c", ".cpp", ".cxx", ".cc", ".h", ".hpp"}
            if title and (
                topic_match or code_match
                or any(word in name for word in (title, *aliases.get(title, ())))
                or (title == "笔记" and re.fullmatch(r"note\d+", compact(path.stem)))
            ):
                matches.append(child)
        if len(matches) != 1:
            return None
        folder = matches[0]
    return None


def usable_folder(folder: Path, destination: Path) -> bool:
    try:
        return folder.is_dir() and folder.resolve(strict=True).is_relative_to(destination)
    except (OSError, RuntimeError):
        return False


def preview(path: Path) -> None:
    try:
        os.startfile(path)
    except OSError as error:
        print(f"无法打开预览：{error}")


def available_folders(destination: Path) -> list[Path]:
    folders = [destination]
    pending = [destination]
    while pending:
        directory = pending.pop()
        try:
            children = sorted(directory.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            continue
        for child in children:
            try:
                # Skip aliases to avoid loops or presenting paths outside the archive.
                if child.resolve(strict=True) != child or not usable_folder(child, destination):
                    continue
            except (OSError, RuntimeError):
                continue
            folders.append(child)
            pending.append(child)
    return folders


def pick_folder(destination: Path) -> Path | None:
    folders = available_folders(destination)
    for number, folder in enumerate(folders, 1):
        label = "目标顶层" if folder == destination else folder.relative_to(destination)
        print(f"{number}. {label}")
    choices = {str(number): folder for number, folder in enumerate(folders, 1)}
    while True:
        choice = input("输入目录编号，或直接回车返回：").strip()
        if not choice:
            return None
        if choice in choices:
            return choices[choice]
        print("该编号无对应目录。")
