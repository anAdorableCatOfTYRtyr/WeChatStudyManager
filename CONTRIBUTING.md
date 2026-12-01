# 贡献指南

WeChatStudyManager 是在 Windows 上运行的本地学习资料归档工具。核心行为包括保留来源文件、预演后复制、SHA-256 去重、可解释的规则分类和本地搜索。群名来自用户登记。程序使用用户选择的文件和目录。

## 开发环境

使用 Windows x64 和 Python 3.11 或 3.12。以下命令在项目根目录的 PowerShell 中执行。

```powershell
py -3.12 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install --only-binary=:all: -r requirements-release.txt
& $python -m pip check
$env:WSM_DATA_HOME = Join-Path ([IO.Path]::GetTempPath()) ("wsm-dev-" + [guid]::NewGuid().ToString('N'))
& $python -B main.py --cli paths show
& $python -B main.py --gui
```

在练习配置中使用自制样本。打开桌面版时可选「暂不创建」快捷方式。关闭该测试终端后会退出其中的环境变量。

## 从哪里修改

| 区域 | 入口 |
| --- | --- |
| 图形界面、命令行 | [ui/desktop.py](ui/desktop.py) · [cli_entry.py](cli_entry.py) |
| 文件解析、分类和归档 | [core/parser.py](core/parser.py) · [core/subcategory.py](core/subcategory.py) · [core/download_archive.py](core/download_archive.py) |
| 来源、历史和搜索 | [database/sources.py](database/sources.py) · [database/subcategory.py](database/subcategory.py) · [database/library_search.py](database/library_search.py) |
| 数据检查、备份和恢复 | [core/maintenance.py](core/maintenance.py) |
| 测试和发布 | [测试目录](tests) · [build-release.ps1](build-release.ps1) · [Windows CI](.github/workflows/ci.yml) |

## 验证改动

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
& $python -B -m unittest discover -s tests -v
& $python -B packaging/make_source_release.py
```

源码清单检查读取 Git 暂存区快照。在源码 ZIP 中可以运行测试。需要核对可发布清单时，请先将候选源码放进独立 Git 工作目录，将需要发布的文件加入暂存区，再用 `git diff --cached` 检查。

修复问题时，写出可复现输入和预期结果。涉及归档、监控或恢复时，用临时目录测试原件、目标文件和历史的状态。涉及搜索或命令行输出时，覆盖没有匹配结果、非法设置和一次成功操作。涉及桌面窗口、托盘或快捷方式时，另做原生 Windows 验收。

提交说明中列出改动的用户行为和实际跑过的测试。报告问题时可附软件版本、Python 或 EXE 入口、Windows 版本、脱敏错误信息和自制复现样本。安全问题按 [安全报告方式](SECURITY.md) 处理。
