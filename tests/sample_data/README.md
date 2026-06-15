# Sample Data Directory

Test video files for unit and integration tests.

## Normative fixtures

Per **Architecture.md** (§ Media Loading & Metadata, § Decode Engine testability), approved fixture paths match:

`tests/sample_data/file_example_*`

Current normative clips:

| File | Role |
|------|------|
| `file_example_AVI_640_800kB_12fps_with_1s_black.mp4` | Primary CFR control (640×360, 12 fps, 1 s black leader) |
| `file_example_AVI_480_750kB_24fps_with_1s_black.mp4` | Second CFR sample (480×270, 24 fps, 1 s black leader) |

Tests and docs must reference these paths (or future `file_example_*` additions) — not bare `.avi` names unless those files are added to the tree.

## Optional dev inputs

Other filenames (e.g. `demo1_*`) may exist for local experiments. They are **not** normative fixture references until renamed to `file_example_*`.

## Usage

Referenced by tests for:

- Metadata extraction (`MetadataExtractor`)
- Frame decoding (`VideoDecoder`)
- Frame-accurate seeking
- GUI integration / manual suite (`tests/manual_suite/TestSuite.md`)

Reference PNG outputs (when generated): `tests/sample_data/reference_frames/<video_stem>/`.
