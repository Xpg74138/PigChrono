# 数据格式 / Data format

## 文件分工

| 文件 | 用途 | 写入规则 |
| --- | --- | --- |
| `frames/*.jpg` | 原始切帧图片 | 只读 |
| `frames/*.json` | 猪只/设施实例 SEG | 猪只只读；设施仅显式同步时写入且有备份 |
| `frames__annotations.json` | 整个片段的人工姿态/行为 | 自动保存与区间结束提交 |
| `label_catalog.json` | 工作区自定义标签与目标类型 | 标签管理保存 |
| 配置指定的 `facilities.json` | 按机位保存的设施 SEG 模板 | 设施编辑确认后保存 |

`frames` 只是示例目录名；正式 JSON 使用实际帧目录名作为前缀并放在同级。

## 自定义词表

`label_catalog.json` 的 `labels` 和 `target_types` 分别保存标签及设施目标类型。
移除过的标签标识保存在 `removed_labels`，避免重开旧片段时从历史快照恢复已删除的选项。
旧版词表缺少后两项时按空列表读取。

区间的 `label_definition` 保存当时的定义。编辑标签后，新区间使用新版本标识
`revision`。自定义目标的 `target_class` 对应设施 SEG 的 `label`，
`target_definition` 同时保存在行为定义和 SEG 的 `attributes` 中。
删除设施后，草稿按机位、片段路径保存待同步的实例 ID 和类别，成功同步后清除。

## 帧与时间

- 第一帧编号为 1，时间为 0。
- 帧时间：`(frame - 1) / fps`。
- 区间为闭区间 `[start_frame, end_frame]`，包括首尾帧。
- 时长：`(end_frame - start_frame + 1) / fps`。
- 25 FPS 下，`#1–25` 的起止时间为 `0–0.96s`，覆盖时长为 `1s`。
- 变速播放不改变这些数值，也不改源文件 FPS。

## 统一 JSON 示例

下面是格式说明，不应覆盖用户正式标注。实际应用还可能保存更多来源/修改元数据。

```json
{
  "schema_version": "pig-annotations/1.0",
  "clip_id": "clip_001",
  "camera_id": "default",
  "fps": 25,
  "frame_count": 25,
  "frames_directory": "clip_001",
  "frame_index_base": 1,
  "time_origin": "first_image",
  "interval_end": "inclusive",
  "postures": [
    {
      "event_id": "posture-example",
      "track_id": "1",
      "posture": "standing",
      "start_frame": 1,
      "end_frame": 25,
      "start_sec": 0,
      "end_sec": 0.96,
      "source": "manual",
      "review_status": "confirmed"
    }
  ],
  "relations": [
    {
      "event_id": "behaviour-example",
      "track_id": "1",
      "subject_id": "pig:1",
      "predicate": "drinking_from",
      "object_id": "facility:D1",
      "object_class": "drinker",
      "state": "present",
      "start_frame": 5,
      "end_frame": 20,
      "start_sec": 0.16,
      "end_sec": 0.76,
      "source": "manual",
      "review_status": "confirmed"
    }
  ],
  "legacy_behaviors": [],
  "manual_corrections": []
}
```

实例引用采用 `pig:<ID>` / `facility:<ID>`，而不是画面上的列表顺序。
`sleeping` 和其他无需客体的行为使用 `object_class: "none"`，目标为空；
逐帧图导出中放在 `activities`，不伪造指向自身的关系。

## 旧标注与空字段

统一 JSON 存在时它是权威来源，不会因读取失败而偷偷回退到旧 CSV。
只有不存在统一 JSON 时才读取旧 CSV。读入本身不删除 CSV；后续编辑写入统一 JSON。
不猜测旧“躺卧”究竟是腹卧还是侧卧，也不凭“饮水”自动填入饮水器 ID。
缺失的主体、目标、维度或标签允许 `null`，用户补齐后保存为新格式。

`unknown` 表示明确标记“无法判断”，`null` 表示尚未填写，
`absent` 表示明确未发生；三者不能互换。

## English summary

Images and pig SEG are read-only. A sibling `<clip>__annotations.json` is the
authoritative clip document. Frames are 1-based with time zero at the first image;
both interval endpoints are included. Posture and present behaviour are exclusive
within their respective lanes, but independent across lanes.
Targets use persistent `pig:` / `facility:` IDs. Targetless behaviours are exported
as activities. Legacy CSV remains readable and is not deleted automatically.
Missing fields remain null; null, unknown and absent have different meanings.
