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
- 猪只姿态与行为保持离线人工标注；眼动仅作为独立、可选的本机采集组件。
- 未经明确同意不得启用摄像头；眼动失败不得影响标注，不得捆绑未获授权的第三方模型。
- PR 中不要包含真实数据、设备路径、密钥、权重、构建产物或缓存。

Preserve source media and pig SEG, independently exclusive posture/behaviour intervals,
explicit new-range completion, atomic autosave, recoverable failures, nullable legacy
annotations, and an offline manual workflow. Optional gaze capture requires explicit
consent, isolated dependencies and data, and must never break annotation on failure.
Never bundle third-party models without reviewing their authorization. Never commit private datasets,
machine-specific paths, credentials, weights, generated binaries or caches.

## 贡献许可 / Contribution license

贡献的代码采用本仓库 MIT 许可；第三方字体继续遵守其自带许可证。
Code contributions use the repository's MIT license. Third-party fonts retain their own license.
