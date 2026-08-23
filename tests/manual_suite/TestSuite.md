# Manual test suite — playback and navigation

Exercise navigation modes systematically and record results when behaviour diverges from [Specification.md](../../Specification.md) and [Architecture.md](../../Architecture.md) (§ *End-to-end strategy*, § *Paint timing: seek vs playback*, § *Timeline slider scrub lifecycle*).

[Issues.md](../../Issues.md) is **historical** (pre-KDS); file new defects against the normative docs above, not Issue IDs, unless re-validated.

---

## Terminology (shared with Specification / Architecture)

| Term | Meaning |
|------|---------|
| **Comparison clock** | Master position **T** + sync offset **Δ** (integer ticks). Video 1 at **T**, video 2 at **T + Δ** in comparison time. |
| **Intent** | Where the user asked to be (**T**, **Δ**). Timeline slider and control-panel position label (**T** in seconds only — no frame ordinals on the label). |
| **Target PTS** | Per-stream `target_pts_*` derived from intent — scheduling input to the cache. |
| **Committed picture** | What is on screen after delivery (`presentation_key`, overlay from that package). |
| **KDS** | Keyframe-delimited sequence: one keyframe → next keyframe in **decode-walk order** (`seek_to_keyframe` + `fill_kds`). Not stepping authority by itself. |
| **Access plan** | RAP seek + prime chain (when **N > 1**) + playhead fill to cache picture **T**. |
| **`KdsSegment`** | Metadata per `fill_kds` burst; **step lattice** neighbours from playhead segment’s presentation-time PTS list. |
| **KDS decode-walk order** | Order pictures emerge during `fill_kds` (PTS not monotonic in walk). |
| **Presentation-time order** | Ascending stream PTS. |
| **Step lattice** | `prev`/`next` = presentation-time adjacent PTS within retained **`KdsSegment`** span(s). |
| **Seeking** | Scrub (drag/release), ±10 s keyboard seek, load settle, REPL `seek-*`, paused **Δ** refresh. |
| **`deliver_at_targets`** | `PlaybackController` path for **seeking**: explicit `(target_pts_v1, target_pts_v2)` → both cache requests → **paired paint** (one UI cycle when both results ready). |
| **Paired paint** | Both panes update together — **only for seeking** (including scrub **release**). |
| **Per-pane paint** | Each pane updates when **its** `FrameResult` is ready — **playback** and **frame step** (video 2 may paint between video 1 updates). |
| **Scrub drag (preview)** | `request_preview` / `seek_to_keyframe` only — rough keyframe per stream; **paired paint**; no `fill_kds`; prefill off. |
| **Scrub release (committed seek)** | `deliver_at_targets` (committed) — **frame-accurate** picture at slider PTS (**access plan** on miss; last cached PTS ≤ target), **not** keyframe-only; **paired paint**. |
| **Step-lattice-led step** | `.` / `,` on video 1 use `next_presentation_pts` / `prev_presentation_pts` from **step lattice** when known; V2 at **T + Δ**; reconcile **T** from V1 delivery. Pair A: **0 → 1 → 2** in presentation-time order (not decode-walk order). |
| **`InfoPaneSnapshot`** | Parsed pane overlay from REPL `info` (`tests/manual_suite/info_parser.py`) — not Architecture’s delivery-bundle `PaneSnapshot`. |

**Do not use “lockstep”** in new notes — it mixed “same callback” with “same frame index.” Prefer **paired paint** vs **per-pane paint** and **comparison-time alignment**.

