# Architecture

This document describes how video data flows from loaded files to pixels on screen. The **pipeline layers (L0–L4)** are the authoritative structure for verification and implementation; legacy *Subsystems* sections below are indexed to those layers.

**Implementation status:** This design matches the normative contracts in **[Specification.md](Specification.md)**. The codebase follows a **purge-first** strategy: only KDS/PTS goal-state APIs remain; upper layers are built on top without legacy coexistence (see **[TODO.md](TODO.md)** Phase 0).

## Stack Baseline
- GUI: wxPython (wx.Frame, wx.Panel, custom drawing with wx.PaintDC)
- Video decode: PyAV (FFmpeg) for frame-accurate seeking/decoding
- Data handling: NumPy for frame buffers and transforms
- Tests: pytest (unit + integration), mypy for types, black/isort for style
- Testing: wxPython components should be mocked in unit tests

## Pipeline layers (normative)

Video delivery is modeled as **five pipeline stages** plus **foundation** (metadata and shared types). Each stage can be tested on top of the stages below it. **KDS** (keyframe-delimited sequence) is the core decode concept; it lives entirely in **L3** and does not know master **T** or sync **Δ**.

```mermaid
flowchart TB
  subgraph foundation [Foundation]
    Media[Media / VideoMetadata]
  end
  subgraph L0 [L0 Comparison clock]
    TC[TimelineController T and Delta]
  end
  subgraph L1 [L1 Scheduling]
    PTS[presentation_pts mapping]
  end
  subgraph L2 [L2 Frame delivery]
    PC[PlaybackController]
  end
  subgraph L3 [L3 Cache and decode KDS]
    FC[FrameCache]
    VD[VideoDecoder]
    PS[PrefillStrategy]
  end
  subgraph L4 [L4 Presentation]
    App[Application and controls]
    VP[VideoPane]
  end
  Media --> TC
  Media --> PTS
  TC --> PTS
  PTS --> PC
  PC --> FC
  PS --> FC
  FC --> VD
  FC --> PC
  PC --> App
  PC --> VP
```

| Pipeline layer | Owns | Must not (data authority) |
|----------------|------|---------------------------|
| **Foundation** | `VideoMetadata`, load/probe, shared enums | Comparison clock, decode, wx paint |
| **L0** | Master **T**, **Δ**, navigable range, step-lattice-led step *intent* | Pictures, cache, demuxer |
| **L1** | `target_pts_ticks` per stream from (**T**, **Δ**) | Cache lookup, decode, wx |
| **L2** | Delivery mode, `deliver_at_targets`, paired vs per-pane paint | Demuxer; CFR `int(t×fps)` for scheduling |
| **L3** | KDS decode, access plans, `request_*`, step lattice `prev`/`next`, prefetch ranges | Master **T**, **Δ**, wx |
| **L4** | wx layout, bitmap paint, intent chrome vs pane overlay | CFR overlay at **T** while showing a different committed picture |

**Verification / acceptance order:** Foundation → **L0** → **L1** → **L3** (KDS; prove with injected `target_pts_ticks`, no L2 required) → **L2** (orchestration; mock L3 early) → **L4** → Phase 12 integration.

**Suggested coding sequence:** Harden L0/L1 → complete L3 KDS request service → L2 `deliver_at_targets` → L4 scrub/overlays → Phase 12 integration. See *Layer verification* for per-layer tests.

**Dual stream (normative):** Each loaded pane has its own **`VideoDecoder`** and **`FrameCache`**, even when both panes open the **same file path**. No shared demuxer, cache, or `FrameResult` between panes.

Detailed contracts: *Layered position and delivery model* (L0–L4 subsections). KDS deep-dive: *Keyframe-delimited sequence (KDS) decode model* (L3).

## KDS roles (L3)

**Keyframe-delimited sequences (KDS)** are the sole decode shape for fulfilling PTS frame requests. KDS is a **concept in L3**, not a separate pipeline layer above L0–L4.

| Component | Pipeline layer | Speaks in terms of | Must not |
|-----------|----------------|-------------------|----------|
| **VideoDecoder** | **L3** | **`seek_to_keyframe`**, **`fill_kds(n)`**; **`cover_pts_range`** maps bounded PTS interval → access plan + fill (see *Committed decode paths*) | UI, master **T**, **Δ**, eviction policy |
| **FrameCache** | **L3** | **PTS frame requests** (picture at PTS ≤ target); **access plans** on committed miss; **`KdsSegment`** table + **step lattice** neighbours; preview vs committed | Master **T**, sync **Δ**; demuxer access |
| **PrefillStrategy** | **L3** (ranges); held by **L2** | **Bounded PTS ranges** (`start_pts`…`end_pts`); window anchored at playhead, ahead or behind | KDS block counts (decoder maps range → KDS) |
| **PlaybackController** | **L2** | Per-stream `target_pts_ticks`, delivery mode, `Optional[PrefillStrategy]` | Demuxer, KDS counts, CFR frame indices for scheduling |

New work targets the KDS/PTS contracts in *Keyframe-delimited sequence (KDS) decode model* only.

## End-to-end strategy: KDS, cache, comparison clock, and UI

This section is the **canonical walkthrough** of the target system (all layers). Detailed contracts: *Layered position and delivery model*; L3 detail: *Keyframe-delimited sequence (KDS) decode model*; product requirements: **Specification.md** § *Playback position and synchronization model*.

### Principles

1. **KDS is the only decode shape** — `seek_to_keyframe` (preview or prime) and `fill_kds(n)` (committed and prefill). Every decoded picture is inserted in the cache under its PTS key.
2. **One comparison clock** — master **T** + sync **Δ** (integer ticks). Float seconds exist only at UI boundaries (slider, REPL seek arguments).
3. **Two PTS targets per event** — video 1 at **T**, video 2 at **T + Δ**. No shared PTS between files.
4. **Delivery package per stream** — each `request_*` returns pixels, `presentation_key`, overlay time/ordinal, and `prev_presentation_pts` / `next_presentation_pts` from the **step lattice** on the playhead **`KdsSegment`** (not global resident-cache sort).
5. **Independent pictures; paired paint only when seeking** — during **playback** and **frame step**, each pane paints on **its own** cadence (video 2 may update between video 1 paints). During **seeking** (scrub, release, coarse seek, load), both panes **paint together** at explicit per-stream PTS targets.
6. **Pane truth = package; chrome truth = intent** — pane overlays describe **the displayed picture only** (time / ordinal / PTS from the delivery package), never master-clock intent alone.
7. **Two decoders, two caches** — independent decode/fill per pane; no same-file shortcut (see *Independent decode per pane* in Specification.md).

### Pipeline (every navigation event)

```mermaid
sequenceDiagram
  participant UI as UI / controls
  participant TC as TimelineController
  participant PC as PlaybackController
  participant FC1 as FrameCache V1
  participant FC2 as FrameCache V2
  participant VD1 as VideoDecoder V1
  participant VD2 as VideoDecoder V2

  UI->>TC: update T and/or Δ
  TC->>PC: target_pts_v1, target_pts_v2
  PC->>FC1: request_committed or request_preview
  PC->>FC2: request_committed or request_preview
  FC1->>VD1: access plan or preview seek
  VD1-->>FC1: pictures + KdsSegment
  FC2->>VD2: access plan or preview seek
  VD2-->>FC2: pictures + KdsSegment
  FC1-->>PC: FrameResult package
  FC2-->>PC: FrameResult package
  PC->>UI: paint (paired on seek; per-pane on play/step)
  PC->>FC1: prefetch_ranges if strategy active
  PC->>FC2: prefetch_ranges if strategy active
```

| Step | Owner | Action |
|------|--------|--------|
| 1 | UI | User action (play tick, step, scrub, seek, sync nudge, load) |
| 2 | `TimelineController` | Update **T** / **Δ** for this event **before** decode (destination instant) |
| 3 | Scheduling | `target_pts_v1` ← **T**; `target_pts_v2` ← **T + Δ** (one PTS mapping per stream) |
| 4 | `PlaybackController` | Choose delivery mode; `cancel_prefetch` on discrete step / drag start |
| 5 | `FrameCache` ×2 | `request_committed(target)` or `request_preview(target)` per stream |
| 6 | `VideoDecoder` ×2 | On committed miss: run **access plan** (RAP seek + prime chain + playhead `fill_kds`); preview: `seek_to_keyframe` only |
| 7 | `FrameCache` | Insert **all** pictures from each fill; record **`KdsSegment`** per burst; compute package + `prev`/`next` from **step lattice** on playhead segment |
| 8 | `PlaybackController` | **Seek:** `deliver_at_targets` → paired paint when both packages ready. **Play/step:** per-stream `request_*` → paint each pane when ready |
| 9 | `Application` / `VideoPane` | Bitmap + overlay from **each** package only |
| 10 | Background | If `PrefillStrategy` not `None`, `prefetch_ranges` → bounded PTS ranges → access plan per range (seek elision when forward) |

### Step-lattice-led frame step (normative)

Single-frame step uses the **reference stream** (video 1) **step lattice** (`prev`/`next` from the playhead **`KdsSegment`**) when neighbours are known. **`TimelineController`** propagates/reconciles **T**; **`PlaybackController`** issues cache requests and paint only.

**Forward `.`** (**,** symmetric):

| Step | Action |
|------|--------|
| 1 | **Choose** `target_pts_v1` from V1 `next_presentation_pts` / `prev_presentation_pts`, or fallback: ± one V1 nominal frame period → PTS |
| 2 | **Propagate** intent **T** from `target_pts_v1`; **update intent chrome** to propagated **T** |
| 3 | **Derive** `target_pts_v2` at **T + Δ** |
| 4 | **Deliver** per-stream `request_committed`; **per-pane paint** |
| 5 | **Reconcile** **T** once from V1 **delivered** `presentation_key`; update chrome once if **T** changed |

**Acyclic rule:** At most one propagation + one reconciliation per step; reconciliation must not re-trigger fetch in the same event. See Specification.md *Comparison clock — who moves T*.

Video 2 never uses video 1’s `next`/`prev` PTS directly — only **T + Δ** in comparison time.

### UI update rules

| Surface | Source | Notes |
|---------|--------|--------|
| Video pane bitmap | Package `frame` / pixels | |
| Pane `Time` / `Frame` | Package only — `presentation_time_seconds` and `presentation_key` (PTS ticks) of **the bitmap on screen** (not intent **T**). Pane `Frame: N` = delivered `presentation_key`. | |
| Timeline slider position | Intent **T** (ticks ↔ float seconds at boundary) | May lead panes during play |
| Control-panel timeline label | Intent **T** in seconds only | Not pane CFR at stale instant |
| Sync offset display | **Δ** | Paused **Δ** change → seek-style `deliver_at_targets` (committed); **V2 pane must update** |

### Delivery mode summary

| Mode | Trigger | Cache API | Paint | Prefill |
|------|---------|-----------|-------|---------|
| **Seek / preview** | Slider drag | `deliver_at_targets` → `request_preview` / `seek_to_keyframe` | **Paired** | **`None`** |
| **Committed continuous** | Play timer | Per-stream `request_committed` | **Per-pane** | Uni-directional power-of-2 chunks (matches play direction) |
| **Committed discrete** | `,` / `.` | Per-stream `request_committed`; step-lattice-led V1 | **Per-pane** | Cancel prefetch; then prefill per **playback state** |
| **Seek / committed** | Release, ±10 s, load, REPL seek, paused sync | `deliver_at_targets` → frame-accurate PTS (`fill_kds`) | **Paired** | After delivery: **PAUSED** → bidirectional ±; **PLAYING** → uni-directional |

