# PigChrono

[中文](README.md) | English

PigChrono is a desktop tool for temporal annotation of pig posture and behaviour,
grounded in instance segmentation (SEG). Select individuals and edit continuous
intervals on a two-lane timeline using frame sequences from fixed-camera videos.

![PigChrono manual workbench with synthetic demo data](docs/images/workbench.png)

## Features

- Select an animal through its SEG; synchronized canvas, inspector and two-lane timeline.
- Independent posture and behaviour: standing and drinking can coexist.
- Continuous intervals, draggable endpoints and precise frame-number editing.
- Autosave for existing records, persistent undo/redo transactions and conflict detection.
- Polygon SEG for drinkers/feeders, with propagation from the first frame to all frames.
- Custom labels with Chinese name, English name, definition and optional target class.
- One JSON document per clip, including nullable legacy annotations.
- 0.25×–4× playback, zoom/pan, keyboard shortcuts, relation arrows and PNG/JSON/CSV/JSONL export.
- PySide6 UI with native-platform Windows `.exe` and Ubuntu `.deb` build scripts.
- Optional webcam gaze recording with interactive 13-point calibration, spatial validation and replay.

## Download and install

Download native installers from [GitHub Releases](https://github.com/Xpg74138/PigChrono/releases):

- Windows 10/11 x64: run `PigChrono-0.0.6-Windows-x64-Setup.exe`.
- Ubuntu 22.04/24.04 amd64: run `sudo apt install ./pigchrono_0.0.6_amd64.deb`.

Launch PigChrono from the application menu. Python is bundled. Windows installers
are not code-signed. Release notes and SHA-256 checksums accompany the downloads.

## Run from source

Use Python 3.11 or 3.12 with PySide6 and Pillow. Run from the repository root:

```bash
python -m venv .venv
```

Ubuntu:

```bash
source .venv/bin/activate
python -m pip install -e .
python annotate_desktop.py
```

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python annotate_desktop.py
```

After installation, `pigchrono` and `python -m annot_pipeline` also launch the app.

Open a clip directly:

```bash
pigchrono --clip-dir "/path/to/frames"
pigchrono --config "/path/to/manual.json" --clip-dir "/path/to/frames"
```

### Demo data

Generate synthetic frames and segmentation labels:

```bash
python scripts/create_demo.py --output workspace/demo/frames
pigchrono --clip-dir workspace/demo/frames
```

## Optional gaze recording

Gaze recording uses the official GazeFollower2 WebSDK 2.4.0 in bundled QtWebEngine.
Open **Gaze** (`Ctrl+Shift+G`), enter your personal Project Key, participant ID and
screen geometry. Defaults are 13 randomized points, automatic sampling, penalty 30,
latency 78 ms and 1-Euro beta 0.005. Independent validation uses 13 random targets.
Recording links gaze to frames, subjects, labels and revisions; offline replay is available.
Validation extends sampling at low frame rates. Failed validation permits recording after
explicit confirmation, preserving both the quality results and the override audit trail.

Capture requires network access and official project authorization; calibration may consume
credits. No demonstration key is included; keys are memory-only and never saved in recordings.
Face video is not saved. Ordinary annotation and existing replay need no key.
See the [gaze guide](docs/gaze.md) and [third-party notices](packaging/INSTALLER-NOTICES.txt).

## Input data


Each clip is a directory of image frames and matching LabelMe/X-AnyLabeling-style JSON files:

```text
dataset/
├── clip_001/
│   ├── frame_000001.jpg
│   ├── frame_000001.json
│   ├── frame_000002.jpg
│   └── frame_000002.json
└── clip_001__annotations.json     # created alongside the frame directory
```

Supported images: `.jpg`, `.jpeg`, `.png`. Filenames are sorted lexicographically;
use zero-padded numbers. The application opens extracted frames, not video files.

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

- Configure accepted pig class names using `annotation.pig_labels`.
- IDs come from `group_id`, `id`, or `track_id`; ID `0` is supported.
- The same pig must have a persistent ID across frames.
- Multiple polygon parts per instance are supported. Pig SEG is read-only.
- Facilities use `drinker`, `feeder` or custom target types, persistent IDs and polygon SEG.

## Annotation workflow

1. Open the frame directory and select a pig on the canvas.
2. Choose posture or behaviour, then a label. New behaviours default to Present.
   You can leave an uncertain target blank and add it later.
3. Press `[` to start an interval. Play with Space or seek to its endpoint.
4. Press `]` or Enter to finish and save the entire interval.
5. For existing records, edit fields or frame bounds directly. Changes are validated
   and saved approximately 450ms after input settles.
6. Drag the red frame number, playhead or time ruler to pause and preview frames. Release to stay on the chosen frame.
7. Drag the white handles to resize a selected interval. Press Delete to remove it.

Each pig has a posture lane and a behaviour lane. At most one posture and one
present behaviour may occupy a frame for that pig. The lanes are independent.
Overlapping intervals trigger a conflict warning and block saving.
Absent/unknown judgements remain distinct from present behaviours.

### Built-in labels

| Dimension | Label | Key | Target |
| --- | --- | --- | --- |
| Posture | Lateral lying | `lateral_lying` | None |
| Posture | Sternal lying | `sternal_lying` | None |
| Posture | Dog sitting | `dog_sitting` | None |
| Posture | Standing, including walking | `standing` | None |
| Posture | Unknown | `unknown` | None |
| Behaviour | Drinking | `drinking_from` | Drinker |
| Behaviour | Feeding | `feeding_from` | Feeder |
| Behaviour | Attacking | `attacking` | Another pig; directed |
| Behaviour | Sleeping | `sleeping` | None |

Lying alone does not prove sleeping. Proximity alone does not prove drinking,
feeding or aggression.

### Labels and target types

Press `Ctrl+L` to search, add, edit or delete custom labels and target types.
Built-in entries are read-only. Enter a Chinese name, an English name and a definition.
The identifier stays fixed after creation. For example, create a Ball target type,
assign it to a new Pushing behaviour, then draw a ball instance in the facility editor.

The workspace stores custom entries in `label_catalog.json`. Saved intervals keep
their original definitions when a label changes or is removed. Update any facilities
and labels using a target type before deleting it.

### Facilities

Draw polygon SEG around each drinker/feeder in the first frame, confirm its class
and ID, then propagate to all frames. Reuse only for a fixed camera,
matching resolution and stationary facilities. Synchronization preserves pig shapes
and creates source backups. A changed camera/resolution requires updated facility SEG.

To remove a facility, select it, click Delete and sync all frames. This also works
for the last facility. Clear or change any behaviour targets that reference the
instance first. Saving a draft leaves the frame SEG files untouched.

### Saving and recovery

- Existing intervals autosave after input settles. Numeric bounds commit on Enter/focus loss.
- Choose a subject, label and applicable judgement before starting an interval.
  Finish to save it, or cancel to discard it.
- Images and SEG are cached by frame. Reload the clip after external SEG changes.
- Existing edits are flushed before changing subjects/clips, exporting or closing.
- A failed write retains the draft and exposes Retry; `Ctrl+S` retries saving.
- `Ctrl+Z` cancels a pending edit or undoes the last saved transaction;
  `Ctrl+Shift+Z` redoes a saved transaction. Undo/redo also write to disk.
- Undo history is limited to the current clip/session and 100 transactions / approximately 64MiB.
- External modification of the annotation JSON blocks overwrites. Avoid simultaneous editors.
- Facility propagation has separate confirmation/backups and is not part of interval undo history.

### Shortcuts

Windows and Ubuntu use the same Ctrl-based bindings. `F1` shows the complete list.

| Action | Shortcut |
| --- | --- |
| Open clip / Manage labels | `Ctrl+O` / `Ctrl+L` |
| Lateral / Sternal / Sitting / Standing / Unknown | `1` / `2` / `3` / `4` / `8` |
| Drinking / Feeding / Attacking / Sleeping | `5` / `6` / `7` / `9` |
| Posture / Behaviour mode | `Ctrl+3` / `Ctrl+4` |
| Start / Finish-save range | `[` / `]` or Enter |
| Start / Finish while typing notes | `Ctrl+[` / `Ctrl+]` |
| Play/pause | Space |
| Previous/next frame; ±1 second | `←` / `→`; `Shift+←` / `Shift+→` |
| First / Last / Jump to frame | `Home` / `End` / `G` |
| Previous/next pig; cycle target | `A` / `D`; `Q` / `E` |
| Present / Absent / Unknown | `Y` / `N` / `U` |
| Slower/faster playback | `Ctrl+,` / `Ctrl+.` |
| Undo / Redo | `Ctrl+Z` / `Ctrl+Shift+Z` |
| Delete interval / Edit selected | `Delete` / `F2` |
| Pan / Zoom / Fit | Hold `H` and drag or middle-drag / Wheel / `F` |
| Focus mode / Cancel | `F11` / `Esc` |
| Command search / Help | `Ctrl+K` / `F1` |

Text fields retain normal typing, spaces and text undo.

## Configuration and storage

See [configs/manual.example.json](configs/manual.example.json):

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

FPS means the actual saved-image sampling rate, not playback speed. Existing annotation
metadata takes precedence and locks FPS to preserve frame/time alignment.
Relative paths resolve against the nearest project directory with
`pyproject.toml`, or the configuration directory if none exists.
See [configs/facilities.example.json](configs/facilities.example.json) for facility configuration.

One `<frame-directory>__annotations.json` stores `postures`, `relations`,
`legacy_behaviors` and `manual_corrections` using schema `pig-annotations/1.0`.
The file defaults to the folder beside the frame directory. The app and data can be on different drives.
For read-only media, choose **文件 → 更改标注保存目录** to copy the current clip's annotations
to a writable directory. Edits, undo and redo then use that copy. If finishing an interval
failed, press `]` again after switching. The app remembers the choice by the full frame
directory path. Hover over the save status to see the active file. **文件 → 恢复片段原标注目录**
reloads the original location and keeps both copies separate. **文件 → 复制最近错误详情**
copies the latest error and paths to the clipboard.

Frames are 1-based, the first image is time zero and endpoints are inclusive.
`#1–50` and `#51–100` are adjacent, not overlapping.
Timestamps are `(frame - 1) / fps`; duration is `(last - first + 1) / fps`.
See [data format](docs/data-format.md).

