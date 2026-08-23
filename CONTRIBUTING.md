# Contributing

## Setting up the environment

Use `poetry`: `poetry install`.

## Technology Stack

### Core Framework: Python + wxPython (wxWidgets)

**Rationale:**
- **Cross-platform support**: Native compatibility with macOS and Linux (and Windows if needed)
- **Minimal dependencies**: No Xcode or complex build tools required - installs via pip/poetry
- **Frame-accurate display control**: Custom `wx.Panel` with `wx.PaintDC` provides pixel-perfect control over zoom and pan operations via transform matrices
- **Native look and feel**: Uses platform-native widgets for consistent user experience
- **Mature ecosystem**: Well-documented, stable, and actively maintained
- **Performance**: Rendering handled by wxWidgets C++ backend, ensuring smooth display operations

### Video Decoding: FFmpeg via PyAV

**Rationale:**
- **Frame-accurate seeking**: Essential requirement — FFmpeg provides precise frame-level seeking capabilities
- **Format support**: Comprehensive support for common formats (MP4, MKV, AVI, ProRes, H.264, H.265)
- **Software decoding**: Version 1 uses software decode only (PyAV/FFmpeg); the application must remain fully functional without GPU or hardware decode backends (see Specification §9)
- **Python integration**: PyAV provides clean Python bindings to FFmpeg's libavcodec/libavformat

### Image Processing: NumPy

**Rationale:**
- **Frame data manipulation**: Efficient handling of decoded video frames as arrays
- **Interoperability**: Seamless conversion between PyAV frame data and wxPython image formats (wx.Bitmap)
- **Performance**: NumPy operations are optimized C implementations

## Architecture Overview

Normative engineering model (KDS decode batches, **access plans**, **`KdsSegment`** step lattice): **[Architecture.md](Architecture.md)** § *Keyframe-delimited sequence (KDS) decode model — L3* (glossary: *Terminology: decode, access, and stepping*). End-user operation: **[MANUAL.md](MANUAL.md)**. Product requirements: **[Specification.md](Specification.md)**.

**Goal state vs tree:** Specification and Architecture describe **target behavior**. **[TODO.md](TODO.md)** tracks what is implemented today and what remains (**BP7b** — segment step lattice, access plans, lookback probe). Do not assume every normative API in those documents already exists in code.

The application follows a modular architecture:

```
┌─────────────────────────────────────┐
│  GUI Layer: wxPython (wxWidgets)    │
│  - wx.Frame, wx.Panel               │
│  - Custom video pane widgets        │
│  - Standard controls (sliders, etc.)│
└─────────────────────────────────────┘
           ↓
┌─────────────────────────────────────┐
│  Video Processing: PyAV (FFmpeg)    │
│  - Frame-accurate decoding          │
│  - Frame-accurate seeking           │
│  - Format support                   │
└─────────────────────────────────────┘
           ↓
┌─────────────────────────────────────┐
│  Image Processing: NumPy            │
│  - Frame data manipulation          │
│  - Scaling/transformation           │
└─────────────────────────────────────┘
           ↓
┌─────────────────────────────────────┐
│  Display: wx.Bitmap                 │
│  - Zoom/pan via custom PaintDC      │
└─────────────────────────────────────┘
```

## Key Design Principles

1. **Frame Accuracy First**: The application prioritizes precise frame selection and display over raw processing speed. Frame decoding and rendering are handled by optimized C/C++ libraries (FFmpeg and wxWidgets), while Python orchestrates the control logic.

2. **Exact Display Control**: Using wxPython's `wx.PaintDC` with transform matrices in custom `wx.Panel` widgets, the application can display any portion of any frame at any zoom level with pixel-level precision.

3. **Modular Design**: The architecture separates concerns (decoding, display, control) per **Architecture.md**.

## Dependencies

See `pyproject.toml` for complete dependency specifications. Key dependencies:

- **wxPython**: wxWidgets Python bindings for cross-platform GUI (no Xcode required)
- **av** (PyAV): FFmpeg Python bindings for video decoding
- **numpy**: Frame data manipulation and array operations

## Development Setup

This project uses Poetry for dependency management. To set up the development environment:

```bash
poetry install
```

## Requirements

- Python 3.10 or higher
- FFmpeg libraries (installed system-wide or via package manager)
- wxWidgets runtime libraries (included with wxPython package)

## Keyboard shortcuts (defaults, developers)

Authoritative end-user copy: **[MANUAL.md](MANUAL.md)**. Normative semantics: **`Specification.md`** (§§3–7, §11). The main window handles **`EVT_CHAR_HOOK`** so shortcuts run before focused children (video panes, sliders, etc.) consume keys.

| Key | Action |
|-----|--------|
| **Space** | Play/pause: pauses when playing; **unpause always forward**; from stopped (with media), start forward |
| **Shift+Space** | From **paused**: unpause **always reverse**; from **stopped**: start reverse; while **playing**, toggles direction (forward ↔ reverse) |
| **← / →** | Seek timeline **10 seconds** backward / forward (clamped) |
| **.** (period) | Step **forward** one frame |
| **,** (comma) | Step **backward** one frame |
| **−** (minus) | Sync offset **−1** frame (when both videos loaded) |
| **=** (equals) | Sync offset **+1** frame (when both videos loaded) |