### What this replaces

Do not use `decode_at_presentation_time`, `request_prefill_frame`, per-frame generator prefill, or `int(t × fps)` as scheduling authority. See *Keyframe-delimited sequence (KDS) decode model* for API tables and scrub lifecycle.

---

## Position model (normative)

**Authoritative product model:** one comparison clock **T** and sync offset **Δ** (integer **nanosecond** ticks — `MASTER_TICKS_PER_SECOND = 10⁹` in `sync/timeline_ticks.py`); per-stream pictures identified by **PTS ticks** in each stream’s `time_base`. Float seconds and CFR `int(t × fps)` exist only at **UI boundaries** and must not define cache keys or which picture is shown.

**Engineering contract:** layer responsibilities, delivery modes, and display truth rules are in *Layered position and delivery model* below. Specification.md states user-visible requirements; this section states how subsystems must implement them.

**Do not** conflate three different concepts (a common source of regressions):

| Concept | Meaning | Must not be mixed with |
|---------|---------|-------------------------|
| **Intent** | Where the user asked to be (**T**, **Δ**) | Picture bytes on screen |
| **Target** | Per-stream `target_pts_ticks` derived from intent | CFR frame index |
| **Committed** | Picture actually shown in a pane after delivery | Intent until delivery completes |

### Dual-stream comparison clock and independent PTS cadence

There is **no** shared PTS space between files. The **comparison clock** is master **T** (integer ticks) plus sync **Δ**; the timeline slider edits **T** via float seconds at the UI boundary only. Each stream maps comparison time to its **own** `target_pts_ticks`:

| Stream | Resolved comparison time | Scheduling target |
|--------|---------------------------|-------------------|
| Video 1 | **T** | `target_pts_v1` |
| Video 2 | **T + Δ** | `target_pts_v2` |

**Navigable range** is computed in comparison time: clamp **T** so both resolved instants lie within each file’s duration (overlap when lengths differ).

**Paint timing: seek vs playback (normative)**

| Class | Examples | Cache requests | Paint |
|-------|----------|----------------|-------|
| **Seeking** | Slider drag (preview), slider **release**, ±10 s, load, REPL `seek-*`, paused **Δ** refresh | Explicit `target_pts_v1`, `target_pts_v2`; preview or committed per phase | **Paired** — both panes update in one UI cycle when both `FrameResult`s are ready (`deliver_at_targets`) |
| **Playback** | Forward/reverse play timer | Per stream when that stream’s target PTS crosses its lattice | **Independent** — each pane paints when **its** committed picture is ready |
| **Frame step** | `,` / `.` | Per stream at lattice-derived / **T + Δ** targets | **Independent** — same as playback |

**Committed seek (release and jumps):** `request_committed` runs an **access plan** on miss so each pane shows the **frame-accurate** picture at the requested PTS (**last cached PTS ≤ target**), **not** keyframe-only. Drag preview remains keyframe-only (`request_preview` / `seek_to_keyframe` only).

**Per-pane picture change:** Each pane receives the picture with **last cached PTS ≤ that stream’s target**. Because **per-stream PTS spacing** differs, video 2 may show a new picture while video 1 repeats (or the reverse). During **playback**, video 2 may **paint** on its own cadence as **T + Δ** crosses its next PTS tick **without** waiting for video 1 to paint. Pane overlays come from **each stream’s delivery package**, not a shared frame index.

**Step-lattice-led frame step:** See *End-to-end strategy* — propagate **T** from V1 target PTS, derive V2 at **T + Δ**, reconcile once from V1 delivered PTS; fallback to one **video 1** nominal frame period when neighbours are unknown.

**Delivery package (`FrameResult` / `PaneSnapshot`):** Each successful cache response includes the delivered picture, `presentation_key` (PTS), anchor-relative time/ordinal for overlay, and **`prev_presentation_pts` / `next_presentation_pts`** (from the **step lattice** on the playhead **`KdsSegment`** after access-plan completion — not a separate decoder “peek” on the hot path). UI pane truth is **only** this package; timeline chrome may show intent **T** in seconds.

**Intent vs display timing:** Set **T** (and derive both targets) **before** `request_committed` so KDS fills the correct destination. Pane overlays update from the package when delivery completes; intent chrome (slider) may follow **T** immediately or lag — pane metadata must never claim a newer instant than the committed bitmap.

---

## Layered position and delivery model (first principles)

This replaces ad hoc “light vs heavy” APIs, overlay splits, and parallel CFR shims. Each layer has one job and one outward contract.

```mermaid
flowchart TB
  subgraph L0["Layer 0 — Comparison clock"]
    T["Master T (ticks)"]
    D["Sync Δ (ticks)"]
  end
  subgraph L1["Layer 1 — Scheduling"]
    PTS["target_pts_ticks per stream"]
  end
  subgraph L2["Layer 2 — Frame delivery"]
    PC["PlaybackController"]
    SNAP["PaneSnapshot committed to UI"]
  end
  subgraph L3["Layer 3 — Cache + decoder"]
    FC["FrameCache"]
    VD["VideoDecoder"]
  end
  subgraph L4["Layer 4 — Presentation"]
    VP["VideoPane pixels + overlay"]
    TL["Timeline chrome intent"]
  end
  T --> PTS
  D --> PTS
  PTS --> PC
  PC --> FC
  FC --> VD
  PC --> SNAP
  SNAP --> VP
  T --> TL
```

### Layer 0 — Comparison clock (`TimelineController`)

**Owns:** user intent only — no pictures, no cache, no decode.

| State | Type | Notes |
|-------|------|--------|
| Master position | `T` in **nanosecond** master ticks | Single comparison clock (`timeline_ticks.py`) |
| Sync offset | `Δ` in master nanosecond ticks | Video 2 instant = **T + Δ** in time |
| Loaded metadata | per slot | Duration, fps labels, `stream_start_pts` |

**Operations:** set/clamp **T**; nudge **Δ** (UI may label nudges in “frames” at **video 1** nominal rate, but storage is always ticks); **frame-step (PTS-first):** choose `target_pts_v1` from V1 lattice `next`/`prev` when known → **propagate T** from that target → derive V2 at **T + Δ** → after delivery **reconcile T** once from V1 delivered PTS; when neighbours are `None`, fall back to ± one **video 1** nominal frame period in master ticks then map to PTS; effective navigable range.

**Forbidden here:** `int(timestamp × fps)` as scheduling authority; `FrameCache`; `VideoDecoder`; choosing which bitmap is shown.

**UI boundary:** slider and keyboard seeks convert float seconds ↔ ticks **once** on entry/exit.

---

### Layer 1 — Scheduling (resolution only)

**Owns:** map intent → per-stream **scheduling target**. Pure functions + `TimelineController` getters; no I/O.

For each loaded stream at current (**T**, **Δ**):

| Output | Rule |
|--------|------|
| `resolved_seconds` | Video 1: **T**; video 2: **T + Δ** (seconds, for labels and conversion) |
| `target_pts_ticks` | `presentation_pts_ticks_from_seconds(resolved_seconds, metadata, stream_start_pts=metadata.stream_start_pts)` |

**Invariant:** the same conversion is used everywhere a target is derived (timeline, prefill, tests). Decoder and cache never invent a second PTS ruler.

**Forbidden here:** cache lookup; decode; deriving pane overlay text; CFR `time_to_frame_*` except optional **non-authoritative** helpers explicitly marked “approximate label only.”

---

### Layer 2 — Frame delivery (`PlaybackController`)

**Owns:** turn scheduling targets into **committed pane state** for both streams, under a **delivery mode** that controls work scheduling only (prefetch, cancel, blocking), **not** picture identity rules.

**Committed delivery record (`PaneSnapshot` / `FrameResult`):** One atomic bundle per pane so **pixels and overlay metadata always describe the same picture** — no mixing intent **T**, scheduled target, and an older bitmap. Fields below map to `FrameResult` today; a dedicated `PaneSnapshot` type is optional sugar.

**`deliver_at_targets(mode, target_pts_v1, target_pts_v2)` (normative for seeking):** `PlaybackController` entry point when the UI has **explicit** per-stream PTS targets from a **seek** gesture. Issues `request_preview` (keyframes-only scrub drag) or `request_committed` (release, ±10 s, load, REPL seek, paused **Δ**) on **each** cache, waits for both `FrameResult`s, then **paired paint** — both panes update in one UI cycle. **Release** and other committed seeks run an **access plan** on miss for **frame-accurate** pictures at those PTS values. **Not** used for play timer ticks or frame step (those use per-pane paint).

**Per-pane committed fields:**

| Field | Source |
|-------|--------|
| `pixels` | Decoded RGB buffer |
| `presentation_key` | PTS ticks of delivered picture (`int(frame.pts)`); pane `Frame: N` shows this value |
| `presentation_time_seconds` | Anchor-relative time of delivered picture |
| `prev_presentation_pts` | Greatest PTS **strictly less** than delivered key (`None` if none) — from **step lattice** on playhead **`KdsSegment`** |
| `next_presentation_pts` | Least PTS **strictly greater** than delivered key in playhead segment span (`None` if none / not yet decoded); at playhead `max_pts`, may come from next **retained** segment `min_pts` |
| `scheduled_target_pts` | Layer 1 target (for diagnostics; may differ when stream lattice is sparse) |

**Seek vs play:** seeking uses `deliver_at_targets` and **paired paint**; playback and frame step paint **each pane independently** when that stream’s package is ready (see *Paint timing: seek vs playback*).

**Delivery modes** (policy only — decode depth differs for **keyframes-only scrub** vs **committed**; see Layer 3 and *Timeline slider scrub lifecycle*):

| Mode | When | Cache read | Decoder work | Prefetch / cancel |
|------|------|------------|--------------|-------------------|
| **Keyframes-only** | Timeline slider **drag** (thumb moving) | Best cached PTS ≤ target (usually keyframe) | **`seek_to_keyframe` only** per jump — **no** `fill_kds` | **`PrefillStrategy = None`** — `cancel_prefetch`; no `prefetch_ranges` |
| **Committed** | Play tick, frame step, slider **release**, load settle | Last cached PTS ≤ target | **Access plan** on miss (Path N=1 or N>1); cache-only when playhead segment covers target | Prefill per **playback state** (§ *Prefill strategy*) |
| **Continuous** (committed) | Timer while `PLAYING` | Committed read each tick | Cache-only when retained playhead segment covers target; else access plan on miss | Uni-directional power-of-2 chunks matching play direction; **paint when `presentation_key` changes** |
| **Discrete** (committed) | Frame step `,` / `.` | Committed read | **Cache-only** when target in retained playhead segment; else access plan on miss | `cancel_prefetch` on entry; prefill per **playback state** after step |
| **Jump** (committed) | ±10 s, load, sync refresh (paused), scrub **release** | Committed read | **Access plan** on miss at release position | Prefill per **playback state** after committed delivery |

**Forbidden here:**

- Mixing intent into pane overlay (split time from **T** and pixels from an older delivery).
- Separate decode contracts per mode beyond **keyframes-only** vs **committed** (modes differ only by the delivery table above).
- Full multi-target prefill on every frame-step.

**Playback clock coupling (normative):**

