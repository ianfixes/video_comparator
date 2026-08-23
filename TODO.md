# TODO: Video Comparator Implementation Plan

This checklist tracks **goal-state** work from **[Specification.md](Specification.md)** and **[Architecture.md](Architecture.md)**. Normative behaviour lives in those documents; this file is the **linear build plan** and test checklist.

**Runtime architecture:** Pipeline layers **L0–L4** (who owns what at runtime) are defined only in [Architecture.md](Architecture.md) (*Pipeline layers (normative)*, *Subsystem index → pipeline layer*). Tags like `(L3)` on bullets below trace to that model — they are **not** build order.

**Normative sources:** [Specification.md](Specification.md), [Architecture.md](Architecture.md). [README.md](README.md) points here. Operator markdown (MANUAL, UI layout diagrams, TestSuite prose, etc.) is **not** a source of truth for this checklist.

---

## Linear Development Contract

1. **Strict sequence:** Work proceeds **BP0 → BP1 → … → BP9** only. Do not start BP *n+1* until every checkbox in BP *n* is `[x]`.
2. **Checkbox means proven:** `[x]` = implemented in the tree **and** covered by passing tests listed in that BP's **Gate** block — not interim or “close enough”.
3. **Within a BP:** Items are ordered top-to-bottom; later bullets may assume earlier bullets in the same BP.
4. **Pre-built shell:** wx UI scaffold (Appendix A) is re-verified inside BP8/BP9 gates, not treated as completed delivery work on its own.
5. **Test skips:** `@unittest.skip` reasons name the BP gate (e.g. `requires-BP6`); see *Testing strategy* below.

**Confidence guarantee:** If you are implementing the first open item in BP *k*, BP0…BP(*k−1*) are done and their gate tests pass.

**Position model (normative):** Master **T** and sync **Δ** in integer nanosecond ticks; per-stream pictures keyed by PTS ticks; **KDS** decode batches + **access plans** (lookback **N**) + **step lattice** on **`KdsSegment`** spans in **L3**; cache APIs (`request_committed`, `request_preview`, `prefetch_ranges`, `cancel_prefetch`); delivery package with step-lattice `prev`/`next` PTS; **paired paint** on seek-class events; **per-pane paint** on play and frame step.

---

## Progress summary

| BP | Focus | Runtime (Arch) | Gate tests | Status |
|----|-------|----------------|------------|--------|
| **BP0** | Legacy purge | — | No legacy APIs in `src/` | **Complete** |
| **BP1** | Foundation core | Foundation | `test_video_metadata.py`, `test_media_loader.py`, Phase 1–3 tests | **Complete** |
| **BP2** | KDS decoder | L3 § Decode | `test_video_decoder.py` (all classes) | **Partial** — primitives; access plans → **BP7b** |
| **BP3** | Cache request service | L3 § Cache | `test_frame_cache.py`, `test_frame_result.py`, FFmpeg PNG gen | **Partial** — PTS service; **`KdsSegment` step lattice** → **BP7b** |
| **BP4** | Prefill + `PtsRange` | L3 § Prefill | `test_prefill_strategy.py`, `test_presentation_ticks.py`, cache prefetch | **Complete** |
| **BP5** | Comparison clock + scheduling | L0 + L1 | `test_timeline_ticks.py`, `test_timeline_controller.py` | **Complete** |
| **BP6** | Delivery orchestration | L2 | `test_playback_controller.py` | **Complete** |
| **BP7** | Step-lattice-led frame step | L0+L1+L2+L3 | Step unit tests; MT-00…MT-16 | **Partial** — delivery plumbing; normative lattice → **BP7b** |
| **BP7b** | `KdsSegment` + access plans | L3 + L2 integration | `requires-BP7b` skipped tests; unskip when shipped | **Not started** |
| **BP8** | Presentation wiring | L4 | `test_ui_controls.py`, `test_video_pane.py`, `test_application.py` | **Complete** (mock gate) |
| **BP9** | REPL + end-to-end acceptance | L4 REPL | `test_script_repl.py`, `test_manual_suite_integration.py`, MT-PERF | **Complete** (mock gate) |

**Docs (normative):** [x] Specification.md and Architecture.md — three-layer KDS model (`KdsSegment`, access plans, step lattice); glossary in Architecture.md *Terminology: decode, access, and stepping*.

**Verification (goal-state):** Unlike-fps fixtures assert **paired paint only on seek-class events**; **per-pane** `presentation_key` cadence on play/step; `prev`/`next` from **playhead `KdsSegment` step lattice** (not global cache sort); pane overlay from package only; two decoders/two caches even for the same file path.

**Next open work:** **BP7b** implementation; optional `RUN_GUI_INTEGRATION=1` MT suite; unskip `requires-BP7b` tests.

---

## BP0 — Legacy purge

**Prerequisite:** — (entry point).

**Status:** Complete. Retained as checklist record.

### Implementation

- [x] Remove legacy L3 decoder/cache APIs (`decode_at_presentation_time`, `request_prefill_frame`, prefetch-worker thread, etc.)
- [x] Remove legacy L1/L2 scheduling and delivery (`protected_presentation_pts_targets`, `TrivialPrefillStrategy`, `request_frames_at_current_position`, CFR display shims)
- [x] Stub broken UI entry points (`TODO(build-l2)` / `TODO(build-l4)`) — no legacy fallbacks
- [x] Delete or skip tests exercising removed APIs
- [x] Delete stale **Issues.md** (pre-KDS symptom list)
- [x] Legacy APIs listed in original Retire section removed from source
- [x] Legacy unit tests deleted or skipped
- [x] `abort_prefetch` → `cancel_prefetch` rename