**Human procedures:** see [MANUAL.md](../../MANUAL.md). **REPL automation:** [CONTRIBUTING.md](../../CONTRIBUTING.md#script-repl) and below.

### Navigation mode → paint rule (normative)

| User action | Delivery | Paint |
|-------------|----------|-------|
| Forward / reverse **play** | Per-stream `request_committed` when target PTS crosses lattice | **Per-pane** |
| **Frame step** (`,` / `.`) | Per-stream committed; V1 PTS-first | **Per-pane** |
| Slider **drag** | `deliver_at_targets` (preview) | **Paired** (rough keyframe) |
| Slider **release**, ±10 s, load, `seek-*` | `deliver_at_targets` (committed, frame-accurate PTS) | **Paired** |

---

## Automated runs

Two pytest classes in `tests/test_manual_suite_integration.py`:

| Class | What it checks |
|-------|----------------|
| **`TestManualSuiteSyncIntegration`** | Controls, timeline/sync, pane overlays via `info` checkpoints (comparison clock + committed pictures). **Not** real-time FPS. |
| **`TestManualSuitePlaybackRate`** | Timed ``play`` delivers panes within **2×** nominal frame period (`VC_PLAY_PERF`). |

### Pytest name ↔ legacy MT ID

Legacy MT IDs are kept for spreadsheets; descriptions use current terminology.

| Pytest method | MT | Target |
|---------------|-----|--------|
| `test_after_load_first_forward_step_advances_one_frame_not_prefetch_cursor` | 00 | Load + first `.` → V1 **step lattice** advance **0 → 1** (presentation-time order on pair A; not decode-walk / prefetch cursor jump) |
| `test_forward_frame_step_from_start_both_panes_time_aligned_at_checkpoints` | 01 | 30× `.` — at each `info`, V1/V2 **Time** aligned (Δ=0); **Frame** match on pair A |
| `test_backward_frame_step_returns_to_start_after_forward_batch` | 02 | +30 then −30 `.` back to start anchor |
| `test_seek_absolute_displays_middle_timeline_both_panes` | 03 | **Seek:** `seek-absolute 5.0` — **paired paint**, frame-accurate at ~5 s |
| `test_forward_frame_step_from_middle_without_backward_flash` | 04 | After seek: 10× `.` — no backward flash on forward step |
| `test_backward_frame_step_from_middle_returns_to_anchor` | 05 | Mid seek +10/−10 `.` |
| `test_forward_play_from_middle_reaches_end_timeline_position` | 06 | **Play:** mid + `play 5.0` → timeline ~10 s (per-pane paint during play) |
| `test_reverse_play_from_middle_returns_to_start` | 07 | Mid + `play -5.0` → ~0 s |
| `test_forward_play_from_start_reaches_five_second_position` | 08 | `play 5.0` from t=0 |
| `test_step_forward_backward_forward_maintains_frame_index_continuity` | 09 | +30/−30/+5 index continuity on V1 |
| `test_coarse_seek_plus_frame_step_interaction` | 10 | **Seek** ±10 s + single `.` |
| `test_frame_step_after_timed_play_updates_both_panes` | 11 | `play 1.0` then step ±1 (per-pane paint after play) |
| `test_sync_offset_absolute_then_forward_step` | 12 | Δ=+5 frames then `.` |
| `test_play_scrub_play_handoff_without_frozen_pane` | 13 | play → **seek** → play |
| `test_play_direction_chain_forward_and_reverse` | 14 | Forward/reverse play chain |
| `test_unlike_fps_pair_times_stay_locked_at_zero_offset` | 15 | Pair C: **Time** aligned at Δ=0 across `.` batch; **Frame** may differ |
| `test_second_cfr_sample_first_step_advances_one_frame` | 16 | Pair B, first `.` |
| `test_forward_play_delivery_at_nominal_fps_from_middle` | PERF | `VC_PLAY_PERF` / 2× frame period |

```bash
RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py -v
RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py::TestManualSuiteSyncIntegration::test_after_load_first_forward_step_advances_one_frame_not_prefetch_cursor -v
RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py::TestManualSuitePlaybackRate -v
```

Sync pass/fail compares `info` blocks to the **Expected `info`** tables below. Every script ends with `quit`. **`play <seconds>`** blocks until timed playback auto-pauses.

Each MT test issues **`info`** at checkpoints; those blocks report pane overlay text plus timeline/sync slider state (see §1.6). Use them as the primary pass/fail signal for “what the GUI is showing,” alongside `[FrameDebug]` lines in §1.5 when debugging interactively.

**Implementation note:** Tests run against **goal-state** APIs (`request_committed`, `deliver_at_targets`, per-pane play tick). Pass/fail tables assume behaviour from Specification / Architecture.

---

## 1. Prerequisites

### 1.1 Environment

| Item | Value |
|------|--------|
| Build | Current branch; record `git rev-parse --short HEAD` locally if useful |
| OS | e.g. macOS 12.x |
| Launch | `poetry run video-comparator` with optional positional video paths (see §1.2) |
| Scripted control | `RUN_GUI_INTEGRATION=1` pytest (see above) or `--repl` manually; see [CONTRIBUTING.md](../../CONTRIBUTING.md#script-repl) |
| Debug (recommended for capture) | `DEBUG_PRINT_FRAMEDEBUG=1` — cache/prefill/step lines to stderr |
| Debug (optional visual) | `DEBUG_FORCE_UNIQUE_FRAMES=1` — makes frames visually distinct when diagnosing wrong index |

### 1.2 Media matrix (`file_example_*` set)

Normative fixtures live under `tests/sample_data/` and match `file_example_*` per **Architecture.md** (§ Media Loading). Optional dev inputs (`demo1_*`, etc.) are not used in this suite.

Run the **core suite** on at least these pairs:

| ID | Video 1 | Video 2 | Purpose |
|----|---------|---------|---------|
| **A** | `file_example_AVI_640_800kB_12fps_with_1s_black.mp4` | same file | **Primary control:** identical CFR, same path twice (independent decode/cache per pane) |
| **B** | `file_example_AVI_480_750kB_24fps_with_1s_black.mp4` | same file | Second CFR sample (different resolution/fps metadata) |
| **C** | `file_example_AVI_480_750kB_24fps_with_1s_black.mp4` | `file_example_AVI_640_800kB_12fps_with_1s_black.mp4` | Unlike fps (24 vs 12) + 1 s black leader at start |
| **D** | `file_example_AVI_640_800kB_12fps_with_1s_black.mp4` | `file_example_AVI_480_750kB_24fps_with_1s_black.mp4` | Manual unlike-fps spot-check (same `file_example_*` pair as **C**; pane order may be swapped) |

**Optional (later):** high-fps unlike-fps stress — not required for baseline manual runs.

CLI preload examples (Δ=0), from repo root:

```bash
# Pair A — identical file twice (control); --repl for stdin scripting
DEBUG_PRINT_FRAMEDEBUG=1 poetry run video-comparator --repl \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4 \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4

# Pair C — unlike fps + black leader
DEBUG_PRINT_FRAMEDEBUG=1 poetry run video-comparator \
  tests/sample_data/file_example_AVI_480_750kB_24fps_with_1s_black.mp4 \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4
```

With optional visual debug (pair A):

```bash
DEBUG_FORCE_UNIQUE_FRAMES=1 DEBUG_PRINT_FRAMEDEBUG=1 poetry run video-comparator \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4 \
  tests/sample_data/file_example_AVI_640_800kB_12fps_with_1s_black.mp4
```

### 1.3 Standard starting state (unless test says otherwise)

1. **Fresh launch** (quit app between sessions for baseline tests).
2. **Both videos loaded** (CLI or File → Open).
3. **Playback: STOPPED** (press Stop if needed; normative: **T = 0**).
4. **Sync offset Δ = 0** (sync slider centred; ±1 not used).
5. **Timeline at start** (slider at 0) — except tests that scrub to middle.
6. **Zoom 1×**, default pan (Reset Zoom / Reset Pan if you changed them earlier).

### 1.4 What to watch on screen

| Location | Fields to record |
|----------|------------------|
| Video 1 pane overlay | **Committed** time / frame (from displayed picture, not intent **T** alone) |
| Video 2 pane overlay | Same — **its** delivery package |
| Timeline slider | **Intent** **T** (may lead panes during play) |
| Both panes | Picture change (Y/N), backward flash on forward `.` (Y/N), freeze (Y/N) |

**Scripted runs:** REPL **`info`** prints pane `Time:` / `Frame:` plus `timeline_slider_ms` and `timeline_label` (see §1.6).

**Comparison-time check (Δ=0):** At each **`info` checkpoint** (after steps or seeks complete), video 2 **Time:** should match video 1 **Time:** (same comparison instant). **Frame:** indices may differ on unlike-fps pairs **C** / **D**.

**During play (manual):** Video 2 may **paint** on timer ticks where video 1 does not (and vice versa) — **per-pane paint** is expected. Do not require both panes to flash on the same wall-clock tick.

**On seek release / `seek-absolute`:** Both panes should update together (**paired paint**) to **frame-accurate** positions at the target PTS, not keyframe-only.

**Pair A — frame step:** On each `.`, V1 overlay should advance **0 → 1 → 2 …** (not 0 → 10 on the first step).

### 1.5 Reading `DEBUG_PRINT_FRAMEDEBUG` output

Capture is optional; use patterns below. **Target** builds log KDS `request_committed` / `request_preview` and `deliver_at_targets` on seek.

| Log line | Meaning |
|----------------------------|---------|
| `PlaybackController: requesting frames at position …` | Discontinuous path (load, scrub, sync) |
| `FrameCache: request received for first_pts=…` | KDS committed/preview request |
| `CACHE MISS` / `PREFETCH MISS` | Target not in cache; decode or background fill |
| `Step forward requested: ticks X -> Y` | Master **T** advanced (frame period or reconciled from V1 PTS) |
| `Application: frame discarded before render (missing)` | One pane not ready; paired callback fired early |
| `Application: rendering to panes frame_v1=… frame_v2=…` | What hit the screen |

**Healthy first `.` on pair A (target):** one step worth of **T** advance; overlay **0 → 1**; no burst of ten+ prefetch misses for one keypress.

**Red flags (implementation, not spec):** first `.` shows `CACHE MISS (ordinal 10)` and `frame_v1=10` while **T** moved one period; duplicate load prefill storms; video 2 **Time:** creeping ahead of video 1 on every `.` at Δ=0.

### 1.6 REPL `info` output format

Authoritative field definitions: **Specification.md** §14 and **Architecture.md** *Script REPL*. This section is procedural QA reference only.

`info` is implemented in `Application._repl_info()` and does not require motion commands. Example block (goal-state label — seconds only on control-panel position label):

```text
OK:
timeline_slider_ms=0
timeline_label='00:00:00.000'
offset_slider_frames=0
offset_label='Offset: +0 frames'
video1:
  File: file_example_AVI_640_800kB_12fps_with_1s_black.mp4 (…)
  Dimensions: 640x360 @ 12.000 fps
  Time: 0.000s / Frame: 0
  Zoom: 1.00x
video2:
  File: file_example_AVI_640_800kB_12fps_with_1s_black.mp4 (…)
  Dimensions: 640x360 @ 12.000 fps
  Time: 0.000s / Frame: 0
  Zoom: 1.00x
playback_state=STOPPED
```

| Field | Meaning |
|-------|---------|
| `timeline_slider_ms` | **Intent** master **T** in milliseconds |
| `timeline_label` | Control-panel position label: **intent** **T** as formatted time (`HH:MM:SS.mmm`) — **seconds only**, no frame ordinals |
| `offset_slider_frames` / `offset_label` | Sync **Δ** |
| `videoN:` → `Time:` / `Frame:` | **Committed** overlay for that pane (must match on-screen). **Frame:** = delivered `presentation_key` (PTS ticks). |
| `playback_state` | `STOPPED`, `PAUSED`, or `PLAYING` |

After `step`, `play`, `seek-*`, or `offset-*`, a one-line summary may appear, e.g. `OK: intent_T=1.000 committed_f1=30 committed_f2=30 sync=0 state=STOPPED`.

**Automated grep checks (MT scripts):**

- Every `info` starts with `OK:` when media is loaded.
- `video1:` / `video2:` include `Time:` and `Frame:`.
- `timeline_slider_ms` ≈ video 1 `Time:` within ~50 ms at **checkpoints** (slider = intent **T**; may lead during play).
- `timeline_label` time portion matches intent **T** / `timeline_slider_ms` (seconds-only label).
- `video1:` / `video2:` **Frame:** lines match `committed_f1` / `committed_f2` on one-line summaries when present (both are PTS ticks).

**Pair A / B (Δ=0, identical file):** At each **`info` after step or seek** (checkpoint), V1 and V2 **Time:** match; **Frame:** match. During continuous **play**, panes may paint on different ticks (**per-pane paint** — do not require simultaneous updates).

**Pair C / D (unlike fps):** **Time:** match at Δ=0 at checkpoints; **Frame:** may differ. Fail if V2 **Time:** drifts ahead of V1 across a `.` batch.

**Normative vs bug (pair A, MT-00):** After load, stream-open shall use **Policy A** (`request_committed` from `K[0]`). First `step 1` shall advance along the **step lattice** (**0 → 1** in presentation-time order). Observing `Frame: 10` (PTS) while only one master tick advanced → **implementation defect** (prefill/decode-walk cursor ahead of UI step lattice), not a spec change.

### 1.7 REPL timed `play` performance line

When timed `play <seconds>` completes, stdout may include:

```text
VC_PLAY_PERF [{"kind":"delivery","t":0.033,"frame_v1":1,"frame_v2":1,"time_v1":0.033,"time_v2":0.033}, ...]
```

**`TestManualSuitePlaybackRate`:** fails if inter-delivery gaps exceed **2×** nominal frame period. Sync tests check **timeline position** after play, not whether V1/V2 painted on the same tick.

### 1.8 Reference anchors by media pair

FPS in `Dimensions:` comes from container metadata. Use for **`info`** expectations after load / step / **seek** (adjust PTS expectations for actual fixture timing).

| Pair | Videos | Δ=0 start (`info` after load) | `step 1` then `info` | `step 30` then `info` | `seek-absolute 5.0` then `info` |
|------|--------|-------------------------------|----------------------|------------------------|----------------------------------|
| **A** | `file_example_AVI_640_800kB_12fps_with_1s_black.mp4` ×2 | `Frame: 0` (PTS), `Time: 0.000s`, slider `0` | both `Frame: 1` (PTS), `Time` ≈ one 12 fps period | both `Frame: 30` (PTS), `Time` ≈ 2.5 s at 12 fps | slider `5000`, `Time` ≈ 5.000 s — **paired** committed seek |
| **B** | `file_example_AVI_480_750kB_24fps_with_1s_black.mp4` ×2 | same pattern (480×270 @ 24 fps) | same as A (one frame period) | adjust for 24 fps cadence | same as A |
| **C** | 24 fps + black / 12 fps + black | both `Time: 0.000s` at start | **Time** ≈ each other; `Frame` (PTS) may differ | after `step 30`: `Time` ≈ each other | `Time` ≈ 5.0 s both; PTS keys may differ |
| **D** | same as **C** (optional manual) | same as C at t=0 | same as C | same as C | same as C |

---

## 2. Capture template (copy per test run)

```text
Test ID:        MT-__
Media pair:     A / B / C / D  (file_example_* set)
Date:
DEBUG_PRINT_FRAMEDEBUG:  Y / N
DEBUG_FORCE_UNIQUE_FRAMES: Y / N
Defect ref:     (Spec § / Architecture § — not stale Issues.md unless re-validated)

Steps performed:
  (brief)

Expected (normative):
  Seek → paired paint, frame-accurate on release
  Play / step → per-pane paint; comparison Time aligned at Δ=0 checkpoints

Observed:
  Pane 1 — start: frame __ time __
  Pane 1 — end:   frame __ time __
  Pane 2 — start: frame __ time __
  Pane 2 — end:   frame __ time __
  Slider moved when panes did not: Y / N
  Backward flash on forward step: Y / N
  Pane frozen while slider moved: Y / N
  Seek release keyframe-only (Y = bug): Y / N

info checkpoints (paste video1:/video2: Time/Frame):
  info #1:
  info #2:

Terminal (if DEBUG): first `.` jump ordinal __ ; miss storm Y/N
Notes:
```