- **Intent chrome** (timeline slider, control-panel time) may reflect **T** immediately on navigation; float seconds are converted to master ticks once at the UI boundary.
- **Pane overlay** must reflect the last delivery package only — metadata for **the picture on screen**, not master-clock intent **T** (preview drag may show rough keyframe metadata until **release**).
- **Scheduling:** For play and seek, update **T** / **Δ**, derive **both** `target_pts_*`. **Seek** → `deliver_at_targets` (paired paint). **Play** → per-stream `request_committed`, paint when ready. **Frame step (PTS-first):** step-lattice V1 target → **propagate T** → V2 at **T + Δ** → deliver → **reconcile T** once from V1 delivered PTS; per-pane paint.
- **Acyclic delivery:** Reconciliation or chrome updates must not re-issue `request_*` in the same user gesture or play/step event (Specification.md *Acyclic rule*).
- **Pane metadata:** Update from each stream’s package when delivery completes; a pane may show a **new** picture or **repeat** the previous one independently of the other pane (see *Dual-stream comparison clock*).
- **Keyframes-only** scrub shows the synchronous keyframe returned by `request_preview`; pane overlay describes **that** picture (rough, not frame-accurate) until **committed** delivery on release.

---

### Layer 3 — Cache and decoder (`FrameCache`, `VideoDecoder`)

**Owns:** fulfilling **PTS frame requests**, KDS fills, keyframe-only preview decodes, and cache retention. **Only `VideoDecoder` touches the PyAV demuxer.** KDS primitives and normative APIs: *Keyframe-delimited sequence (KDS) decode model — L3*.

**FrameCache is a PTS request service**, not a “prefill frame list” executor. Callers ask for a picture at a target PTS (committed or preview). On hit, return from cache. On committed miss, run **Path N=1** or **Path N>1** (*Committed decode paths and seek elision*). Inserts every picture the decoder produces, records **`KdsSegment`** per burst, and returns a `FrameResult` with **step lattice** neighbours.

| Responsibility | Contract |
|----------------|----------|
| Cache key | `presentation_key` = stream PTS ticks (`int(frame.pts)`); integer equality for hit/miss |
| **Committed request** | Picture with largest cached PTS ≤ `target_pts_ticks`; on miss, **access plan** (Path N=1 or N>1) with seek elision |
| **Committed cache hit** | Target PTS in **retained playhead `KdsSegment`** span → cache read only (no seek) |
| **Preview / keyframes-only request** | Slider **drag**: `request_preview` runs **synchronously** — `seek_to_keyframe`, decode **only** the landing keyframe (KDS start), insert under PTS, return immediately; largest cached PTS ≤ target — **no** `fill_kds`; **`PrefillStrategy = None`** |
| **Neighbours on return** | Every successful `FrameResult` carries `prev_presentation_pts` / `next_presentation_pts` from **step lattice** on playhead `KdsSegment` |
| **Background prefetch** | Only when `PrefillStrategy` is **not** `None`; access plan per uncached range — see *Prefill strategy* |
| Retention | At least the **playhead `KdsSegment`** (full `pts_in_presentation_time_order`); prime/prefetch segments optional; protect keys in active prefill ranges; capacity ≥ **1.5×–2×** largest GOP (frame count) per stream |

**Does not know:** master **T**; sync **Δ**; wx; overlay strings.

**Output to Layer 2:** `FrameResult` with `presentation_key`, `presentation_time_seconds`, pixels, `prev_presentation_pts`, `next_presentation_pts`.

See *Keyframe-delimited sequence (KDS) decode model* for decoder primitives, request APIs, and prefill.

---

### Layer 4 — Presentation (`Application`, `VideoPane`, controls)

**Owns:** threading to wx main loop, layout, zoom, paint.

| UI element | Displays |
|------------|----------|
| Video pane bitmap | `PaneSnapshot.pixels` |
| Video pane overlay (`Time` / `Frame`) | **Displayed picture only** — `presentation_time_seconds` and `presentation_key` (PTS ticks; pane `Frame: N`) from the last delivery package (never intent **T** alone) |
| Timeline slider + position label | **Intent** — **T** in seconds only |
| Sync offset controls | **Δ** |

**Specification alignment:** §3 “reflecting that pane’s resolved instant” means the **committed** picture’s instant, not the master clock while delivery lags.

**Forbidden here:** recomputing frame index as `int(T × fps)` while showing a different picture’s time; updating pane overlay from master-clock CFR helpers after async delivery instead of from the last `PaneSnapshot`.

---

### End-to-end flows (reference)

| User action | L0 | L1 | L2 mode | L4 |
|-------------|----|----|---------|-----|
| Play tick | **T** += wall-clock delta | per-stream `target_pts` from **T** / **T+Δ** | Continuous (committed) | **Per-pane paint** when `presentation_key` changes (or first tick after seek); cache lookup each tick |
| Frame step | PTS-first V1 target; reconcile **T** after V1 delivery | per-stream PTS | Discrete (committed) | **Per-pane paint** |
| Scrub drag | **T** intent updates freely | `target_pts_*` | Keyframes-only seek | `deliver_at_targets` (preview) → **paired paint** (rough keyframe); prefill **None** |
| Scrub release | **T** at release | `target_pts_*` | Jump (committed) | **Access plan** on miss → accurate pane; prefill per **playback state** |
| Sync nudge | Change **Δ** | Recompute V2 target | Jump (committed) | Committed refresh of V2 at **T + Δ** (V1 unchanged) |

---

### Prohibited patterns

| Prohibited | Requirement |
|------------|-------------|
| CFR frame index from master **T** on pane overlay | Overlay uses **committed** `PaneSnapshot` time and ordinal (or time-derived label) only |
| Split overlay sources (time from one field, frame index from **T**) | Single `PaneSnapshot` drives all pane overlay fields |
| Showing a committed picture while pane overlay claims a newer instant than that picture | Committed read only after KDS covers target; unlike-fps may **repeat** the same committed picture |
| Nominal-frame forward window or ordinal scheduling in the decoder | **KDS** `fill_kds` and `seek_to_keyframe` only |
| Unbounded background prefetch during **Discrete** committed step | `cancel_prefetch` before `request_committed`; bounded `prefetch_ranges` for **Continuous** |

---

## Layer verification

How to prove each pipeline layer in isolation. Normative layer definitions: *Pipeline layers (normative)* and *Layered position and delivery model*.

| Layer | Inputs | Outputs | Forbidden upward knowledge | Representative tests |
|-------|--------|---------|---------------------------|----------------------|
| **Foundation** | File paths | `VideoMetadata`, load errors | **T**, **Δ**, decode | `tests/test_video_metadata.py`, `tests/test_media_loader.py` |
| **L0** | Metadata, user **T** / **Δ** | Clamped **T**, effective range, step intent | Pictures, PTS cache keys | `tests/test_timeline_ticks.py` (clock/range) |
| **L1** | L0 (**T**, **Δ**), metadata | `target_pts_ticks` per stream | Cache, decode, wx | `tests/test_presentation_ticks.py`, `tests/test_timeline_ticks.py` (PTS mapping) |
| **L3** | Explicit `target_pts_ticks` (from L1 or test) | `FrameResult`, step lattice | Master **T**, **Δ** | `tests/test_video_decoder.py`, `tests/test_frame_cache.py`, reference-frame bisect (below) |
| **L2** | L1 targets, delivery mode | Committed packages, paint policy | Demuxer | `tests/test_playback_controller.py` (mock cache for pure L2; real cache for integration) |
| **L4** | L2 callbacks, wx events | Bitmaps, intent chrome, overlays | CFR scheduling authority on pane overlay | `tests/test_video_pane.py`, `tests/test_application.py`, `tests/test_ui_controls.py`, REPL/integration |

**L3 before L2:** `FrameCache` / `VideoDecoder` accept PTS targets directly. Prove KDS fills and selection rules without `PlaybackController`. L2 then wires L1 → L3 and enforces paired vs per-pane paint.

### Reference-frame bisect (debug PNG dumps)

[`tests/test_reference_frames_by_layer.py`](tests/test_reference_frames_by_layer.py) dumps PNGs per stack depth for frame-step debugging. **Only pipeline layers L0–L4** use `L` numbers elsewhere in this document. Bisect output directories use the **`bisect_*` prefix** — never `L0`–`L4` in directory names:

| Bisect output directory | Pipeline layer | What it exercises |
|-------------------------|----------------|-------------------|
| `bisect_schedule_ordinal` | L0 + L1 | Schedule ordinal probe (fresh decode per **T**; scheduling + PTS mapping) |
| `bisect_decoder_pts` | **L3** decoder | Direct KDS `seek_to_keyframe` / `fill_kds` |
| `bisect_cache_discrete_step` | **L3** cache | `request_committed` (discrete frame step) |
| `bisect_cache_continuous` | **L3** cache | Continuous play-tick `request_committed` |
| `bisect_playback_step` | **L2** | `PlaybackController.frame_step_forward` |
| `bisect_playback_after_prefill` | **L2** | Same after `deliver_current` + background prefetch |

Regenerate dumps when KDS/access-plan APIs change. Test harness directory names SHALL match this table (rename any older `L1_decoder_pts`-style paths).

---

## Keyframe-delimited sequence (KDS) decode model — L3

L3 separates three concepts that older docs conflated:

| Layer | Role |
|-------|------|
| **KDS** (decoder primitive) | One keyframe (inclusive) → next keyframe (exclusive) in **forward decode walk**; `fill_kds(n)` batches *n* consecutive walks |
| **Access plan** | Minimal seek + fill sequence to place picture **T** in cache; uses **keyframe lookback N** when open GOP requires it |
| **`KdsSegment`** | Metadata for each completed `fill_kds` burst; **step lattice** neighbours come from the **playhead** segment’s presentation-time PTS list |

### Problem and invariants

**Problem:** The decoder emits pictures in **KDS decode-walk order** (B-frames; PTS not monotonic during a walk). Background prefetch can cache PTS values far ahead of the UI playhead. If stepping or play used **decode order** or **global cache key order** as authority, the UI would advance to the wrong picture (e.g. pair A: first `.` shows PTS **10** instead of **1**).

**Product invariants (normative):**

1. **Stepping and play authority** is **presentation-time order** on the **playhead `KdsSegment`** (`pts_in_presentation_time_order`). `.` / `,` and play-tick targets use `next_presentation_pts` / `prev_presentation_pts` from that list.
2. **KDS decode-walk order** and **resident cache key order** are **never** stepping authority — even when prefetch has cached distant PTS values.
3. **Committed display** uses inequality selection (last cached PTS ≤ target) after an **access plan** completes (or cache-only hit inside the retained playhead segment).
4. **Pair A example (normative):** after stream-open at **T = 0**, first forward step must advance **0 → 1** in presentation-time order, not to a prefetched decode cursor (e.g. **10**).

**KDS (keyframe-delimited sequence):** pictures from one **keyframe** (inclusive) up to but not including the next keyframe in **KDS decode-walk order** (demuxer forward decode; PTS is not monotonic in the walk). PyAV does not expose codec CVS boundaries directly; KDS is defined operationally via `frame.key_frame` / first picture after seek.

**Building block:** decode work fills the **cache** via access plans that call `seek_to_keyframe` and `fill_kds`. The UI never calls the demuxer; it issues **PTS frame requests** to `FrameCache`.

### Terminology: decode, access, and stepping

| Term | Definition | Used for |
|------|------------|----------|
| **KDS decode-walk order** | Order pictures emerge during `fill_kds` (B-frames; PTS not monotonic in walk) | Decoder proofs, PyAV `container.decode` reference walks |
| **Presentation-time order** | Strictly ascending stream PTS among pictures that exist | Chronology, comparison clock mapping |
| **Step lattice** | `prev_presentation_pts` / `next_presentation_pts` = presentation-time adjacent PTS within **retained playhead `KdsSegment` span(s)** | `.` / `,` target selection, prefill neighbour endpoints |
| **Resident cache keys** | Which PTS keys are currently in RAM (implementation detail) | Eviction, diagnostics — **must not** define step neighbours when gaps exist |
| **Access plan** | RAP seek + prime chain (when **N > 1**) + playhead fill to cache picture **T** | `request_committed` on miss, stream-open Policy A |
| **RAP** (random access point) | Keyframe `K[i]` where the forward decode chain for GOP containing **T** must start | `seek_to_keyframe(K[rap_index])` |

