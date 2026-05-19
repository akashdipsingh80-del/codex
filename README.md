# PixelForge

A powerful, single-file digital drawing studio written in pure Python.
Runs on Windows, macOS and Linux. Just install Pillow and go.

![PixelForge screenshot placeholder](docs/screenshot.png)

## Features

- **Tools** — Brush (soft, antialiased), Pencil, Eraser, Line, Rectangle,
  Ellipse, Fill bucket, Spray, Eyedropper, Text
- **Layers** — Add, duplicate, reorder, rename, toggle visibility, per-layer
  opacity, thumbnail previews
- **Undo / Redo** — 60-step history (`Ctrl+Z` / `Ctrl+Y`)
- **Colors** — Primary + secondary swatches, swap with `X`, recent-colors
  palette, full color picker
- **Brush settings** — Size (1–200 px), opacity, hardness (soft edges),
  spray density
- **Mirror drawing** — Horizontal and/or vertical symmetry
- **Zoom & pan** — `Ctrl+wheel` to zoom toward the cursor, `Ctrl+0` to fit,
  middle-drag or `Space+drag` to pan
- **Grid overlay** at high zoom levels, plus a checkerboard transparency
  background
- **File I/O** — New (custom size), Open, Save, Save As, Export PNG / JPEG /
  BMP
- **Keyboard shortcuts** for every tool and command

## Install & run

```bash
pip install pillow
python pixelforge.py
```

On Linux you may also need Tk:

```bash
sudo apt-get install python3-tk
```

## Keyboard shortcuts

| Category | Shortcut | Action |
|---|---|---|
| Tools | `B` `P` `E` | Brush / Pencil / Eraser |
| Tools | `L` `R` `O` | Line / Rectangle / Ellipse |
| Tools | `F` `A` `I` `T` | Fill / Spray / Eyedropper / Text |
| Brush | `[` / `]` | Decrease / increase size |
| Colors | `X` | Swap primary and secondary |
| Edit | `Ctrl+Z` / `Ctrl+Y` | Undo / Redo |
| Edit | `Delete` | Clear active layer |
| File | `Ctrl+N` / `Ctrl+O` / `Ctrl+S` | New / Open / Save |
| View | `Ctrl++` / `Ctrl+-` / `Ctrl+0` | Zoom in / out / fit |
| View | `G` | Toggle pixel grid |
| View | `Space+drag` or middle-drag | Pan |

## Architecture

PixelForge is intentionally a single Python file so it is easy to read,
hack on, and copy into other projects. The main pieces are:

- `Document` and `Layer` — RGBA Pillow images, composited top-down.
- `UndoManager` — Snapshots the active layer before each stroke and stores
  the (before, after) pair so undo and redo are precise.
- `Tool` — Each tool subclasses `Tool` and implements `on_press / on_drag /
  on_release`. Soft brush stamps are precomputed once per stroke for speed.
- `DrawingApp` — A `tk.Tk` window that owns the document, the tools, the
  layer panel, and the canvas rendering loop. The canvas itself is a
  Pillow image rendered through `ImageTk.PhotoImage` so zoom, pan, grid
  and the checkerboard background can all be composited cheaply.

## License

MIT.
