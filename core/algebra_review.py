import os
import re
from itertools import islice
from pathlib import Path
from unicodedata import normalize


FOLDERS = {"1": "01_讲义与课件", "2": "02_笔记"}
CANDIDATE = re.compile(r"高等代数|高代|线性代数|线代|讲义|笔记|手写|^note\s*\d|^第.+讲", re.I)
TOPICS = ("线性方程组", "向量空间", "标准正交基", "最小二乘法", "矩阵的转置")
OTHER_COURSE = re.compile(r"高等数学|高数")


def assess(path: Path) -> tuple[bool, str | None, str]:
    if path.suffix.lower() != ".pdf" or OTHER_COURSE.search(path.stem):
        return False, None, ""
    named = bool(CANDIDATE.search(path.stem))
    try:
        from pypdf import PdfReader

        with path.open("rb") as file:
            pages = list(islice(PdfReader(file).pages, 2))
            texts = [normalize("NFKC", page.extract_text() or "").strip() for page in pages]
            with_images = [bool(page.images) for page in pages]
    except Exception:
        return named, None, "当前无法分析 PDF 页面，请预览确认。"

    relevant = named or any(term in "".join(texts).replace(" ", "") for term in TOPICS)
    if not relevant:
        return False, None, ""
    if texts and len(texts[0]) >= 120 and not with_images[0]:
        return True, "1", "首页有排版文字层，建议讲义。"
    if len(pages) == 2 and all(with_images) and re.search("手写|笔记", path.stem):
        return True, "2", "前两页含图像，文件名也提示手写笔记。"
    return True, None, "页面特征不足以区分扫描讲义和笔记，请预览确认。"


def choose_target(path: Path, destination: Path, suggestion: str | None, reason: str) -> Path | None:
    print(f"待确认高等代数候选：{path.name}。{reason}")
    if suggestion is not None:
        print(f"建议选 {suggestion}（{FOLDERS[suggestion]}）。")
    while True:
        choice = input("1 讲义  2 笔记  p 预览原件  0 放在目标顶层  回车跳过：").strip().lower()
        if not choice:
            return None
        if choice == "0":
            return destination / path.name
        if choice == "p":
            try:
                os.startfile(path)
            except OSError as error:
                print(f"无法打开预览：{error}")
            continue
        if choice in FOLDERS:
            folder = destination / "高等代数" / FOLDERS[choice]
            if folder.is_dir() and folder.resolve().is_relative_to(destination):
                return folder / path.name
            print(f"目标子目录不可用：{folder}")
        else:
            print("请输入 1、2、p、0，或直接回车。")