**Retired wording:** “presentation lattice”; “cache lattice” when meaning step neighbours; treating one KDS fill as synonymous with random access or stepping authority.

### Access plan execution and segment lifecycle

For target PTS **T**, keyframe index list `K[0..]`, GOP index `i` where `K[i] ≤ T < K[i+1]`, and lookback **N** from `VideoMetadata.keyframe_lookback_max` (probe at load; **N = 1** for closed GOP normative media):

| Phase | Action | `KdsSegment` produced | Stepping authority |
|-------|--------|----------------------|-------------------|
| **1 — Plan** | `rap_index = max(0, i − (N−1))`; count KDS walks from `rap_index` through GOP containing **T** | (none) | — |
| **2 — RAP seek** | `seek_to_keyframe(K[rap_index])` | Preview path may insert landing keyframe only | No |
| **3 — Prime chain** | When **N > 1**: `fill_kds(1)` for each KDS from `rap_index` .. `i−1` | One segment per burst, `role = prime` | No — decode scaffolding; may remain for retention |
| **4 — Playhead fill** | `fill_kds(1)` on GOP `i` until picture at **T** cached | `role = playhead`, span contains **T** | **Yes** — `pts_in_presentation_time_order` drives step lattice |
| **5 — Delivery** | `FrameResult` neighbours from **playhead** segment (and `min_pts` of next retained segment at boundary) | — | Active |

**`fill_kds(n)` vs lookback N:** **N** is keyframe-index lookback backward from GOP(**T**). **`n`** in `fill_kds(n)` is consecutive KDS walks from the current demuxer anchor. An access plan may use one `fill_kds(k)` after a single seek when GOPs are consecutive, or successive `fill_kds(1)` calls — equivalent if demuxer state is preserved.

**Normative sentence:** A `KdsSegment` is created per `fill_kds` burst; stepping and committed delivery at PTS **T** use the **playhead** segment only after the access plan for **T** has finished its **prime chain** (predecessor KDS when **N > 1**).

### `KdsSegment` and PTS span

Each completed `fill_kds` burst records:

| Field | Meaning |
|-------|---------|
| `anchor_pts` | Landing keyframe PTS `K[j]` for this burst |
| `keyframe_index` | Index `j` in `K[0..]` |
| `min_pts`, `max_pts` | Span endpoints computed from **all** pictures in the burst (not assumed equal to `anchor_pts`) |
| `pts_in_presentation_time_order` | Sorted unique PTS from the burst |
| `plan_rap_pts` | `K[rap_index]` from the access plan that produced this burst |
| `lookback_n` | **N** used by that plan (from metadata probe) |
| `role` | `prime` (dependency-only) or `playhead` (lattice authority for **T**) |

**Consecutive segments:** `max_pts(n) < min_pts(n+1)` on the presentation timeline (non-overlapping). Gaps at stream-open (skipped earlier GOP) are **not** overlap.

**Neighbour rules:**

1. **Within playhead segment:** `prev`/`next` = greatest/least PTS in `pts_in_presentation_time_order` strictly below/above playhead key.
2. **At `max_pts` of playhead segment:** if segment `n+1` is retained, `next = min_pts(n+1)`; else miss → access plan / prefill.
3. **Do not** merge overlapping spans — telemetry showing `min_pts(n+1) ≤ max_pts(n)` is unsupported mux (log / error).

**Segment “ready” for stepping (three gates):**

1. **Decode-valid** — prime chain completed with correct **N**.
2. **Cached** — playhead segment PTS needed for stepping are resident under retention policy.
3. **Lattice-active** — `FrameCache` designates the playhead segment; neighbours come from its `pts_in_presentation_time_order`.

### Access plans and keyframe lookback N

**Closed GOP (normative test media):** **`keyframe_lookback_max = 1`** — seek to GOP start containing **T**, one playhead `fill_kds` suffices after RAP seek (Path N=1).

**Open GOP:** pictures in GOP `i` may reference pictures from GOP `i−1` (or further back). **`keyframe_lookback_max`** is the worst-case count of preceding keyframes required for correct decode across the file.

**`VideoMetadata` fields:** `keyframe_pts_index: tuple[int, ...]`; `keyframe_lookback_max: int` (from load-time probe below).

**Committed miss path:** `request_committed` SHALL run **Path N=1** or **Path N>1** via `access_plan_for` — never ad-hoc `seek_to_keyframe(T)` without an access-plan decision. When **N = 1**, Path N=1 still applies (with seek-elision rules).

#### Keyframe lookback probe (load time)

Run at `VideoMetadata.from_path` after building **`keyframe_pts_index`** `K[0..]` (strictly ascending sync-keyframe PTS from demuxer keyframe flags):

| Phase | Action |
|-------|--------|
| **1 — Index** | Collect `K[0], K[1], …` from packet/keyframe scan (or first-decode fallback at `stream_start_pts`). |
| **2 — Closed-GOP check** | For each GOP `i ≥ 1`, decode-walk from `K[i]` only (`seek_to_keyframe(K[i])` + `fill_kds(1)`). If every picture in GOP `i` decodes without referencing an earlier GOP, lookback for that GOP is **1**. |
| **3 — Open-GOP escalation** | When GOP `i` fails with lookback 1, repeat with `rap_index = i − 2`, `i − 3`, … until decode succeeds or `rap_index = 0`. Record lookback count for that GOP. |
| **4 — Aggregate** | `keyframe_lookback_max = max(lookback per GOP)`. Normative closed-GOP fixtures (pair A/B) SHALL yield **1**. |
| **5 — Failure** | Overlapping segment spans, probe decode failure on a required asset → log and surface error; do not silently force **N = 1** on assets that failed open-GOP validation. |

**Implementation scope without open-GOP fixture:** Path **N=1**, Policy A, step lattice, and all normative pair A/B tests are fully specified. Path **N>1** prime-chain behaviour is specified here and in *Committed decode paths*; integration proof requires an open-GOP sample in `tests/sample_data/` (see § *Foundation — Media Loading & Metadata*). Until that fixture exists, prime-chain tests remain skipped; closed-GOP implementation is not blocked.

### Committed decode paths and seek elision

Two **committed-decode paths** minimize unnecessary seeks under their constraints. **Frame step (`.` / `,`)** when the target PTS lies in the **retained playhead `KdsSegment`** is **cache-only** (no access plan, no seek) — the “structurally no miss” case.

**Path selection:** `N = VideoMetadata.keyframe_lookback_max` from load-time probe (§ *Foundation — Media Loading & Metadata*). **N = 1** for normative closed-GOP fixtures.

| Path | When | RAP index | Decode sequence |
|------|------|-----------|-----------------|
| **Path N=1** | `N = 1` (closed GOP) | `rap_index = i` where `K[i] ≤ T < K[i+1]` | RAP seek (if needed) → `fill_kds` until **T** cached |
| **Path N>1** | `N > 1` (open GOP) | `rap_index = max(0, i − (N−1))` | RAP seek (if needed) → prime chain `fill_kds(1)` × (i − rap_index) → playhead `fill_kds` until **T** cached |

**Stream-open Policy A:** `request_committed(stream_start_pts)` uses **Path N=1** with **`rap_index = 0`** (`K[0]`, first keyframe / file start), not demuxer-default `seek(0)` landing alone.

**Stream-open delivery package (normative, pair A):** Policy A governs **which KDS is filled** (`K[0]`), not which key overrides inequality selection. After `request_committed(stream_start_pts)`:

| Field | Pair A (normative) |
|-------|-------------------|
| `presentation_key` | `stream_start_pts` (**0**) — real PTS 0 or **stream anchor shim** when no picture ≤ anchor |
| `prev_presentation_pts` | `None` |
| `next_presentation_pts` | **1** — least real PTS above anchor in playhead segment |

First forward `.` then targets `next_presentation_pts` (**1**), not a prefetched decode cursor.

#### `access_plan_for` contract (normative API)

**Owner:** `FrameCache` (L3). `VideoDecoder` exposes KDS primitives only.

**Inputs:**

| Input | Source |
|-------|--------|
| `target_pts` | Committed request target |
| `keyframe_pts_index` | `VideoMetadata` (load-time probe) |
| `keyframe_lookback_max` | `VideoMetadata` (probe; **1** for closed GOP) |
| `stream_start_pts` | `VideoMetadata` |
| `demuxer_anchor_pts` | `VideoDecoder.current_anchor_pts()` (optional; for seek elision) |
| `policy_a` | `True` when `target_pts == stream_start_pts` |

**Output:** ordered steps `(rap_pts, fill_kds_count, role)` where `role ∈ {prime, playhead}`:

```
plan = access_plan_for(T)
gop_i = index i where K[i] ≤ T < K[i+1]
if T == stream_start_pts: rap_index = 0  # Policy A
else: rap_index = max(0, i - (N-1))
steps = []
for j in rap_index .. gop_i-1: steps.append(seek K[j] if needed, fill_kds(1), role=prime)
repeat: fill_kds(1), role=playhead until picture at T cached (may span GOPs)
```

Each `fill_kds` burst records one **`KdsSegment`**. Only the final **playhead** segment containing **T** drives step lattice.

**Preview (slider drag):** **Not** an access plan. `request_preview` → `seek_to_keyframe(target_pts)` + decode **only** the landing keyframe. No step-lattice authority; no prime chain.

#### Seek elision (both paths)

Skip `seek_to_keyframe` when **all** hold:

1. Demuxer anchor PTS is already at the plan **RAP** `K[rap_index]` (or forward of it within the same access plan).
2. Forward `fill_kds` from the current anchor can reach **T** without seeking **backward** (never seek backward when already primed ahead for the next KDS).
3. **Extend-in-place:** when **T** is ahead within the current KDS and the demuxer has not passed the picture, extend `fill_kds(n)` forward — **no** seek.

When elision applies, the access plan runs **fill only** from the current demuxer position.

**Seek-elision decision table:**

| Demuxer anchor vs RAP | Target **T** vs current KDS | Action |
|----------------------|----------------------------|--------|
| Before RAP | any | `seek_to_keyframe(RAP)` then fill |
| At or after RAP, before **T** in same GOP | **T** not yet cached | `fill_kds` forward only (extend-in-place) |
| At or after RAP | **T** already cached in playhead segment | **No decode** (cache-only) |
| Ahead of RAP but before next plan RAP | committed miss to earlier **T** | **No backward seek** — run new access plan only if forward fill cannot reach **T** |

**Pair A worked example (frame step in-segment):** playhead segment spans PTS 0…N; user presses `.` with target PTS 1 already in `pts_in_presentation_time_order` → `request_committed(1, lattice_target=True)` is **cache-only** (no seek, no `fill_kds`).

#### Prime segment retention

`KdsSegment` bursts with `role = prime` (Path N>1 scaffolding) may remain in cache under retention/eviction policy. Only the **`role = playhead`** segment drives **step lattice** neighbours. Background prefill may create additional segments (`role = prime` or dedicated prefetch role); they do not override playhead lattice.

#### Prefill and `cover_pts_range`

