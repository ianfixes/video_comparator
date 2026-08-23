
# Specification: Video Comparison GUI Tool

## Overview

This software project aims to deliver a cross-platform graphical user interface (GUI) application enabling detailed, side-by-side visual comparison of two video files. The primary user group includes those evaluating video encoding quality, emphasizing high-fidelity, frame-accurate display with support for zooming and close inspection for expert, frame-by-frame analysis.

**Implementation status:** Requirements in this document describe **target behavior**. What is already built in the repository is tracked in **[TODO.md](TODO.md)**.

---

## Playback position and synchronization model

**Engineering reference:** The full target pipeline (KDS decode batches, **access plans**, **`KdsSegment`** step lattice, comparison clock **T** / **Δ**, seek vs playback paint rules, step-lattice-led step) is in **Architecture.md** § *Keyframe-delimited sequence (KDS) decode model — L3* and § *End-to-end strategy*.

The application maintains a **single master timeline position** expressed in **time** (internally as **integer nanosecond ticks** on the comparison clock — see below — not a drifting `float` accumulator). Float seconds appear only at UI boundaries (slider, labels, REPL seek arguments). All navigation—playback timer, timeline slider, coarse ±10 s seeks, and single-frame step—updates this master position.

**Master tick unit (normative):** **T** and **Δ** are stored as integer **nanosecond** ticks (`MASTER_TICKS_PER_SECOND = 10⁹` in the current implementation). Per-stream decode targets use each stream’s PTS tick domain; do not mix the two rulers.

- **Video 1** displays the picture whose **presentation time** corresponds to the master position **T**.
- **Video 2** displays the picture whose presentation time corresponds to **T + Δ**, where **Δ** is the **sync offset** (also stored as a duration in the same time units).

**Comparison clock — who moves T (normative):** **T** unifies two unlike frame-rate streams. Only the **user** sets **T** directly in a few cases; on frame step and continuous play the system **propagates or reconciles information through T** as coordination (not an unbounded feedback loop).

| Who moves **T** | User actions | Flow |
|-----------------|--------------|------|
| **User-direct** | **Stop** (**T**=0); slider **drag** (intent **T** at scrubbed comparison time; preview keyframe per stream — **T** remains comparison time, not a keyframe index); slider **release** / ±10 s seek (committed **T** → frame-accurate PTS per stream) | Intent **T** → derive `target_pts_v1`, `target_pts_v2` → deliver |
| **System-derived** | Frame step (`.` / `,`); continuous **play** | V1 **step lattice** or wall-clock → **propagate/reconcile T** → derive V2 at **T + Δ** → deliver |

**Acyclic rule (normative):** Per single user gesture or single play/step event: (1) at most **one** propagation of intent **T** from the V1 step target, or **one** clock advance on play; (2) at most **one** reconciliation of **T** from V1 **delivered** `presentation_key` after frame step (play advances **T** from the timer each tick — delivery does not re-trigger fetch in the same tick); (3) **no** path where reconciliation or overlay update re-issues `request_committed` / `request_preview` for the same event; (4) pane overlays always from **committed** packages; intent chrome may lead during play but must not drive fetch in a loop. **`TimelineController`** owns V1 step target selection, **T** propagation/reconciliation, and `target_pts_v2`; **`PlaybackController`** owns cache requests, delivery mode, and paint only.

Once the user aligns the two streams, playback shall keep them aligned in **time**: both sides share one comparison clock **T** (and **Δ** for video 2) during play and step. Each pane shows the picture at **its** resolved instant (**T** for video 1, **T + Δ** for video 2), mapped via **comparison-time → per-stream PTS** (each file has its own PTS spacing). Alignment is in **comparison seconds**, not in shared frame numbers or shared PTS. The timeline slider represents **T** as a float at the UI boundary; internally **T** and **Δ** are integer ticks.

**Dual-stream cadence (normative):** Video 1 and video 2 have **independent** PTS spacing and **independent paint timing** during **playback** and **frame step**: each pane updates when **its** stream has a new committed (or preview) picture to show — video 2 advances on **its own** cadence as **T + Δ** crosses that stream’s presentation ticks, without waiting for video 1 to paint (and vice versa). During **seeking** (timeline scrub, coarse seek, load settle, REPL seek), both panes **paint together** once both streams have satisfied their targets for that seek instant. Each pane’s overlay shall reflect **its own** delivery package, not the other pane’s frame index.

**Sync offset in the UI:** Rough and fine sync controls may be labeled in **frames** (e.g. ±1 frame at **video 1** nominal rate) for expert workflows, but the authoritative value is a **duration** derived from that nudge (one frame period at **video 1** metadata fps, stored as **Δ** ticks). Frame-equivalent labels and REPL/CLI offset arguments always use **video 1** as the reference stream; when only video 2 is loaded, sync controls are disabled and frame-equivalent offset labels are N/A. The implementation shall not treat `int(timestamp * metadata_fps)` as the sole definition of which picture belongs at an instant.

**Decode model (three layers — normative):** See Architecture.md *Problem and invariants* and *Terminology: decode, access, and stepping*. **Core rule:** UI step/play authority is **presentation-time order** on the playhead **`KdsSegment`**; decode-walk order and global cache key order are never stepping authority (pair A: first `.` must be **0→1**, not **0→10** from prefetch).