### Gate

- **Legacy grep:** no `decode_at_presentation_time` / `request_prefill_frame` in `src/`
- **Command:** `./validate.sh`

---

## BP1 — Foundation core

**Prerequisite:** BP0 gate passed.

**Runtime:** Foundation (Arch §2 Media Loading & Metadata; shared types).

### Implementation

**Common types** (`common/types.py`, `cache/frame_result.py`):

- [x] `LayoutOrientation`, `ScalingMode`, `PlaybackState`, `FrameRequestStatus` enums
- [x] `FrameResult` dataclass (base fields)
- [x] Unit tests: enum values, `FrameResult` init cases

**Settings** (`config/settings.py`):

- [x] All fields, validation, serialization — unit tests

**VideoMetadata** (`media/video_metadata.py`):

- [x] PyAV fields, SAR/DAR, `dimensions`, `display_dimensions`, validation — unit tests

**Utilities:**

- [x] Metadata extraction (`VideoMetadata.from_path`): PyAV open, first video stream, errors — unit tests
- [x] **ScalingCalculator:** independent/match_larger, aspect ratio, coordinate transforms — unit tests
- [x] **ErrorDialog / ErrorHandler:** wx dialog wrapper, formatting, logging — unit tests
- [x] **Test fixtures:** `tests/sample_data/file_example_*` normative; `demo1_*` dev-only

**Media loading** (`media/media_loader.py`):

- [x] File dialog, validation, `VideoMetadata.from_path`, ErrorHandler, returns `VideoMetadata` — unit tests

**Error taxonomy (Foundation / load)** — Spec §12:

- [x] **Media loading:** `MetadataExtractionError`, `UnsupportedFormatError`, `NoVideoStreamError`

### Gate

- **Tests:** `tests/test_frame_result.py`, `tests/test_video_metadata.py`, `tests/test_media_loader.py`, `tests/test_scaling_calculator.py`, `tests/test_settings.py`, `tests/test_settings_manager.py`, `tests/test_error_handler.py`, `tests/test_error_dialog.py`
- **Skip unlock:** tests tagged `requires-BP1` become active
- **Command:** `./validate.sh`

---

## BP2 — VideoDecoder KDS `(L3)`

**Prerequisite:** BP1 gate passed.

**Status:** **Partial** — `seek_to_keyframe` / `fill_kds` / `cover_pts_range` exist; **access plans + lookback probe** → **BP7b**.

**Runtime:** L3 § Decode Engine — Arch *Keyframe-delimited sequence (KDS) decode model*.

### Implementation

- [x] `seek_to_keyframe(target_pts_ticks)` — demuxer seek; decode **only** landing keyframe; demuxer at KDS start
- [x] `fill_kds(n, start_pts=None)` — decode `n` full KDS forward; **`n`** chosen by `FrameCache` (typically `n=1`, optional `n>1`)
- [x] `cover_pts_range(start_pts, end_pts)` — bounded inclusive PTS interval → access plan + fill (normative; BP7b wires to same machinery as `request_committed`)
- [x] Selection rule: last picture with PTS ≤ target
- [x] **Single PTS ruler per stream:** decoder uses same `stream_start_pts` / tick domain as L1 scheduling (Arch *PTS rulers*)
- [x] Tests: keyframe-only seek inserts one picture; `fill_kds(1)` fills one KDS; range spans multiple KDS across keyframe boundaries
- [x] Tests: decoder infrastructure (`TestVideoDecoder` — container open/close, context manager, stream selection) on live samples

**Error taxonomy** — Spec §12:

- [x] **Decode engine:** `DecodeError`, `SeekError`, `UnsupportedFormatError` in `video_decoder.py`

### Gate

- **Tests:** `tests/test_video_decoder.py` (all classes)
- **Skip unlock:** tests tagged `requires-BP2` become active
- **Command:** `./validate.sh`

---

## BP3 — FrameCache PTS request service `(L3)`

**Prerequisite:** BP2 gate passed.

**Status:** **Partial** — PTS request service and eviction plumbing exist; **`KdsSegment` + step lattice neighbours** → **BP7b** (current `_lattice_neighbours` = global cache sort, interim only).

**Runtime:** L3 § Frame Cache — Arch *FrameCache is a PTS request service*.

### Implementation

