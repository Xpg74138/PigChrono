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

- Windows 10/11 x64: run `PigChrono-0.0.4-Windows-x64-Setup.exe`.
- Ubuntu 22.04/24.04 amd64: run `sudo apt install ./pigchrono_0.0.4_amd64.deb`.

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

Full desktop builds include a private gaze runtime and public models; no separate
Python setup or model download is needed. Open **Gaze** or press `Ctrl+Shift+G`,
complete 13-point calibration (9 points optional) and independent five-point validation,
then record while annotating. Gaze is linked to displayed frames, subjects, labels and
annotation revisions, with a separate replay canvas. Explicit consent is required;
face video is not saved. See the [gaze guide](docs/gaze.md) for setup, storage, quality
limits and third-party licensing. The gaze component retains GazeFollower's
CC BY-NC-SA 4.0 terms, including its NonCommercial condition.
By default, fixate and press Space or click each target to collect samples.
Choose 720p, 1080p or 480p capture; the panel reports the actual camera resolution and quality warnings.
Calibration waits for stable head/iris geometry and compares affine and feature-ridge mappings
using held-out calibration targets. Targets advance only after enough usable samples;
**View validation points** shows spatial errors and quality-rejection counts.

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
- Facilities use classes `drinker` / `feeder`, persistent IDs and polygon SEG.

## Annotation workflow

1. Open the frame directory and select a pig on the canvas.
2. Choose posture or behaviour, then a label. Select a target for directed behaviours;
   incomplete targets may remain blank for later completion.
3. Press `[` to start an interval. Play with Space or seek to its endpoint.
4. Press `]` or Enter to finish and save the entire interval.
5. For existing records, edit fields or frame bounds directly. Changes are validated
   and saved approximately 450ms after input settles.
6. Drag timeline endpoints to adjust the interval. Press Delete to remove the selected interval.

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
feeding or aggression. Use `Ctrl+L` to inspect definitions or add labels.
Custom labels are stored in the workspace's `label_catalog.json`; saved events carry
a definition snapshot.

### Facilities

Draw polygon SEG around each drinker/feeder in the first frame, confirm its class
and ID, then propagate to all frames. Reuse only for a fixed camera,
matching resolution and stationary facilities. Synchronization preserves pig shapes
and creates source backups. A changed camera/resolution requires updated facility SEG.

### Saving and recovery

- Existing intervals autosave after input settles. Numeric bounds commit on Enter/focus loss.
- New ranges require Start → Finish/save. Cancelling does not write data.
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
Ubuntu output is `pigchrono_0.0.4_amd64.deb`.
The builder creates an isolated gaze build environment using the
[pinned requirements](packaging/gaze-requirements.txt), then ships only the frozen
backend under `dist/PigChrono/gaze-runtime/`. Building requires network access;
installed recording/replay is offline. Build and installation checks run real model
inference on a public example image without opening a camera.

The [release workflow](.github/workflows/release.yml) supports `v*` tags,
`release/v*` branches and manual dispatch. Installers and `SHA256SUMS.txt` are
published after tests and installation checks pass on both platforms.
After committing a version update, push the matching tag (for example, `v0.0.4`),
or enter `0.0.4` under Actions → Release installers → Run workflow.
Use a new version for each release; published installer assets are not overwritten.
Pushing only to `main` does not create a formal Release.

For Windows test builds, use [Windows preview installer](.github/workflows/windows-preview.yml).
App/build/test changes pushed to `main` trigger a build; manual runs are also supported.
Download **PigChrono-Windows-Gaze-Preview** from the successful run's **Artifacts**,
unzip it and run the `.exe` whose name contains `gaze` and the commit's short SHA.
The preview includes the private gaze runtime and public models, expires after 14 days,
and does not create tags or replace existing Releases.

## License

Code: [MIT](LICENSE). Bundled Noto fonts retain their
[original license](annot_pipeline/resources/fonts/LICENSE.Noto.txt).
PySide6, Pillow and other dependencies remain under their respective licenses.
GazeFollower and its public model, included in full desktop builds, retain
CC BY-NC-SA 4.0 terms. See [installer notices](packaging/INSTALLER-NOTICES.txt).