1. **KDS** — operational decode-walk batch: one keyframe (inclusive) through next keyframe (exclusive); **`seek_to_keyframe`** (demuxer seek + decode **only** that keyframe) and **`fill_kds(n)`** (decode *n* full KDS forward). Not synonymous with random access or stepping.
2. **Access plan** — on committed miss, **Path N=1** or **Path N>1** (*Architecture.md* *Committed decode paths and seek elision*) to place picture **T** in cache using keyframe lookback **N** (`keyframe_lookback_max` on `VideoMetadata` from load-time probe; **N = 1** for closed GOP). Phases: RAP seek (with seek elision) → prime chain when **N > 1** → playhead fill. Stream-open **Policy A:** `rap_index = 0` at `stream_start_pts`.
3. **Step lattice** — `prev_presentation_pts` / `next_presentation_pts` = presentation-time adjacent PTS within the **playhead `KdsSegment`** after access-plan completion.

Only **`VideoDecoder`** touches the demuxer; the UI issues **PTS frame requests** to **`FrameCache`**, which runs access plans and records **`KdsSegment`** metadata per `fill_kds` burst.

**Frame cache requests:** The application asks `FrameCache` for a picture at a target **PTS** (committed or preview). Each successful response is a **delivery package** per stream: pixels, delivered PTS (`presentation_key`), anchor-relative time/ordinal for overlay, and **`prev_presentation_pts` / `next_presentation_pts`** when known (from the **step lattice** on the playhead **`KdsSegment`**). Packages drive pane UI. **Step-lattice-led frame step (normative)** on the **reference** stream (video 1) uses `next_presentation_pts` / `prev_presentation_pts` from the last package when present; prefill uses the same neighbours when choosing range endpoints.

**Prefill (normative):** **`PrefillStrategy` has no KDS insight.** It yields an **ordered list** of **bounded inclusive PTS ranges** (`start_pts`…`end_pts` per stream). **`FrameCache`** fills each uncached range via **access plan + seek elision** (same paths as committed miss). Chunk sizes follow **1, 2, 4, 8, 16, 32, 64** nominal frame periods (powers of two); nearest chunks are **highest priority**. Neighbour endpoints prefer **step lattice** when known. **PLAYING:** uni-directional prefill only (forward play → ahead; reverse play → behind) — do not mix directions during playback. **PAUSED:** bidirectional prefill alternating **+1, −1, +2, −2, +4, −4, …** nominal periods ahead/behind the anchor. **STOPPED:** **`PrefillStrategy = None`** — decoder not running; no background prefill (cache may retain pictures until media unload). **Slider drag:** **`None`**. See Architecture.md *Prefill strategy (power-of-2 chunked PTS ranges)*.

**Frame-accurate display (committed):** For each **committed** target instant, the picture is the **last cached picture with PTS ≤ target** after the **access plan** completes (or a cache hit inside a retained playhead **`KdsSegment`**). **Committed** actions: play tick (after prior delivery), frame step, timeline scrub **release**, coarse ±10 s seek, load settle. **Keyframes-only scrub** (timeline slider **drag** while held): the timeline signals that a **rough** picture near intent **T** is acceptable—**no** `fill_kds`, **no** background prefill (`PrefillStrategy = None`). Per stream, `FrameCache.request_preview` runs **synchronously**: `VideoDecoder.seek_to_keyframe` decodes **only** the keyframe that **starts** the KDS covering the target PTS, inserts that picture under its PTS key, and returns it immediately. The rest of the KDS at the release position is **not** cached until **release**.

**Timeline slider prefill (normative):** While the slider thumb is moving, **PrefillStrategy is not active** (`None` — no `prefetch_ranges`, any in-flight prefetch cancelled). On **release** (mouse/thumb up), the app performs a **committed** fetch (**access plan** on miss so the playhead `KdsSegment` covers the target), then attaches prefill per **playback state**:

| Playback state at release | Prefill after committed delivery |
|---------------------------|----------------------------------|
| **STOPPED** | **`None`** |
| **PAUSED** | Bidirectional ± (`+1, −1, +2, −2, …` nominal frame periods) |
| **PLAYING** forward | Forward-only chunks |
| **PLAYING** reverse | Backward-only chunks |

**Release** is the committed boundary for both **drag** (preview only while the thumb moves) and **click** (jump to a position with no meaningful drag phase — committed delivery on the same release event, no separate preview requirement).

**Scrub while PLAYING (normative):** If the user begins a slider **drag** during **PLAYING**, the app shall remember the prior play direction, enter **PAUSED** at drag start (**T** unchanged), and use the same preview path as a paused scrub (`cancel_prefetch`, `PrefillStrategy = None`, `request_preview` / paired rough paint). On **release**, perform committed delivery and attach prefill per the table above (typically **PAUSED** → bidirectional ±). If playback was active before the drag, resume **PLAYING** in the **prior direction** from release **T** (committed delivery at resume if required by §5 play-from-pause rules, then timer **per-pane** paint).

**Caching (performance goals):** The frame cache retains at least the **playhead `KdsSegment`** and supports **read-ahead** (access plans for following PTS ranges) while idle. Per-stream capacity shall be maintained at at least **1.5×** (target **2×**) the **largest GOP** (picture count in the longest keyframe-delimited sequence) so one full GOP plus headroom can stay resident. **Committed** play and frame-step shall be **cache-only** when `target_pts` lies in the **retained playhead `KdsSegment`**. **Preview** scrub shall not run a full KDS decode on every drag event. Cache keys are **PTS ticks** per stream (`int(frame.pts)`), not float seconds or ordinal frame indices. **Cache retention (normative):** Normal navigation (Stop, seek, step, prefill strategy changes) **does not** forcibly empty the cache. **PrefillStrategy** changes which PTS keys are **protected from LRU eviction**; cancelling prefetch stops background fill without clearing stored pictures. The cache is **cleared** only when the **underlying source video changes** (load or replace a file in a pane, **File → Close Videos**).

