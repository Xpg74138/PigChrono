# PigChrono

中文 | [English](README.en.md)

PigChrono 是基于实例分割（SEG）的猪只姿态与行为时序标注工具。
通过个体选择、双轨时间轴和连续区间编辑，完成固定机位视频帧序列的人工标注。

![PigChrono 人工标注工作台（合成演示数据）](docs/images/workbench.png)

## 功能

- 通过 SEG 轮廓点选个体；画布、右侧属性和双轨时间轴联动。
- 姿态和行为独立标注，同一头猪可以同时“站立”和“饮水”。
- 支持连续区间标注、时间轴端点拖动和精确帧号编辑。
- 自动保存、撤销/重做与区间冲突检测。
- 食槽、饮水器使用多边形 SEG，支持首帧标注后同步到所有帧。
- 自定义姿态/行为标签，包含中文名、英文名、定义及目标类型。
- 每个片段使用一个 JSON 保存姿态、行为与兼容记录，支持主体和目标留空。
- 支持 0.25×–4× 播放、缩放平移、快捷键、关系箭头、PNG/JSON/CSV/JSONL 导出。
- 基于 PySide6，提供 Windows `.exe` 和 Ubuntu `.deb` 构建脚本。
- 可选摄像头眼动采集：13 点交互校准、独立验证、验证点位图与轨迹回放。

## 下载与安装

