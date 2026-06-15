# Video Comparator

A cross-platform GUI application for frame-accurate, side-by-side visual comparison of two video files. Designed for expert video quality evaluation with precise frame-by-frame analysis capabilities.

![Video Comparator UI Overview](img/video_comparator_2026-05-05.png)

## Documentation

| Document | Audience |
|----------|----------|
| **[MANUAL.md](MANUAL.md)** | How to install, launch, and use the application |
| **[Specification.md](Specification.md)** | Normative product requirements |
| **[Architecture.md](Architecture.md)** | Engineering design (developers) |
| **[CONTRIBUTING.md](CONTRIBUTING.md)** | Development setup, testing, Script REPL |

## Install

Requirements: Python 3.10+, [Poetry](https://python-poetry.org/), FFmpeg libraries, wxWidgets (via wxPython).

```bash
poetry install
```

## Quick start

```bash
poetry run video-comparator
```

Load videos via **File → Open Video 1/2**, click an empty pane, or drag-and-drop. See **[MANUAL.md](MANUAL.md)** for controls, timeline, sync offset, zoom, and keyboard shortcuts.

Optional CLI:

```bash
poetry run video-comparator video1.mp4 video2.mp4 --offset 0
```

## License

Apache 2.0