**Comparison and scheduling contract (normative):** Below the UI boundary, picture identity and cache/prefill scheduling use **integer equality** on discrete keys (PTS ticks in stream `time_base`, and master-timeline ticks for **T** / **Δ**). **Do not** use float–float equality to match pictures, cache entries, or prefill targets. Float seconds may appear at UI boundaries (slider, labels); convert once to integer ticks before scheduling or decode. Committed selection uses **inequality** only (last cached picture with PTS ≤ target), never float equality on presentation time. PrefillStrategy yields **PTS ranges** (stream tick intervals) per stream, not float instants and not KDS block counts. Neighbour steps use **`prev_presentation_pts` / `next_presentation_pts`** from the last delivery when present; otherwise nominal frame-period tick deltas—not `int(t * fps)` frame indices.

**Use of decode work (not wasteful):** **`fill_kds`** inserts **every** picture in each walked KDS under its PTS key. Those pictures support later **committed** ticks, backward step within the **retained playhead `KdsSegment`**, and prefetch. The cache may **evict** under policy but shall not drop the playhead segment without a refill path. **`seek_to_keyframe`** alone (preview) caches only the landing keyframe until a committed **access plan** runs.

**Presentation key identity (normative):** A single stream shall use **one** integer ruler for scheduling, cache lookup, and stored cache keys:

- **Authoritative cache key:** the decoded picture’s stream PTS in `time_base` ticks (`int(frame.pts)` from PyAV), identical to the value used as `presentation_key` on `FrameResult` and in `FrameCache`.
- **Scheduling target:** resolved `target_pts_ticks` and `request_committed(target_pts_ticks)` must use the **same** tick domain as cache keys (including `stream_start_pts` / first-picture anchor semantics). Do not use a second PTS anchor in the decoder for **equality** lookups.
- **Selection rule at decode time** remains inequality-based (last picture with PTS ≤ target). **Cache membership** remains **exact integer equality** on PTS keys.

**Stream anchor shim (normative exception):** At **stream open only** — when the scheduling target equals `stream_start_pts` (timeline **T = 0**, Stop, load, play-from-stopped) and the first access-plan playhead segment yields **no** picture with PTS ≤ `stream_start_pts` — `FrameCache` may insert **one** synthetic cache entry keyed at `stream_start_pts`. The raster is copied from the **lowest PTS** picture in the **first playhead `KdsSegment`** (not from an arbitrary later seek landing). Overlay `presentation_time_seconds` on the synthetic entry is **0.0** (anchor-relative), not the source picture’s decode time. Step lattice neighbours: `prev_presentation_pts = None`, `next_presentation_pts` = least real PTS above the anchor. **Stream-open Policy A:** committed open uses access plan from **first keyframe** (`K[0]`), not demuxer-default landing alone — Policy A selects **which KDS to fill**; the **delivery package** at **T = 0** still uses inequality + shim: `presentation_key = stream_start_pts` (**0** on pair A), `next_presentation_pts = 1`. **Scope limits:** applies only when `target_pts_ticks == stream_start_pts` after the immediate fill for that request; **no** shim for mid-timeline targets; **no** shim when `stream_start_pts` is already cached or equals the minimum real PTS; **no** shim when the fill produced zero pictures. This is the sole exception to “cache key = decoded `int(frame.pts)` only.”

If nominal neighbor prefetch steps (`current_pts ± n × nominal_frame_period_pts_ticks`) do not land on PTS values that actually occur in the file, prefetch must not treat each miss as a reason to run a full independent seek chain; neighbors shall be derived from the **step lattice** on the playhead **`KdsSegment`** or from pictures inserted during the last access-plan fill (see Architecture.md *Step lattice*).

**Frame delivery by navigation mode (normative):** How the UI requests pictures depends on how the user moves the timeline:

| Navigation | Delivery | Expected behaviour |
|------------|----------|-------------------|
| **Continuous play** (timer while `PLAYING`) | **Committed** | Each tick: advance **T**, derive per-stream `target_pts`, call `request_committed` (O(1) on cache hit inside **retained playhead `KdsSegment`**). **Paint per pane** only when `presentation_key` changes (repeating the same picture is valid for unlike-fps); video 2 may update on ticks where video 1 does not (and vice versa). |
| **Single-frame step** (`,` / `.`) | **Committed** | Step-lattice-led V1 target; **propagate T** from V1 target PTS; V2 at **T + Δ**; `request_committed` per stream; **per-pane paint** — not a multi-target prefetch storm. |
| **Slider drag** (scrub while held) | **Seek / preview** | Intent **T** updates; **`deliver_at_targets`** (preview): both targets from slider; synchronous **`request_preview`** → **`seek_to_keyframe`** per stream; **paired paint** (rough keyframe per pane); **no** `fill_kds`; **`PrefillStrategy = None`**. |
| **Slider release** (mouse/thumb up after drag or click) | **Seek / committed** | **`deliver_at_targets`** (committed): **access plan** on miss so each pane shows the **frame-accurate** picture at the slider PTS (**last cached PTS ≤ target**), not keyframe-only; **paired paint**; then prefill per **playback state** (§ *Prefill*). |
| **±10 s seek**, load | **Seek / committed** | Same as slider **release** (precise committed PTS, paired paint); prefill per **playback state**. |

Single-frame step shall **not** trigger a full multi-target prefill storm that leaves the demuxer far ahead of the UI target.

**Frame-step correctness (normative):** When the user steps **forward**, the displayed picture in each pane shall advance to the next resolved instant along the master clock (or repeat the same picture if that stream’s **per-stream PTS spacing** does not change for one master step—see unlike-fps note below). The UI shall **not** briefly show an **earlier** picture because background prefetch or an over-eager fill left the committed path serving a picture before the scheduled target. After each step, committed overlay **time and ordinal** shall move consistently with the committed picture and step direction (no backward flash when **T** increased), except for intentional **Δ** alignment between panes.

