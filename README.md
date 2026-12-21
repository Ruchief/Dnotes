<p align="center">
  <img src="docs/branding/Dnotes.png" width="84" alt="Dnotes">
</p>

<h1 align="center">Dnotes</h1>

<p align="center"><strong>简体中文</strong> · <a href="README.en.md">English</a></p>

<p align="center">Windows 离线画布笔记 · 截图识字 · 置顶便签</p>

<p align="center">
  <a href="https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-setup.exe">下载 1.0 安装版</a> ·
  <a href="https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-portable.zip">便携版 ZIP</a> ·
  <a href="docs/USER_GUIDE.md">使用与备份</a> ·
  <a href="docs/CHANGELOG.md">更新记录</a>
</p>

Dnotes 把截图、文字、表格和代码放在同一张可以缩放的画布上。比如排查程序报错时，你可以截下错误提示，让本地 OCR 提取文字，在旁边记下解决方法。下次按 **Ctrl+F** 搜索报错关键词，就能找到原图。

![Dnotes 完整窗口，示例笔记把骑行记录、SQL 代码和出发清单放在同一张画布上](docs/screenshots/canvas.png)

## 开始使用

适用于 **Windows 10 / 11 x64**。安装版和便携版均包含运行环境与 OCR 模型，无需另外安装 Python。应用运行时无需账号或网络，不收集遥测数据。

| 版本 | 使用方式 | 笔记位置 |
| --- | --- | --- |
| [安装版](https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-setup.exe) | 运行安装程序，可选桌面快捷方式 | `%LOCALAPPDATA%\Dnotes` |
| [便携版](https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-portable.zip) | 完整解压后运行 `Dnotes.exe` | 程序旁的 `data` 文件夹 |

**下载提示**　1.0 暂未进行代码签名。可用 PowerShell 的 `Get-FileHash` 对照 [SHA-256 清单](https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/SHA256SUMS.txt)。干净断网 Windows 10/11 的安装与卸载、出站连接监测、真实混合 DPI 双屏截图仍待验证。详见 [1.0 发布说明](https://github.com/Ruchief/Dnotes/releases/tag/v1.0.0)。

## 在一张画布上工作

- **收集资料**　双击空白处输入文字，直接粘贴图片或 Excel 单元格。按 Ctrl+Alt+1 截取区域，右键图片可识别文字并生成可编辑的文字块。
- **整理内容**　框选多个内容块一起拖动。切换到网格吸附或自动排版，切回自由布局时保留原来的坐标。按 Ctrl+滚轮缩放，按住中键平移。
- **记录代码**　插入 Python 或 SQL 代码块，保留缩进并显示语法高亮。代码只用于展示，不会执行。
- **随手记事**　把页签拖出窗口，切换到便签模式并置顶。右键选择「勾选框列表」，点击行首方框即可完成待办。
- **查找和分享**　Ctrl+F 搜索标题、正文、表格、代码及已识别的图片文字。导出 `.dnotes` 可保留布局、图片和识别结果，也可以导出 PNG、PDF 或 TXT。

## 数据与备份

笔记保存在本机，默认未加密。Dnotes 会自动保存，按 Ctrl+S 可立即保存，内容或布局有变化时才新增历史版本。升级或换机前，请按[备份与恢复说明](docs/USER_GUIDE.md#备份与恢复)备份整个笔记库。仅复制正在使用的 `notes.db` 可能漏掉最近的编辑和图片。

## 从源码运行

在 Windows x64 上安装 Git 和 uv，然后在 PowerShell 中运行以下命令。首次准备 Python 和依赖需要访问软件源，或提前准备好本地缓存。

```powershell
git clone https://github.com/Ruchief/Dnotes.git
Set-Location Dnotes
uv python install 3.12.16
uv sync --locked --group packaging
uv run --locked --group packaging dnotes --data-dir .\build\demo
```

### 测试与构建

在 Windows 交互桌面运行测试。构建脚本使用项目目录中的 uv 缓存，先将依赖同步到对应的位置。

```powershell
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$PWD\.uv-python"
uv sync --locked --group packaging
uv run --locked --group packaging python -m pytest -q
.\packaging\build.ps1 -PortableOnly
```

如需同时生成安装版，安装 Inno Setup 6 并执行 `build.ps1 -CompilerPath`，传入本机 `ISCC.exe` 的完整路径。输出位于 `dist` 下按版本和时间创建的目录。

| 路径 | 内容 |
| --- | --- |
| [src/dnotes](src/dnotes) | PySide6 界面与画布、文档模型、SQLite 存储、截图和 OCR |
| [tests](tests) | GUI 交互、存储、笔记交换与恢复测试 |
| [packaging](packaging) | PyInstaller 构建、Inno Setup 安装脚本与[第三方声明](packaging/THIRD_PARTY.md) |
| [docs](docs) | [产品需求](docs/Dnotes_PRD.md)、[技术设计](docs/Dnotes_TDD.md)及用户文档 |

反馈问题时，请在 [Issues](https://github.com/Ruchief/Dnotes/issues) 附上系统版本、显示缩放比例和复现步骤。请先移除截图中的私人信息。
