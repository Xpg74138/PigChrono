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
| `gaze_ui.py`, `gaze_web.py`, `gaze_metrics.py` | WebSDK 桥接、验证/回放和分口径指标 |

## 写入边界

普通浏览和缩放不写源图片或 SEG。已有事件在输入停止后调度保存，
新事件必须结束区间才提交；切换上下文前会先提交已有事件草稿。
命令层验证冲突，通过后使用原子 JSON 替换，并记录当前会话撤销事务。
失败保留草稿；外部文件内容变化时拒绝覆盖。

设施传播是单独的、显式确认的写入流程，只修改设施形状并保存备份，
不会被混入区间撤销历史。导出文件不能覆盖源图片、逐帧 JSON 或正式标注 JSON。

## 历史兼容

眼动采集的进程协议、质量约束和数据格式见 [gaze.md](gaze.md)。
QtWebEngine 在显式同意并提供个人 Project Key 后启动，加载官方 GazeFollower2 WebSDK 2.4.0。
QtWebChannel 只暴露有界消息与计时桥接；本机 HTTP 服务只监听 127.0.0.1 并提供固定页面资源。
校准回归和采样由 SDK 完成；Python 不加载 GazeFollower 1、OpenCV、MNN 或本地眼动模型。
Project Key 不写配置或记录；临时浏览器配置在断开后释放。安装包包含 QtWebEngine 运行组件，
SDK/模型按官方渠道运行时加载，适用其域名授权与计费规则。
浏览器推理起始时间通过最小 RTT 探针对齐到 Qt 时钟，视口坐标按全屏逻辑尺寸映射。
D3 最佳窗口报告与全样本通过门限分开。采集通过独立会话、事件 ID 和标注版本关联，
不改变正式标注 JSON。安装自检不授权 SDK、不访问摄像头，不代表完成真实校准验证。

存储层保留旧文件中的来源、置信度、复核状态等元数据，以免整理代码造成数据损失。
这些兼容字段不代表当前应用还包含模型推理或复核工作流。
历史不连续观测范围也不会在可视化中被扩展成新的事实。

文件名约定统一由 `annotation_store.paths()` 管理。载入与撤销/重做共用
`apply_annotation_document()`，编辑列表与已保存快照互相隔离；新增、修改、删除和
旧标签补充共用 `commit_annotation_state()`，保存失败时统一还原暂存状态。

## English summary

All launchers enter `app.main()` and create the manual workbench. The UI reuses a
manual data-services layer and a frame-player base. Optional consent-based gaze capture
runs in bundled QtWebEngine with the official GazeFollower2 WebSDK; it never predicts
pig behaviours or changes SEG. Authorization requires a personal Project Key and network.
Keys are memory-only. Browser timestamps are explicitly synchronized to Qt. Installer checks
never open cameras or authorize the SDK; no Python gaze model or fallback is shipped.
Commands own validation and atomic writes, storage owns JSON/CSV compatibility,
and widgets only render or request edits. Existing ranges autosave; new ranges
require explicit completion. Facility propagation is separately confirmed and backed up.
Legacy provenance/status metadata is preserved for data compatibility, not used to
re-enable an automated workflow.