**Frame stepping (PTS-first, normative):** Discrete step is owned by **PTS ticks**, not by advancing a float time in seconds. **`TimelineController`** chooses video 1 `target_pts_v1` from the **step lattice** (`next_presentation_pts` / `prev_presentation_pts` on the last video 1 package) when known. **Forward `.`** algorithm (**,** symmetric with `prev`):

1. **Choose** `target_pts_v1` from V1 lattice, or **fallback:** advance **T** by ± one V1 nominal frame period in master ticks → map to `target_pts_v1`.
2. **Propagate** intent **T** ← comparison time corresponding to `target_pts_v1` (PTS → comparison clock). **Update intent chrome** (timeline slider, control-panel time) to propagated **T** immediately.
3. **Derive** `target_pts_v2` ← map(**T + Δ**) to V2 PTS ticks (never V1’s raw next/prev PTS).
4. **Deliver** per-stream `request_committed`; **per-pane paint** (not paired seek paint).
5. **Reconcile** **T** once from V1 **delivered** `presentation_key` if it differs from the propagated instant; **update intent chrome once** if **T** changed (V2 delivery does not feed back into **T**).

**Unlike-fps example (Δ=0):** V1 at comparison **T**=1.000 s (60p); user presses `.`; V1 `next_presentation_pts` → **T** propagates to ~1.0167 s; V2 (50p) target maps ~1.0167 s on **its PTS spacing** (may repeat or advance independently). After reconcile, intent **T** matches V1 delivered comparison time.

Video 2’s target is always derived from **T + Δ** after **T** is propagated for that step. Prefill after step follows **playback state** (§ *Prefill*). Step uses **per-pane paint**. Prefill range endpoints prefer package neighbours over nominal period when building bounded PTS ranges.

**Seeking vs playback paint (normative):** **Seeking** — scrub (drag preview and **release**), ±10 s keyboard seek, load, REPL `seek-*` — uses explicit `(target_pts_v1, target_pts_v2)` and **paired paint** (both panes update in one UI cycle when both results are ready). **Release** and other **committed** seeks require **frame-accurate** pictures at the requested PTS (**access plan** on miss), not keyframe-only. **Playback** and **frame step** — each pane paints on **its own** cadence when that stream’s committed picture is ready; do not hold one pane waiting for the other.

**Step-lattice-led frame step (normative):** Forward step (`.`) uses video 1’s `next_presentation_pts` from the last delivery package when known; backward step (`,`) uses `prev_presentation_pts`. See *Frame stepping (PTS-first)* above for reconciliation and fallback.

**Unlike frame rates and sync:** Video 2’s committed picture may change on a step where video 1 repeats, or repeat where video 1 advances. During continuous play, video 2 may update on timer ticks between visible video 1 updates. Stepping **backward** visually on forward step is not acceptable. Optional future enhancement: per-stream step size for expert alignment—out of scope unless specified elsewhere.

**Independent decode per pane (normative):** Video 1 and video 2 are always driven through **separate** decoder and frame-cache instances. The product shall **not** detect that both panes reference the same file on disk and skip, merge, or share decode work between panes. Each pane must complete its own **access plan** and committed delivery every tick and step, even when both inputs are identical.

### Layered contracts (intent, target, committed)

Implementation shall separate three concepts end-to-end (see **Architecture.md** *Layered position and delivery model*):

1. **Intent** — Master **T** and **Δ** (integer ticks). Updated by slider, play clock, frame-step, and sync controls. Answers: “where did the user ask to be on the comparison timeline?”
2. **Target** — Per-stream `target_pts_ticks` derived from intent via one PTS mapping. Answers: “which picture should this pane show?”
3. **Committed** — The picture actually displayed after frame delivery. Answers: “what is on screen right now?”

**Rules:**

- Scheduling and cache identity use **targets** (PTS ticks), never `int(float_seconds × metadata_fps)`.
- **Scheduling order:** For play and seek, update **T** / **Δ** and derive both `target_pts_*` **before** cache requests. **Frame step (PTS-first):** choose V1 `target_pts` from step lattice `next`/`prev` when known → **propagate T** from that target → derive video 2 from **T + Δ** → deliver → **reconcile T** once from V1 delivered PTS when complete.
- **Acyclic rule (normative):** Per single user gesture or single play/step event: at most **one** propagation of intent **T** from V1 target (step) or one clock advance (play); at most **one** reconciliation of **T** from V1 **delivered** `presentation_key` (step only); **no** path where reconciliation or overlay update re-issues `request_committed` / `request_preview` for the same event. Pane overlays always from **committed** packages; intent chrome may lead during play but must not drive fetch in a loop.
- **QA checkpoints (normative):** During continuous play, intent chrome may **lead** committed pane overlays. **At checkpoints** — after seek-class **committed** delivery (slider release, ±10 s, load, REPL `seek-*`, paused **Δ** change) and after frame-step once committed delivery completes — each pane’s `Time:` equals its resolved comparison instant (**T** or **T + Δ**). The control-panel position label shows intent **T** in seconds only (no frame ordinals). REPL `info`: `timeline_slider_ms` = intent **T**; `video1:` / `video2:` = committed overlays.
- **Committed panes:** Pixels and overlay (time / frame / ordinal) describe **only the picture on screen** — one delivery package per stream so metadata always matches the bitmap. Overlays are **not** intent chrome: they must not show master **T** or a CFR index at **T** while displaying a different committed picture.
- **Intent chrome:** Timeline slider and control-panel position label show **T** in seconds only (float at UI boundary only — no frame ordinals on the control-panel label). They may lead panes during play. During slider **drag** preview, pane overlays describe the **rough** keyframe returned (not frame-accurate until **release**).
- **Independent cadence (playback / step):** Each pane may repeat or advance `presentation_key` on its own schedule; video 2 may paint between video 1 updates (and vice versa).
- **Delivery mode** controls decode depth: keyframes-only drag (`seek_to_keyframe` only, no `fill_kds`, prefill off) vs committed (**access plan** on miss). Committed selection is always last cached PTS ≤ target after the plan completes when needed.

