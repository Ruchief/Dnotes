# Dnotes 软件技术设计文档（TDD）
版本 1.0 · 2026-12-14 · 对应 Dnotes PRD 1.0

## 1. 架构约束与技术选型
采用单进程桌面 GUI、后台任务与本地持久化架构；OCR 可独立工作进程隔离。Windows 10/11 x64 为建议首发目标。Python 3.12、PySide6、SQLite、RapidOCR、ONNX Runtime CPU、Pillow、PyInstaller 为候选基线；具体版本须在 Windows 原型通过后锁定，不直接使用无上限 latest。安装器建议 Inno Setup。无需 Web 服务、浏览器运行时或 GPU。

Qt Graphics View 提供场景、坐标映射和对象绘制；QTextDocument 提供富文本；QUndoStack 管理文档级命令；QImage 用于后台图像数据，QPixmap 与图形对象仅在 GUI 线程创建。SQLite 使用 Python sqlite3。OCR 模型权重及字典预先随离线发行包提供，禁止运行时自动下载。

## 2. 分层架构与目录
数据流：窗口/工具栏 → CanvasController → DocumentModel / CommandStack → Repository → SQLite 与资源目录。OCR、截图、导出通过服务接口返回结果，由控制器创建或更新对象；服务不得直接修改场景或数据库业务状态。DocumentModel 为内容与坐标的唯一运行时事实来源，QGraphicsItem 为视图投影。

```text
Dnotes/
  pyproject.toml / requirements.lock
  src/dnotes/
    main.py, bootstrap.py, config.py
    ui/          main_window.py, toolbar.py, tabs.py, settings.py
    canvas/      view.py, scene.py, controller.py, selection.py
    blocks/      base.py, text.py, image.py, code.py, table.py
    domain/      document.py, block.py, commands.py, layout.py
    storage/     repository.py, schema.py, migrations/, assets.py
    services/    capture.py, clipboard.py, autosave.py, history.py
                 ocr.py, search.py, export.py, model_provider.py
    platform/    windows_capture.py, hotkeys.py, paths.py
    resources/   icons/, ocr_models/
  tests/         unit/, integration/, gui/, fixtures/
  packaging/     dnotes.spec, installer.iss
  docs/          PRD.md, TDD.md
```

依赖方向：ui/canvas → domain；storage/services 实现 domain 所需接口；domain 不导入 Qt 控件、数据库或 OCR 库。启动层注入依赖，便于单元测试。禁止模块循环依赖及跨模块直接操作全局变量。

## 3. 核心类与接口契约
| 类 / 接口 | 职责与主要方法 |
|---|---|
| MainWindow | set_mode(mode), set_topmost(bool), set_opacity(float) |
| DocumentModel | add_block, update_block, remove_block, snapshot；维护 revision |
| CanvasController | paste, select_rect, move_selection, switch_layout, dispatch(command) |
| CanvasView / Scene | 坐标转换、绘制、输入事件、选择投影 |
| BlockItem | bind(block), render(), begin_edit(), commit_edit() |
| LayoutEngine | snap_delta(), auto_layout(blocks, order, width) |
| CommandStack | push, undo, redo；每笔记独立 |
| NoteRepository | load_note, save_snapshot, list_notes, move_note |
| AssetStore | put(bytes), open(hash), collect_unreferenced() |
| CaptureService | capture(mode, target) → CaptureResult |
| OcrService | submit(asset_id), cancel(job_id), result/error signals |
| ExportService | export(snapshot, format, scope, destination) |
| ModelProvider | capabilities(), analyze_image()；当前仅禁用实现 |

接口异常统一为 DnotesError(code, message, recoverable)，GUI 显示可操作错误。后台结果包含 note_id、block_id、asset_hash、revision 或任务 ID；目标已删除或图片已替换时丢弃过期结果。

## 4. 数据模型与 SQLite 设计
使用 UUID 字符串主键、UTC ISO 8601 时间、逻辑像素 REAL 坐标。内容 JSON 有 schema_version，禁止 pickle 反序列化外部数据。所有几何值须有限且宽高为正；限制异常大坐标和资源尺寸。

| 表 | 字段及约束 |
|---|---|
| folders | id PK, parent_id FK nullable, name, sort_order, deleted_at |
| notes | id PK, folder_id FK, title, revision, layout_mode, created_at, updated_at, deleted_at |
| blocks | id PK, note_id FK, type, payload_json, asset_hash FK nullable, z_index, updated_at |
| placements | block_id FK, mode, x, y, width, height, order_index；联合 PK(block_id, mode) |
| assets | hash PK, relative_path UNIQUE, mime, bytes, pixel_w, pixel_h |
| ocr_results | asset_hash FK, engine_version, model_hash, status, text, boxes_json, updated_at；联合 PK(asset_hash, engine_version, model_hash) |
| revisions | id PK, note_id FK, revision, snapshot_json, created_at, reason |
| revision_assets | revision_id FK, asset_hash FK；联合 PK |
| settings | key PK, value_json |