从 [GitHub Releases](https://github.com/Xpg74138/PigChrono/releases) 下载安装包：

- Windows 10/11 x64：运行 `PigChrono-0.0.5-Windows-x64-Setup.exe`。
- Ubuntu 22.04/24.04 amd64：运行 `sudo apt install ./pigchrono_0.0.5_amd64.deb`。

安装后从应用菜单打开 PigChrono。安装包不要求另装 Python；Windows 版本暂未进行代码签名。
校验值与版本说明一并放在 Releases 中。

## 从源码运行

### 环境

Python 3.11 或 3.12，运行依赖为 PySide6 和 Pillow。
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

安装后也可使用 `pigchrono` 或 `python -m annot_pipeline` 启动。

直接打开片段：

```bash
pigchrono --clip-dir "/path/to/frames"
pigchrono --config "/path/to/manual.json" --clip-dir "/path/to/frames"
```

### 演示数据

生成合成帧序列与分割标签：

```bash
python scripts/create_demo.py --output workspace/demo/frames
pigchrono --clip-dir workspace/demo/frames
```

## 眼动采集（可选）

完整桌面构建内置眼动运行环境和模型，无需另装 Python 或下载权重。
点击顶部“眼动”或按 `Ctrl+Shift+G`，完成 13 点校准（可选 9 点）和独立五点验证后开始记录。
默认 480p（可选 720p / 1080p），显示实际分辨率及读帧、推理速率。
校准直接使用官方 GazeFollower Python 控制器、SVR 和滤波器；按空格开始后自动切换点位。
“查看验证点位”显示独立验证的各点偏差。
眼动数据与当前显示帧、主体、标签和标注版本关联，
支持独立画布回放。摄像头需明确同意后启用，默认不保存人脸视频。

源码开发配置、数据格式、质量门限和第三方授权见 [眼动采集指南](docs/gaze.md)。
眼动组件遵循 GazeFollower 的 CC BY-NC-SA 4.0 授权，使用前请确认非商业用途等条件。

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
- 同一头猪跨帧必须使用一致的实例 ID。
- 支持一个实例的多个分割区域。猪只 SEG 只读，设施同步不会覆盖猪只轮廓。
- 设施类别为 `drinker` / `feeder`，使用稳定实例 ID 与多边形 SEG。

## 标注流程

1. 打开帧目录，在画布点选猪只。
2. 选择“姿态”或“行为”，再选择标签。饮水/采食/攻击可选择目标，目标暂不明确时允许留空。
3. 按 `[` 标起点，用空格播放或方向键定位终点。
4. 按 `]` 或 Enter 结束并保存整段。
5. 选中已有区间后，直接修改字段或起止帧；停止输入约 450ms 后自动校验保存。
6. 在时间轴拖动端点可调整区间长度；按 Delete 删除选中区间。

姿态、行为各有一条时间轴。同一头猪同一时刻最多一个姿态、一个明确发生的行为；
两条轴相互独立，重叠区间会触发冲突提示并阻止保存。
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
按 `Ctrl+L` 查看定义或新增标签。自定义标签保存在工作区 `label_catalog.json`，
相应标注记录包含定义快照。

### 设施标注

点击“首帧设施 SEG”，沿饮水器、食槽边界描绘多边形，确认类别和实例 ID 后保存，
再同步到所有帧。仅在固定机位、相同分辨率、设施不移动时复用。
同步过程保留源文件备份及其他对象，不删除猪只分割；移动机位或更换分辨率后应重新标注。

### 保存与撤销

- 已有区间：停止输入后自动保存；帧号在回车或离开输入框后提交。
- 新区间：必须通过“开始 → 结束保存”提交；取消不改文件。
- 切换个体、片段、导出或关闭时，自动提交已有区间的修改。
- 保存失败保留草稿，显示“重试保存”；可用 `Ctrl+S` 重试，或用撤销取消修改。
- `Ctrl+Z` 在落盘前取消当前修改；落盘后撤销最近一次事务，`Ctrl+Shift+Z` 重做。
- 撤销历史仅在当前片段会话内有效，最多 100 步 / 约 64MiB。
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
已有标注中的帧率优先并锁定，以保持帧号与时间一致。
相对路径以配置向上找到的项目目录（含 `pyproject.toml`）为基准；找不到则以配置目录为基准。
设施配置参考 [configs/facilities.example.json](configs/facilities.example.json)。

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
缺失的主体、目标或类别保留为空，可在界面中补充。转换命令：

```bash
python scripts/convert_annotations_json.py --frames-dir "/path/to/frames"
```

转换默认保留源文件。`--archive-csv` 仅支持具有 GIO 回收站的 Linux 环境。

## 开发与项目结构

```text
annot_pipeline/
├── app.py                    # 桌面应用入口
├── desktop.py                # 帧目录读取、SEG 解析、缓存与播放底层
├── manual_ui.py              # 人工数据、设施、可视化及导出服务
├── workbench_ui.py           # 工作台、自动保存及快捷键
├── workbench_widgets.py      # 画布、双轨时间轴与属性编辑器
├── workbench_commands.py     # 原子区间命令、冲突校验和撤销历史
├── annotation_store.py       # 统一 JSON 与旧 CSV 读取
├── label_catalog.py          # 自定义标签与定义校验
└── resources/                # 图标、字体及字体许可证
configs/                      # 配置示例
docs/                         # 数据格式与维护说明
scripts/                      # 演示、转换、构建与源码归档
tests/                        # 回归测试
packaging/                    # Windows 安装脚本与 Ubuntu 桌面入口
```

```bash
python -m pip install -e ".[dev]"
python -m ruff check annot_pipeline scripts tests
python -m ruff format --check annot_pipeline scripts tests
python -m pytest
```

无显示环境下可设置 `QT_QPA_PLATFORM=offscreen` 运行测试。
贡献指南见 [CONTRIBUTING.md](CONTRIBUTING.md)，模块职责见 [架构说明](docs/architecture.md)。

## 桌面打包

在目标操作系统上安装构建依赖并运行：

```bash
python -m pip install -e ".[desktop-build]"
# Ubuntu amd64
python scripts/build_desktop.py --deb
# Windows
python scripts/build_desktop.py
```

默认产物在 `build/desktop/`：Windows 的 `dist/PigChrono/` 是完整运行目录，
安装程序再用 Inno Setup 编译 `packaging/windows.iss`；Ubuntu 产物为 `pigchrono_0.0.5_amd64.deb`。
构建脚本自动创建隔离的眼动构建环境，安装 [固定依赖](packaging/gaze-requirements.txt)，
将独立可执行后端放入 `dist/PigChrono/gaze-runtime/`，不携带构建用虚拟环境。
首次构建需要联网；安装后的采集与回放不联网。构建及安装检查会运行不打开摄像头的模型推理自检。

[发布工作流](.github/workflows/release.yml) 支持 `v*` 标签、`release/v*` 分支和手动触发，
完成双平台测试与安装检查后发布安装包及 `SHA256SUMS.txt`。
提交版本更新后，推送对应标签（如 `v0.0.5`），
或在 Actions → Release installers → Run workflow 中输入 `0.0.5`。
每次发布使用新的版本号；已发布版本的安装包不会被覆盖。
仅推送 `main` 不会创建正式 Release。

Windows 测试构建使用 [Windows preview installer](.github/workflows/windows-preview.yml)。
推送应用、打包或测试代码到 `main` 会自动构建，也可在 Actions 中手动运行。
构建成功后，在该次运行的 **Artifacts** 下载 `PigChrono-Windows-Gaze-Preview`，
解压后运行文件名含 `gaze` 和提交短哈希的 `.exe`。测试构建包含眼动环境和公开模型，
不创建标签或替换已发布的 Release；产物保留 14 天。

## 许可

代码采用 [MIT License](LICENSE)。Noto 字体使用其[原始许可证](annot_pipeline/resources/fonts/LICENSE.Noto.txt)，
PySide6、Pillow 等依赖遵守各自许可证。
随完整桌面构建分发的 GazeFollower 眼动组件及公开模型遵循 CC BY-NC-SA 4.0，
第三方声明见 [INSTALLER-NOTICES.txt](packaging/INSTALLER-NOTICES.txt)。
