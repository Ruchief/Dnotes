<p align="center">
  <img src="docs/branding/Dnotes.png" width="84" alt="Dnotes">
</p>

<h1 align="center">Dnotes</h1>

<p align="center"><a href="README.md">简体中文</a> · <strong>English</strong></p>

<p align="center">Offline canvas notes for Windows · Searchable screenshots · Always-on-top sticky notes</p>

<p align="center">
  <a href="https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-setup.exe">Download the 1.0 installer</a> ·
  <a href="https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-portable.zip">Portable ZIP</a> ·
  <a href="docs/USER_GUIDE.md">User guide (Chinese)</a> ·
  <a href="docs/CHANGELOG.md">Changelog (Chinese)</a>
</p>

Dnotes puts screenshots, text, tables, and code on one zoomable canvas. When you're troubleshooting a bug, capture the error message, run optical character recognition (OCR) locally, and write the fix beside the screenshot. The next time you see that error, press **Ctrl+F** and search for a few words to find the original image.

![Dnotes with a cycling log, a SQL query, and a pre-ride checklist on the same canvas](docs/screenshots/canvas.png)

## Get started

Dnotes runs on **Windows 10 and 11 (x64)**. Both downloads include the Python runtime and OCR models. The app works offline without an account and collects no telemetry. The interface is in Simplified Chinese.

| Edition | How to start | Default location for notes |
| --- | --- | --- |
| [Installer](https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-setup.exe) | Run the installer. You can add desktop shortcuts during setup. | `%LOCALAPPDATA%\Dnotes` |
| [Portable ZIP](https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/Dnotes-1.0.0-windows-x64-portable.zip) | Extract the entire archive to a writable folder and run `Dnotes.exe`. | The `data` folder next to `Dnotes.exe` |

**Before you install**

Version 1.0 is unsigned. Use PowerShell's `Get-FileHash` to compare your download with the [SHA-256 checksums](https://github.com/Ruchief/Dnotes/releases/download/v1.0.0/SHA256SUMS.txt). Pending checks include installation and removal on clean, offline Windows 10 and 11 systems, outbound network monitoring, and screen capture on two physical displays with different scaling settings. See the [1.0 release notes (Chinese)](https://github.com/Ruchief/Dnotes/releases/tag/v1.0.0).

## Work on the canvas

- **Collect material.** Double-click an empty area to type, or paste an image or a range of Excel cells. Press Ctrl+Alt+1 to capture a region. Right-click an image to recognize text and turn it into an editable text block.
- **Arrange blocks.** Drag a selection box around several blocks to move them together. Snap blocks to a grid or switch to automatic layout. Returning to free layout restores your original positions. Hold Ctrl and scroll to zoom, or drag with the middle mouse button to pan.
- **Keep code snippets.** Python and SQL blocks preserve indentation and highlight syntax. Dnotes displays code without running it.
- **Keep a checklist in view.** Drag a tab out into its own window, switch to sticky note mode (便签模式), and pin it on top (置顶). Right-click selected text and choose 勾选框列表 to create a checklist. Click a box to mark an item as done.
- **Find and share notes.** Ctrl+F searches titles, text, tables, code, and text recognized in images. Export a `.dnotes` file to preserve the layout, images, and OCR results. You can also export PNG, PDF, or TXT files.

## Storage and backups

Dnotes stores notes locally, unencrypted by default. It saves automatically. Press Ctrl+S to save immediately. Dnotes adds a history entry only when the content or layout has changed since the last version.

Before upgrading or moving to another computer, back up the entire library. Close Dnotes and copy the whole data folder, or follow the [backup and restore guide (Chinese)](docs/USER_GUIDE.md#备份与恢复). Copying only `notes.db` while the app is running can leave out recent edits and images.

## Run from source

Install Git and uv on Windows x64, then run the following commands in PowerShell. Setting up Python and dependencies for the first time requires access to package sources or a populated local cache.

```powershell
git clone https://github.com/Ruchief/Dnotes.git
Set-Location Dnotes
uv python install 3.12.16
uv sync --locked --group packaging
uv run --locked --group packaging dnotes --data-dir .\build\demo
```

### Test and build

Run the tests in an interactive Windows desktop session. The build script uses a project-local uv cache. Set the paths below before syncing dependencies for the build.

```powershell
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$PWD\.uv-python"
uv sync --locked --group packaging
uv run --locked --group packaging python -m pytest -q
.\packaging\build.ps1 -PortableOnly
```

To build both editions, install Inno Setup 6 and run `.\packaging\build.ps1` with `-CompilerPath` followed by the full path to `ISCC.exe`. The script writes the packages to a folder under `dist` named for the version and build time.

| Path | Contents |
| --- | --- |
| [src/dnotes](src/dnotes) | PySide6 interface and canvas, document model, SQLite storage, screen capture, and OCR |
| [tests](tests) | Tests for desktop interactions, storage, note import and export, and recovery |
| [packaging](packaging) | PyInstaller configuration, Inno Setup scripts, and [third-party notices (Chinese)](packaging/THIRD_PARTY.md) |
| [docs](docs) | [Product requirements](docs/Dnotes_PRD.md), [technical design](docs/Dnotes_TDD.md), and user documentation in Chinese |

To report a bug, [open an issue](https://github.com/Ruchief/Dnotes/issues) with your Windows version, display scaling, and steps to reproduce the problem. Remove private information from screenshots before posting.