Legacy posture/behaviour CSV files remain readable. Editing writes unified JSON;
the original CSV files are not automatically removed. Missing fields remain nullable.

```bash
python scripts/convert_annotations_json.py --frames-dir "/path/to/frames"
```

Conversion preserves source files by default. `--archive-csv` is supported only on Linux with GIO trash.

## Development

The package separates app startup, frame/SEG playback, annotation services,
the workbench, atomic commands/history, document storage and label definitions.
See [architecture](docs/architecture.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
python -m pip install -e ".[dev]"
python -m ruff check annot_pipeline scripts tests
python -m ruff format --check annot_pipeline scripts tests
python -m pytest
```

Use `QT_QPA_PLATFORM=offscreen` when running tests without a display.

## Desktop builds

Install build dependencies and run on the target operating system:

```bash
python -m pip install -e ".[desktop-build]"
python scripts/build_desktop.py --deb   # Ubuntu amd64
python scripts/build_desktop.py         # Windows
```

Output: `build/desktop/`. Windows produces a complete `dist/PigChrono/` runtime
directory; compile `packaging/windows.iss` with Inno Setup to create the installer.
Ubuntu output is `pigchrono_0.0.6_amd64.deb`.
The installer includes QtWebEngine, QtWebChannel and local bridge assets, with no
separate Python gaze environment or GazeFollower 1 models. Installer checks do not
access cameras or authorize the SDK. Actual capture requires network access and a personal key.

Follow the [release checklist](docs/releasing.md). After pushing the release commit, run
[Release installers](https://github.com/Xpg74138/PigChrono/actions/workflows/release.yml)
on `main` with the version number (e.g. `0.0.6`). Both installers and `SHA256SUMS.txt`
appear under [Releases](https://github.com/Xpg74138/PigChrono/releases) after both platforms
pass the tests and installation checks.

For Windows test builds, use [Windows preview installer](.github/workflows/windows-preview.yml).
App/build/test changes pushed to `main` trigger a build; manual runs are also supported.
Download **PigChrono-Windows-Gaze-Preview** from the successful run's **Artifacts**,
unzip it and run the `.exe` whose name contains `gaze` and the commit's short SHA.
The preview includes QtWebEngine, requires a personal key for gaze capture, expires after 14 days,
and does not create tags or replace existing Releases.

## License

Code: [MIT](LICENSE). Bundled Noto fonts retain their
[original license](annot_pipeline/resources/fonts/LICENSE.Noto.txt).
PySide6, Pillow and other dependencies remain under their respective licenses.
GazeFollower2 SDK, models and services retain their official licensing and authorization terms. See [installer notices](packaging/INSTALLER-NOTICES.txt).