- [x] **`cancel_prefetch()`** — stops background fill without clearing cache; used on step and Stop
- [x] **Cache retention policy** documented: navigation retains pictures; `invalidate()` only on media lifecycle (load/replace, Close Videos)
- [x] **`prepare_for_decoder_close()`** before decoder teardown on load/replace and Close Videos
- [x] **Decoder thread safety:** all `VideoDecoder` entry points serialized via `_decoder_lock` in `FrameCache`
- [x] **`get(presentation_key) -> Optional[np.ndarray]`** — synchronous diagnostics lookup
- [x] **`request_committed(target_pts_ticks) -> FrameResult`** — fill via KDS when needed; return picture with PTS ≤ target
- [x] **`request_preview(target_pts_ticks) -> FrameResult`** — keyframes-only per call (no `fill_kds`)
- [x] **`prefetch_ranges(strategy, decoder)`** — background fill via `cover_pts_range` / `fill_kds`
- [x] **`start_background_prefetch(strategy, decoder)`** — threaded wrapper; skips when a burst is in flight
- [x] **`request_*` preempts** background range fill at decode boundaries (`cancel_prefetch` at start of `request_committed` / `request_preview`; tests in `test_frame_cache.py`)
- [ ] Every success sets `prev_presentation_pts` / `next_presentation_pts` from **step lattice on playhead `KdsSegment`** (currently: global cache sort — **not goal state**)
- [x] **`presentation_key`** on every delivery package; pane `Frame:` shows delivered PTS ticks
- [x] **Backward navigation:** cache-only read when lattice populated; lattice miss refills via `fill_kds` (`lattice_target=True` on frame step — `test_backward_lattice_miss_refills_missing_presentation_key`)
- [x] **Eviction:** protect keys in active ranges + playhead KDS; capacity floor ≥ **1.5×** (target **2×**) largest GOP picture count; LRU for surplus (`test_protected_presentation_keys_survive_lru_before_unprotected`, `test_capacity_floor_tracks_largest_gop`)
- [x] **Two decoders, two caches:** separate `VideoDecoder` + `FrameCache` per pane even when both open the same file path (Spec § independent decode)
- [x] **Integration — decode-walk raster oracle:** `test_avi640_picture_correctness.py` — pipeline vs PyAV **KDS decode-walk** reference (exact RGB at PTS)
- [ ] **Integration — step-lattice sequence:** presentation-time 0→1→2 stepping, **T** after first step → **BP7b** (`requires-BP7b` skipped tests)
- [x] **FrameCache errors:** `InvalidPresentationKeyError` / `CacheCapacityError` surfaced via L2 `PlaybackController._request_stream` → `ErrorHandler` (`test_cache_presentation_key_error_routes_to_error_handler`)
- [x] **Stream anchor shim:** at `target_pts == stream_start_pts`, synthesize cache entry when first segment has no floor (`_maybe_insert_stream_anchor_shim`; committed + preview; `test_anchor_shim_synthesizes_at_stream_start_pts`, `TestTimelineStartCommittedContract`)

**FrameResult delivery package:**

- [x] Base `FrameResult` with `presentation_key`, `resolved_presentation_time_seconds`, status, pixels
- [x] `presentation_key`, `prev_presentation_pts`, `next_presentation_pts` on every success package

### Gate

- **Tests:** `tests/test_frame_cache.py`, `tests/test_frame_result.py`, `tests/test_avi640_picture_correctness.py` (PyAV reference)
- **Skip unlock:** tests tagged `requires-BP3` become active
- **Command:** `./validate.sh`

---

## BP4 — PrefillStrategy + `PtsRange` `(L3)` / `(L1 type)`

**Prerequisite:** BP3 gate passed.

**Runtime:** L3 § Prefill Strategy; `PtsRange` is an L1-owned type consumed by L3 (Arch *Prefill strategy*).

### Implementation

- [x] **`PtsRange` type:** bounded inclusive PTS intervals (`start_pts`…`end_pts`) in `sync/presentation_ticks.py`
- [x] `prefill_ranges() -> list[PtsRange]` — ordered bounded inclusive ranges; chunk sizes **1, 2, 4, 8, 16, 32, 64** nominal frame periods; **no** KDS counts in strategy
- [x] **PLAYING** forward / reverse: uni-directional chunk list only
- [x] **PAUSED:** bidirectional alternating ± chunks (+1, −1, +2, −2, …)
- [x] `prefetch_ranges` / threaded prefetch integration with `FrameCache`
- [x] **Cache prefetch integration tests:** memory limit stops without evicting protected segments; strategy rollover evicts keys outside new strategy; protected set **replaced** per burst (`TestFrameCachePrefetchIntegration` in `test_frame_cache.py`)
- [x] **PrefillStrategy errors (happy path):** `PrefillRangeError` on invalid construction (`test_prefill_strategy.py`); background prefetch decode/seek failures out of scope until reproducible fixtures; user-visible error log deferred

### Gate

- **Tests:** `tests/test_prefill_strategy.py`, `tests/test_presentation_ticks.py` (`PtsRange` validation)
- **Skip unlock:** tests tagged `requires-BP4` become active
- **Command:** `./validate.sh`

---

## BP5 — Comparison clock and scheduling `(L0 + L1)`

**Prerequisite:** BP4 gate passed.

**Runtime:** L0 Comparison clock + L1 Scheduling — Arch *Layer 0*, *Layer 1*, §5 Sync & Timeline.

Spec § *Playback position*; effective range; PTS mapping from (**T**, **Δ**).

### Implementation

- [x] Master **T** and sync **Δ** stored as integer master ticks (`MASTER_TICKS_PER_SECOND = 10⁹`); UI converts to/from float seconds only at boundaries
- [x] Slider and ±10 s seeks operate in tick space
- [x] Frame-step **fallback:** advance **T** by one video 1 nominal frame period when lattice neighbours unknown (`advance_master_by_frame_period`)
- [x] **Effective navigable range:** `get_effective_range_ticks()` clamps **T** so **T** and **T + Δ** lie in overlap
- [x] **`TimelineController.get_target_pts_ticks()`:** returns `(target_pts_v1, target_pts_v2)` for current (**T**, **Δ**)
- [x] Per-stream `target_pts_ticks` from (**T**, **Δ**) via `presentation_pts_ticks_from_seconds` with `stream_start_pts` ruler shared with decode/cache
- [x] Master **T** / **Δ** are the only intent sources; targets derived once per navigation event or tick
- [x] **Scheduling prohibition:** no `int(t × fps)` / CFR frame numbers for cache keys, scheduling targets, or picture identity (CFR helpers chrome-only in `video_pane` / `controls`; scheduling via `TimelineController` + `presentation_pts_ticks_from_seconds`)
- [x] **`InvalidPositionError` / `OutOfRangeError`:** raised on invalid **T**; unit tests for raise paths (`test_timeline_ticks.py`, `test_timeline_controller.py`)
- [x] Tests: unlike-fps + non-zero **Δ** assert resolved presentation times differ exactly by **Δ**; `test_resolved_video2_time_differs_by_sync_offset_ticks`, `test_resolved_pts_ticks_video2_differs_with_offset_unlike_fps`; goal-state paths in `test_timeline_controller.py` (requires-BP5 unskipped)

