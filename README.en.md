# PigLabel

[中文](README.md) | English

An **offline, manual desktop annotator** for pig posture and behaviour intervals,
grounded in existing instance segmentation (SEG). Designed for frame sequences
extracted from fixed-camera videos.

![PigLabel manual workbench with synthetic demo data](docs/images/workbench.png)

## Features

- Select an animal through its SEG; synchronized canvas, inspector and two-lane timeline.
- Independent posture and behaviour: standing and drinking can coexist without a combined class.
- Continuous intervals, draggable endpoints and precise frame-number editing.
- Autosave for existing records, persistent undo/redo transactions and conflict detection.
- Polygon SEG for drinkers/feeders; explicitly propagate fixed facilities from the first frame.
- Custom labels with Chinese name, English name, definition and optional target class.
- One JSON document per clip, including nullable legacy annotations.
- 0.25×–4× playback, zoom/pan, keyboard shortcuts, relation arrows and PNG/JSON/CSV/JSONL export.
- PySide6 UI with native-platform Windows `.exe` and Ubuntu `.deb` build scripts.

## Installation

Use Python 3.11 or 3.12. Runtime dependencies are PySide6 and Pillow only.
PyTorch, CUDA and FFmpeg are not required by the application. Run from the repository root:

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

After installation, `piglabel` and `python -m annot_pipeline` also launch the app.
`python annotate_behaviors_manual.py` remains a compatibility launcher.
There is no model mode.

```bash
piglabel --clip-dir "/path/to/frames"
piglabel --config "/path/to/manual.json" --clip-dir "/path/to/frames"
```

### Synthetic demo

```bash
python scripts/create_demo.py --output workspace/demo/frames
piglabel --clip-dir workspace/demo/frames
```

The demo creates synthetic frames and SEG only, with no private farm images or
prefilled behaviour answers. It refuses to overwrite a non-empty directory.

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
- The same pig must have a persistent ID across frames. Identity switches are not repaired.
- Multiple polygon parts per instance are supported. Pig SEG is read-only.
- Facilities use classes `drinker` / `feeder`, persistent IDs and polygon SEG—not bounding boxes.
- Missing objects usually mean missing/mismatched JSON, class names or IDs.

## Annotation workflow

1. Open the frame directory and select a pig on the canvas.
2. Choose posture or behaviour, then a label. Select a target for directed behaviours;
   incomplete targets may remain blank for later completion.
3. Press `[` to start an interval. Play with Space or seek to its endpoint.
4. Press `]` or Enter to finish and save the entire interval.
5. For existing records, edit fields or frame bounds directly. Changes are validated
   and saved approximately 450ms after input settles.
6. Drag timeline endpoints and release to save. Deletion defaults to the selected
   whole interval, not every annotation on the current frame.

Each pig has a posture lane and a behaviour lane. At most one posture and one
present behaviour may occupy a frame for that pig. The lanes are independent.
Conflicting writes are rejected; neighbouring intervals are never shifted or overwritten.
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
feeding or aggression. Definitions live in [label_definitions.py](annot_pipeline/label_definitions.py)
and [annotations.py](annot_pipeline/annotations.py). Use `Ctrl+L` to inspect or add labels.
Custom labels are stored in the workspace's `label_catalog.json`; saved events carry
a definition snapshot so copied annotations remain interpretable.

### Facilities

Draw polygon SEG around each drinker/feeder in the first frame, confirm its class
and ID, then explicitly propagate to all frames. Reuse only for a fixed camera,
matching resolution and stationary facilities. Synchronization preserves pig shapes
and creates source backups. A changed camera/resolution requires updated facility SEG.

### Saving and recovery

- Existing intervals autosave after input settles. Numeric bounds commit on Enter/focus loss;
  IME composition is not interrupted.
- New ranges require Start → Finish/save. Cancelling does not write data.
- Existing edits are flushed before changing subjects/clips, exporting or closing.
- A failed write retains the draft and exposes Retry; `Ctrl+S` retries saving.
- `Ctrl+Z` cancels a pending edit or undoes the last saved transaction;
  `Ctrl+Shift+Z` redoes a saved transaction. Undo/redo also write to disk.
- History is per clip/session, bounded to 100 transactions / approximately 64MiB,
  and is not restored after restarting.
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
metadata takes precedence and locks FPS to preserve frame/time alignment. No FPS input
is shown in the UI. Relative paths resolve against the nearest project directory with
`pyproject.toml`, or the configuration directory if none exists.
Missing facility templates are allowed; an [empty example](configs/facilities.example.json) is provided.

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

Default conversion preserves all source files. Advanced `--archive-csv` requires
Linux/GIO trash and is not part of the Windows workflow.

## Development

The package separates app startup, frame/SEG playback, manual data services,
the current workbench, atomic commands/history, document storage and label definitions.
See [architecture](docs/architecture.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

```bash
python -m pip install -e ".[dev]"
python -m ruff check annot_pipeline scripts tests
python -m ruff format --check annot_pipeline scripts tests
python -m pytest
```

Use `QT_QPA_PLATFORM=offscreen` without a display. CI is configured for Windows/Ubuntu
with Python 3.11/3.12. Local Linux test results do not replace Windows/high-DPI acceptance testing.

## Desktop builds

Build on the target OS; Linux-to-Windows cross-compilation is not provided:

```bash
python -m pip install -e ".[desktop-build]"
python scripts/build_desktop.py --deb   # Ubuntu amd64
python scripts/build_desktop.py         # Windows
```

Output: `build/desktop/`. Distribute `dist/PigLabel/PigLabel.exe` with its entire
directory, not the executable alone. Ubuntu output is `piglabel_0.2.0_amd64.deb`.
Publish binaries through GitHub Releases. Installed configuration lives in user-writable
locations; desktop launchers do not reference developer-machine paths.

## Publishing clean source

Local `workspace/`, weights, research checkouts, reports, credentials, machine-specific
facility templates and build artifacts are ignored, not deleted. Do not upload the
entire working directory. Export an allowlisted source archive instead:

```bash
python scripts/export_source.py --list
python scripts/export_source.py --output /path/to/piglabel-source.zip
```

Inspect the manifest and initialize your Git repository from the extracted `piglabel/`
directory. Only source, tests, documentation, empty examples, icons, fonts and licenses
are included. Existing archives are never overwritten. No remote repository is created
and no push/upload is performed by these scripts.

## License

Code: [MIT](LICENSE). Bundled Noto fonts retain their
[original license](annot_pipeline/resources/fonts/LICENSE.Noto.txt).
PySide6, Pillow and other dependencies remain under their respective licenses.
