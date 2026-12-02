# PigLabel

中文 | [English](README.en.md)

基于已有实例分割（SEG）的猪只姿态与行为**纯人工、离线桌面标注工具**。
以个体和连续时间区间为中心，分别记录姿态与行为，适用于固定机位视频的切帧图像。

![PigLabel 人工标注工作台（合成演示数据）](docs/images/workbench.png)

## 功能

- 通过 SEG 轮廓点选个体；画布、右侧属性和双轨时间轴联动。
- 姿态和行为独立：同一头猪可以同时“站立”和“饮水”，不创建组合类别。
- 按连续区间标注，而不是逐帧重复点击；支持拖动区间两端或精确输入帧号。
- 已有记录自动保存；撤销/重做也写入文件；冲突与保存失败有明确反馈。
- 食槽、饮水器使用多边形 SEG；首帧标注后可显式同步到后续所有帧。
- 自定义姿态/行为标签，要求中文名、英文名和定义，可指定目标类型。
- 单个 JSON 保存整个片段的姿态、行为和旧版人工记录；允许未知主体/目标留空补充。
- 支持 0.25×–4× 播放、缩放平移、快捷键、关系箭头、PNG/JSON/CSV/JSONL 导出。
- 基于 PySide6，提供 Windows `.exe` 和 Ubuntu `.deb` 构建脚本。

## 快速开始

### 环境

Python 3.11 或 3.12。运行依赖仅为 PySide6 和 Pillow；不需要 PyTorch、CUDA 或 FFmpeg。
以下命令在仓库根目录执行。

```bash
python -m venv .venv
```

Ubuntu：

```bash
source .venv/bin/activate
python -m pip install -e .
python annotate_desktop.py
```