### Gate

- **Tests:** `tests/test_timeline_ticks.py`, `tests/test_timeline_controller.py`, `tests/test_presentation_ticks.py` (clock/PTS mapping)
- **Skip unlock:** tests tagged `requires-BP5` become active
- **Command:** `./validate.sh`

---

## BP6 — Delivery orchestration `(L2)`

**Prerequisite:** BP5 gate passed.

**Runtime:** L2 Frame delivery — Arch §6 Playback & Stepping; Spec *Frame delivery by navigation mode*, *Acyclic rule*.

### Implementation

**Core delivery:**

- [x] **`DeliveryMode`** enum and **`deliver_at_targets(mode, target_pts_v1, target_pts_v2)`** — normative seek entry point (preview vs committed)
- [x] **`PlaybackController` uses `TimelineController.get_target_pts_ticks()`** exclusively for scheduling targets (`deliver_current`, `refresh_on_sync_offset_change`)
- [x] **Seek-class** paired delivery via `deliver_at_targets` / `deliver_current` / `refresh_on_sync_offset_change` (scrub preview/committed, load, stop, paused **Δ** — Application wiring in BP8)
- [x] **Seek-class error placeholders:** deferred — happy path only; error log window future work
- [x] **Single-video mode:** only loaded stream decodes; other pane gets placeholder `FrameResult`
- [x] **Play timer:** per-stream `request_committed`; paired callback with per-pane packages (pane may no-op when `presentation_key` unchanged)
- [x] **`tick(delta)`** advances **T** in master tick space (continuous play timer path)
- [x] **Boundary halt** (Spec §5): at min/max navigable **T** during play → **PAUSED** at clamped **T** (not **STOPPED**)
- [x] **Play from STOPPED:** one committed delivery at start **T** via `deliver_current` (**paired paint**), then timer ticks skip redundant fetch when lattice not crossed
- [x] **Stop** (Spec §5): **T** = 0, `cancel_prefetch`, committed paired paint at start PTS — no cache `invalidate()`
- [x] **Frame-step delivery (L2 headless):** cancel prefetch, per-stream `request_committed`, paired callback, prefill after step — lattice target selection remains in controller for BP6 delivery plumbing; UI hotkeys in **BP7**
- [x] **Acyclic delivery:** at most one **T** propagation + one reconciliation per step (`test_step_issues_exactly_one_request_per_stream_acyclic`)
- [x] **Paused sync Δ change:** `refresh_on_sync_offset_change()` → committed paired delivery at (**T**, **T + Δ**); no-op while **PLAYING**
- [x] **Sync Δ while PLAYING:** no mid-tick committed refresh; change applies on **next play tick** only
- [x] Wire `cancel_prefetch` before discrete step; prefill per **playback state** after step/seek
- [x] **`PrefillStrategy = None` when STOPPED** (no background prefill at rest)
- [x] Continuous mode: `_stream_needs_tick_delivery` skips fetch when target has not crossed lattice
- [x] Stale prefetch vs scrub-release → play race — **BP8** Application wiring (out of BP6 L2 gate)

**PlaybackController shell (interim wiring — extend under goal delivery above):**

- [x] `PlaybackState` enum; state machine STOPPED ↔ PLAYING ↔ PAUSED
- [x] `play_forward` / `play_reverse` / `pause` / `stop`; frame step forward/backward
- [x] Frame requests delegated via `FrameCache` (no direct decoder calls from controller)
- [x] Reverse ↔ forward toggle during **PLAYING** without timeline jump
- [x] `PlaybackStateError` defined; integrate with `TimelineController` and `ErrorHandler`

**L2 unit tests:**

- [x] Paired paint on seek-class events (`TestPlaybackControllerBP6HappyPath`, `TestPlaybackControllerGoalDelivery`)
- [x] Per-pane cadence on play timer; unlike-fps lattice-cross test (`test_tick_fetches_only_streams_that_cross_lattice_unlike_fps`)
- [x] Midpoint step-then-play and end-of-timeline step no-op (`test_pause_step_forward_at_midpoint_*`, `test_frame_step_forward_at_timeline_end_does_not_advance`)
- [x] State machine, reverse play, pause → step → play continuity, CANCELLED/error handling

### Gate

- **Tests:** `tests/test_playback_controller.py` (mock cache for pure L2; real cache smoke optional)
- **Skip unlock:** tests tagged `requires-BP6` become active
- **Command:** `./validate.sh`

---

## BP7 — Step-lattice-led frame step `(L0 + L1 + L2 + L3 integration)`

**Prerequisite:** BP6 gate passed.

**Status:** **Partial** — delivery plumbing + mock step-lattice tests done; **normative step lattice + stream-open Policy A** → **BP7b**. Headless MT acceptance pending.

**Runtime:** Cross-layer — Spec *Frame stepping (PTS-first)*; Arch *Step-lattice-led frame step*.

### Implementation