Each **uncached** PTS range from `PrefillStrategy` is filled via the same access-plan + seek-elision machinery as `request_committed`, starting at `range.start_pts` (or the first uncached PTS in the range) with lookback **N**. Range-to-range: if the demuxer remains at or forward of the next range’s RAP, elide seek and continue forward fill. Prefill SHALL NOT issue independent bare seek chains per nominal-period miss; neighbour endpoints prefer **step lattice** when known.

See also *Access plan execution and segment lifecycle* (phase table) and *Prefill strategy*.

### Step lattice

`prev_presentation_pts` / `next_presentation_pts` on each delivery package SHALL be presentation-time neighbours within the **playhead `KdsSegment`** (and next retained segment at boundary). Prefill strategy uses the same neighbours for range endpoints when known.

Stepping without re-seek when **T** lies in a retained playhead segment’s span. Random access to a new **T** always runs an access plan first.

### Data flow

```mermaid
flowchart LR
  PC[PlaybackController]
  PS[PrefillStrategy PTS ranges]
  FC1[FrameCache V1]
  FC2[FrameCache V2]
  VD1[VideoDecoder V1]
  VD2[VideoDecoder V2]
  PC -->|target_pts committed/preview| FC1
  PC -->|target_pts committed/preview| FC2
  PC --> PS
  PS -->|PTS ranges + direction| FC1
  PS -->|PTS ranges + direction| FC2
  FC1 -->|access plan or preview| VD1
  FC2 -->|access plan or preview| VD2
  VD1 -->|pictures in walked KDS| FC1
  VD2 -->|pictures in walked KDS| FC2
  FC1 -->|FrameResult + prev/next PTS| PC
  FC2 -->|FrameResult + prev/next PTS| PC
```

### PTS frame requests (`FrameCache`)

| Request kind | When | Decoder work | Returned picture |
|--------------|------|--------------|------------------|
| **Committed** | Play tick, frame step, scrub **release**, ±10 s seek, load | **Access plan** on miss (`seek_to_keyframe` + prime chain + `fill_kds`); cache hit when playhead segment covers target | Last cached PTS ≤ `target_pts_ticks` |
| **Preview (keyframes-only)** | Timeline slider **drag** (thumb moving) | **Synchronous** `request_preview` → `seek_to_keyframe` only — **no** `fill_kds` | Last cached PTS ≤ target (the landing keyframe at KDS start) |

### Timeline slider scrub lifecycle

While dragging, the timeline signals that a **rough** picture near intent **T** is acceptable: **`PrefillStrategy = None`**, no background prefetch. Each `request_preview` is **synchronous** on the UI path — `seek_to_keyframe` for the target PTS, decode **only** the keyframe that **starts** that KDS, insert under its PTS key, return that `FrameResult` immediately.

Normative behaviour for the bottom timeline slider (wx slider thumb drag vs release):

**Click** on the track (jump without a drag phase) and **drag release** (mouse/thumb up) both use the **Release** row below — committed delivery on the same release event. Preview applies only while intent **T** changes **during** a drag (thumb moving).

**Scrub while PLAYING (normative):** If the user begins a slider drag during **PLAYING**, remember the prior play direction; enter **PAUSED** at drag start (**T** unchanged); use the **Drag** row below. On **release**, run the **Release** row, then if playback was active before the drag, resume **PLAYING** in the **prior direction** from release **T** (committed delivery at resume if required, then timer **per-pane** paint).

| Phase | User action | Decode | Cache contents | PrefillStrategy |
|-------|-------------|--------|----------------|-----------------|
| **Drag** | Thumb moving; intent **T** updates | **`deliver_at_targets`** (preview) → sync **`seek_to_keyframe`** per stream (landing keyframe only) | Keyframe PTS keys for visited positions; **no** full KDS | **`None`** — `cancel_prefetch()` on drag start; **paired paint** |
| **Release** | Mouse up / thumb settled (after drag or click) | **`deliver_at_targets`** (committed) → **access plan** on miss until each stream’s **frame-accurate** picture at slider PTS (**last cached PTS ≤ target**, not keyframe-only) | Playhead + prime `KdsSegment` pictures under PTS keys | **Paired paint**; attach prefill per **playback state** |
| **After release** | Play, step, another release | Committed / continuous paths | Grows via background prefill | **PLAYING:** uni-directional; **PAUSED:** bidirectional ± |

**Application wiring:** `TimelineSlider` must distinguish **drag** events from **release** (e.g. track thumb tracking vs `EVT_SCROLL_THUMBRELEASE` / equivalent). Drag → `PlaybackController` preview/keyframes-only path only. Release → committed path + attach prefill per **playback state**. Programmatic slider updates during playback must not enter keyframes-only mode.

On **every** successful response, `FrameResult` includes:

| Field | Meaning |
|-------|---------|
| `presentation_key` | PTS ticks of the delivered picture |
| `prev_presentation_pts` | Greatest PTS strictly less than `presentation_key` in **step lattice** (playhead `KdsSegment`), or `None` |
| `next_presentation_pts` | Least PTS strictly greater than `presentation_key` in **step lattice**, or `None` |

Neighbours reflect the **step lattice** on the playhead **`KdsSegment`** after access-plan completion. **Step-lattice-led frame step** on video 1 and the **power-of-2 chunked** prefill strategy use `next_presentation_pts` / `prev_presentation_pts` instead of CFR `int(t × fps)` when present; fall back to nominal frame-period ticks when `None`.

### Decoder primitives (`VideoDecoder`)

Only `VideoDecoder` holds demuxer state. On **open / first use**, position at the **first keyframe** (stream start) and prime cache as needed.

| Primitive | Behavior |
|-----------|----------|
| **`seek_to_keyframe(target_pts)`** | Demuxer seek to keyframe with PTS ≤ `target_pts`. Decode **only that keyframe** into cache. Set **anchor** = that keyframe PTS. **Do not** decode the rest of the KDS — demuxer stays at the KDS start for a subsequent `fill_kds`. Used for preview scrub and as the first step before a committed fill. |
| **`fill_kds(n, start_pts=None)`** | From `start_pts` or current anchor/demuxer position, decode forward through **`n` complete KDS**, returning every picture for cache insertion. After each KDS, anchor advances to the **next** keyframe. **`n` is supplied by `FrameCache`** (typically **`n = 1`**; may pass **`n > 1`** to batch). |
| **`cover_pts_range(start_pts, end_pts)`** (decoder / cache cooperation) | Fill every picture with PTS in **`start_pts`…`end_pts`**. Delegates to the same **access-plan + seek-elision** machinery as `request_committed`, starting at `start_pts` (or first uncached PTS in range) with lookback **N**. Used by background prefill; not a separate bare-seek API. |

| Situation | Plan |
|-----------|------|
| `start_pts=None` | Continue from current demuxer position (must be at RAP or forward within active plan). |
| Target ahead **within** current KDS | Extend `fill_kds(n)` forward — **no** seek (seek elision). |
| Target **outside** current KDS / cache miss | New **access plan** (Path N=1 or N>1) with seek elision when demuxer already at or forward of RAP. |

### Prefill strategy (power-of-2 chunked PTS ranges)

**PrefillStrategy has no KDS insight.** It yields an **ordered list** of **bounded inclusive PTS ranges** (`start_pts`…`end_pts` in stream ticks). **`FrameCache`** calls `prefetch_ranges(strategy, decoder)` only when strategy is **not** `None`; each uncached range is filled via **access plan + seek elision** (same paths as committed miss). Neighbour endpoints for chunk boundaries prefer **step lattice** `prev`/`next` when known.

**Chunk sizes (nominal frame periods per stream):** `1, 2, 4, 8, 16, 32, 64` (2⁰…2⁶). Ranges are emitted in **priority order** (nearest first). Boundaries use `nominal_frame_period_pts_ticks(metadata)` from the anchor `presentation_key`; first forward chunk starts at `next_presentation_pts` when known, else `anchor + step`.

**Playback-state selects prefill mode** (replaces legacy “sticky backward until forward” wording):

| State / condition | Prefill mode |
|-------------------|--------------|
| `PLAYING` forward | Forward-only chunk list (ahead) |
| `PLAYING` reverse | Backward-only chunk list (behind) |
| `PAUSED` | Bidirectional alternating ±: +1, −1, +2, −2, +4, −4, … (separate ahead/behind cursors) |
| Slider **drag** | **`None`** |
| `STOPPED` | **`None`** — decoder not running; no background prefill |

Entering **PAUSED** (pause, boundary halt, timed REPL `play` end) → bidirectional prefill. Starting **forward** or **reverse play** → uni-directional matching direction. Seek **release** while **PAUSED** → committed delivery, then bidirectional prefill. Frame step while **PAUSED** → discrete committed step, then bidirectional prefill again.

**Full forward-only sequence (ordinal labels; implementation uses PTS ticks):** anchor 100 → 101–101 (1), 102–103 (2), 104–107 (4), 108–115 (8), … through 64-period chunk (127 nominal periods total if all chunks fill).

**Cache bounds fill:** Background fill may stop when cache is full; strategy still lists all chunks in priority order. UI **committed** / **preview** requests preempt background range fills at decode boundaries. A single frame-step must not expand into an unbounded multi-range storm.

Later strategies may extend chunk sizes or add KDS-aware scheduling; they still output **PTS ranges** only and respect **`None`** during slider drag and **STOPPED**.

### Normative `FrameCache` API (target)

| Method | Role |
|--------|------|
| `request_committed(target_pts_ticks) -> FrameResult` | Synchronous UI path: satisfy committed selection rule; run **access plan** on miss |
| `request_preview(target_pts_ticks) -> FrameResult` | Slider **drag**: keyframes-only (`seek_to_keyframe` only) |
| `prefetch_ranges(strategy, decoder)` | Background KDS fill for strategy’s PTS ranges; **`strategy` must not be `None`** |
| `cancel_prefetch()` | Stop background fill — call at slider **drag** start and before discrete committed navigation |

Legacy `request_prefill_frame` / per-frame generator lists are **not** part of the target design.

### Backward navigation

There is **no** reverse demux. Backward step and reverse play use **cache-only** reads when `prev_presentation_pts` is populated from the **step lattice**. On miss, run an **access plan** at the backward prefill range start (Path N=1 or N>1, with seek elision), then committed read.

### Memory / retention

Retention policy shall keep at least the **playhead `KdsSegment`** (full `pts_in_presentation_time_order` for stepping) and keys covered by active prefill ranges. **Cache capacity** for each stream shall be maintained at at least **1.5×** (target **2×**) the **largest GOP** in that stream, measured in **picture count** (frames per keyframe-delimited sequence), so one full KDS plus headroom can remain resident during forward/backward navigation. Long-GOP assets may still stress memory; the multiplier is the normative floor, not a hard upper bound on total cache size.

---

## Presentation key alignment and frame delivery

Specification.md defines product behaviour; *Layered position and delivery model* defines layer contracts. This subsection states how **one PTS ruler** and **delivery modes** apply end-to-end.

### PTS rulers (one key space per stream)

| Stage | Ruler |
|-------|--------|
| Layer 1 scheduling | `presentation_pts_ticks_from_seconds` at **T** / **T+Δ** (same `stream_start_pts` as decode) |
| Cache / `FrameResult.presentation_key` | `int(frame.pts)` in stream `time_base` |
| Decoder anchor and fills | Same `stream_start_pts` as Layer 1 |
| Pane overlay frame label | **Committed** ordinal or time-derived label from `PaneSnapshot` only |
| Prefill neighbours | `prev_presentation_pts` / `next_presentation_pts` on last `FrameResult`; prefill strategy extends **PTS ranges** ahead or behind |