Windows PowerShell：

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python annotate_desktop.py
```

安装后也可使用 `piglabel` 或 `python -m annot_pipeline`。
旧的 `python annotate_behaviors_manual.py` 启动命令仍可使用；不再提供模型模式入口。

直接打开片段：

```bash
piglabel --clip-dir "/path/to/frames"
piglabel --config "/path/to/manual.json" --clip-dir "/path/to/frames"
```

### 无需真实数据的演示

```bash
python scripts/create_demo.py --output workspace/demo/frames
piglabel --clip-dir workspace/demo/frames
```

演示脚本只生成合成图片和 SEG，不包含真实养殖场图像，也不预先填写行为答案。
目录非空时脚本会拒绝覆盖。

## 输入要求

一个片段对应一个帧目录，同名 JSON 存放猪只及设施的多边形分割：

```text
dataset/
├── clip_001/
│   ├── frame_000001.jpg
│   ├── frame_000001.json
│   ├── frame_000002.jpg
│   └── frame_000002.json
└── clip_001__annotations.json     # 标注后生成，与帧目录同级
```

图片支持 `.jpg`、`.jpeg`、`.png`，按文件名排序，请使用补零编号。
本工具打开的是切帧目录，不直接解码视频文件。

SEG 使用 LabelMe/X-AnyLabeling 风格的 `shapes`：

```json
{
  "imageWidth": 960,
  "imageHeight": 540,
  "shapes": [
    {
      "label": "pig",
      "group_id": 1,
      "shape_type": "polygon",
      "points": [[100, 100], [220, 100], [220, 180], [100, 180]]
    }
  ]
}
```

- 猪只类别可在配置中指定；实例 ID 从 `group_id`、`id` 或 `track_id` 读取，支持 ID `0`。
- 同一头猪跨帧必须使用一致的实例 ID；本工具不会修复跟踪漂移或身份交换。
- 支持一个实例的多个分割区域。猪只 SEG 只读，设施同步不会覆盖猪只轮廓。
- 设施类别为 `drinker` / `feeder`，同样要求稳定实例 ID 与多边形 SEG，不用 bbox 代替。
- 若看不到猪只，请检查同名 JSON、类别名和实例 ID，而不只是确认图片存在。

## 标注流程

1. 打开帧目录，在画布点选猪只。
2. 选择“姿态”或“行为”，再选择标签。饮水/采食/攻击可选择目标，目标暂不明确时允许留空。
3. 按 `[` 标起点，用空格播放或方向键定位终点。
4. 按 `]` 或 Enter 结束并保存整段。新区间未结束时不会提前写成单帧。
5. 选中已有区间后，直接修改字段或起止帧；停止输入约 450ms 后自动校验保存。
6. 在时间轴拖动区间端点，松开后保存；默认删除选中整段，而不是删除本帧全部标注。

姿态、行为各有一条时间轴。同一头猪同一时刻最多一个姿态、一个明确发生的行为；
两条轴相互独立。冲突时拒绝覆盖，不会自动移动相邻区间。
“明确未发生 / 无法判断”保留为独立判断，不等同于发生行为。

### 内置标签

| 维度 | 中文 | 标识 | 目标 |
| --- | --- | --- | --- |
| 姿态 | 侧卧 | `lateral_lying` | 无 |
| 姿态 | 腹卧 | `sternal_lying` | 无 |
| 姿态 | 犬坐 | `dog_sitting` | 无 |
| 姿态 | 站立（含走动） | `standing` | 无 |
| 姿态 | 未知 | `unknown` | 无 |
| 行为 | 饮水 | `drinking_from` | 饮水器 |
| 行为 | 采食 | `feeding_from` | 食槽 |
| 行为 | 攻击 | `attacking` | 另一头猪，有方向 |
| 行为 | 睡觉 | `sleeping` | 无 |

睡觉不等于躺卧，必须结合连续画面的休息证据判断。
靠近饮水器、食槽或其他猪只，也不足以单独认定饮水、采食或攻击。
内置定义见 [label_definitions.py](annot_pipeline/label_definitions.py) 与
[annotations.py](annot_pipeline/annotations.py)；`Ctrl+L` 可查看定义和新增标签。
新增标签保存在工作区 `label_catalog.json`，使用该标签的事件也携带定义快照。

### 设施标注

点击“首帧设施 SEG”，沿饮水器、食槽边界描绘多边形，确认类别和实例 ID 后保存，
再显式同步到所有帧。仅在固定机位、相同分辨率、设施不移动时复用。
同步过程保留源文件备份及其他对象，不删除猪只分割；移动机位或更换分辨率后应重新标注。

### 保存与撤销

- 已有区间：停止输入后自动保存；帧号在回车或离开输入框后提交；输入法组字时不打断。
- 新区间：必须通过“开始 → 结束保存”提交；取消不改文件。
- 切换个体、片段、导出或关闭前先提交已有区间的修改。
- 保存失败保留草稿，显示“重试保存”；可用 `Ctrl+S` 重试，或用撤销取消修改。
- `Ctrl+Z` 在落盘前取消当前修改；落盘后撤销最近一次事务，`Ctrl+Shift+Z` 重做。
- 历史只在当前片段当前会话有效，最多 100 步 / 约 64MiB；重启后不保留撤销历史。
- 检测到其他程序修改同一 JSON 时阻止覆盖。避免在多个窗口同时编辑同一片段。
- 设施批量同步拥有自己的确认与备份，不属于区间撤销历史。

### 常用快捷键

Windows 与 Ubuntu 均使用 Ctrl。完整列表按 `F1` 查看。

| 操作 | 快捷键 |
| --- | --- |
| 打开片段 / 标签管理 | `Ctrl+O` / `Ctrl+L` |
| 姿态：侧卧、腹卧、犬坐、站立、未知 | `1`、`2`、`3`、`4`、`8` |
| 行为：饮水、采食、攻击、睡觉 | `5`、`6`、`7`、`9` |
| 姿态 / 行为模式 | `Ctrl+3` / `Ctrl+4` |
| 区间开始 / 结束保存 | `[` / `]` 或 Enter |
| 播放 / 暂停 | 空格 |
| 上一帧 / 下一帧；前后 1 秒 | `←` / `→`；`Shift+←` / `Shift+→` |
| 第一帧 / 最后一帧 / 跳帧 | `Home` / `End` / `G` |
| 上一个 / 下一个主体；切换目标 | `A` / `D`；`Q` / `E` |
| 发生 / 未发生 / 无法判断 | `Y` / `N` / `U` |
| 降低 / 提高播放倍速 | `Ctrl+,` / `Ctrl+.` |
| 撤销 / 重做 | `Ctrl+Z` / `Ctrl+Shift+Z` |
| 删除选中区间 / 编辑选中 | `Delete` / `F2` |
| 平移 / 缩放 / 适应画布 | 按住 `H` 拖动或中键 / 滚轮 / `F` |
| 全屏专注 / 取消操作 | `F11` / `Esc` |
| 命令搜索 / 快捷键帮助 | `Ctrl+K` / `F1` |

文字输入框内数字、字母与空格用于正常输入；文本框内 `Ctrl+Z` 用于文字撤销。

## 配置与数据格式

参考 [configs/manual.example.json](configs/manual.example.json)：

```json
{
  "workspace_dir": "workspace",
  "facilities_file": "configs/facilities.json",
  "annotation": {
    "fps": 25,
    "pig_labels": ["pig", "pigs", "swine", "piglet", "猪", "猪只"]
  }
}
```

`fps` 是**保存图片序列的实际帧率**，不是播放倍速；例如 25 FPS 视频逐帧切图则设 25。
已有标注中的帧率优先并锁定，以免帧号与时间不一致。界面不再显示 FPS 输入框。
相对路径以配置向上找到的项目目录（含 `pyproject.toml`）为基准；找不到则以配置目录为基准。
设施模板不存在时允许从空模板开始；[设施空模板](configs/facilities.example.json) 可供参考。

每个片段默认保存一个 `<帧目录名>__annotations.json`，位于帧目录同级，主要字段：

| 字段 | 内容 |
| --- | --- |
| `schema_version` | `pig-annotations/1.0` |
| `fps`, `frame_count`, `frames_directory` | 帧率、帧数与帧目录 |
| `postures` | 各主体的姿态区间 |
| `relations` | 行为区间，含目标及三态判断；睡觉无需目标 |
| `legacy_behaviors` | 兼容旧版人工记录 |
| `manual_corrections` | 人工修改记录 |

帧号从 1 开始，首帧时间为 0；区间首尾帧都包含：`#1–50` 与 `#51–100` 相邻且不重叠。
时间戳按 `(帧号 - 1) / fps` 计算，持续时长按 `(终止帧 - 起始帧 + 1) / fps` 计算。
数据格式与迁移说明见 [docs/data-format.md](docs/data-format.md)。