索引：notes(folder_id, deleted_at)、blocks(note_id)、revisions(note_id, created_at)、placements(mode, block_id)。外键开启；笔记硬删除时级联块和布局，资源不直接级联删除。文件夹移动需检查祖先链防止循环。资源使用 SHA-256 去重，历史引用通过 revision_assets 保留。

payload 示例：text={html, plain_text}；image={alt, display_mode}；code={language, text}；table={rows: [[cell,...]], column_widths}。富文本 HTML 使用 Qt 支持的安全子集，过滤外部链接资源、脚本及远程图片；纯文本从文档重新提取，避免搜索索引失配。

数据库启用 foreign_keys=ON、WAL、busy_timeout=5000，建议 synchronous=FULL 优先保障耐久性。使用单写入队列，每线程独立连接；保存事务更新块、布局、搜索索引及 notes.revision，失败回滚。PRAGMA user_version 管理迁移，升级前用 SQLite backup API 备份；失败停止写入并提示恢复，禁止直接覆盖旧库。

## 5. 画布引擎与事件状态机（FR03–05、07–08）
QGraphicsView 使用 mapToScene 转换鼠标位置，QGraphicsScene 按需扩展 sceneRect，避免真实无限范围导致滚动条溢出。建议坐标上限 ±10^7 逻辑像素，接近边界时提示；缩放锚定鼠标位置，平移不改变对象坐标。场景索引与视口更新策略由 1000 块基准测试决定。

状态：Idle → Selecting / Dragging / Editing / Panning / Capturing；鼠标释放提交命令并回到 Idle，Esc 回滚未提交拖动或取消操作。编辑时禁用画布拖动；空格平移仅在非文本编辑状态生效。选择边界使用 sceneBoundingRect 相交测试，隐藏对象不选；选择集合由 block_id 维护。组合是可选持久元数据，首版不依赖 QGraphicsItemGroup 重设父子坐标。

群组拖动开始时记录所有选中块坐标和整体包围盒；移动过程中仅更新预览；结束时以统一 delta 写入 MoveBlocksCommand。网格吸附以整体左上角 a 为锚：delta_snap = round((a + delta)/g)*g - a（逐轴计算），禁止逐块吸附。撤销恢复所有旧坐标；重做使用已记录新坐标，不重新计算。

文字块采用 QGraphicsTextItem/QTextDocument；双击进入编辑，失焦或 Ctrl+Enter 提交，Esc 取消本次编辑。代码块使用等宽编辑器及可选 QSyntaxHighlighter；表格采用自绘显示、按需打开单元格编辑器，避免每个单元格永久创建 QWidget。图片使用 QGraphicsPixmapItem 显示缩略图，原始文件用于导出和 OCR。调整尺寸时图片默认等比，文字块宽度变化触发重新换行。

## 6. 布局算法
placements.mode 仅存 free 与 auto；grid 为 free 的交互策略，不额外复制坐标。自动布局以 order_index、创建时序及 UUID 作为稳定排序依据，首次由自由布局按 y/x 排序初始化。建议列宽 320、间距 16、布局参考宽度 1024 逻辑像素，均可配置；不随窗口大小自动改变参考宽度。

算法：按顺序逐块测量自然高度；计算列数 max(1, floor((W+gap)/(column_width+gap)))；每行填入最多列数的块，行高取最大高度，下一行 y 增加行高及间距。超宽表格可独占一行，图片等比缩放；不裁切文本。拖动自动模式对象改变 order_index，重排后以一个命令提交。自由布局坐标不变。

新增块在 free 视口附近生成位置并追加 auto 顺序；删除同步移除两套 placement。切换布局只更新当前 mode，内容共享。保存 auto 参考宽度、顺序和计算结果；内容变更触发重排。单元测试验证不重叠、顺序稳定、模式往返不损失 free 坐标。

## 7. 截图、剪贴板与 Windows 适配（FR09–10）
CaptureService 状态：prepare → hide → capture → select → commit/cancel → restore。隐藏窗口后等待桌面重绘，避免截入自身；finally 恢复窗口可见性、置顶、透明度和焦点。区域截图用每屏冻结图像与透明覆盖层；跨屏选区按各屏逻辑坐标交集裁剪并映射到物理像素，再按明确输出比例拼合。不得用单一 devicePixelRatio 处理全部显示器。