**Unlike frame rates (display):** When a stream’s target PTS does not advance past the last committed picture, that pane **repeats**; when only the other stream’s target advances, **that** pane may update **without** the other pane changing. Each pane overlay reflects **that pane’s delivered picture** (`presentation_time_seconds`, `presentation_key` — pane `Frame: N` is the PTS ticks of the delivered picture) — not the other pane’s index and not master-clock intent alone.

---

## Functional Requirements

1. **Cross-Platform GUI**
   - The application shall be built using a cross-platform GUI toolkit, preferably GNU-based (e.g., Qt, GTK, wxWidgets), to ensure compatibility with at least OSX and Linux desktops.
   - The application must not depend on platform-specific video decoders, and should use well-supported open-source video processing libraries (such as FFmpeg or GStreamer).
   - On normal startup, the main window shall request activation and come to the foreground (receive keyboard focus where the OS allows). Platform policies may prevent activation in some contexts (e.g. launching from certain terminals or background services); the implementation should follow wxWidgets best practices for raising the frame after `Show()`.

2. **Dual Video Display**
   - The application shall allow the user to load two independent video files.
   - Loading shall be available via **File > Open Video 1** and **File > Open Video 2** (or equivalent shortcuts). Each menu item opens a file chooser and loads the selected file into the corresponding pane.
   - The File menu shall provide **File > Close Videos**, which unloads both videos, resets both panes to their empty/default state, and restores timeline/sync controls to startup defaults (time slider at 0, sync offset slider at 0).
   - Clicking the empty video pane (or the "no video loaded" placeholder text) shall open the file chooser for that pane, so users can load a video by clicking where it will appear.
   - Both videos shall be displayed simultaneously, in a side-by-side or stacked configuration.
   - Users must be able to toggle the layout between vertical (top/bottom) and horizontal (left/right) split (e.g. via **View > Toggle Layout** and keyboard shortcut).
   - Each video pane should display **its** video’s frame for the **corresponding instants on the comparison clock** (**T** for video 1, **T + Δ** for video 2 after sync adjustments). The two panes need not show the same frame index or change picture on the same paint event when frame rates or PTS spacing differ (see *Frame delivery by navigation mode* — per-pane paint during play and frame step).
   - Both videos are displayed within matched bounding boxes, ensuring that the comparison area is visually consistent, regardless of original dimensions.
   - If the source dimensions differ, users can toggle between two modes (e.g. via **View → Toggle Scaling Mode**):
     1. Each video scaled to fill its own bounding box (preserving aspect ratio).
     2. The larger video fills the box, and the smaller video is scaled proportionally to the displayed size of the larger one.
   - Each video's native dimensions must be displayed in text.
   - Display geometry must honor stream/display aspect metadata. For sources with non-square pixels (anamorphic content), rendering must use display aspect ratio semantics (e.g., SAR/DAR) rather than coded raster dimensions alone.
   - The system must permit zooming in both panes to analyze specific regions of the videos in more detail.

3. **Timeline Navigation**
   - There must be a slider at the bottom of the window representing the **master timeline** (shared comparison clock in time).
   - Dragging or clicking the slider moves both videos to the specified **time**, keeping them synchronized (with applicable sync offset **Δ**). **Click** (jump without a drag phase) and **drag release** (mouse/thumb up) both end in the same **committed** outcome; preview applies only while the thumb is **moving** during a drag.
   - **Slider drag preview (normative):** While the thumb is moving, intent **T** updates freely and each pane may show a **rough** picture near that instant: `PrefillStrategy` is **None** (cancel any in-flight prefetch); per stream, `request_preview` performs a **synchronous** `seek_to_keyframe` (decode only the keyframe that starts the KDS for the target PTS), caches that picture, and returns it immediately — **no** `fill_kds` on drag. Pane overlays describe that returned keyframe; they are not required to be frame-accurate until **release**. See Architecture.md *Timeline slider scrub lifecycle*.
   - **Scrub while PLAYING:** Beginning a drag during **PLAYING** implicitly pauses ( **T** unchanged at drag start); preview applies while the thumb moves; **release** commits frame-accurate pictures, then resumes playback in the **prior direction** if the user was playing before the drag. See *Timeline slider prefill* above.
   - On slider **release** (mouse/thumb up after drag or click), behaviour is **committed seek**: both panes **paint together** at the **frame-accurate** pictures for the slider PTS (**access plan** on miss; last cached PTS ≤ target per stream — **not** keyframe-only), then attach prefill per **playback state** (§ *Prefill* and *Timeline slider prefill* table).
   - The current playback **time** and optional frame/ordinal label on each pane shall describe that pane’s **committed** picture (the instant actually shown), not the master clock while a newer **T** is still being decoded. The timeline slider and control-panel position label show **intent** (**T** in seconds only). See *Layered contracts* above.
   - **Default keyboard (coarse seek):** **Left Arrow** shall move the timeline backward by **10 seconds**; **Right Arrow** shall move it forward by **10 seconds**, both clamped to the valid navigable range. Both videos remain synchronized (including sync offsets).