旧版姿态/行为 CSV 可以直接读取；编辑保存后写入统一 JSON，原 CSV 不自动删除。
缺失主体、目标或类别时保留空值，不凭旧名称推断答案。显式转换命令：

```bash
python scripts/convert_annotations_json.py --frames-dir "/path/to/frames"
```

默认保留所有源文件。高级 `--archive-csv` 依赖 Linux/GIO 回收站，不作为 Windows 工作流使用。

## 开发与项目结构

```text
annot_pipeline/
├── app.py                    # 唯一桌面启动流程
├── desktop.py                # 帧目录读取、SEG 解析、缓存与播放底层
├── manual_ui.py              # 人工数据、设施、可视化及导出服务
├── workbench_ui.py           # 当前工作台、自动保存及快捷键
├── workbench_widgets.py      # 画布、双轨时间轴与属性编辑器
├── workbench_commands.py     # 原子区间命令、冲突校验和撤销历史
├── annotation_store.py       # 统一 JSON 与旧 CSV 读取
├── label_catalog.py          # 自定义标签与定义校验
└── resources/                # 图标、字体及字体许可证
configs/                      # 可公开的空配置示例
docs/                         # 数据格式与维护说明
scripts/                      # 合成演示、转换、构建、干净源码导出
tests/                        # 临时数据与离线回归测试
packaging/                    # Ubuntu 桌面入口
```

```bash
python -m pip install -e ".[dev]"
python -m ruff check annot_pipeline scripts tests
python -m ruff format --check annot_pipeline scripts tests
python -m pytest
```

CI 配置覆盖 Ubuntu/Windows、Python 3.11/3.12。本地已验证 Linux；
添加 CI 不等于已完成 Windows 实机、各桌面环境与高 DPI 的验收。
更多约束见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [架构说明](docs/architecture.md)。

## 桌面打包

安装构建依赖，然后**在目标系统上**构建；不提供 Linux → Windows 交叉编译：

```bash
python -m pip install -e ".[desktop-build]"
# Ubuntu amd64
python scripts/build_desktop.py --deb
# Windows
python scripts/build_desktop.py
```

默认产物在 `build/desktop/`：Windows 的 `dist/PigLabel/PigLabel.exe` 需连同整个同名目录分发；
Ubuntu 为 `piglabel_0.2.0_amd64.deb`。打包文件放 GitHub Releases，不放进源码历史。
安装版配置写到用户可写目录；桌面启动器不引用开发机绝对路径。

## 发布到 GitHub

本地可能还保留 `workspace/`、`models/`、`third_party/`、`reports/`、旧安装包和设备配置。
它们不会被自动删除，已加入 `.gitignore`；**不要直接上传整个工作目录**。
可使用白名单导出一份不含本地数据的干净源码：

```bash
python scripts/export_source.py --list
python scripts/export_source.py --output /path/to/piglabel-source.zip
```

先检查导出清单，再将解压后的 `piglabel/` 目录作为 Git 仓库上传。
导出只包含代码、测试、文档、空配置、图标与许可证，不收集工作区、图片标注、权重或历史报告。
已有归档不会被覆盖。不在此仓库中执行上传、推送或创建远程仓库。

## 许可

代码采用 [MIT License](LICENSE)。随附 Noto 字体保留其[原始许可证](annot_pipeline/resources/fonts/LICENSE.Noto.txt)，
不因项目使用 MIT 而改变；PySide6、Pillow 等依赖遵守各自许可证。
