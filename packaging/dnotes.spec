# -*- mode: python ; coding: utf-8 -*-
from importlib.metadata import version
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata
from PyInstaller.utils.win32 import versioninfo as vi
from packaging.version import Version

project = Path(SPECPATH).parent
data_files = collect_data_files("dnotes") + collect_data_files("rapidocr_onnxruntime")
for package in ("dnotes", "rapidocr-onnxruntime", "onnxruntime"):
    data_files += copy_metadata(package)

analysis = Analysis(
    [str(project / "src" / "dnotes" / "main.py")],
    pathex=[str(project / "src")],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=data_files,
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)
# OCR uses OpenCV image operations only. Its optional FFmpeg video backend
# is a separately loaded plugin and is outside the desktop application's scope.
analysis.binaries = [
    entry for entry in analysis.binaries
    if not Path(entry[0]).name.lower().startswith("opencv_videoio_ffmpeg")
]
analysis.datas = [
    entry for entry in analysis.datas
    if not Path(entry[0]).name.lower().startswith("opencv_videoio_ffmpeg")
]
archive = PYZ(analysis.pure)
release = Version(version("dnotes"))
numbers = (release.major, release.minor, release.micro, release.pre[1] if release.pre else 0)
details = vi.VSVersionInfo(
    ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers, flags=2 if release.is_prerelease else 0),
    kids=[
        vi.StringFileInfo([vi.StringTable("040904B0", [
            vi.StringStruct("FileDescription", "Dnotes"),
            vi.StringStruct("ProductName", "Dnotes"),
            vi.StringStruct("OriginalFilename", "Dnotes.exe"),
            vi.StringStruct("FileVersion", str(release)),
            vi.StringStruct("ProductVersion", str(release)),
        ])]),
        vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
    ],
)
executable = EXE(
    archive, analysis.scripts, [], exclude_binaries=True, name="Dnotes",
    icon=str(project / "src" / "dnotes" / "resources" / "Dnotes.ico"),
    version=details,
    debug=False, strip=False, upx=False, console=False,
)
distribution = COLLECT(
    executable, analysis.binaries, analysis.datas, strip=False, upx=False, name="Dnotes",
)