- [x] **Step-lattice-led step (plumbing):** `.` / `,` choose V1 `target_pts` from `next_presentation_pts` / `prev_presentation_pts` when known → propagate/reconcile **T** (headless + REPL unit tests; UI hotkeys in **BP8**)
- [x] **Frame step delivery:** per-stream `request_committed` with `lattice_target=True`; paired callback (per-pane packages)
- [x] **Discrete mode:** no backward flash on forward step when **T** increased (`test_forward_step_monotonic_presentation_keys_and_master_t`)
- [ ] Forward step: monotonic `presentation_key` per stream on **real cache** (presentation-time 0→1→2 on pair A); O(1) decode when target inside playhead **`KdsSegment`** — **BP7b** + GUI / MT-00
- [x] REPL `step` uses committed path (same as UI frame step) (`TestApplicationBP7Step`)

**L2+L3 unit tests (happy path):**

- [x] Lattice forward/backward targets `next_pts` / `prev_pts` with `lattice_target=True`
- [x] V2 target at **T + Δ** after propagate (`test_forward_step_derives_v2_at_timeline_plus_delta`)
- [x] Fallback step without lattice neighbours (`test_fallback_step_without_lattice_neighbours_*`)
- [x] Forward step ignores stale `prev_pts` when stepping forward
- [x] Batch backward steps decrease master **T** from midpoint
- [x] Single reconcile from delivered V1 PTS (`test_step_reconcile_updates_master_once_*`)
- [x] Acyclic one request per stream (`test_step_issues_exactly_one_request_per_stream_acyclic` in `TestPlaybackControllerGoalDelivery`)

**Integration acceptance (step-focused):**

- [ ] **MT-00 … MT-16:** link to **BP7b** + skipped headless tests (`TestFrameCacheBP7bStepLatticeGoalState`, `TestAvi640BP7bStepLatticeGoalState`, `TestPlaybackControllerBP7bStepLatticeGoalState`)

### Gate

- **Tests:** `tests/test_playback_controller.py` (frame-step plumbing); `requires-BP7b` skipped goal tests; `tests/test_manual_suite_integration.py` MT-00…MT-16 (when `RUN_GUI_INTEGRATION=1`)
- **Skip unlock:** tests tagged `requires-BP7` become active; **BP7b** unskips `requires-BP7b`
- **Command:** `./validate.sh`; scoped GUI integration as above

---

## BP7b — `KdsSegment`, access plans, step lattice `(L3 + integration)`

**Prerequisite:** BP7 partial gate (delivery plumbing).

**Status:** **Not started** (normative docs landed; skipped TDD tests in tree).

**Runtime:** Arch *Access plan execution and segment lifecycle*, *`KdsSegment` and PTS span*, *Step lattice*.

### Docs

- [x] Glossary + three-layer model in Architecture.md and Specification.md
- [x] Satellite docs (CONTRIBUTING, MANUAL, TestSuite.md, tests/README.md) aligned
- [x] **BP7b-doc gate:** normative coherence grep clean in `Architecture.md` + `Specification.md` (see *Coherence verification* below) — **required before any BP7b `src/` changes**

**Coherence verification (normative doc gate):**

```bash
# Must be zero in Architecture.md + Specification.md:
rg -n 'cache lattice|presentation lattice|filled KDS|minimal KDS' Architecture.md Specification.md

# Bare seek+fill without access-plan context (allowed only in preview, decoder primitives, seek-elision examples, legacy-until-BP7b notes):
rg -n 'seek_to_keyframe.*fill_kds' Architecture.md Specification.md
```

Manual read-through: one committed seek (release), one frame step (in-segment), one stream-open, one prefill range — each traceable through Path N=1 / N>1 + step lattice without contradiction.

**Phase 1 doc gaps (plan `doc_gaps_and_proof`):** [x] Problem and invariants; [x] Stream-open delivery package (pair A: key=0, next=1); [x] Play-tick rule unified; [x] L2 neighbour wording; [x] `access_plan_for` contract + seek-elision table; [x] Open-GOP fixture note. **Stop here for validation before Phase 2 (test purge).**

### Implementation

- [ ] Load-time **keyframe index** + **lookback probe** (`keyframe_lookback_max` on `VideoMetadata`) — normative spec: Architecture.md § *Foundation — Media Loading & Metadata* (*Keyframe index and lookback probe*)
- [ ] `access_plan_for(T)` — RAP seek, prime chain (`role=prime`), playhead fill (`role=playhead`)
- [ ] `KdsSegment` on each `fill_kds` burst (`plan_rap_pts`, `lookback_n`, `keyframe_index`, `role`)
- [ ] `_step_lattice_neighbours` from playhead `KdsSegment` `pts_in_presentation_time_order` (and next retained segment at boundary)
- [ ] Retention: playhead segment full `pts_in_presentation_time_order` intact for stepping
- [ ] Stream-open **Policy A:** committed open from first keyframe / `K[0]`

### Tests

- [x] Skipped `requires-BP7b` goal-state tests added (step sequence, Policy A, segment metadata)
- [ ] **Open-GOP fixture:** add normative open-GOP sample to `tests/sample_data/` for prime-chain tests; until then `test_open_gop_access_plan_fills_prime_chain_before_playhead` stays skipped (see Architecture.md § *Foundation — Media Loading & Metadata*)
- [ ] Unskip `requires-BP7b` when segment lattice ships; then MT-00…MT-16

### Gate

- **Tests:** all `requires-BP7b` tests pass; `./validate.sh` green
- **Command:** `./validate.sh`; `RUN_GUI_INTEGRATION=1` for MT suite

---

## BP8 — Presentation wiring `(L4)`

**Prerequisite:** BP7 unit gate passed.

**Status:** Complete (mock gate — `./validate.sh`; 511 tests). Optional GUI duplicates under BP9 / `RUN_GUI_INTEGRATION=1`.

