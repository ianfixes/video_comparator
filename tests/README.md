# Conventions for tests

**Goal state vs tree:** **Specification.md** and **Architecture.md** describe normative behaviour (KDS batches, **access plans**, **`KdsSegment`** step lattice, `request_committed` / `request_preview`, `deliver_at_targets`, per-pane play/step paint). After Phase 0 purge, **legacy APIs are gone**. Tests for build phases not yet gated are skipped with `@unittest.skip("requires-BPn")` per **[TODO.md](../TODO.md)** *Linear Development Contract*.

**Active unit tests (default `validate.sh`):** Through **BP4** — `test_video_decoder.py`, `test_frame_cache.py`, `test_prefill_strategy.py`, `test_presentation_ticks.py`, `test_frame_result.py`, foundation tests (BP1). **BP6+** — `test_playback_controller.py` (partial). Picture-correctness on real AVI: `test_avi640_picture_correctness.py` (**KDS decode-walk** raster oracle). **BP7b** goal-state tests are skipped with `@unittest.skip("requires-BP7b")` until segment step lattice ships.

## GUI integration (MT TestSuite)

- `tests/test_manual_suite_integration.py` — two suites with **descriptive pytest names** (legacy MT-00 … MT-16 IDs in docstrings; mapping in `tests/manual_suite/TestSuite.md`):
  - **`TestManualSuiteSyncIntegration`** — `info` checkpoints for comparison clock, sync controls, and committed pane overlays (see terminology in `tests/manual_suite/TestSuite.md`: **paired paint** on seek, **per-pane paint** on play/step).
  - **`TestManualSuitePlaybackRate`** — `test_forward_play_delivery_at_nominal_fps_from_middle`.
- Skipped unless `RUN_GUI_INTEGRATION=1`.

**REPL `info` format (normative):** Architecture.md *Script REPL*; Specification.md §14. TestSuite §1.6 is procedural QA only.

### REPL command lines (use `ReplCommand`, not ad hoc strings)

Normative verbs and builders: `video_comparator.app.script_repl.ReplCommand` (`STEP`, `PLAY`, `INFO`, `seek_absolute`, etc.). Example script:

```python
from video_comparator.app.script_repl import ReplCommand

repl_lines = [
    ReplCommand.INFO,
    ReplCommand.seek_absolute(5.0),
    ReplCommand.step(10),
    ReplCommand.play(5.0),
    ReplCommand.QUIT,
]
```

### REPL subprocess I/O

- `tests/manual_suite/session.py` — spawns `video-comparator --repl`; `ReplIntegrationSession.run_script(repl_lines)`.
- `tests/manual_suite/repl_io.py` — `REPL_READY_MARKER`, `INFO_DONE_PREFIX`, `PLAY_PERF_PREFIX`, timeouts (`repl_command_io_timeout_seconds`).
- `tests/manual_suite/expectations.py` — asserts parsed `info` snapshots (`InfoPaneSnapshot` in `info_parser.py` — parsed REPL output, not Architecture’s delivery-bundle `PaneSnapshot`).

Examples:

- `RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py::TestManualSuiteSyncIntegration -v`
- `RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py::TestManualSuitePlaybackRate -v`

## PyAV KDS decode-walk reference (picture correctness)

- `tests/test_avi640_picture_correctness.py` — pipeline layers compared against an independent `container.decode` walk in **KDS decode-walk order** (`tests/real_media_avi640.py`). Exact `np.array_equal` on RGB rasters; no ffmpeg dependency. **Step-lattice sequence** tests (0→1→2 stepping) are **BP7b** (`requires-BP7b`).
- `tests/test_raster_matching.py` — synthetic unit tests for raster diff / greedy / brute-force matching helpers (no media files).

## Unit tests

- Always use `unittest.TestCase` for test structure
- Never use mocking functionality that works via decorators -- only use functions that are context managers
- DO NOT write unit tests for trivial assignments like setters, getters, or constructors/dataclasses that only assign member variables to the values passed in.
  - If a test only verifies that `obj.field == value` where `value` was the input to the constructor, it's testing trivial assignment and should be removed.
  - Only test constructors/initializers if they contain actual logic (validation, transformation, computation, side effects, etc.).
  - **Example of trivial test to avoid**: Creating a dataclass with `KeyBinding(key_code=5, ...)` and then asserting `binding.key_code == 5`. This just verifies Python/dataclasses work, not the code's behavior.
