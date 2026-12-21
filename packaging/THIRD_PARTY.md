# Dnotes 第三方声明

- Windows 发行包使用 CPython、Qt 6.8.3、PySide6 与 Shiboken6 的动态库。组件清单见同目录的 `runtime-components.txt`。Qt for Python 社区发行包上游提供 LGPLv3/GPLv3 许可，许可正文随包提供。Qt 部分对应源码和许可可从上游取得。[Qt 6.8.3 源码](https://download.qt.io/archive/qt/6.8/6.8.3/single/) [PySide6 6.8.3 源码](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/) [Qt for Python 许可证](https://doc.qt.io/qtforpython-6.8/licenses.html)
- RapidOCR 软件部分由 RapidOCR Authors 提供，采用 Apache-2.0。发行包中的 PP-OCRv4 检测、识别以及 PP-OCR 文字方向分类模型来自官方 PaddleOCR 系列，由 RapidOCR 转换为 ONNX。模型权重版权归百度和相关 PaddleOCR 权利人，采用 Apache-2.0。Dnotes 使用 wheel 随附的模型，未修改其权重，识别词表嵌在识别模型内。具体文件和 SHA-256 见安装目录中 `_internal/dnotes/resources/ocr_models/manifest.json`。[模型来源及许可](https://github.com/RapidAI/RapidOCR/blob/main/python/MODEL_LICENSES.md) [PaddleOCR 许可证](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE)
- ONNX Runtime CPU 的 MIT 许可证和第三方声明随运行库附带。OpenCV、NumPy、Pillow 及其他依赖的 wheel 附带声明保留在本目录的相应组件子目录。[ONNX Runtime](https://github.com/microsoft/onnxruntime)
- PyInstaller 仅作构建工具。发行包包含其引导程序，相关许可证和例外条款随包提供。[PyInstaller 许可证](https://pyinstaller.org/en/stable/license.html)
