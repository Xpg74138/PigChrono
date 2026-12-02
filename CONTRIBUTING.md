# 参与开发 / Contributing

## 本地检查 / Local checks

```bash
python -m pip install -e ".[dev]"
python -m ruff check annot_pipeline scripts tests
python -m ruff format --check annot_pipeline scripts tests
python -m pytest
```

无显示器时设置 `QT_QPA_PLATFORM=offscreen`。测试仅使用临时目录和合成图片。
Use `QT_QPA_PLATFORM=offscreen` without a display. Tests use temporary synthetic data.

## 变更底线 / Invariants

- 不修改源视频、图片或猪只 SEG；设施同步必须显式确认并保留备份。
- 姿态与行为独立，各自同一主体不能有重叠的有效状态区间。
- 新区间必须结束后才保存；已有区间自动保存，失败保留草稿且不得覆盖其他进程的修改。
- 旧 CSV、缺失主体/目标、旧版标签必须可读取，不推断补齐未知事实。
- 不引入模型请求、云端上传或推理依赖；本项目只保留离线人工标注。
- PR 中不要包含真实数据、设备路径、密钥、权重、构建产物或缓存。

Preserve source media and pig SEG, independently exclusive posture/behaviour intervals,
explicit new-range completion, atomic autosave, recoverable failures, nullable legacy
annotations, and a fully offline manual workflow. Never commit private datasets,
machine-specific paths, credentials, weights, generated binaries or caches.

## 贡献许可 / Contribution license

贡献的代码采用本仓库 MIT 许可；第三方字体继续遵守其自带许可证。
Code contributions use the repository's MIT license. Third-party fonts retain their own license.