**Requirement:** `FrameResult.presentation_key` is the delivered picture’s PTS. Pane overlay time/ordinal always describe **that delivered picture** (not master-clock intent **T**). When sparse step lattices cause delivered key &lt; scheduled target, the pane **repeats** or shows that earlier picture while intent **T** may already reflect the step target; after step-lattice-led step, reconcile **T** from video 1’s delivered PTS. The other pane may still change picture on the same event if its lattice crossed a new PTS.

### Frame delivery by user action

| User action | Layer 2 mode | FrameCache / VideoDecoder |
|-------------|--------------|---------------------------|
| Timer while `PLAYING` | Continuous (committed) | Per-stream `request_committed`; **per-pane paint** |
| Frame step | Discrete (committed) | `cancel_prefetch`; per-stream `request_committed`; **per-pane paint** |
| Play from `STOPPED` | Seek / committed | `deliver_at_targets` at start position; **paired paint**; then play uses per-pane paint |
| Scrub drag | Seek / preview | `deliver_at_targets` (preview); prefill **`None`**; **paired paint** |
| Scrub release | Seek / committed | `deliver_at_targets` (committed, frame-accurate PTS, `fill_kds`); **paired paint**; then prefill per **playback state** |
| Load, sync (paused), ±10 s seek | Seek / committed | `deliver_at_targets`; **paired paint**; prefill per **playback state** |

### Decoder / cache vs UI target (correctness)

**Discrete (committed):** `cancel_prefetch` before `request_committed` so a fill does not leave the demuxer far ahead of the UI target.

**Continuous (committed):** play ticks use **cache-only** reads when the **retained playhead `KdsSegment`** already contains `target_pts`; background `prefetch_ranges` must not block the tick path.

**Keyframes-only scrub:** drag may call `request_preview` often; only one keyframe per seek; **no** `fill_kds` and **no** prefill until release.

**Scrub release:** `deliver_at_targets` (committed) runs **access plan** on miss for **frame-accurate** pictures at slider PTS; **paired paint**; then `prefetch_ranges` per **playback state** (bidirectional ± if **PAUSED**).

### Stream anchor priming (L3)

When Layer 1 maps **T = 0** (or Stop / load) to `target_pts_ticks == metadata.stream_start_pts`, the committed inequality rule can fail on the first decode: `stream_start_pts` is often **below** the first real presentation PTS in the file (e.g. anchor 0, first picture at PTS 1). That is a scheduling-vs-lattice gap, not a KDS bug.

**Trigger (all must hold):**

| Condition | Meaning |
|-----------|---------|
| `target_pts_ticks == stream_start_pts` | Stream-open anchor only — not arbitrary mid-timeline PTS |
| After access-plan playhead segment (committed) or `seek_to_keyframe` insert (preview) | Immediate segment from that request |
| No floor | `_best_cached_presentation_key_at_or_before(target)` is `None` |
| Cache non-empty | At least one picture from that segment |
| Anchor not already keyed | `stream_start_pts` not already in cache |
| `min(cached PTS) > stream_start_pts` | Real pictures start strictly above the anchor |

**Action (`FrameCache._maybe_insert_stream_anchor_shim`):** `put(stream_start_pts, copy of raster at **first playhead burst’s `KdsSegment.min_pts`**`, presentation_time_seconds=0.0)`. Lattice: `prev=None`, `next=min real PTS`.

**Non-goals:** Does not change floor selection for targets between sparse lattice points; does not synthesize when fill returns zero pictures; does not apply when the user seeks to a non-anchor PTS that happens to sit below all cached pictures (those remain `OUT_OF_RANGE`).

## Subsystems

Legacy numbered sections below retain full detail; **pipeline layer** is the authoritative index. Read in **verification order** when building or testing incrementally.

### Subsystem index → pipeline layer

| Subsystem (§ below) | Pipeline layer | Test focus |
|---------------------|----------------|------------|
| 2) Media Loading & Metadata | **Foundation** | Metadata, probes, errors |
| 5) Sync & Timeline Controller | **L0 + L1** | Tick math, effective range, `target_pts_*` |
| 3) Decode Engine | **L3** (KDS) | `seek_to_keyframe`, `fill_kds`, access plans, PTS ruler |
| 4) Frame Cache & Prebuffer, 4a) Prefill Strategy | **L3** (+ strategy held by L2) | `request_*`, `prefetch_ranges`, step lattice |
| 6) Playback & Stepping Controller | **L2** | Modes, paired vs per-pane paint |
| 1) Application Shell & Composition | **L4** | Timer, scrub lifecycle, wiring |
| Script REPL | **L4** (automation) | Committed seek/step protocols |
| 7) Render Layer (Video Panes) | **L4** | Pane bitmap + overlay |
| 8) Layout & Controls | **L4** | Slider, buttons, routes to L2 |
| 9) Input & Shortcuts | **L4** | Keyboard → same controller paths |

**Verification reading order:** §2 Foundation → §5 L0+L1 → §3–§4a L3 → §6 L2 → §1, §7–§9, Script REPL L4.

---

### L4 — 1) Application Shell & Composition
#### Responsibilities
- bootstrap
- dependency wiring
- global event loop
- top-level menu/toolbars
    - File
      - File > Open Video 1 / Open Video 2 trigger file chooser and load video for the corresponding pane;
      - File > Close Videos unloads media for both panes, resets both panes to their default empty state, and restores timeline/sync sliders to startup defaults (0/0).
    - View
      - View > Toggle Layout toggles orientation and refreshes layout
      - View > Toggle Scaling Mode toggles scaling mode (independent vs "match larger").
    - Help
- quitting lifecycle.
- **Playback timer:** A wx.Timer fires periodically (e.g. ~33 ms). When `PlaybackController` is `PLAYING`, Application calls **`tick(delta)` only** — it does not advance master **T** via `set_position` on the timer path. `tick` updates **T** in master ticks and drives **per-stream** committed delivery with **per-pane paint** (video 2 on its own cadence). Application refreshes the timeline slider from authoritative position. **Boundary halt:** when **T** reaches min or max navigable position during play, transition to **PAUSED** at that **T** (do **not** set **STOPPED** — that is reserved for user **Stop**). Paused/stopped timer events reset the wall-clock baseline so resume does not apply pause elapsed time as a playback delta.
- **Timeline slider (normative):**
  - **Drag start:** `cancel_prefetch()`; set prefill strategy to **`None`** for both caches. If **PLAYING**, remember play direction and enter **PAUSED** (**T** unchanged).
  - **While dragging:** update intent **T**; `deliver_at_targets` (preview) — rough keyframe per stream; **paired paint**.
  - **Release:** `deliver_at_targets` (committed) at release **T** — **frame-accurate** PTS per stream (**access plan** on miss); **paired paint**; then attach prefill per **playback state** (`STOPPED` → **`None`**; `PAUSED` → bidirectional ±; `PLAYING` → uni-directional matching direction).
  - **After release if was playing before drag:** resume **PLAYING** in the prior direction from release **T**.
  - Keyboard ±10 s seek: committed delivery + prefill per **playback state** (not keyframes-only).
  - While **playing**, programmatic slider refresh from the controller must **not** enter keyframes-only mode (no conflation with user drag).
- **Play start:** Transition `STOPPED → PLAYING` **shall** perform one committed delivery at the current instant (goal-state: `deliver_at_targets` with **paired paint**); the timer then advances **T** via `tick()` with **per-pane paint** without a second delivery at the same **T**.
- **Stop (UI Stop, Ctrl+S, REPL `stop`):** Shared path: `PlaybackController.stop()` sets **T** = 0; Application syncs timeline slider and position label; **committed** frame request at start (**T**, **T + Δ**) so both panes show start pictures. Use `cancel_prefetch` / prefill policy updates as needed — **not** `FrameCache.invalidate()` (cache clear is **media lifecycle** only).
- **Script REPL (`--repl`):** Optional stdin driver for automated QA. See *Script REPL* below and Specification.md §14. No REPL `pause` verb — timed `play` auto-pauses.
#### Testability
- unit tests for wiring (mocks)
- smoke tests that instantiate the app without loading media.
- GUI integration may drive `--repl` per *Script REPL* when `RUN_GUI_INTEGRATION=1`.

### L4 — Script REPL (automated GUI QA)

Normative command grammar and stdout protocol are defined in this section. **Application** executes commands on the GUI thread; a background reader dispatches stdin lines without blocking wx.

#### Launch

```bash
poetry run video-comparator --repl [video1] [video2] [--offset N]
```

Startup loads positional videos like the normal CLI. A background thread reads stdin; a wx.Timer (~50 ms) dispatches lines on the **main thread**. Readiness is signaled on stderr/stdout:

`[repl] ready (commands: step play stop info quit offset-relative offset-absolute seek-relative seek-absolute)`

#### Command name constants (`ReplCommand`)

Use these string constants (and builders) in automated tests — do not hard-code divergent spellings.

| Constant | CLI verb | Argument | Builder (tests) |
|----------|----------|----------|-----------------|
| `ReplCommand.STEP` | `step` | signed **int** frames | `ReplCommand.step(n)` → `"step {n}"` |
| `ReplCommand.PLAY` | `play` | signed **float** seconds (auto-pause) | `ReplCommand.play(seconds)` |
| `ReplCommand.STOP` | `stop` | none | `"stop"` |
| `ReplCommand.INFO` | `info` | none | `"info"` |
| `ReplCommand.QUIT` | `quit` | none | `"quit"` |
| `ReplCommand.OFFSET_RELATIVE` | `offset-relative` | signed **int** frames | `ReplCommand.offset_relative(n)` |
| `ReplCommand.OFFSET_ABSOLUTE` | `offset-absolute` | signed **int** frames | `ReplCommand.offset_absolute(n)` |
| `ReplCommand.SEEK_RELATIVE` | `seek-relative` | signed **float** seconds | `ReplCommand.seek_relative(seconds)` |
| `ReplCommand.SEEK_ABSOLUTE` | `seek-absolute` | float ≥ 0 seconds | `ReplCommand.seek_absolute(seconds)` |

**Parser sets** (for validation / tooling): `TIME_COMMANDS`, `FRAME_COMMANDS`, `NO_ARG_COMMANDS`, `ALL_COMMANDS`. Lines that are blank or start with `#` are ignored. Invalid input yields `ERR:` on stdout.

#### Behaviour mapping

| Verb | Maps to |
|------|---------|
| `step N` | `N` iterations of **Committed** frame-step forward (`N>0`) or backward (`N<0`) |
| `play S` | `S>0`: forward timed play; `S<0`: reverse timed play; auto-pause after \|S\| timeline seconds; returns asynchronously |
| `stop` | Same as UI **Stop**: `PlaybackController.stop()` (**T** = 0), slider + pane refresh at start; **no** `invalidate()` |
| `offset-relative N` | sync Δ += N **video 1** frame periods (±1 UI buttons × \|N\|) |
| `offset-absolute N` | set sync **Δ** to N **video 1** frame-equivalents |
| `seek-relative S` | **Committed** seek: float seconds → master **T** → per-stream `target_pts_ticks` → `request_committed` (**access plan** on miss; last cached PTS ≤ target) — same as keyboard ±10 s |
| `seek-absolute S` | **Committed** seek to absolute timeline seconds (float → **T** → PTS → **access plan** on miss → committed picture from cache), not keyframe-only preview |
| `info` | Multiline snapshot (overlays + sliders); no video required |
| `quit` | Exit application |

Motion commands require ≥1 loaded video. `info` and `quit` always work.

#### Stdout protocol (responses)