Windows 窗口截图建议枚举可见顶层窗口，使用 DWM 窗口边界与屏幕抓取；最小化、遮挡及保护内容不保证完整，失败提示。若后续需要无遮挡窗口捕获，再评估 Windows Graphics Capture。全屏支持当前屏或全部屏；多 DPI、负坐标、显示器拔插为必测场景。

QClipboard 按编辑状态分流：文字编辑器优先粘贴安全 HTML/纯文本；画布优先识别 Dnotes 自定义 MIME（内部块复制），其次图片、TSV 表格、文本、受支持本地文件。复制多块保留相对坐标，粘贴生成新 UUID。限制图片解码尺寸，拒绝未知文件类型。全局快捷键可用 RegisterHotKey，注册失败提示并回退应用内快捷键。

置顶使用 Qt WindowStaysOnTopHint，修改 flags 后重新 show 并恢复几何；透明度使用 setWindowOpacity，最低值限制 0.4。便签模式仅切换窗口布局，不创建第二份文档。

## 8. 保存、资源与恢复（FR11）
建议安装版数据根目录 %LOCALAPPDATA%/Dnotes，便携版使用程序目录下 data/（不可写则提示选择目录，不静默切换）。目录包含 notes.db、assets/、backups/、logs/。同一数据目录仅允许一个写入实例，使用 QLockFile 或 Windows 互斥机制；异常退出后检查锁有效性。

资源写入：校验并计算 hash → 同目录临时文件 → flush/fsync → 原子替换 → 数据库事务引用。事务失败可能留下孤立资源，启动维护时延迟清理；清理必须检查当前块、历史版本及待提交任务。禁止先删除仍被引用的图片。

自动保存：GUI 生成不可变 snapshot，写入队列合并同笔记未执行快照；后台按 revision 顺序提交，旧版本不得覆盖新版本。成功信号只清除对应 revision 的 dirty 状态；失败保留 dirty 并允许重试。关闭时等待最终保存完成或提示用户选择。历史快照默认 10 分钟/有变更、手动保存触发，保留 30 份；恢复以新 revision 写入，保留恢复前快照。

备份使用 SQLite backup API 生成一致数据库副本，并在暂停资源清理期间复制其引用资源及 manifest。恢复前验证 schema、hash 与完整性，先备份当前数据。不得在 WAL 活跃时仅复制 notes.db 当作完整备份。

## 9. OCR、搜索与模型接口（FR13–16）
RapidOCR 通过适配器封装具体版本 API，CPU ONNX Runtime；启动不加载模型，首个任务按需初始化，单工作线程或进程复用 session。默认队列并发 1，限制线程数，避免占满 CPU。模型路径、字典、版本和 SHA-256 写入 manifest，缺失时提示安装离线资源，不下载。

输入为原图或受限尺寸的副本，输出 OcrResult(text, lines, polygons, confidence, model_version)。坐标统一映射回原图像素；结果按阅读顺序拼接，代码缩进与复杂表格不保证准确。取消等待任务立即移除；正在推理的任务若不可中断则标记丢弃结果，不能阻塞 GUI。任务完成后校验目标 hash，再持久化。相同 hash 与模型版本复用缓存；模型升级可手动重新识别。

搜索索引按块生成 search_text，包含富文本、代码、表格和 OCR；建议 SQLite FTS5（启动检测可用性），中文使用 trigram 或子串 LIKE 回退，参数化 SQL 并转义通配符。查询在后台执行、输入防抖 250ms，分页返回 note_id、block_id、snippet。删除、恢复及 OCR 更新与索引更新保持事务一致；可重建索引。

ModelProvider 只定义 capabilities 与 analyze_image(image, options) 契约，当前 DisabledProvider 返回功能未启用。不得引入联网 SDK、HTTP 服务或自动下载；未来本机模型 IPC 需重新评审隐私与依赖。

## 10. 导入导出与安全（FR12、18）
.dnotes 建议为 ZIP 容器，含 manifest.json、note.json、assets/<hash>；manifest 包含 format_version、应用版本、资源大小及 hash。导入先在临时目录校验版本、路径、文件数量、解压大小、hash 和 JSON schema；拒绝绝对路径、..、符号链接、重复路径、异常压缩比及未知对象类型。导入生成新 note/block UUID，不覆盖现有笔记，资源按 hash 复用。失败清理临时目录并回滚事务。

PNG/PDF 以不可变快照渲染，排除选择框和辅助线；PNG 建议最大 8192×8192 像素，超限提示降低分辨率或分块。PDF 使用 QPdfWriter/QPainter，按纸张与边距分页，跨页对象允许分割并提示；TXT UTF-8，按 auto 顺序或 free 阅读顺序输出，表格 TSV，OCR 标注来源。输出先写同目录临时文件，成功后原子替换，覆盖前确认。