**Runtime:** L4 — Arch §1 Application Shell, §7 Render Layer, §8 Layout & Controls.

### Implementation

**Pane overlays (committed truth):**

- [x] Pane overlays (`Time:` / `Frame:`) from delivery package via `PlaybackController._overlay_from_package` → `Application._apply_frames_to_panes` → `VideoPane.set_playback_info`
- [x] Video 2 overlay uses its resolved instant (**T + Δ**) — per-stream package metadata on paint (not video 1 **T** alone)
- [x] `VideoPane.set_playback_info` docstring: time and PTS key from committed picture (`presentation_key`, resolved time seconds)

**Timeline slider and scrub lifecycle:**

- [x] Scrub drag/release wired: `TimelineSlider` THUMBTRACK / THUMBRELEASE / ENDSCROLL → `Application._on_timeline_scrub_drag` / `_on_timeline_scrub_release`
- [x] **Control-panel position label:** intent **T** in **seconds only** (`TimelineSlider._update_position_display`)
- [x] **Scrub drag:** `deliver_at_targets(PREVIEW)`; `cancel_prefetch`; no `start_background_prefetch` on preview path
- [x] **Scrub release** (and click-jump): `deliver_current(COMMITTED)` + prefill per playback state
- [x] **Scrub while PLAYING:** drag start → remember direction, **PAUSED** (**T** unchanged), preview; release → committed + resume prior direction
- [x] Distinguish thumb drag from release; programmatic `update_position` uses `_updating_from_controller` (no preview path)
- [ ] **Slider drag UX polish (non-normative):** rate-limit preview seeks during fast scrub if needed

**Scrub behaviour tests (cache + UI):**

- [x] Preview delivery cancels prefetch and skips background prefill (`test_deliver_at_targets_preview_cancels_prefetch_without_background_prefill`)
- [x] **PAUSED** → bidirectional ± prefill after committed scrub release (`test_prefetch_bidirectional_strategy_while_paused`)
- [x] **PLAYING** → forward prefill after scrub-release-resume (`test_scrub_while_playing_prefill_mode_sequence`)

**Application playback timer:**

- [x] Play timer calls `PlaybackController.tick(delta)` only — does **not** call `TimelineController.set_position` on the timer path
- [x] Pause/stop timer events reset wall-clock baseline (`_last_tick_time`) so resume does not apply elapsed pause time as a playback delta

**L4 unit tests (happy path):**

- [x] `test_repl_status_summary_uses_committed_pane_frames` — `committed_f*` from pane overlay
- [x] `test_first_forward_step_frame_not_prefetch_cursor` — MT-00 class
- [x] Control-panel label seconds-only (`test_timeline_label_seconds_only_*`, `test_position_display_seconds_only_format`)
- [x] Scrub callbacks (`test_scrub_drag_*`, `test_scrub_release_*`, `test_click_jump_*` in `test_ui_controls.py`)
- [x] Application scrub wiring (`TestApplicationBP8HappyPath`)
- [x] Pane overlay checkpoints: committed package times at **T** / **T + Δ** (`test_info_checkpoint_pane_times_from_committed_package`)
- [x] Anamorphic display geometry (`test_rendering_uses_display_dimensions_for_non_square_pixels`)

**Mock acceptance map** (each integration scenario has a `./validate.sh` counterpart):

| Scenario | Mock / unit test |
|----------|------------------|
| Scrub drag: preview, prefill off | `test_deliver_at_targets_preview_*`, `test_scrub_drag_on_real_controller_*`, `TestTimelineSlider.test_scrub_drag_*` |
| Scrub release: committed + prefill | `test_scrub_release_*`, `test_prefetch_bidirectional_strategy_while_paused` |
| Scrub while PLAYING: pause → preview → release → resume | `test_scrub_while_playing_*` (Application + `test_scrub_while_playing_prefill_mode_sequence`) |
| Pane **Time:** at **T** / **T + Δ** | `test_info_checkpoint_*`, `test_pane_overlay_*`, `test_on_frames_ready_*` |
| Control-panel label seconds only | `test_timeline_label_seconds_only_*` |
| Anamorphic geometry | `test_rendering_uses_display_dimensions_for_non_square_pixels` |

**Optional GUI integration** (`RUN_GUI_INTEGRATION=1`, `requires-BP9` — same scenarios, real wx + sample video):

- [ ] Timeline scrub **drag:** keyframe preview, paired paint, panes not blank
- [ ] Timeline scrub **release:** frame-accurate pictures at slider PTS
- [ ] Scrub while **PLAYING:** full slider handoff (MT-13 currently uses `seek-absolute` surrogate)
- [ ] Pane overlays at checkpoints with real decode
- [ ] Anamorphic sample fixture end-to-end

**Appendix A shell re-verify (goal paths):**

- [x] `requires-BP8` skips removed — shell widgets route through goal delivery (`test_layout_manager`, `test_main_frame`, `test_shortcut_manager`, `test_control_panel`)
- [x] Timeline slider drag/release split (replaces interim single-path `deliver_current` on every slider tick)

### Gate

- **Tests:** `tests/test_ui_controls.py`, `tests/test_video_pane.py`, `tests/test_application.py`, `tests/test_layout_manager.py`, `tests/test_main_frame.py`, `tests/test_shortcut_manager.py`; L2 scrub prefill in `tests/test_playback_controller.py`
- **Skip unlock:** tests tagged `requires-BP8` become active (done)
- **Command:** `./validate.sh`
- **Optional:** GUI duplicates above when `RUN_GUI_INTEGRATION=1` (BP9 gate)

---

## BP9 — REPL + end-to-end acceptance