4. **Frame-by-Frame Control**
   - Hotkeys and on-screen buttons must allow users to skip forward or backward **one presentation step** for **both** videos in a **single user gesture** (**PTS-first** on video 1 via step lattice `next`/`prev` when known; video 2 at **T + Δ**; reconcile **T** from video 1’s delivered picture after the step — see *Frame stepping (PTS-first)*). “Simultaneously” means both streams are scheduled for that step, not that both panes must paint in one callback or show the same frame index; **per-pane paint** is allowed when **per-stream PTS spacing** differs (see *Frame delivery by navigation mode*).
   - Frame-step hotkeys/buttons should work even when the videos are paused.
   - **Default keyboard:** **Period** (`.`) shall step **forward** one frame; **Comma** (`,`) shall step **backward** one frame (same behaviour as the on-screen frame-step controls).
   - **Performance:** One frame step shall complete with **O(1) decode work per stream** in the common case (target PTS inside the **retained playhead `KdsSegment`**)—see *Frame delivery by navigation mode* above. Debug builds may log cache misses; production behaviour shall not issue a large burst of prefetch misses per single step.
   - **Correctness:** Forward step shall not display pictures from an earlier presentation instant than the previous step except when stepping backward (`,`). See *Frame-step correctness* above.

5. **Playback Control**
   - There must be **forward play**, **reverse play**, pause, and stop controls so both videos can advance **either direction** through the timeline together while staying in sync.
   - **Continuous play** shall use **committed cache-only** ticks when the playhead lies in a **retained playhead `KdsSegment`** (background prefill via **access plans** for following PTS ranges; no full prefill cancel/requeue on every timer tick). **Each play tick:** advance **T** on the comparison clock, derive per-stream `target_pts`, call `request_committed(target_pts)` (O(1) on cache hit). **Paint** each pane only when its delivered `presentation_key` changes (repeating the same picture is valid for unlike-fps). Starting play from **STOPPED** shall perform one **Committed** delivery at the start position (**Policy A** access plan from `K[0]`), then advance via the play timer without a second delivery at the same **T**.
   - **Layout:** On the playback control row, **reverse play** shall appear immediately **to the left** of **forward play** (see `UI_LAYOUT_DIAGRAM.md`). Each uses a short caption consisting of a **pointing triangle** and the word **Play**, viz. **`◀ Play`** (U+25C0 BLACK LEFT-POINTING TRIANGLE + space + “Play”) for reverse and **`▶ Play`** (U+25B6 BLACK RIGHT-POINTING TRIANGLE + space + “Play”) for forward. Implementations shall use UTF-8 button labels where the toolkit and fonts allow; if glyphs fail on a platform, ASCII fallback (`< Play` / `> Play`) is acceptable provided tooltips clarify direction.
   - **Semantics:** **Forward play** advances timeline time toward the end. **Reverse play** advances playback **backward** in time (toward the start) at the same effective speed semantics as forward play (subject to playback-speed settings). Starting **forward play** while reverse-playing (and vice versa) shall switch to the newly requested direction **from the current timeline position** without requiring stop first (smooth directional toggle).
   - **Pause** (Pause button, **Space** while **playing**): enter **PAUSED**; master **T** is **unchanged**; panes continue to show the committed pictures at that position. Halting playback without rewinding is **pause**, not stop.
   - **Stop** (Stop button, **Ctrl+S**): enter **STOPPED**; set master **T** = 0; move the timeline slider and control-panel position readout to the start; **committed** refresh so both panes show the pictures at the start of the timeline (**T** and **T + Δ**) — paired paint when using seek-class delivery (see *Frame delivery by navigation mode*). The frame cache is **not** cleared on Stop; **`PrefillStrategy = None`** (decoder not running). A refresh at **T** = 0 may be a cache hit if start pictures are already resident.
   - **Pause** and **Stop** apply regardless of playback direction.
   - **Boundary halt (normative):** When continuous playback reaches the **start** of the timeline during **reverse play**, or the **end** during **forward play**, enter **PAUSED** at the clamped boundary **T** (minimum or maximum navigable position). **T** does **not** rewind. This is distinct from **Stop** (**STOPPED**, **T** = 0). User **Pause** also leaves **T** unchanged at the current position.
   - **Both direction-specific play buttons** shall be enabled **only when at least one video is loaded**, disabled when no video is loaded. Button enabled/disabled styling should reflect **which direction is active** when playing (e.g. de-emphasize the inactive-direction play button while one direction is active).
   - When only one video is loaded, that video shall still be playable in **both** directions (plus pause, stop, frame step, and timeline seek).
   - Playback should maintain synchronization between both videos (within the configured sync settings) in **either** direction.
   - **Default keyboard (play/pause and direction):**
     - **Space** shall act as **play/pause**: when **playing** (**forward or reverse**), it shall **pause**; when **paused**, it shall **always** resume **forward** play from the current timeline position; when **stopped** with at least one video loaded, it shall start **forward** play (same effective outcome as **▶ Play** from rest).
     - **Shift+Space**: when **paused**, shall **always** resume **reverse** play from the current timeline position (never forward). When **stopped** with at least one video loaded, shall start **reverse** play (**◀ Play**). When **already playing**, shall toggle playback direction (**forward ↔ reverse**) at the current timeline position (same intent as swapping **◀ Play** / **▶ Play**).

