# 架构 / Architecture

## 运行路径

`pigchrono` / `python -m annot_pipeline` / `annotate_desktop.py` 均进入 `app.main()`，
创建 `ManualWorkbenchWindow`，姿态与行为均由人工标注。
可选眼动通过独立进程运行本机摄像头和第三方模型，不参与行为判断。

当前界面与底层采用三层复用，避免重写已经验证的数据读取和播放逻辑：

```text
ManualWorkbenchWindow
├── GazeWorkbenchMixin         可选眼动会话与操作记录
├── WorkbenchMixin             当前画布工作台、键盘交互、450ms 自动保存
└── ManualRelationAnnotatorWindow
    └── BehaviorAnnotatorWindow 帧读取、SEG 解析、播放时钟和异步图片缓存
```

`manual_ui.py` 保留人工数据操作与内部基础表单，正式入口始终使用工作台；
历史 CSV 和空字段补充仍受兼容测试保护。不要把基础类当作另一个推荐启动入口。

## 模块边界

| 模块 | 责任 |
| --- | --- |
| `app.py`, `desktop_resources.py` | CLI、Qt 启动、字体与安装版用户配置 |
| `desktop.py` | 图像目录、分割解析、后台预读、源时间轴与播放 |
| `manual_ui.py` | 片段 JSON/CSV、设施模板、人工可视化与导出 |
| `workbench_ui.py` | 当前工作台、选择上下文、自动保存调度和快捷键 |
| `workbench_widgets.py` | 画布、双轨时间轴、属性表单 |
| `workbench_commands.py` | 原子增删改、范围校验、内存撤销事务 |
| `annotation_store.py` | 统一文档读写、旧 CSV 迁移、字段保留 |
| `legacy_annotations.py` | 旧标签补充、区间片段与空值兼容 |
| `label_catalog.py`, `label_definitions.py` | 内置与自定义词表、定义校验 |
| `facility_labels.py`, `facilities_ui.py` | 多边形设施标注、显式传播及源文件备份 |
| `relation_visualization.py`, `timeline_model.py` | 只根据已保存标注构建图与时间轴，不推断事实 |
| `gaze_data.py`, `gaze_integration.py` | 眼动时空对齐、独立 JSONL 存储、会话及操作关联 |
| `gaze_ui.py`, `gaze_worker.py`, `gaze_runtime.py` | 校准/验证/回放、独立后端与内置运行路径 |

## 写入边界

普通浏览和缩放不写源图片或 SEG。已有事件在输入停止后调度保存，
新事件必须结束区间才提交；切换上下文前会先提交已有事件草稿。
命令层验证冲突，通过后使用原子 JSON 替换，并记录当前会话撤销事务。
失败保留草稿；外部文件内容变化时拒绝覆盖。

设施传播是单独的、显式确认的写入流程，只修改设施形状并保存备份，
不会被混入区间撤销历史。导出文件不能覆盖源图片、逐帧 JSON 或正式标注 JSON。

## 历史兼容

眼动采集的进程协议、质量约束和数据格式见 [gaze.md](gaze.md)。
主进程不导入 GazeFollower、OpenCV 或 MNN。桌面安装包包含 `gaze-runtime/`，
这是在隔离环境中冻结的独立可执行后端，包含 Python、依赖、本地公开模型和第三方授权。
安装版不读取开发用 Python 配置，按主程序位置定位后端，不依赖工作目录或联网下载。
源码版优先使用本地冻结构建，其次使用开发 Python；模型依赖不进入主界面进程。
`scripts/build_gaze.py` 负责隔离构建和无摄像头模型自检，`build_desktop.py` 组合两个运行目录。
Windows Inno Setup 与 Ubuntu `.deb` 均完整包含后端，安装检查再次验证模型能加载。
第三方组件的授权不因本项目 MIT 许可而改变。
采集通过独立会话目录、事件 ID 和标注版本快照关联，不改变正式标注 JSON。

存储层保留旧文件中的来源、置信度、复核状态等元数据，以免整理代码造成数据损失。
这些兼容字段不代表当前应用还包含模型推理或复核工作流。
历史不连续观测范围也不会在可视化中被扩展成新的事实。

文件名约定统一由 `annotation_store.paths()` 管理。载入与撤销/重做共用
`apply_annotation_document()`，编辑列表与已保存快照互相隔离；新增、修改、删除和
旧标签补充共用 `commit_annotation_state()`，保存失败时统一还原暂存状态。

## English summary

All launchers enter `app.main()` and create the manual workbench. The UI reuses a
manual data-services layer and a frame-player base. Optional consent-based gaze capture
runs in a bundled private process; it never predicts pig behaviours or changes SEG.
The installer includes its Python runtime, dependencies and public models. Source
development may use an external environment. No camera is opened by build/install checks.
Commands own validation and atomic writes, storage owns JSON/CSV compatibility,
and widgets only render or request edits. Existing ranges autosave; new ranges
require explicit completion. Facility propagation is separately confirmed and backed up.
Legacy provenance/status metadata is preserved for data compatibility, not used to
re-enable an automated workflow.