**Prerequisite:** BP8 mock gate passed.

**Status:** Complete (mock gate — `./validate.sh`; 573 tests). Optional GUI MT suite under `RUN_GUI_INTEGRATION=1`.

**Runtime:** L4 Script REPL + Phase 12 integration — Spec §14; Arch *Script REPL*.

### Implementation

**REPL command set (extend wired verbs to goal delivery):**

- [x] `--repl` mode: stdin thread + wx.Timer on GUI thread; `OK:` / `ERR:` + `_repl_status_summary()`
- [x] Verbs: `step`, `play`, `stop`, `offset-relative`, `offset-absolute`, `seek-relative`, `seek-absolute`, `info`, `quit` (`ReplCommand` constants)
- [x] Blank lines and `#` comments ignored; motion commands require ≥1 loaded video; `info` / `quit` always allowed
- [x] Timed `play`: auto-pause after |N| timeline seconds; defer final `OK:` until then; queue stdin during timed play
- [x] `info` multiline checkpoint: `timeline_slider_ms` = intent **T**; `video1:` / `video2:` = committed overlays; ends with `playback_state=`
- [x] One-liner: `intent_T=… committed_f1=… committed_f2=… sync=… state=…`
- [x] **`seek-relative` / `seek-absolute`:** committed path via `_seek_timeline_seconds` / `_repl_seek_absolute` → `_on_timeline_scrub_release`
- [x] **Invalid timeline position** on REPL seek → `ERR:` (`OutOfRangeError` / `ValueError`; `test_repl_seek_absolute_out_of_range_*`)
- [x] REPL `info`: `timeline_label` seconds-only (BP8 label; `test_repl_info_*`, `test_multiline_info`)
- [x] REPL one-liner `committed_f*`: from pane overlay (`get_committed_presentation_key` ← `set_playback_info` / delivery package)

**REPL infrastructure:**

- [x] `PlayPerfRecorder` + `VC_PLAY_PERF` emission; parsing helpers (`test_play_perf.py`)
- [x] Integration protocol helpers: `REPL_READY_MARKER`, `INFO_DONE_PREFIX`, `VC_PLAY_PERF` prefix
- [x] Parser + dispatch; REPL `stop`: no cache `invalidate()`; calls `cancel_prefetch` + `PlaybackController.stop()`
- [x] Motion without loaded video → `ERR: no video loaded`
- [x] REPL I/O helpers (`test_manual_suite_repl_io.py`)
- [x] CLI startup wiring (`test_main.py`: paths, `--offset`, `--repl`)
- [x] GUI integration suite scaffold (`test_manual_suite_integration.py`; optional `RUN_GUI_INTEGRATION=1`)

**Mock acceptance map:**

| Scenario | Mock / unit test |
|----------|------------------|
| REPL parser (all verbs) | `TestReplParser` |
| `step` / `play` / `stop` / offsets | `TestApplicationScriptCommands` |
| `seek-relative` / `seek-absolute` committed | `test_repl_seek_*` |
| Invalid seek → `ERR:` | `test_repl_seek_absolute_out_of_range_*`, `test_repl_seek_absolute_negative_*` |
| `info` multiline + overlays | `test_repl_info_*`, `test_info_checkpoint_*` |
| Timed `play` + stdin queue | `test_repl_play_*`, `test_script_repl_queues_stdin_*` |
| Play perf parsing / nominal rate | `TestPlayPerfParsing`, `TestPlayPerfRecorder` |
| REPL stdout collection | `TestCollectReplResponse` |
| CLI `--offset` / `--repl` | `TestCliParsing`, `TestMainEntrypoint` |

**Optional GUI integration** (`RUN_GUI_INTEGRATION=1`, `requires-BP9` on `test_manual_suite_integration.py`):

- [ ] **MT-00 … MT-16:** Full sync/playback matrix with real wx + sample videos
- [ ] **MT-PERF:** Timed play delivery ≤ 2× V1 nominal frame period
- [ ] Drag-and-drop, workflows, error scenarios (Appendix A re-verify)

**Downstream docs (non-blocking):**

- [ ] Rewrite operator markdown (MANUAL, UI layout diagrams, TestSuite expectations, CONTRIBUTING/testing guides) to match Spec/Arch

### Gate

- **Tests:** `tests/test_script_repl.py`, `tests/test_play_perf.py`, `tests/test_manual_suite_repl_io.py`, `tests/test_main.py`
- **Skip unlock:** `requires-BP9` removed from unit files above (done); `test_manual_suite_integration.py` remains optional GUI gate
- **Command:** `./validate.sh`
- **Optional:** `RUN_GUI_INTEGRATION=1 poetry run pytest tests/test_manual_suite_integration.py -v`

---

## Appendix A — Foundation shell (pre-built wx scaffold)

**Not a delivery gate on its own.** Re-verified under BP8 (scrub/overlays) and BP9 (workflows). Checkboxes record scaffold behaviour verified before goal delivery rewiring.

### Phase 7: Rendering (`render/video_pane.py`)

- [x] wx panel, paint, zoom, pan, scaling modes, matched bounding box
- [x] Overlays: filename + size, dimensions + FPS, time/frame, zoom level
- [x] Click empty pane → file chooser; mouse drag pan, wheel zoom, Shift-drag region zoom
- [x] Zoom/pan persistence across seeks/steps; reset on load (both panes if synchronized zoom)
- [x] Pan-only reset API + unit tests
- [x] SAR/DAR display geometry in unit tests (`test_video_pane.py` anamorphic case)
- [x] `RenderingError` — unit tests

### Phase 8: UI components

