from pathlib import Path


packaging = Path(SPECPATH)
root = packaging.parent
icon = str(root / "assets" / "app.ico")
programs = {
    "desktop_entry": ("WeChatStudyManager", False, "windows-version.txt"),
    "cli_entry": ("WeChatStudyManager-CLI", True, "cli-windows-version.txt"),
}
analysis = Analysis(
    [str(root / f"{entry}.py") for entry in programs],
    pathex=[str(root)],
    datas=[(icon, "assets"), (str(root / "assets" / "NotoSansCJKsc-Regular.otf"), "assets")],
    excludes=["pymupdf", "fitz", "numpy", "cryptography"],
)
modules = PYZ(analysis.pure)
executables = []
for entry, (name, console, version) in programs.items():
    scripts = [script for script in analysis.scripts if script[0] not in programs or script[0] == entry]
    executables.append(EXE(
        modules, scripts, [], exclude_binaries=True, name=name, console=console, upx=False,
        icon=icon, version=str(packaging / version),
    ))
bundle = COLLECT(*executables, analysis.binaries, analysis.datas, name="WeChatStudyManager", upx=False)