无遥测、网络请求、远程字体、在线更新。日志只记录错误码、耗时、版本和匿名任务 ID；避免记录正文、截图和完整敏感路径。数据默认未加密，依赖 Windows 用户权限保护；删除不等于安全擦除。依赖许可证及 OCR 权重分发许可必须在发布前审查。

## 11. 测试与性能验证
| 测试编号 / 对应需求 | 测试及通过标准 |
|---|---|
| T01 / FR02,10 | 双模式切换、置顶、透明度与窗口恢复正常 |
| T02 / FR03,04 | 负坐标、缩放后框选、相交选中及统一位移正确 |
| T03 / FR05 | 三布局往返、增删同步、无重叠、撤销恢复 |
| T04 / FR07,08 | 中文输入法、富文本、图片、代码、TSV 粘贴正确 |
| T05 / FR09 | 双屏混合 DPI、取消、失败恢复及保护窗口提示 |
| T06 / FR11 | 杀进程、磁盘满、写入失败、历史恢复无旧数据覆盖 |
| T07 / FR12 | 专用格式往返、PNG/PDF/TXT、恶意 ZIP 拒绝 |
| T08 / FR13–15 | 断网 OCR、缓存、取消、过期任务、中文搜索 |
| T09 / FR18 | 断网启动与全部功能，监控无外部网络请求 |
| T10 / FR19 | 干净 Windows 10/11 安装、便携、卸载保留数据 |
| T11 / FR16 | 模型接口禁用，不启动服务、不访问网络 |

单元测试使用 pytest，GUI 测试使用 pytest-qt，SQLite 使用临时目录真实数据库。截图及安装测试必须在真实 Windows 环境执行，不能仅依赖无头 CI。OCR 使用自制中英文、代码、低清截图样本，记录字符错误率、耗时、内存；阈值待样本评估后确定。

性能基准与 PRD 一致：冷启动 ≤3 秒、空白内存 ≤150MB、1000 混合块拖动 ≥30 FPS、普通编辑反馈 ≤100ms。记录机器、版本、块类型和图片尺寸；OCR 首次加载与热推理分别统计。图片按需解码、LRU 缓存、只更新脏对象、限制撤销历史（建议 100 条），大图使用缩略图。未达目标先剖析瓶颈再决定优化，不将目标写成实测值。

## 12. 开发顺序与交付门槛
| 任务 | 依赖 | 交付及退出条件 |
|---|---|---|
| M0-1 工程骨架 | 无 | 可启动窗口、锁定候选依赖 |
| M0-2 画布原型 | M0-1 | 文本/图片、多选、坐标测试 |
| M0-3 截图原型 | M0-1 | 混合 DPI 验证 |
| M1-1 数据层 | M0-1 | 迁移、事务、资源测试 |
| M1-2 命令与布局 | M0-2 | 撤销、三布局验收 |
| M1-3 窗口与笔记 | M1-1/2 | 双模式、标签、保存 |
| M2-1 内容与截图 | M1 | 代码、表格、三截图模式 |
| M2-2 历史与导出 | M1 | 恢复、导入导出、安全测试 |
| M2-3 OCR 与搜索 | M1 | 离线识别、索引、异步测试 |
| M3 发布 | M2 | 全量回归、安装及便携包 |

打包建议 PyInstaller onedir，便携 ZIP 与 Inno Setup 安装器共用构建产物；不建议首版 onefile 自解压以免启动慢。构建在 Windows x64 环境进行，包含 Qt plugins、ONNX Runtime DLL、OCR 模型、许可证及第三方声明；在无 Python、无网络的干净虚拟机验证。卸载默认保留用户数据；升级前备份，签名证书未确认时明确提示未签名状态。

Codex 开发约束：先读取 PRD/TDD，按任务编号逐个实现；每次提交包含测试和变更说明；不自行增加网络、AI、云服务或修改已确认范围；遇到技术冲突记录 ADR 并等待确认。完成定义：代码可运行、相关测试通过、错误路径覆盖、文档更新、无未说明的依赖变更。

## 13. 风险与待决策记录
高风险：多 DPI 截图、文本编辑与拖动冲突、资源与数据库一致性、OCR 包体积及许可。应对：M0 原型先验证截图和交互；事务与故障注入；模型按需加载、独立统计体积；发布前许可证审查。

建议决策而非用户已确认：Python 3.12、x64、SQLite WAL/FULL、网格与自动排版参数、历史保留策略、ZIP 专用格式、安装器、性能目标。待验证：实际依赖版本、OCR 模型及准确率、截图后端兼容性、安装包体积、签名与分发方式。本文为设计规范，尚未实现或在 Windows 实测，不应视为已验证的技术能力。