- [x] **LayoutManager:** orientation/scaling toggle, pane sizing — unit tests
- [x] **TimelineSlider:** slider widget, range, position handler, display hook — unit tests *(scrub lifecycle: BP8)*
- [x] **SyncControls:** offset slider, ±1 buttons, display, refresh when paused/stopped, defer when playing — unit tests *(committed delivery: BP6/BP8)*
- [x] **ZoomControls:** zoom in/out/reset, red label when not 1×, Reset Pan button per Spec §7 — unit tests
- [x] **ControlPanel:** play/pause/stop/step buttons; play enabled ≥1 video; sync enabled both videos; inactive-direction play button disabled while **PLAYING** — unit tests

### Phase 9: Input (`input/shortcut_manager.py`)

- [x] Spec §11 default keyboard bindings
- [x] `EVT_CHAR_HOOK` on main frame; custom binding overrides; tooltips — unit tests

### Phase 10: Configuration (`config/settings_manager.py`)

- [x] Load/save/validate settings JSON; graceful missing/corrupt file — unit tests

### Phase 11: Application shell

- [x] **MainFrame:** menus, layout, shortcuts — unit tests
- [x] **Application:** wiring, startup foreground activation, load zoom reset, Close Videos full reset, event loop — unit tests
- [x] **CLI** (`__main__.py`): argparse, 0–2 positional videos, `--offset`, shared load path — unit tests
- [x] **Drag and drop:** per-pane drop target, shared load path, validation — unit tests

**KeyBinding** (`input/shortcut_manager.py`): [x] wx key codes, validation — unit tests *(listed in BP1 scope; shell-adjacent)*

---

## Appendix B — Checklist maintenance notes

- **Pipeline layers (runtime):** Only [Architecture.md](Architecture.md) *Pipeline layers (normative)* defines L0–L4 ownership.
- **Build phases (this file):** BP0–BP9 define linear implementation and test gates only.
- **Checkbox rule:** `[x]` means the current tree matches the bullet as written. Interim behaviour must say **(interim)** in the bullet.
- **Normative sources only:** Spec + Arch drive checkboxes; operator markdown is BP9 downstream refresh.
- **Play-direction affordance (Spec §5):** Disabling the inactive-direction play button while **PLAYING** satisfies “de-emphasize”.
- **Integration hygiene (non-blocking):** Rename reference-frame bisect dirs to `bisect_*` names per Architecture *Reference-frame bisect (debug PNG dumps)*.

---

## Future / non-normative v1

Out of scope for goal-state completion; Spec §9 notes software decode for v1.

- [ ] Hardware video acceleration (future release)
- [ ] Tooltips on all UI controls (partial coverage exists)
- [ ] Status bar with helpful information
- [ ] About dialog
- [ ] Cross-platform verification pass (macOS, Linux)
- [ ] Performance optimization pass
- [ ] UI/UX refinement

---

## Testing strategy

Each module: unit tests for public API and error paths; mock wxPython/PyAV per project conventions (context managers, not decorators). Test files mirror `src/` under `tests/`.

**Test policy:** After Phase 0 purge, tests for not-yet-gated BPs use `@unittest.skip("requires-BPn")`. Un-skip when that BP's gate passes. Active `validate.sh` run (2026-06-14): **573 passed**, 19 skipped.

### Test inventory by build phase

| File | BP | Role |
|------|-----|------|
| `tests/test_frame_result.py` | BP1 | Delivery package fields |
| `tests/test_video_metadata.py`, `tests/test_media_loader.py` | BP1 | Metadata and load |
| `tests/test_scaling_calculator.py`, `tests/test_settings.py`, `tests/test_settings_manager.py` | BP1 | Utilities |
| `tests/test_error_handler.py`, `tests/test_error_dialog.py` | BP1 | Errors |
| `tests/test_video_decoder.py` | BP2 partial | KDS primitives **active**; access-plan tests → BP7b |
| `tests/test_frame_cache.py` | BP3 partial | PTS service **active**; `TestFrameCacheBP7bStepLatticeGoalState` skipped |
| `tests/test_avi640_picture_correctness.py` | BP3+ partial | Decode-walk raster oracle **active**; step sequence → BP7b |
| `tests/test_prefill_strategy.py`, `tests/test_presentation_ticks.py` | BP4 | Prefill + `PtsRange` **active** |
| `tests/test_timeline_ticks.py`, `tests/test_timeline_controller.py` | BP5 | Clock + scheduling |
| `tests/test_playback_controller.py` | BP6–BP7 partial | Delivery **active**; `TestPlaybackControllerBP7bStepLatticeGoalState` skipped |
| `tests/test_video_pane.py`, `tests/test_application.py`, `tests/test_ui_controls.py` | BP8 | Presentation |
| `tests/test_layout_manager.py`, `tests/test_main_frame.py`, `tests/test_shortcut_manager.py` | BP8 | Shell widgets |
| `tests/test_script_repl.py`, `tests/test_play_perf.py`, `tests/test_manual_suite_repl_io.py` | BP9 | REPL |
| `tests/test_manual_suite_integration.py`, `tests/test_main.py` | BP9 | GUI acceptance + CLI |

### Verification commands (checklist maintenance)

```bash
# Goal APIs (expect matches in src/)
rg -l 'deliver_at_targets|seek_to_keyframe|request_committed' src/

# Removed legacy APIs (expect no matches in src/)
rg -l 'decode_at_presentation_time|request_prefill_frame' src/

# Boundary halt tests (goal: PAUSED not STOPPED at timeline end)
rg 'PlaybackState.STOPPED' tests/test_playback_controller.py
```