Other defaults: **Ctrl+S** Stop, **Ctrl+L** layout, **Ctrl+Shift+M** scaling, **Ctrl+[** / **Ctrl+]** zoom out/in, **0** reset zoom (see `Architecture.md` §9).

## Testing

The project uses pytest for unit and integration tests. Test files are located in the `tests/` directory.

### Test Data

Test video files are in `tests/sample_data/`. **Normative fixtures** match `file_example_*` per **Architecture.md** (§ Media Loading & Metadata), e.g.:

- `tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4`
- `tests/sample_data/file_example_AVI_480_750kB_24fps_with_1s_black.mp4`

Other filenames (e.g. `demo1_*`) are optional dev inputs only.

### Testing wxPython Components

wxPython components should be mocked in unit tests. No test fixtures are currently available for wxPython widgets. Consider using context manager-based mocking (e.g., `unittest.mock.patch`) rather than decorators, following the project's testing conventions.

### Script REPL

Launch with `--repl` to drive the live GUI from stdin (one command per line). Commands run on the wx main thread. Normative grammar: `src/video_comparator/app/script_repl.py` (`ReplCommand`, `parse_repl_line`). Architecture: *Script REPL* in [Architecture.md](Architecture.md). Specification: §14.

#### Commands (verbs and arguments)

| `ReplCommand` constant | CLI line | Argument type |
|------------------------|----------|---------------|
| `STEP` | `step` | signed **integer** (frames) |
| `PLAY` | `play` | signed **float** (timeline seconds; auto-pause) |
| `STOP` | `stop` | none |
| `INFO` | `info` | none |
| `QUIT` | `quit` | none |
| `OFFSET_RELATIVE` | `offset-relative` | signed **integer** (frames) |
| `OFFSET_ABSOLUTE` | `offset-absolute` | signed **integer** (frames) |
| `SEEK_RELATIVE` | `seek-relative` | signed **float** (seconds) |
| `SEEK_ABSOLUTE` | `seek-absolute` | **float** ≥ 0 (seconds) |

**Builders for tests** (preferred over string literals):

```python
from video_comparator.app.script_repl import ReplCommand

ReplCommand.step(30)              # "step 30"
ReplCommand.play(5.0)             # "play 5.0"
ReplCommand.seek_absolute(12.5)   # "seek-absolute 12.5"
ReplCommand.offset_relative(-1)   # "offset-relative -1"
ReplCommand.INFO                  # "info"  (use constant for no-arg verbs)
```

Parser sets: `TIME_COMMANDS`, `FRAME_COMMANDS`, `NO_ARG_COMMANDS`, `ALL_COMMANDS`.

#### Launch

```bash
poetry run video-comparator --repl \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4 \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4
```

Readiness line: `[repl] ready (commands: …)`. Blank lines and `#` comments are ignored. Motion commands need ≥1 loaded video; `info` and `quit` do not.

#### Responses

- Immediate success: `OK: intent_T=<seconds> committed_f1=<frame> committed_f2=<frame> sync=<frames> state=<PLAYING|PAUSED|STOPPED>` (`intent_T` = master **T**; `committed_f*` = pane overlay **Frame:** / `presentation_key` PTS ticks from the committed delivery package)
- Error: `ERR: <message>`
- `info`: multiline block starting with `OK:`; ends with `playback_state=…` — field list in **Architecture.md** *Script REPL* and **Specification.md** §14 (`timeline_slider_ms` / `timeline_label` = intent **T**; `video1:` / `video2:` = committed pane overlays). Procedural examples: [tests/manual_suite/TestSuite.md](tests/manual_suite/TestSuite.md) §1.6 (non-normative).
- Timed `play`: final `OK:` (and optional `VC_PLAY_PERF …` JSON line) prints when auto-pause completes; stdin lines sent during play are **queued** and run afterward

#### Automated test harness

Integration tests use `tests/manual_suite/session.py` (`ReplIntegrationSession`) and constants from `tests/manual_suite/repl_io.py`:

| Symbol | Purpose |
|--------|---------|
| `REPL_READY_MARKER` | `"[repl] ready"` after spawn |
| `INFO_DONE_PREFIX` | `"playback_state="` — end of `info` response |
| `PLAY_PERF_PREFIX` | `"VC_PLAY_PERF "` — optional line after timed `play` |
| `DEFAULT_IO_TIMEOUT_SECONDS` | Default per-command stdout timeout (env `REPL_IO_TIMEOUT`) |
| `repl_command_io_timeout_seconds(cmd)` | Scaled timeout for `play N` |

Build command lists with `ReplCommand` and assert checkpoints with `ReplCommand.INFO`. Run:

```bash
RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py -v
```

See [tests/manual_suite/TestSuite.md](tests/manual_suite/TestSuite.md) for manual QA procedures (non-normative; must match Spec/Architecture).

### Running Tests

Run the validation script to execute all linting and tests:

```bash
./validate.sh
```

This runs:
- `isort` for import sorting
- `black` for code formatting
- `mypy` for type checking
- `pytest` for unit and integration tests