| Pattern | When | Content |
|---------|------|---------|
| `OK: (ignored)` | Blank / comment line | — |
| `OK: intent_T=… committed_f1=… committed_f2=… sync=… state=…` | Immediate command success | **intent** **T** (seconds); **committed_f1** / **committed_f2** = pane overlay **Frame:** line (`presentation_key` / PTS ticks from the committed delivery package); sync **Δ**; playback state |
| `ERR: …` | Parse / handler / no-video errors | Single line |
| `OK:` + multiline block | `info` | See below; ends with `playback_state=PLAYING\|PAUSED\|STOPPED` |
| `OK: …` then `VC_PLAY_PERF …` | Timed `play` completed | Second line is JSON performance log (prefix `VC_PLAY_PERF `) |

**`info` block fields:** `timeline_slider_ms` and `timeline_label` = **intent** master **T**; `offset_slider_frames` / `offset_label` = sync **Δ**; `video1:` / `video2:` lines = **committed** pane overlay text (pictures on screen); final `playback_state=STOPPED|PAUSED|PLAYING`.

**Timed `play`:** While a timed play is running, additional stdin lines may be read but command dispatch is **queued** until play auto-pauses; then the final `OK:` line is printed (and optional `VC_PLAY_PERF` JSON on the following line). Timeline budget clamps at the requested duration during `tick()`.

#### Integration protocol markers

| Marker | Role |
|--------|------|
| `[repl] ready` | Process ready for commands (stderr/stdout) |
| `playback_state=` | Final line of multiline `info` response |
| `VC_PLAY_PERF ` | Optional JSON performance log after timed `play` |

Automated suites set `RUN_GUI_INTEGRATION=1` to enable GUI integration tests. I/O timeouts may be configured via environment (`REPL_IO_TIMEOUT`, `REPL_LOAD_TIMEOUT`); timed `play` budgets scale with requested seconds.

### Foundation — 2) Media Loading & Metadata
#### Responsibilities
- file selection
- validation
- probing via PyAV (duration, fps, coded dimensions, pixel format, total_frames, time_base, sample/display aspect metadata)
- **Keyframe index and lookback probe (normative):** at `VideoMetadata.from_path`, build **`keyframe_pts_index`** and run the **lookback probe** (see *Keyframe lookback probe (load time)* under *Access plans and keyframe lookback N*). Normative closed-GOP fixtures SHALL yield **`keyframe_lookback_max = 1`**.
- **Open-GOP test fixture:** prime-chain integration tests require an open-GOP sample in `tests/sample_data/` (not yet present). Until added, `test_open_gop_access_plan_fills_prime_chain_before_playhead` remains skipped. Closed-GOP implementation (Path N=1, step lattice, Policy A) does not depend on this fixture.
- L3 access plans consume **`keyframe_pts_index`** and **`keyframe_lookback_max`** — see *Committed decode paths and seek elision* and *Access plans and keyframe lookback N*.
- user-facing errors for unsupported formats.
#### Testability
- unit tests with known media samples from `tests/sample_data/`
- approved fixture filenames in that directory must match `file_example_*`
- other video filenames in `tests/sample_data/` (e.g. `demo1_*`) are optional dev inputs only and are ignored by normative fixture references until renamed to `file_example_*`
- error-path tests for missing/invalid files.

### L3 — 3) Decode Engine (one `VideoDecoder` per pane)
#### Responsibilities
- **one instance per loaded pane** — never shared between video 1 and video 2, even for the same file path
- open containers; on first use, seek to the **first keyframe** and establish KDS anchor
- **own the demuxer exclusively** — no other subsystem seeks or decodes
- **`seek_to_keyframe(target_pts)`:** demuxer seek; decode **only** the landing keyframe; leave demuxer at the start of that KDS (preview scrub and committed priming)
- **`fill_kds(n, start_pts=None)`:** decode `n` full KDS forward (`n` from **FrameCache**, typically **1**); return **every** picture for cache insertion under its PTS key
- **`cover_pts_range(start_pts, end_pts)`** (cache/decoder): fill bounded PTS interval via **access plan + seek elision** per *Committed decode paths* — same machinery as `request_committed`, not a separate bare-seek API
- decode to NumPy arrays; treat metadata `fps` as auxiliary (labels, nominal step size when `next`/`prev` PTS are unknown), not as the time→picture law
#### Testability
- unit tests on deterministic sample clips keyed by PTS
- approved fixture filenames for decode tests match `tests/sample_data/file_example_*` only.

**Note:** Hardware acceleration is not implemented to keep dependencies simple.

**Thread safety:** PyAV/FFmpeg are not thread-safe per container. All `VideoDecoder` entry points for a given instance must be serialized (e.g. lock in `FrameCache` around decode calls).

**Decoder/Cache contract:** `FrameCache` issues access plans (via `seek_to_keyframe` / `fill_kds` primitives) and range coverage; owns retention and request priority. The decoder does not choose eviction, master timeline, or prefill direction. Every picture produced during a fill is handed to `FrameCache` for insertion and **`KdsSegment`** recording.

### L3 — 4) Frame Cache & Prebuffer
#### Responsibilities
- **Fulfill PTS frame requests** (`request_committed`, `request_preview`) — the only UI-facing decode entry points
- store decoded pictures keyed by **`presentation_key`** (PTS ticks only—not float seconds or CFR indices)
- on every successful request, return **`prev_presentation_pts`** and **`next_presentation_pts`** from the **step lattice** on the playhead **`KdsSegment`**
- **Preview / keyframes-only (slider drag):** synchronous `seek_to_keyframe` only (landing keyframe at KDS start → cache → return); **no** `fill_kds`; **`PrefillStrategy = None`**
- **Committed (release, play, step, seek):** last cached PTS ≤ target; on miss, **access plan** (Path N=1 or N>1); cache-only when playhead segment covers target
- background **`prefetch_ranges`** only when strategy is not `None` (forward default after release; backward after reverse navigation)
- minimum retention: **playhead `KdsSegment`** + keys in active prefill ranges; capacity floor **≥ 1.5×** (target **2×**) largest GOP picture count per stream
- LRU eviction; protected keys come from the **current** prefill strategy only (L2 biases strategy toward playhead; L3 cache is unbiased)
- memory bounds; UI-first preemption at decode boundaries
- request cancellation when navigation changes

**Cache retention vs clear (normative):**

| Operation | Cache pictures | Background prefetch |
|-----------|----------------|---------------------|
| Stop, seek, step, prefill strategy change | **Retained** (LRU may evict unprotected keys) | `cancel_prefetch()` stops fill; each new strategy **replaces** protected keys |
| Load/replace video in pane, Close Videos | **`invalidate()`** full clear | Decoder teardown / `prepare_for_decoder_close` |

Navigation does **not** call `invalidate()`. Stop refresh at **T** = 0 may be a cache hit.

#### Performance goals (product)
- **Committed** play and frame-step are **cache-only** when `target_pts` lies in the **retained playhead `KdsSegment`**
- **Keyframes-only** scrub: one keyframe per drag event — **no** `fill_kds` on drag; committed **access plan** on release when needed
- **Backward** step/play: cache hits when backward prefill range or prior forward fills populated `prev_presentation_pts`
- **Read-ahead / read-behind:** power-of-2 chunked PTS strategy fills ranges ahead (forward play), behind (reverse play), or alternating ± while **PAUSED**

#### Design
- FrameCache is the **scheduler and sole cache writer**; `VideoDecoder` is the execution engine
- **Request path (main thread):**
  1. `request_committed(target_pts)` or `request_preview(target_pts)`
  2. Cache lookup: last key ≤ target
  3. On miss: preview → **synchronous** `seek_to_keyframe` only; committed → **access plan** (`seek_to_keyframe` + prime chain + `fill_kds` as needed)
  4. Insert every picture the decoder returns; record **`KdsSegment`**; compute `prev`/`next` from **step lattice**
  5. Return `FrameResult`
- **Prefetch path (background thread):**
  1. `prefetch_ranges(strategy, decoder)` reads `strategy.prefill_ranges()` → list of `(start_pts, end_pts)` + direction
  2. **Replace** the protected key set with cached keys inside the strategy's ranges (no accumulation across bursts)
  3. For each range in priority order: skip single-PTS ranges already resident; decode uncached ranges; admit only when eviction can free **unprotected** keys
  4. Stop the burst when the next uncached range would require evicting a protected key (strategy takes precedence over LRU)
  5. **L2** chooses strategies biased toward the playhead; **L3** cache is unbiased — it executes the current strategy's protected set only
- **Seeking:** `deliver_at_targets` issues both `request_*` calls; **paired paint** when both results are ready.
- **Playback / step:** per-stream `request_*`; **paint each pane** when that stream’s result is ready — do not block one pane on the other.
- Background prefetch may proceed per stream after the relevant paint.
- **Decoder access:** serialize all `VideoDecoder` calls per instance (lock in `FrameCache`).
- **Priority:** after each KDS operation completes, service the highest-priority pending **UI request** before continuing range prefetch.
- **Population rule:** never discard decoded pixels at the decoder boundary except via explicit cache eviction.
- **Hot-path:** O(1)-style cache membership; incremental memory accounting; minimize redundant copies.

#### FrameResult (target shape — delivery package)

**Legacy:** older code used a CFR `frame_number` field for scheduling and overlays. The target package is **PTS-keyed** only (`presentation_key`); do not use `frame_number` as scheduling authority.

- `presentation_key` — delivered picture PTS ticks; pane `Frame: N` and REPL `committed_f*` show this value
- `presentation_time_seconds` — overlay time from delivered PTS / time_base
- `prev_presentation_pts: Optional[int]` — greatest PTS &lt; `presentation_key` in **step lattice** (step-lattice-led step / backward prefill)
- `next_presentation_pts: Optional[int]` — least PTS &gt; `presentation_key` in **step lattice** (step-lattice-led step / forward prefill)
- `frame: Optional[np.ndarray]`
- `status: FrameRequestStatus` (`SUCCESS`, `CANCELLED`, `DECODE_ERROR`, `SEEK_ERROR`, `OUT_OF_RANGE`)
- `error: Optional[Exception]`

#### External interface (target)
- `request_committed(target_pts_ticks: int) -> FrameResult`
- `request_preview(target_pts_ticks: int) -> FrameResult`
- `prefetch_ranges(strategy: PrefillStrategy, decoder: VideoDecoder) -> None`
- `cancel_prefetch() -> None`
- `get(presentation_key) -> Optional[np.ndarray]` — synchronous lookup (tests/diagnostics)
- `put(...)` — internal/test insertion only; production path inserts from decoder results

**Legacy (remove):** `request_prefill_frame`, `generate_protected_frames()` frame lists, `signal_sync_complete()` tied to generator consumption.

#### Testability
- keyframes-only drag vs committed release (drag never `fill_kds`; release fills KDS; prefill `None` on drag)
- `prev`/`next` PTS correctness after partial and full KDS fills
- directional prefill ranges for forward vs reverse
- cache hit/miss, eviction under pressure, prefetch cancellation
- UI request preemption over background range fill
- thread safety on concurrent request + prefetch

### L3 — 4a) Prefill Strategy
#### Responsibilities
- declare **ordered PTS ranges** (inclusive `start_pts`…`end_pts` per stream) — **not** KDS counts and **not** per-frame generator lists
- **`None` during timeline slider drag** and **`STOPPED`** (decoder idle)
- **PLAYING:** uni-directional power-of-2 chunks (forward or reverse matching play direction)
- **`PAUSED`:** bidirectional alternating ± power-of-2 chunks
- swappable implementations; first ship **power-of-2 chunked PTS strategy**