6. **Sync Adjustment Controls for Second Video**
   - Sync adjustment controls (slider and +/-1 frame buttons) shall be enabled only when **both** videos are loaded; they shall be disabled when fewer than two videos are loaded.
   - The second video must feature at the top:
     - A slider for rough adjustment of sync offset **Δ** relative to the first video (UI may label in frames; stored value is a **duration**).
     - "+" and "-" buttons for precise adjustment: nudging **Δ** by one frame period at **video 1** nominal rate (forward/backward in time).
   - The effective sync offset must be visually indicated (time and/or frame-equivalent label).
   - When playback is **paused** or **stopped**, changing **Δ** (slider or ±1 controls) shall trigger a **committed** refresh of **video 2** so the second pane **visibly** updates to the picture at **T + Δ** (video 1 remains at **T**).
   - When playback is **PLAYING**, changing **Δ** shall take effect on the **next play tick** (no separate mid-tick double refresh).
   - **Default keyboard:** When sync controls are enabled (**both** videos loaded), **Minus** (`-`, US keyboard hyphen/minus) shall apply a **−1** frame-period nudge to **Δ**; **Equals** (`=`) shall apply a **+1** frame-period nudge (same as the on-screen **−1** / **+1** controls). When sync controls are disabled, these keys shall have no effect on sync.

7. **Zoom and Region Inspection**
   - The application must provide controls and/or hotkeys to zoom in and out on the video display area, as well as to reset zoom to default.
   - Default **zoom** keyboard bindings (if any) shall **not** use the same unmodified keys as the **sync** defaults (**Minus**, **Equals**) or the **frame-step** defaults (**Comma**, **Period**) defined elsewhere in this specification; implementations shall choose distinct chords or keys and document them.
   - Mouse interactions for zoom and pan:
     - **Mouse drag**: Clicking and dragging the mouse within a video pane must pan the zoomed region, allowing users to inspect different areas of the frame.
     - **Scroll wheel**: Scrolling the mouse wheel over a video pane must zoom in (scroll up) or zoom out (scroll down) on that pane.
     - **Shift-drag rectangle**: Holding Shift while clicking and dragging must draw a selection rectangle, and releasing the mouse must zoom to fit the selected region.
   - Zoom must be supported independently or synchronously for each video pane, allowing detailed comparison.
   - The zoom state (level and pan position) must remain consistent during video playback, frame stepping, and when seeking the timeline.
   - When a video file is successfully loaded into a pane (including via **File → Open**, click-to-open on an empty pane, drag-and-drop, or CLI startup paths), **that pane's** zoom factor and pan position shall reset to their defaults (1× zoom and default centered pan for the renderer). If zoom is **synchronized** across both panes, loading a new file into either pane shall reset zoom and pan for **both** panes so magnifications stay aligned.
   - Invoking **File → Close Videos** shall reset zoom and pan to defaults for **both** panes, clear pane playback/render state so both panes show the empty/not-loaded state consistently, and reset each pane's displayed time/frame overlay to the startup baseline.
   - The zoom feature must not interfere with video synchronization or performance.
   - Tooltips and UI labels must clarify the functionality and shortcuts for zoom and pan actions.
   - The zoom level label in the control panel shall use **red** foreground text whenever **any** zoom factor shown in that label is **not exactly** 1×, and default/neutral foreground (e.g. standard window text colour) when **every** displayed factor is exactly 1× — regardless of synchronized vs independent zoom mode.
   - The **Reset Zoom** button shall be **enabled** only when at least one pane's zoom factor is **not exactly** 1× (same numerical notion of “exactly 1×” as for the label); it shall be **disabled** when **both** panes are exactly 1×. Its action restores **both** zoom (to 1×) **and** pan (to each pane's default centered alignment) for every pane it affects — consistent with synchronized vs independent zoom behaviour already used for zoom operations.
   - A **Reset Pan** button shall appear **immediately to the right** of the zoom level label. It shall be **disabled** when **both** panes are at their default pan position (“properly centered” in renderer coordinates); **enabled** when **either** pane's pan differs from that default. When invoked, it resets **only** panning — **not** zoom — on **both** panes (zoom level unchanged), restoring each pane's pan to its default centered alignment.
   - **Interaction note (non-normative):** Zoom operations (e.g. scaling about the cursor or fitting a region) may change pan components as part of maintaining anchor semantics. This specification does **not** require normalizing or splitting those effects; users rely on **Reset Zoom** to restore both zoom and pan, and **Reset Pan** to correct pan only without changing magnification.

---

## Additional Requirements & Considerations

8. **Frame Accuracy**
   - The application must ensure precise, frame-accurate seeking and display for both videos at their **resolved presentation instants** (see Playback position and synchronization model).
   - Timeline, playback, and frame-step operations must remain consistent when source files differ in frame rate, timebase, or PTS spacing; metadata `fps` is informative for UI labels and step size, not the sole authority for which picture is shown.

9. **Performance**
   - The tool shall pre-buffer via **background access plans** (`prefetch_ranges` → `cover_pts_range`) so **single-frame step** and **short reverse review** within the **retained playhead `KdsSegment`** are responsive without a demuxer seek on every tick during playback.
   - Frame-cache capacity per stream shall be sized to at least **1.5×** (target **2×**) the largest GOP (frame count), as described under *Caching* above.
   - Version 1 shall use **software decoding** (FFmpeg/PyAV) and remain fully functional without hardware acceleration. Optional hardware acceleration may be added in a future release.
   - Zoom operations should be smooth and low-latency, even during playback.

10. **Supported Formats**
    - The application must support a range of commonly used video formats (e.g., .mp4, .mkv, .avi, ProRes, H.264, H.265), depending on backend capabilities.

