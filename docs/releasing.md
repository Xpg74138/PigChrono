# 发布 PigChrono 桌面版

一次正式发布提供 Windows x64 安装程序、Ubuntu amd64 软件包和 SHA-256 校验文件。
以下步骤以 `0.0.6` 为例。推荐从 `main` 手动运行一次 [Release installers](https://github.com/Xpg74138/PigChrono/actions/workflows/release.yml)，由工作流创建标签和 Release。

## 1. 准备版本

| 文件 | 本次内容 |
| --- | --- |
| [pyproject.toml](../pyproject.toml) | `version = "0.0.6"` |
| [annot_pipeline/__init__.py](../annot_pipeline/__init__.py) | `__version__ = "0.0.6"` |
| [packaging/windows.iss](../packaging/windows.iss) | `#define AppVersion "0.0.6"` |
| [发布说明](releases/v0.0.6.md) | `docs/releases/v0.0.6.md`，内容将直接显示在 GitHub Releases |
| [中文 README](../README.md) 与 [英文 README](../README.en.md) | 更新两个平台的安装包文件名和安装命令 |

在仓库根目录检查分支、待提交文件、远端标签和[已发布版本](https://github.com/Xpg74138/PigChrono/releases)。
若该版本已正式发布，递增版本号并同步上表文件。

```bash
git status --short --branch
git ls-remote --tags origin refs/tags/v0.0.6
git diff --check
```

使用安装了开发依赖的 Python 3.11 或 3.12 环境执行本地检查。

```bash
python -m pip install -e ".[dev]"
python -m ruff check annot_pipeline scripts tests
python -m ruff format --check annot_pipeline scripts tests
python -m pytest -q
```

## 2. 推送待发布提交

在 `main` 上逐项暂存本次修改。以下命令适用于 0.0.6 的跨盘保存与标注编辑更新。
后续版本按 `git status` 调整新增文件清单。提交前检查暂存区，排除数据、密钥和本地构建产物。

```bash
git add -u -- .github/workflows/release.yml README.md README.en.md annot_pipeline docs scripts tests
git add -- annot_pipeline/clip_io.py annot_pipeline/disk_io.py scripts/check_release.py
git add -- tests/test_clip_io.py tests/test_workflow_fixes.py docs/releasing.md
git diff --cached --stat
git diff --cached --check
git status --short
```

确认清单包含发布说明及全部新增模块后执行以下命令。通过 PR 合并时，以合并后的 `main` 提交为准。

```bash
git commit -m "release: prepare PigChrono v0.0.6"
git push origin main
git rev-parse HEAD
git ls-remote origin refs/heads/main
```

最后两条命令的提交哈希应一致。仅推送 `main` 会运行 CI，相关代码变更还会生成 Windows 预览包。
预览包在 Actions 的 **Artifacts** 内，正式安装包在 **Releases** 内。

## 3. 启动正式发布

1. 打开 [Actions → Release installers](https://github.com/Xpg74138/PigChrono/actions/workflows/release.yml)，点击 **Run workflow**。
2. 分支选择 **main**，版本输入 **0.0.6**，省略前缀 `v`。点击 **Run workflow** 确认。
3. 打开刚启动的运行，核对提交哈希。等待下列任务全部通过。

| 任务 | 检查与产物 |
| --- | --- |
| `plan` | 核对版本、发布说明、已有 Release 和标签指向 |
| `build (windows-2022, windows-x64)` | 测试、PyInstaller 打包、Inno Setup 编译、安装后跨盘打开合成片段 |
| `build (ubuntu-22.04, ubuntu-amd64)` | 测试、构建并安装 DEB、启动已安装应用 |
| `publish` | 汇总双平台产物、生成 SHA-256、复查标签、创建 Release 并标为 Latest |

同一版本只选一种触发方式。推送 `v0.0.6` 标签或创建 `release/v0.0.6` 分支也会触发正式发布。
手动运行时无需提前创建标签、分支或空白 Release。

## 4. 确认用户可以下载

从运行的 **Summary** 打开发布链接，或进入 [Releases](https://github.com/Xpg74138/PigChrono/releases)。
确认 `PigChrono v0.0.6` 标为 **Latest**，展开 **Assets** 并检查三个文件。

- `PigChrono-0.0.6-Windows-x64-Setup.exe`
- `pigchrono_0.0.6_amd64.deb`
- `SHA256SUMS.txt`

GitHub 自动生成的 Source code 压缩包另计。下载目标平台安装包及校验文件，核对对应的 SHA-256 值。

Windows PowerShell

```powershell
Get-FileHash .\PigChrono-0.0.6-Windows-x64-Setup.exe -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

Ubuntu

```bash
sha256sum --check --ignore-missing SHA256SUMS.txt
```

## 发布失败时

| 现象 | 处理 |
| --- | --- |
| 只有 Windows 预览包 | 查看是否运行了 **Release installers**，并检查其 `publish` 任务 |
| `Release ... already exists` | 查看同名正式版和草稿。已发布的版本保留，修订版使用新版本号 |
| `Tag ... points to ...` | 核对标签所指提交。若要发布另一份代码，使用新版本号，保留原标签 |
| 版本校验失败 | 对照第 1 步，并检查输入是否含 `v` |
| 某个平台构建失败 | 查看该平台第一个失败步骤。临时故障可重跑失败任务，代码修正后从新提交重新运行 |
| `publish` 权限不足 | 检查仓库或组织的 Actions 策略及标签规则，发布任务需要 `contents: write` |
| 上传中断 | 先检查 Releases、草稿和标签。确认没有同名发布且标签指向本次提交，再重跑失败任务 |