#### Design — power-of-2 chunked PTS strategy (first implementation)

Chunk sizes: **1, 2, 4, 8, 16, 32, 64** nominal frame periods. `prefill_ranges()` returns ranges in **priority order**; `FrameCache` fills in list order subject to cache capacity.

| Playback state | `prefill_ranges()` yields |
|----------------|---------------------------|
| `PLAYING` forward | Forward-only list: 101–101, 102–103, 104–107, … (PTS ticks per stream) |
| `PLAYING` reverse | Backward-only list (symmetric behind anchor) |
| `PAUSED` | Alternating ±: +1, −1, +2, −2, +4, −4, … |
| Scrub **release** / load / ±10 s while **PAUSED** | Bidirectional ± after committed delivery |
| Scrub **release** then **forward play** | Switch to forward-only on play start |

The strategy does **not** call the demuxer.

#### Creation & lifecycle
- `PlaybackController` holds `Optional[PrefillStrategy]` per `FrameCache` / stream
- **`None` during timeline slider drag** and **`STOPPED`**; `cancel_prefetch` on drag start
- **After committed delivery:** attach strategy matching **playback state** + play direction
- `FrameCache.prefetch_ranges(strategy, decoder)` only when `strategy is not None`

#### Testability
- forward vs reverse range endpoints from synthetic `prev`/`next` on `FrameResult`
- range boundaries with unlike-fps **per-stream PTS spacing**
- deterministic range list for reconstruction of protected keys

### L0+L1 — 5) Sync & Timeline Controller
#### Responsibilities
- single source of truth for **master timeline position T** (tick-based) and **sync offset Δ** (duration in same ticks)
- all seeks, steps, and playback ticks update **T** (and **Δ** only via sync controls); consumers receive **per-video target presentation times**
- converts UI float seconds ↔ internal ticks at boundaries only
- provides `resolved_presentation_time(video_id)` to decode/cache for each request
- **Frame-step (PTS-first):** prefer video 1 `next_presentation_pts` / `prev_presentation_pts` from the last delivery package to set `target_pts_v1`; reconcile **T** from video 1’s delivered PTS after the step; when neighbours are `None`, fall back to ± one reference frame period in master ticks then map to PTS — not `int(t * fps)` on an arbitrary float alone
- **±1 frame sync nudge:** adjusts **Δ** by one frame period at **video 1** nominal rate (stored as duration ticks). Frame-equivalent labels and REPL/CLI offset arguments always use **video 1** metadata; when only video 2 is loaded, sync controls are disabled.
- **Resolved-time semantics:** with non-zero **Δ**, video 1 and video 2 target instants differ by **Δ** in the comparison clock; **pane overlays** reflect each pane’s **delivered** picture from its `FrameResult` package, not intent **T** alone
- **Offset consistency invariant:** changing **Δ** or **T** and requesting frames yields stable pairing: both panes show pictures at **T** and **T+Δ** respectively, independent of unequal metadata fps or KDS/keyframe spacing
- **Sync while paused:** when playback is **not** `PLAYING`, changing **Δ** (slider or ±1) shall trigger a **committed** refresh of **video 2** so the second pane **visibly** updates to the picture at **T + Δ** (video 1 unchanged at **T**)

#### Testability
- pure logic tests for offset math
- frame/time conversions
- layout-mode impacts on displayed sizes.

### L2 — 6) Playback & Stepping Controller
#### Responsibilities
- play/pause/stop state machine extended with **playback direction**: continuous playback advances timeline toward **maximum** or **minimum** via periodic `tick()` at configured `playback_speed`; **boundary halt** → **PAUSED** at clamped **T** (not **STOPPED**)
- frame-step forward/backward even when paused
- drives tick events that request frames from the cache/decoder
- delegates position math to Sync
- keeps both streams aligned in **comparison time** (**T**, **Δ**) while allowing **independent paint cadence** during play/step
- **Delivery orchestration** (see *Layer 2* — `deliver_at_targets` for seeks):
  - **Committed continuous (play):** `tick()` advances **T**; per-stream `request_committed` when needed; **per-pane paint** (video 2 on its own cadence).
  - **Committed discrete (step):** `cancel_prefetch` → per-stream `request_committed`; **per-pane paint**; step-lattice-led V1 targets.
  - **Seek preview:** scrub drag → `deliver_at_targets` (preview); `cancel_prefetch`; strategy **`None`**.
  - **Seek committed:** scrub **release**, load, ±10 s seek, REPL seek, paused **Δ** → `deliver_at_targets` (committed, frame-accurate PTS, `fill_kds` as needed); **paired paint**; then prefill per **playback state**
- `Optional[PrefillStrategy]` per `FrameCache`
  - **`None`** while slider thumb is dragging or **`STOPPED`**
  - **`PLAYING`:** uni-directional power-of-2 chunks matching play direction
  - **`PAUSED`:** bidirectional ± power-of-2 chunks
- provides frame callbacks with `FrameResult` (including `prev`/`next` PTS for overlay/step logic)
- **Seek:** waits for both streams’ results before **paired paint** via `deliver_at_targets`
- **Play/step:** paints each pane when that stream’s `FrameResult` is ready
- **Displayed frame metadata correctness:** overlay metadata must correspond to the **delivered** picture for that pane (not stale intent **T**)
- **Step/play continuity:** after pause + frame-step (+/-) + play, playback should continue from the stepped position without discontinuous jumps to an unrelated timestamp — **including** after switching between reverse play and forward play from pause or mid-playback as specified.
#### Design
- **Seeking:** `deliver_at_targets(mode, target_pts_v1, target_pts_v2)` — both `request_*` calls, **paired paint** when both complete (including error placeholders for a missing stream).
- **Play/step:** per-stream `request_committed` (or preview if ever used outside seek); **per-pane** UI update when that stream’s result arrives.
- After seek paired paint, start `prefetch_ranges` on each cache with direction-appropriate strategy.
- **Error handling:** log decode/seek errors; pass `FrameResult` with error status to UI; on seek, still run paired paint when both slots resolve (success or error).
- **Navigation races:** `cancel_prefetch` + new `request_*` when position or mode changes rapidly
- **Single-video mode:** only loaded stream’s cache decodes; other pane gets placeholder `FrameResult`
- **No same-file shortcut:** When both panes load the same path, `PlaybackController` must still fetch and deliver **both** streams independently on every play tick and frame-step. Do not reuse one pane’s `FrameResult`, cache entry, or demuxer fill for the other based on path equality or Δ = 0. See Specification.md *Independent decode per pane*.
#### Testability
- unit tests on state transitions and emitted requests
- simulated tick tests without GUI
- tests for PrefillStrategy creation and updates
- tests verifying strategies are submitted to FrameCache on position changes
- tests for callback invocation with correct frame data

### L4 — 7) Render Layer (Video Panes)
#### Responsibilities
- draw frames into wx.Panel using wx.PaintDC
- apply zoom/pan transforms
- support two scaling modes (independent fit vs. match larger video)
- matched bounding boxes for comparison
- overlays for filename
- native dimensions
- display aspect-aware presentation (honor SAR/DAR so anamorphic sources are not stretched)
- playback time/frame
- zoom level
- overlay time/frame text reflects the actual frame currently displayed in that pane, including per-video sync offsets
- maintain zoom/pan state across seeks/steps/layout changes
- reset zoom/pan for a pane when a new video is loaded into that pane (and both panes when synchronized-zoom mode requires matched factors); wire from Application/media load path into `VideoPane` / control-panel zoom display
- expose **pan-only** reset (zoom unchanged), distinct from `reset_zoom_pan()` / full view reset, for the **Reset Pan** control
- mouse interactions:
  - mouse drag for panning
  - scroll wheel for zoom in/out
  - Shift-drag rectangle for zoom to region
- **Empty state**: Clicking the "no video loaded" overlay (or empty pane) opens the file chooser for that pane so the user can load a video by clicking where it will appear.
#### Testability
- logic tests for transform math (pan/zoom/fit calculations)
- mouse event handling tests (drag, wheel, Shift-drag)
- golden-image tests optional via offscreen buffers.

### L4 — 8) Layout & Controls
#### Responsibilities
- toggle orientation (horizontal/vertical) and scaling mode (independent fit vs. match larger video), wired to View menu and/or shortcuts
- timeline slider (optional on_position_changed callback so Application can request frames when user seeks)
- play (**forward** and **reverse**, captions `◀ Play` / `▶ Play` per Specification §5); pause/stop; **both direction-specific play buttons enabled only when at least one video is loaded**
- frame-step buttons
- sync-offset slider + ±1 buttons; **sync controls enabled only when both videos are loaded**
- zoom controls: zoom in/out; **Reset Zoom** (full zoom+pan restore — enabled only when any pane zoom ≠ 1× per §7); **Reset Pan** to the right of the zoom label (pan-only — enabled when either pane pan ≠ default centered); zoom level label foreground turns **red** vs default text colour when any displayed zoom factor is not exactly 1× (see Specification §7); refresh enabled states whenever zoom/pan changes or displays update
- layout mode toggle
- routes UI events to controllers.
#### Testability
- event wiring tests (signals -> controller calls)
- deterministic UI command tests with mocks.

### L4 — 9) Input & Shortcuts
#### Responsibilities
- keyboard shortcuts per **`Specification.md`** §§3–7 and §11; end-user guide in **[MANUAL.md](MANUAL.md)**; **`ShortcutManager`** holds bindings + dispatch; **`MainFrame`** binds **`EVT_CHAR_HOOK`** so shortcuts fire even when a video pane or control has focus (before **`EVT_KEY_DOWN`** reaches the focused child).
- **Normative defaults** (summary; full semantics in Specification and MANUAL):

  | Key | Command intent |
  |-----|----------------|
  | **Space** | Play/pause: pause when playing; unpause **forward** when paused; start forward when stopped (with media) |
  | **Shift+Space** | From paused: unpause **reverse**; from stopped: start reverse; while playing: toggle direction (forward ↔ reverse) |
  | **Left / Right Arrow** | Timeline seek **−10 s** / **+10 s** (clamped) |
  | **Period** | Frame step forward |
  | **Comma** | Frame step backward |
  | **Minus** | Sync offset −1 frame (both videos loaded) |
  | **Equals** | Sync offset +1 frame (both videos loaded) |

- Additional defaults: **Ctrl+S** Stop; **Ctrl+L** / **Ctrl+Shift+M** layout & scaling; **Ctrl+[** / **Ctrl+]** zoom out/in; **0** zoom reset — distinct from unmodified **Minus**/**Equals**/**Comma**/**Period** (Specification §7).
- tooltip/help text aligned with bindings
- optional shortcut customization (`Settings.shortcut_overrides`)
- unified dispatch so toolbar/menu actions and keys invoke the same controller methods where applicable.
#### Testability
- keybinding maps are pure data
- unit tests ensure commands dispatch to controllers.

## Error Handling

Each subsystem should define per-class exceptions that match its responsibilities:
- **Media Loading**: Exceptions for file validation, format errors, missing codecs
- **Decode Engine**: Exceptions for decode failures, seek errors, unsupported formats
- **Frame Cache**: Exceptions for cache capacity errors, invalid presentation keys
- **Prefill Strategy**: Exceptions for strategy-specific errors (e.g., `FramesNotGeneratedError`)
- **Timeline Controller**: Exceptions for invalid positions, out-of-range seeks
- **Playback Controller**: Exceptions for playback state errors, synchronization failures

Exceptions should be caught at appropriate boundaries and passed to `ErrorHandler` for user-friendly display. Lower-level exceptions may be wrapped in higher-level exceptions to provide context.