11. **User Interface and Usability**
    - Each pane should display video filename, coded resolution, display dimensions/aspect context (when non-square pixel metadata is present), and playback time/frame.
    - Tooltips and labels should clarify the purpose of all controls, including zoom and pan features.
    - Keyboard shortcuts must be **documented** for end users in **[MANUAL.md](MANUAL.md)** (see consolidated normative summary table below; full operation guide in MANUAL) and **customizable if possible** without breaking the logical commands (play/pause, seek, frame step, sync nudge, zoom, layout, etc.).
    - **Consolidated default bindings (normative summary):** The application shall implement at least the following defaults (detailed semantics in §§3–7):

      | Key | Action |
      |-----|--------|
      | **Space** | Pause if playing; if paused or stopped (with media), resume/start **forward** play |
      | **Shift+Space** | From **paused**, unpause **always reverse**; from **stopped** (with media), start **reverse**; while **playing**, toggle direction forward ↔ reverse |
      | **Left Arrow** | Seek timeline **−10 s** (clamped) |
      | **Right Arrow** | Seek timeline **+10 s** (clamped) |
      | **Period** (`.`) | Frame step **forward** |
      | **Comma** (`,`) | Frame step **backward** |
      | **Minus** (`-`) | Sync offset **−1** frame (when both videos loaded) |
      | **Equals** (`=`) | Sync offset **+1** frame (when both videos loaded) |

    - UI should clearly indicate the current zoom level and allow resetting the view easily (including non-default zoom called out via label coloring per §7, **Reset Zoom** / **Reset Pan** enablement per §7, and tooltips that distinguish “reset magnification + pan” from “reset pan only”).

12. **Error Handling**
    - Graceful handling of unsupported formats, missing codecs, or video loading errors.
    - Clear error messages and user guidance.
    - Each subsystem defines per-class exceptions matching its responsibilities:
      - Media Loading: file validation, format errors, missing codecs
      - Decode Engine: decode failures, seek errors, unsupported formats
      - Frame Cache: cache capacity errors, invalid presentation keys
      - Prefill Strategy: strategy-specific errors (e.g., frames not generated)
      - Timeline Controller: invalid positions, out-of-range seeks
      - Playback Controller: playback state errors, synchronization failures
    - Exceptions are caught at appropriate boundaries and displayed via ErrorHandler with user-friendly messages.

13. **Modularity**
    - Subsystems follow the boundaries in **Architecture.md** (decode, cache, timeline, playback, UI). Components interact through documented APIs; avoid coupling overlay or control logic to legacy CFR shims.

14. **Script REPL (automated manual QA)**
    - The application may be launched with **`--repl`** to accept **one command per line** on stdin while running the full wx GUI. Commands execute on the **main/GUI thread** (same code paths as buttons and keyboard shortcuts where applicable).
    - **Normative command set** (verbs and argument types). Constants and line builders are defined on `ReplCommand` in `src/video_comparator/app/script_repl.py`; automated tests must use those constants rather than ad hoc strings.

      | Verb | Argument | Semantics |
      |------|----------|-----------|
      | `step` | signed integer (frames) | Repeat frame-step forward (`N>0`) or backward (`N<0`) |
      | `play` | signed float (seconds) | Timed forward (`N>0`) or reverse (`N<0`) play; auto-pause after \|N\| **timeline** seconds |
      | `stop` | none | Same as UI **Stop** (§5): **STOPPED**, **T = 0**, timeline slider and panes at start; **no** cache clear |
      | `info` | none | Multiline checkpoint: timeline fields = **intent** **T**; `video1:` / `video2:` lines = **committed** pane overlays; ends with `playback_state=` (see Architecture.md *Script REPL*) |
      | `quit` | none | Exit the application |
      | `offset-relative` | signed integer (frames) | Adjust sync **Δ** by N **video 1** frame periods (±1 controls × \|N\|) |
      | `offset-absolute` | signed integer (frames) | Set sync **Δ** to N **video 1** frame-equivalents |
      | `seek-relative` | signed float (seconds) | **Committed** seek: move master **T** by N seconds (±10 s keyboard equivalent); float → PTS → **access plan** on miss → committed picture (last cached PTS ≤ target), not keyframe-only |
      | `seek-absolute` | float ≥ 0 (seconds) | **Committed** seek: set master **T** to absolute time; same committed path as slider release / ±10 s seek |

    - Blank lines and lines starting with `#` are ignored. Each non-ignored line yields either **`OK:`** or **`ERR:`** on stdout (response shapes in Architecture.md *Script REPL*). Timed **`play`** defers its final **`OK:`** until playback auto-pauses; additional stdin lines are queued until then. There is **no** REPL `pause` verb — use **`play <seconds>`** for bounded playback that auto-pauses when the duration elapses.
    - **Immediate `OK:` one-liner:** `intent_T=<seconds>` = master comparison intent **T**; `committed_f1` / `committed_f2` = pane overlay **Frame:** values (`presentation_key` / PTS ticks from the committed delivery package); `sync` = **Δ** in **video 1** frame-equivalent units; `state` = playback state.
    - **`info`** responses are multiline and end with `playback_state=STOPPED|PAUSED|PLAYING`. They are the authoritative checkpoint format for automated QA (field list in Architecture.md *Script REPL*). `timeline_slider_ms` / timeline label = **intent** **T**; `video1:` / `video2:` lines = **committed** pane overlays.
    - Motion commands require at least one loaded video. **`info`** and **`quit`** do not.
    - Automated integration suites use `RUN_GUI_INTEGRATION=1`, wait for `[repl] ready`, and honor the stdout markers documented in Architecture.md *Script REPL* (*Integration protocol markers*).

---

## Out of Scope

- Automated/computed video quality metrics (PSNR, SSIM, VMAF) are out of scope for this version.
- Support for Windows is not a requirement, though should not be blocked by the design.

---

## End Goal

At completion, users will be able to:
- Load two video files.
- Align them accurately.
- Step through individual or sequences of frames.
- Visually compare corresponding frames at any timestamp, with adjustable sync for imperfect sources.
- Inspect fine detail in both videos via zoom and pan controls, with both videos scaled to equal presentation area for direct visual comparison.
- Use a responsive and intuitive interface suited for expert video quality evaluation.
