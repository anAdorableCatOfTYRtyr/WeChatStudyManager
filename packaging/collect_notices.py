import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


BUILD_COMPONENTS = (
    "PySide6-Essentials", "shiboken6", "watchdog", "pypdf", "python-docx", "python-pptx",
    "openpyxl", "lxml", "et-xmlfile", "Pillow", "XlsxWriter", "typing_extensions", "PyInstaller",
    "pyinstaller-hooks-contrib", "altgraph", "packaging", "pefile", "pywin32-ctypes", "setuptools",
)


def collect_notices(bundle):
    notices = bundle / "licenses"
    shutil.copytree(Path(__file__).with_name("qt-licenses"), notices / "Qt")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
    shutil.copyfile(Path(__file__).resolve().parents[1] / "assets" / "NotoSansCJK-LICENSE.txt",
                    notices / "NotoSansCJK-LICENSE.txt")
    for name in BUILD_COMPONENTS:
        package = distribution(name)
        target = notices / f"{name}-{package.version}"
        target.mkdir()
        (target / "METADATA.txt").write_text(package.read_text("METADATA"), encoding="utf-8")
        for entry in package.files or ():
            if ".dist-info" not in str(entry):
                continue
            if "licenses" in entry.parts or entry.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                out = target.joinpath(*entry.parts[1:])
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(package.locate_file(entry), out)


def write_zip(bundle, destination):
    with ZipFile(destination, "x", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(bundle.parent))


if __name__ == "__main__":
    bundle, destination = map(Path, sys.argv[1:])
    collect_notices(bundle)
    write_zip(bundle, destination)
