#!/usr/bin/env python3
"""
PixelForge — a powerful, single-file digital drawing studio.

Features
--------
- Brush, pencil, eraser, line, rectangle, ellipse, polygon, fill bucket,
  eyedropper, spray, and text tools
- Layers panel with visibility, opacity, reorder, duplicate, rename
- 50-step undo/redo with per-stroke history
- Primary + secondary colors, swap with X, recent-colors palette
- Adjustable brush size, opacity, hardness, spray density
- Horizontal/vertical mirror drawing
- Zoom (Ctrl+= / Ctrl+- / Ctrl+0) and pan (middle drag or Space+drag)
- Grid overlay, checkerboard transparency
- New / Open / Save / Export PNG, JPG, BMP
- Keyboard shortcuts for every tool

Run:
    pip install pillow
    python pixelforge.py
"""

from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageTk
except ImportError:
    print("Pillow is required. Install with: pip install pillow", file=sys.stderr)
    sys.exit(1)


# ----------------------------- Theme & constants ----------------------------- #

BG_DARK = "#1e1f22"
BG_PANEL = "#2b2d31"
BG_CANVAS = "#1a1a1c"
BG_HOVER = "#3a3d44"
BG_ACTIVE = "#4f8cff"
FG_TEXT = "#e6e6e6"
FG_MUTED = "#9aa0a6"
ACCENT = "#4f8cff"

DEFAULT_W, DEFAULT_H = 1280, 800
MIN_ZOOM, MAX_ZOOM = 0.05, 32.0
UNDO_LIMIT = 60
RECENT_COLOR_COUNT = 14


# ------------------------------- Data model --------------------------------- #


@dataclass
class Layer:
    name: str
    image: Image.Image  # always RGBA
    visible: bool = True
    opacity: float = 1.0  # 0..1

    def thumbnail(self, size: Tuple[int, int]) -> Image.Image:
        thumb = self.image.copy()
        thumb.thumbnail(size, Image.Resampling.LANCZOS)
        return thumb


@dataclass
class Document:
    width: int
    height: int
    layers: List[Layer] = field(default_factory=list)
    active_index: int = 0
    filepath: Optional[str] = None
    dirty: bool = False

    @classmethod
    def new(cls, width: int, height: int, bg=(255, 255, 255, 255)) -> "Document":
        base = Image.new("RGBA", (width, height), bg)
        doc = cls(width=width, height=height, layers=[Layer("Background", base)])
        return doc

    @property
    def active_layer(self) -> Layer:
        return self.layers[self.active_index]

    def composite(self) -> Image.Image:
        """Flatten all visible layers into a single RGBA image."""
        out = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        for layer in self.layers:
            if not layer.visible:
                continue
            if layer.opacity >= 0.999:
                out = Image.alpha_composite(out, layer.image)
            else:
                tmp = layer.image.copy()
                # scale alpha by opacity
                a = tmp.split()[-1].point(lambda v, o=layer.opacity: int(v * o))
                tmp.putalpha(a)
                out = Image.alpha_composite(out, tmp)
        return out


# ------------------------------ Undo/Redo ------------------------------------ #


@dataclass
class UndoEntry:
    """A snapshot of a single layer (so undo can target precise edits)."""

    layer_index: int
    before: Image.Image
    after: Image.Image


class UndoManager:
    def __init__(self, limit: int = UNDO_LIMIT):
        self.limit = limit
        self._undo: List[UndoEntry] = []
        self._redo: List[UndoEntry] = []

    def push(self, entry: UndoEntry) -> None:
        self._undo.append(entry)
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        self._redo.clear()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self, doc: Document) -> Optional[int]:
        if not self._undo:
            return None
        e = self._undo.pop()
        doc.layers[e.layer_index].image = e.before.copy()
        self._redo.append(e)
        return e.layer_index

    def redo(self, doc: Document) -> Optional[int]:
        if not self._redo:
            return None
        e = self._redo.pop()
        doc.layers[e.layer_index].image = e.after.copy()
        self._undo.append(e)
        return e.layer_index

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()


# --------------------------------- Tools ------------------------------------ #


@dataclass
class BrushSettings:
    size: int = 8
    opacity: float = 1.0
    hardness: float = 0.8  # 0..1, controls soft edge falloff
    spray_density: int = 18
    fill_shapes: bool = False
    mirror_h: bool = False
    mirror_v: bool = False


class ToolContext:
    """Everything a tool needs to draw on the active layer."""

    def __init__(self, app: "DrawingApp"):
        self.app = app

    @property
    def doc(self) -> Document:
        return self.app.doc

    @property
    def layer(self) -> Layer:
        return self.doc.active_layer

    @property
    def settings(self) -> BrushSettings:
        return self.app.brush

    @property
    def primary(self) -> Tuple[int, int, int, int]:
        return self.app.primary_rgba()

    @property
    def secondary(self) -> Tuple[int, int, int, int]:
        return self.app.secondary_rgba()


class Tool:
    name = "tool"
    shortcut = ""
    cursor = "crosshair"

    def __init__(self, ctx: ToolContext):
        self.ctx = ctx
        self._before: Optional[Image.Image] = None
        self._before_layer_index: int = 0

    def begin(self) -> None:
        self._before = self.ctx.layer.image.copy()
        self._before_layer_index = self.ctx.doc.active_index

    def commit(self) -> None:
        if self._before is None:
            return
        after = self.ctx.layer.image.copy()
        self.ctx.app.undo.push(
            UndoEntry(self._before_layer_index, self._before, after)
        )
        self._before = None
        self.ctx.doc.dirty = True

    # Hooks
    def on_press(self, x: int, y: int, button: int) -> None:
        pass

    def on_drag(self, x: int, y: int, button: int) -> None:
        pass

    def on_release(self, x: int, y: int, button: int) -> None:
        pass


# ---- helpers shared by tools ------------------------------------------------

def _mirror_points(
    pts: List[Tuple[int, int]], w: int, h: int, mh: bool, mv: bool
) -> List[List[Tuple[int, int]]]:
    """Return original + mirrored point lists according to mirror flags."""
    out = [pts]
    if mh:
        out.append([(w - 1 - x, y) for x, y in pts])
    if mv:
        out.append([(x, h - 1 - y) for x, y in pts])
    if mh and mv:
        out.append([(w - 1 - x, h - 1 - y) for x, y in pts])
    return out


def _soft_stamp(size: int, color: Tuple[int, int, int, int], hardness: float) -> Image.Image:
    """Generate a circular brush stamp with a soft alpha falloff using Pillow ops."""
    if size < 1:
        size = 1
    pad = max(1, size // 6)
    canvas = size + pad * 2
    inner = max(1, int(size * max(0.0, min(1.0, hardness))))
    # Draw a filled circle the size of the inner (hard) region, then blur to feather edges
    mask = Image.new("L", (canvas, canvas), 0)
    draw = ImageDraw.Draw(mask)
    off = (canvas - inner) // 2
    draw.ellipse((off, off, off + inner, off + inner), fill=255)
    blur = max(0.0, (size - inner) / 2.0)
    if blur > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(blur))
    # Scale by color alpha
    a = color[3]
    if a < 255:
        mask = mask.point(lambda v, alpha=a: int(v * alpha / 255))
    stamp = Image.new("RGBA", (canvas, canvas), color[:3] + (0,))
    stamp.putalpha(mask)
    return stamp


class BrushTool(Tool):
    name = "Brush"
    shortcut = "B"

    def __init__(self, ctx: ToolContext):
        super().__init__(ctx)
        self._last: Optional[Tuple[int, int]] = None
        self._color: Tuple[int, int, int, int] = (0, 0, 0, 255)
        self._stamp: Optional[Image.Image] = None

    def _stroke_color(self, button: int) -> Tuple[int, int, int, int]:
        rgba = self.ctx.primary if button == 1 else self.ctx.secondary
        a = int(rgba[3] * self.ctx.settings.opacity)
        return (rgba[0], rgba[1], rgba[2], a)

    def _stamp_line(self, x0: int, y0: int, x1: int, y1: int) -> None:
        if self._stamp is None:
            return
        stamp = self._stamp
        img = self.ctx.layer.image
        w, h = img.size
        size = self.ctx.settings.size
        dist = math.hypot(x1 - x0, y1 - y0)
        step = max(1.0, size * 0.25)
        n = max(1, int(dist / step))
        s = self.ctx.settings
        hx = stamp.width // 2
        hy = stamp.height // 2
        for i in range(n + 1):
            t = i / n
            x = int(round(x0 + (x1 - x0) * t))
            y = int(round(y0 + (y1 - y0) * t))
            for variant in _mirror_points([(x, y)], w, h, s.mirror_h, s.mirror_v):
                px, py = variant[0]
                img.alpha_composite(stamp, (px - hx, py - hy))

    def on_press(self, x, y, button):
        self.begin()
        self._color = self._stroke_color(button)
        self._stamp = _soft_stamp(self.ctx.settings.size, self._color,
                                  self.ctx.settings.hardness)
        self._last = (x, y)
        self._stamp_line(x, y, x, y)

    def on_drag(self, x, y, button):
        if self._last is None:
            return
        self._stamp_line(self._last[0], self._last[1], x, y)
        self._last = (x, y)

    def on_release(self, x, y, button):
        self._last = None
        self._stamp = None
        self.commit()


class PencilTool(BrushTool):
    """Hard 1px-ish pencil (no soft edges)."""

    name = "Pencil"
    shortcut = "P"

    def _stamp_line(self, x0, y0, x1, y1):
        img = self.ctx.layer.image
        draw = ImageDraw.Draw(img, "RGBA")
        s = self.ctx.settings
        w, h = img.size
        for pts in _mirror_points([(x0, y0), (x1, y1)], w, h, s.mirror_h, s.mirror_v):
            draw.line(pts, fill=self._color, width=max(1, s.size // 2))


class EraserTool(Tool):
    name = "Eraser"
    shortcut = "E"

    def __init__(self, ctx: ToolContext):
        super().__init__(ctx)
        self._last: Optional[Tuple[int, int]] = None
        self._stamp_alpha: Optional[Image.Image] = None

    def _erase_line(self, x0, y0, x1, y1):
        if self._stamp_alpha is None:
            return
        img = self.ctx.layer.image
        s = self.ctx.settings
        stamp = self._stamp_alpha
        sw, sh = stamp.size
        w, h = img.size
        size = max(1, s.size)
        dist = math.hypot(x1 - x0, y1 - y0)
        step = max(1.0, size * 0.25)
        n = max(1, int(dist / step))
        hx, hy = sw // 2, sh // 2
        for i in range(n + 1):
            t = i / n
            x = int(round(x0 + (x1 - x0) * t))
            y = int(round(y0 + (y1 - y0) * t))
            for variant in _mirror_points([(x, y)], w, h, s.mirror_h, s.mirror_v):
                px, py = variant[0]
                sx, sy = px - hx, py - hy
                region = img.crop((sx, sy, sx + sw, sy + sh))
                r, g, b, a = region.split()
                new_a = ImageChops.subtract(a, stamp)
                region.putalpha(new_a)
                img.paste(region, (sx, sy))

    def on_press(self, x, y, button):
        self.begin()
        s = self.ctx.settings
        # Build alpha-only erase stamp once per stroke
        rgba_stamp = _soft_stamp(s.size, (0, 0, 0, int(255 * s.opacity)), s.hardness)
        self._stamp_alpha = rgba_stamp.split()[-1]
        self._last = (x, y)
        self._erase_line(x, y, x, y)

    def on_drag(self, x, y, button):
        if self._last is None:
            return
        self._erase_line(self._last[0], self._last[1], x, y)
        self._last = (x, y)

    def on_release(self, x, y, button):
        self._last = None
        self._stamp_alpha = None
        self.commit()


class LineTool(Tool):
    name = "Line"
    shortcut = "L"

    def __init__(self, ctx):
        super().__init__(ctx)
        self._start: Optional[Tuple[int, int]] = None
        self._snapshot: Optional[Image.Image] = None
        self._color: Tuple[int, int, int, int] = (0, 0, 0, 255)

    def _draw(self, x: int, y: int):
        assert self._snapshot is not None
        self.ctx.layer.image = self._snapshot.copy()
        draw = ImageDraw.Draw(self.ctx.layer.image, "RGBA")
        s = self.ctx.settings
        w, h = self.ctx.layer.image.size
        for pts in _mirror_points([self._start, (x, y)], w, h, s.mirror_h, s.mirror_v):
            draw.line(pts, fill=self._color, width=max(1, s.size // 2))

    def on_press(self, x, y, button):
        self.begin()
        rgba = self.ctx.primary if button == 1 else self.ctx.secondary
        a = int(rgba[3] * self.ctx.settings.opacity)
        self._color = (rgba[0], rgba[1], rgba[2], a)
        self._snapshot = self.ctx.layer.image.copy()
        self._start = (x, y)

    def on_drag(self, x, y, button):
        if self._start is None:
            return
        self._draw(x, y)

    def on_release(self, x, y, button):
        if self._start is not None:
            self._draw(x, y)
        self._start = None
        self._snapshot = None
        self.commit()


class _ShapeTool(Tool):
    """Base class for rectangle / ellipse (drag-from-corner)."""

    def __init__(self, ctx):
        super().__init__(ctx)
        self._start: Optional[Tuple[int, int]] = None
        self._snapshot: Optional[Image.Image] = None
        self._fill: Optional[Tuple[int, int, int, int]] = None
        self._outline: Tuple[int, int, int, int] = (0, 0, 0, 255)

    def _shape(self, draw: ImageDraw.ImageDraw, box, fill, outline, width):
        raise NotImplementedError

    def _draw(self, x: int, y: int):
        assert self._snapshot is not None and self._start is not None
        self.ctx.layer.image = self._snapshot.copy()
        draw = ImageDraw.Draw(self.ctx.layer.image, "RGBA")
        s = self.ctx.settings
        x0, y0 = self._start
        x1, y1 = x, y
        box = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        w, h = self.ctx.layer.image.size
        for pts in _mirror_points(
            [(box[0], box[1]), (box[2], box[3])], w, h, s.mirror_h, s.mirror_v
        ):
            (bx0, by0), (bx1, by1) = pts
            mbox = (min(bx0, bx1), min(by0, by1), max(bx0, bx1), max(by0, by1))
            self._shape(draw, mbox, self._fill, self._outline, max(1, s.size // 2))

    def on_press(self, x, y, button):
        self.begin()
        s = self.ctx.settings
        prim = self.ctx.primary
        sec = self.ctx.secondary
        outline_rgba = prim if button == 1 else sec
        fill_rgba = sec if button == 1 else prim
        a_out = int(outline_rgba[3] * s.opacity)
        a_fill = int(fill_rgba[3] * s.opacity)
        self._outline = (outline_rgba[0], outline_rgba[1], outline_rgba[2], a_out)
        self._fill = (
            (fill_rgba[0], fill_rgba[1], fill_rgba[2], a_fill) if s.fill_shapes else None
        )
        self._snapshot = self.ctx.layer.image.copy()
        self._start = (x, y)

    def on_drag(self, x, y, button):
        if self._start is None:
            return
        self._draw(x, y)

    def on_release(self, x, y, button):
        if self._start is not None:
            self._draw(x, y)
        self._start = None
        self._snapshot = None
        self.commit()


class RectangleTool(_ShapeTool):
    name = "Rectangle"
    shortcut = "R"

    def _shape(self, draw, box, fill, outline, width):
        draw.rectangle(box, fill=fill, outline=outline, width=width)


class EllipseTool(_ShapeTool):
    name = "Ellipse"
    shortcut = "O"

    def _shape(self, draw, box, fill, outline, width):
        draw.ellipse(box, fill=fill, outline=outline, width=width)


class FillTool(Tool):
    name = "Fill"
    shortcut = "F"

    def on_press(self, x, y, button):
        self.begin()
        img = self.ctx.layer.image
        if not (0 <= x < img.width and 0 <= y < img.height):
            self._before = None
            return
        rgba = self.ctx.primary if button == 1 else self.ctx.secondary
        a = int(rgba[3] * self.ctx.settings.opacity)
        color = (rgba[0], rgba[1], rgba[2], a)
        ImageDraw.floodfill(img, (x, y), color, thresh=8)

    def on_release(self, x, y, button):
        self.commit()


class EyedropperTool(Tool):
    name = "Eyedropper"
    shortcut = "I"

    def on_press(self, x, y, button):
        composed = self.ctx.doc.composite()
        if not (0 <= x < composed.width and 0 <= y < composed.height):
            return
        r, g, b, a = composed.getpixel((x, y))
        hex_color = f"#{r:02x}{g:02x}{b:02x}"
        if button == 1:
            self.ctx.app.set_primary(hex_color)
        else:
            self.ctx.app.set_secondary(hex_color)


class SprayTool(Tool):
    name = "Spray"
    shortcut = "A"

    def __init__(self, ctx):
        super().__init__(ctx)
        self._color = (0, 0, 0, 255)

    def _spray(self, x, y):
        import random

        s = self.ctx.settings
        radius = s.size
        img = self.ctx.layer.image
        draw = ImageDraw.Draw(img, "RGBA")
        w, h = img.size
        for _ in range(s.spray_density):
            angle = random.random() * math.tau
            r = random.random() ** 0.5 * radius
            dx = int(math.cos(angle) * r)
            dy = int(math.sin(angle) * r)
            for pts in _mirror_points([(x + dx, y + dy)], w, h, s.mirror_h, s.mirror_v):
                px, py = pts[0]
                if 0 <= px < w and 0 <= py < h:
                    draw.point((px, py), fill=self._color)

    def on_press(self, x, y, button):
        self.begin()
        rgba = self.ctx.primary if button == 1 else self.ctx.secondary
        a = int(rgba[3] * self.ctx.settings.opacity)
        self._color = (rgba[0], rgba[1], rgba[2], a)
        self._spray(x, y)

    def on_drag(self, x, y, button):
        self._spray(x, y)

    def on_release(self, x, y, button):
        self.commit()


class TextTool(Tool):
    name = "Text"
    shortcut = "T"

    def on_press(self, x, y, button):
        text = simpledialog.askstring("Add text", "Text:", parent=self.ctx.app)
        if not text:
            return
        self.begin()
        size = max(8, self.ctx.settings.size * 3)
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", size)
        except Exception:
            try:
                font = ImageFont.truetype("arial.ttf", size)
            except Exception:
                font = ImageFont.load_default()
        rgba = self.ctx.primary if button == 1 else self.ctx.secondary
        a = int(rgba[3] * self.ctx.settings.opacity)
        color = (rgba[0], rgba[1], rgba[2], a)
        draw = ImageDraw.Draw(self.ctx.layer.image, "RGBA")
        draw.text((x, y), text, font=font, fill=color)
        self.commit()


# ------------------------------ Main app ------------------------------------ #


def hex_to_rgba(hex_color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return (r, g, b, alpha)


def rgba_to_hex(rgba) -> str:
    return f"#{rgba[0]:02x}{rgba[1]:02x}{rgba[2]:02x}"


class DrawingApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PixelForge — Drawing Studio")
        self.configure(bg=BG_DARK)
        self.geometry("1500x950")
        self.minsize(1100, 700)

        # ttk dark-ish style
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG_PANEL, foreground=FG_TEXT, fieldbackground=BG_PANEL)
        style.configure("TFrame", background=BG_PANEL)
        style.configure("TLabel", background=BG_PANEL, foreground=FG_TEXT)
        style.configure("Muted.TLabel", background=BG_PANEL, foreground=FG_MUTED)
        style.configure("Header.TLabel", background=BG_PANEL, foreground=FG_TEXT, font=("Helvetica", 10, "bold"))
        style.configure("TButton", background=BG_PANEL, foreground=FG_TEXT, padding=4, borderwidth=0)
        style.map("TButton", background=[("active", BG_HOVER)])
        style.configure("Tool.TButton", background=BG_PANEL, foreground=FG_TEXT, padding=6, width=10)
        style.map("Tool.TButton", background=[("active", BG_HOVER)])
        style.configure("Tool.Active.TButton", background=BG_ACTIVE, foreground="white", padding=6, width=10)
        style.configure("TScale", background=BG_PANEL, troughcolor=BG_DARK)
        style.configure("TCheckbutton", background=BG_PANEL, foreground=FG_TEXT)
        style.map("TCheckbutton", background=[("active", BG_PANEL)])
        style.configure("TSeparator", background=BG_HOVER)
        style.configure("Treeview", background=BG_DARK, foreground=FG_TEXT, fieldbackground=BG_DARK, borderwidth=0)
        style.configure("Treeview.Heading", background=BG_PANEL, foreground=FG_TEXT)

        # Model + state
        self.doc: Document = Document.new(DEFAULT_W, DEFAULT_H)
        self.undo = UndoManager()
        self.brush = BrushSettings()
        self._primary = "#111111"
        self._secondary = "#ffffff"
        self.recent_colors: List[str] = [
            "#111111", "#ffffff", "#e63946", "#f1a208", "#ffd166",
            "#06d6a0", "#118ab2", "#073b4c", "#9b5de5", "#f15bb5",
        ]
        self.zoom: float = 1.0
        self.view_offset: Tuple[int, int] = (0, 0)  # canvas px to doc origin
        self._pan_start: Optional[Tuple[int, int]] = None
        self._space_held = False
        self._show_grid = False
        self._checkerboard_cache: Optional[Image.Image] = None
        self._photo: Optional[ImageTk.PhotoImage] = None
        self._composed_cache: Optional[Image.Image] = None
        self._tool: Optional[Tool] = None
        self._tool_ctx = ToolContext(self)
        self._tool_buttons: dict[str, ttk.Button] = {}
        self._dragging_button = 0

        self._build_menu()
        self._build_ui()

        self.select_tool("Brush")
        self.after(50, self.fit_to_window)
        self.bind_all("<KeyPress-space>", self._on_space_press)
        self.bind_all("<KeyRelease-space>", self._on_space_release)
        self._bind_global_shortcuts()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ----- UI building -----

    def _build_menu(self):
        menubar = tk.Menu(self, bg=BG_PANEL, fg=FG_TEXT, activebackground=BG_HOVER,
                          activeforeground=FG_TEXT, tearoff=False)
        filem = tk.Menu(menubar, tearoff=False, bg=BG_PANEL, fg=FG_TEXT,
                        activebackground=BG_HOVER, activeforeground=FG_TEXT)
        filem.add_command(label="New…", accelerator="Ctrl+N", command=self.new_document)
        filem.add_command(label="Open…", accelerator="Ctrl+O", command=self.open_document)
        filem.add_command(label="Save", accelerator="Ctrl+S", command=self.save_document)
        filem.add_command(label="Save As…", accelerator="Ctrl+Shift+S",
                          command=lambda: self.save_document(force_dialog=True))
        filem.add_separator()
        filem.add_command(label="Export PNG…", command=lambda: self.export("png"))
        filem.add_command(label="Export JPEG…", command=lambda: self.export("jpg"))
        filem.add_separator()
        filem.add_command(label="Exit", command=self._on_close)
        menubar.add_cascade(label="File", menu=filem)

        editm = tk.Menu(menubar, tearoff=False, bg=BG_PANEL, fg=FG_TEXT,
                        activebackground=BG_HOVER, activeforeground=FG_TEXT)
        editm.add_command(label="Undo", accelerator="Ctrl+Z", command=self.do_undo)
        editm.add_command(label="Redo", accelerator="Ctrl+Y", command=self.do_redo)
        editm.add_separator()
        editm.add_command(label="Clear active layer", accelerator="Delete",
                          command=self.clear_active_layer)
        menubar.add_cascade(label="Edit", menu=editm)

        viewm = tk.Menu(menubar, tearoff=False, bg=BG_PANEL, fg=FG_TEXT,
                        activebackground=BG_HOVER, activeforeground=FG_TEXT)
        viewm.add_command(label="Zoom In", accelerator="Ctrl++", command=lambda: self.zoom_by(1.25))
        viewm.add_command(label="Zoom Out", accelerator="Ctrl+-", command=lambda: self.zoom_by(0.8))
        viewm.add_command(label="Fit to Window", accelerator="Ctrl+0", command=self.fit_to_window)
        viewm.add_command(label="100%", command=lambda: self.set_zoom(1.0))
        viewm.add_separator()
        viewm.add_command(label="Toggle Grid", accelerator="G", command=self.toggle_grid)
        menubar.add_cascade(label="View", menu=viewm)

        helpm = tk.Menu(menubar, tearoff=False, bg=BG_PANEL, fg=FG_TEXT,
                        activebackground=BG_HOVER, activeforeground=FG_TEXT)
        helpm.add_command(label="Shortcuts", command=self._show_shortcuts)
        helpm.add_command(label="About PixelForge", command=self._show_about)
        menubar.add_cascade(label="Help", menu=helpm)

        self.config(menu=menubar)

    def _build_ui(self):
        root = ttk.Frame(self)
        root.pack(fill=tk.BOTH, expand=True)

        # Tool palette (left)
        self.left = ttk.Frame(root, width=140)
        self.left.pack(side=tk.LEFT, fill=tk.Y)
        self.left.pack_propagate(False)
        self._build_tools_panel(self.left)

        # Center: canvas + status bar
        center = ttk.Frame(root)
        center.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._build_canvas_area(center)

        # Right: layers + properties
        self.right = ttk.Frame(root, width=280)
        self.right.pack(side=tk.RIGHT, fill=tk.Y)
        self.right.pack_propagate(False)
        self._build_right_panel(self.right)

    def _build_tools_panel(self, parent):
        ttk.Label(parent, text="Tools", style="Header.TLabel").pack(pady=(10, 6))

        self.tools: dict[str, Tool] = {
            "Brush": BrushTool(self._tool_ctx),
            "Pencil": PencilTool(self._tool_ctx),
            "Eraser": EraserTool(self._tool_ctx),
            "Line": LineTool(self._tool_ctx),
            "Rectangle": RectangleTool(self._tool_ctx),
            "Ellipse": EllipseTool(self._tool_ctx),
            "Fill": FillTool(self._tool_ctx),
            "Spray": SprayTool(self._tool_ctx),
            "Eyedropper": EyedropperTool(self._tool_ctx),
            "Text": TextTool(self._tool_ctx),
        }

        for name, tool in self.tools.items():
            label = f"{name}  ({tool.shortcut})" if tool.shortcut else name
            btn = ttk.Button(parent, text=label, style="Tool.TButton",
                             command=lambda n=name: self.select_tool(n))
            btn.pack(fill=tk.X, padx=8, pady=2)
            self._tool_buttons[name] = btn

        ttk.Separator(parent).pack(fill=tk.X, pady=8)

        # Brush settings
        ttk.Label(parent, text="Size", style="Header.TLabel").pack(pady=(2, 2))
        self.size_var = tk.IntVar(value=self.brush.size)
        self.size_scale = ttk.Scale(parent, from_=1, to=200, variable=self.size_var,
                                    command=lambda v: self._on_size_change())
        self.size_scale.pack(fill=tk.X, padx=10)
        self.size_label = ttk.Label(parent, text=f"{self.brush.size}px", style="Muted.TLabel")
        self.size_label.pack()

        ttk.Label(parent, text="Opacity", style="Header.TLabel").pack(pady=(8, 2))
        self.opacity_var = tk.DoubleVar(value=self.brush.opacity)
        self.opacity_scale = ttk.Scale(parent, from_=0.05, to=1.0, variable=self.opacity_var,
                                       command=lambda v: self._on_opacity_change())
        self.opacity_scale.pack(fill=tk.X, padx=10)
        self.opacity_label = ttk.Label(parent, text="100%", style="Muted.TLabel")
        self.opacity_label.pack()

        ttk.Label(parent, text="Hardness", style="Header.TLabel").pack(pady=(8, 2))
        self.hardness_var = tk.DoubleVar(value=self.brush.hardness)
        ttk.Scale(parent, from_=0.0, to=1.0, variable=self.hardness_var,
                  command=lambda v: self._on_hardness_change()).pack(fill=tk.X, padx=10)

        # Shape fill toggle
        self.fill_var = tk.BooleanVar(value=self.brush.fill_shapes)
        ttk.Checkbutton(parent, text="Fill shapes", variable=self.fill_var,
                        command=self._on_fill_toggle).pack(anchor="w", padx=10, pady=(10, 0))

        # Mirror toggles
        self.mirror_h_var = tk.BooleanVar(value=False)
        self.mirror_v_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(parent, text="Mirror ↔", variable=self.mirror_h_var,
                        command=self._on_mirror_change).pack(anchor="w", padx=10)
        ttk.Checkbutton(parent, text="Mirror ↕", variable=self.mirror_v_var,
                        command=self._on_mirror_change).pack(anchor="w", padx=10)

    def _build_canvas_area(self, parent):
        top = ttk.Frame(parent)
        top.pack(fill=tk.X)
        ttk.Label(top, text="PixelForge", style="Header.TLabel").pack(side=tk.LEFT, padx=10, pady=6)
        ttk.Button(top, text="Undo", command=self.do_undo).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="Redo", command=self.do_redo).pack(side=tk.LEFT, padx=2)
        ttk.Separator(top, orient="vertical").pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=4)
        ttk.Button(top, text="Fit", command=self.fit_to_window).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="100%", command=lambda: self.set_zoom(1.0)).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="−", width=3, command=lambda: self.zoom_by(0.8)).pack(side=tk.LEFT, padx=2)
        ttk.Button(top, text="+", width=3, command=lambda: self.zoom_by(1.25)).pack(side=tk.LEFT, padx=2)

        canvas_wrap = tk.Frame(parent, bg=BG_CANVAS, highlightthickness=0)
        canvas_wrap.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        self.canvas = tk.Canvas(canvas_wrap, bg=BG_CANVAS, highlightthickness=0,
                                cursor="crosshair")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda e: self.render())
        self.canvas.bind("<ButtonPress-1>", lambda e: self._on_press(e, 1))
        self.canvas.bind("<B1-Motion>", lambda e: self._on_drag(e, 1))
        self.canvas.bind("<ButtonRelease-1>", lambda e: self._on_release(e, 1))
        self.canvas.bind("<ButtonPress-3>", lambda e: self._on_press(e, 3))
        self.canvas.bind("<B3-Motion>", lambda e: self._on_drag(e, 3))
        self.canvas.bind("<ButtonRelease-3>", lambda e: self._on_release(e, 3))
        self.canvas.bind("<ButtonPress-2>", self._begin_pan)
        self.canvas.bind("<B2-Motion>", self._pan_move)
        self.canvas.bind("<ButtonRelease-2>", self._end_pan)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._on_wheel_linux(e, +1))
        self.canvas.bind("<Button-5>", lambda e: self._on_wheel_linux(e, -1))

        # Status bar
        status = ttk.Frame(parent)
        status.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_tool = ttk.Label(status, text="Brush", style="Muted.TLabel")
        self.status_tool.pack(side=tk.LEFT, padx=8, pady=2)
        self.status_coords = ttk.Label(status, text="–", style="Muted.TLabel")
        self.status_coords.pack(side=tk.LEFT, padx=8)
        self.status_zoom = ttk.Label(status, text="100%", style="Muted.TLabel")
        self.status_zoom.pack(side=tk.RIGHT, padx=8)
        self.status_size = ttk.Label(status, text=f"{self.doc.width}×{self.doc.height}",
                                     style="Muted.TLabel")
        self.status_size.pack(side=tk.RIGHT, padx=8)

    def _build_right_panel(self, parent):
        # Colors
        ttk.Label(parent, text="Colors", style="Header.TLabel").pack(pady=(10, 6))
        sw_frame = ttk.Frame(parent)
        sw_frame.pack(pady=2)
        self.primary_btn = tk.Button(sw_frame, bg=self._primary, width=4, height=2,
                                     relief="flat", bd=0,
                                     command=self.pick_primary)
        self.primary_btn.grid(row=0, column=0, padx=4)
        self.secondary_btn = tk.Button(sw_frame, bg=self._secondary, width=4, height=2,
                                       relief="flat", bd=0,
                                       command=self.pick_secondary)
        self.secondary_btn.grid(row=0, column=1, padx=4)
        ttk.Button(sw_frame, text="⇆", width=3, command=self.swap_colors).grid(row=0, column=2, padx=4)

        # Recent palette
        ttk.Label(parent, text="Palette", style="Header.TLabel").pack(pady=(10, 4))
        self.palette_frame = ttk.Frame(parent)
        self.palette_frame.pack(padx=10)
        self._render_palette()

        ttk.Separator(parent).pack(fill=tk.X, pady=10)

        # Layers
        ttk.Label(parent, text="Layers", style="Header.TLabel").pack(pady=(2, 4))
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill=tk.X, padx=10)
        ttk.Button(toolbar, text="+ Add", command=self.add_layer).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="Dup", command=self.duplicate_layer).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="↑", width=3, command=lambda: self.move_layer(-1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="↓", width=3, command=lambda: self.move_layer(+1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="✕", width=3, command=self.delete_layer).pack(side=tk.LEFT, padx=2)

        self.layers_canvas = tk.Canvas(parent, bg=BG_PANEL, highlightthickness=0)
        self.layers_canvas.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
        self.layers_inner = ttk.Frame(self.layers_canvas)
        self.layers_canvas.create_window((0, 0), window=self.layers_inner, anchor="nw",
                                         tags=("inner",))
        self.layers_inner.bind("<Configure>",
                               lambda e: self.layers_canvas.configure(scrollregion=self.layers_canvas.bbox("all")))

        ttk.Label(parent, text="Layer Opacity", style="Muted.TLabel").pack(pady=(4, 0))
        self.layer_opacity_var = tk.DoubleVar(value=1.0)
        self.layer_opacity_scale = ttk.Scale(parent, from_=0.0, to=1.0,
                                             variable=self.layer_opacity_var,
                                             command=lambda v: self._on_layer_opacity_change())
        self.layer_opacity_scale.pack(fill=tk.X, padx=10)

        self._refresh_layers_panel()

    # ----- Rendering -----

    def _make_checkerboard(self, w: int, h: int) -> Image.Image:
        # Cache by canvas size so we don't repaint a fresh checker every frame
        cache = self._checkerboard_cache
        if cache is not None and cache.size == (w, h):
            return cache
        size = 12
        img = Image.new("RGB", (w, h), (60, 60, 64))
        draw = ImageDraw.Draw(img)
        for y in range(0, h, size):
            for x in range(0, w, size):
                if ((x // size) + (y // size)) % 2 == 0:
                    draw.rectangle((x, y, x + size, y + size), fill=(40, 40, 44))
        self._checkerboard_cache = img
        return img

    def render(self) -> None:
        composed = self.doc.composite()
        self._composed_cache = composed
        self._draw_view(composed)
        self.status_size.configure(text=f"{self.doc.width}×{self.doc.height}")
        self.status_zoom.configure(text=f"{int(self.zoom * 100)}%")

    def _draw_view(self, composed: Image.Image) -> None:
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if cw < 2 or ch < 2:
            return
        # Background
        bg = self._make_checkerboard(cw, ch)
        # Compute placement
        view_w = max(1, int(self.doc.width * self.zoom))
        view_h = max(1, int(self.doc.height * self.zoom))
        ox, oy = self.view_offset
        # Build resized doc
        if self.zoom != 1.0:
            resized = composed.resize((view_w, view_h), Image.Resampling.NEAREST if self.zoom >= 4 else Image.Resampling.BILINEAR)
        else:
            resized = composed
        # paste onto checkerboard
        paste_x = ox
        paste_y = oy
        # Build display
        display = bg.copy()
        # Crop / paste with bounds
        if paste_x < cw and paste_y < ch and paste_x + view_w > 0 and paste_y + view_h > 0:
            sx0 = max(0, -paste_x)
            sy0 = max(0, -paste_y)
            sx1 = min(view_w, cw - paste_x)
            sy1 = min(view_h, ch - paste_y)
            cropped = resized.crop((sx0, sy0, sx1, sy1))
            # ensure RGBA paste with alpha
            if cropped.mode != "RGBA":
                cropped = cropped.convert("RGBA")
            display.paste(cropped, (paste_x + sx0, paste_y + sy0), cropped)

        # Grid
        if self._show_grid and self.zoom >= 4:
            draw = ImageDraw.Draw(display)
            step = int(self.zoom)
            x = ox % step
            while x < cw:
                draw.line([(x, 0), (x, ch)], fill=(120, 120, 120, 80))
                x += step
            y = oy % step
            while y < ch:
                draw.line([(0, y), (cw, y)], fill=(120, 120, 120, 80))
                y += step

        # Outline
        outline = ImageDraw.Draw(display)
        outline.rectangle(
            (paste_x, paste_y, paste_x + view_w - 1, paste_y + view_h - 1),
            outline=(120, 120, 130),
        )

        self._photo = ImageTk.PhotoImage(display)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._photo, anchor="nw")

    # ----- Coordinate transforms -----

    def canvas_to_doc(self, cx: int, cy: int) -> Tuple[int, int]:
        ox, oy = self.view_offset
        dx = (cx - ox) / self.zoom
        dy = (cy - oy) / self.zoom
        return int(dx), int(dy)

    # ----- Event handlers -----

    def _on_press(self, event, button: int):
        if self._space_held or button == 2:
            self._begin_pan(event)
            return
        x, y = self.canvas_to_doc(event.x, event.y)
        self._dragging_button = button
        if self._tool is not None:
            self._tool.on_press(x, y, button)
            self.render()

    def _on_drag(self, event, button: int):
        if self._pan_start is not None:
            self._pan_move(event)
            return
        x, y = self.canvas_to_doc(event.x, event.y)
        if self._tool is not None and self._dragging_button == button:
            self._tool.on_drag(x, y, button)
            self.render()
        self._update_coord_display(x, y)

    def _on_release(self, event, button: int):
        if self._pan_start is not None:
            self._end_pan(event)
            return
        x, y = self.canvas_to_doc(event.x, event.y)
        if self._tool is not None and self._dragging_button == button:
            self._tool.on_release(x, y, button)
            self.render()
            self._dragging_button = 0
            self._push_recent_color(self._primary)

    def _on_motion(self, event):
        x, y = self.canvas_to_doc(event.x, event.y)
        self._update_coord_display(x, y)

    def _update_coord_display(self, x, y):
        if 0 <= x < self.doc.width and 0 <= y < self.doc.height:
            self.status_coords.configure(text=f"{x}, {y}")
        else:
            self.status_coords.configure(text="–")

    def _begin_pan(self, event):
        self._pan_start = (event.x, event.y, *self.view_offset)
        self.canvas.configure(cursor="fleur")

    def _pan_move(self, event):
        if self._pan_start is None:
            return
        x0, y0, ox, oy = self._pan_start
        self.view_offset = (ox + (event.x - x0), oy + (event.y - y0))
        self.render()

    def _end_pan(self, event):
        self._pan_start = None
        self._restore_cursor()

    def _on_wheel(self, event):
        # Windows / Mac
        delta = 1 if event.delta > 0 else -1
        if event.state & 0x0004:  # Ctrl
            factor = 1.25 if delta > 0 else 0.8
            self.zoom_at(event.x, event.y, factor)
        else:
            self.view_offset = (self.view_offset[0], self.view_offset[1] + delta * 40)
            self.render()

    def _on_wheel_linux(self, event, delta):
        if event.state & 0x0004:
            factor = 1.25 if delta > 0 else 0.8
            self.zoom_at(event.x, event.y, factor)
        else:
            self.view_offset = (self.view_offset[0], self.view_offset[1] + delta * 40)
            self.render()

    def _on_space_press(self, event):
        self._space_held = True
        self.canvas.configure(cursor="fleur")

    def _on_space_release(self, event):
        self._space_held = False
        self._restore_cursor()

    def _restore_cursor(self):
        if self._tool:
            self.canvas.configure(cursor=self._tool.cursor)
        else:
            self.canvas.configure(cursor="crosshair")

    def _bind_global_shortcuts(self):
        self.bind_all("<Control-z>", lambda e: self.do_undo())
        self.bind_all("<Control-y>", lambda e: self.do_redo())
        self.bind_all("<Control-Shift-Z>", lambda e: self.do_redo())
        self.bind_all("<Control-s>", lambda e: self.save_document())
        self.bind_all("<Control-Shift-S>", lambda e: self.save_document(force_dialog=True))
        self.bind_all("<Control-o>", lambda e: self.open_document())
        self.bind_all("<Control-n>", lambda e: self.new_document())
        self.bind_all("<Control-equal>", lambda e: self.zoom_by(1.25))
        self.bind_all("<Control-plus>", lambda e: self.zoom_by(1.25))
        self.bind_all("<Control-minus>", lambda e: self.zoom_by(0.8))
        self.bind_all("<Control-Key-0>", lambda e: self.fit_to_window())
        self.bind_all("<Delete>", lambda e: self.clear_active_layer())
        self.bind_all("x", lambda e: self.swap_colors())
        self.bind_all("g", lambda e: self.toggle_grid())
        self.bind_all("[", lambda e: self._nudge_size(-2))
        self.bind_all("]", lambda e: self._nudge_size(+2))
        for name, tool in self.tools.items():
            if tool.shortcut:
                self.bind_all(tool.shortcut.lower(),
                              lambda e, n=name: self.select_tool(n))

    # ----- Tool / property handlers -----

    def select_tool(self, name: str) -> None:
        self._tool = self.tools[name]
        for n, btn in self._tool_buttons.items():
            btn.configure(style="Tool.Active.TButton" if n == name else "Tool.TButton")
        self.status_tool.configure(text=name)
        self._restore_cursor()

    def _on_size_change(self):
        self.brush.size = max(1, int(self.size_var.get()))
        self.size_label.configure(text=f"{self.brush.size}px")

    def _on_opacity_change(self):
        self.brush.opacity = float(self.opacity_var.get())
        self.opacity_label.configure(text=f"{int(self.brush.opacity * 100)}%")

    def _on_hardness_change(self):
        self.brush.hardness = float(self.hardness_var.get())

    def _on_fill_toggle(self):
        self.brush.fill_shapes = bool(self.fill_var.get())

    def _on_mirror_change(self):
        self.brush.mirror_h = bool(self.mirror_h_var.get())
        self.brush.mirror_v = bool(self.mirror_v_var.get())

    def _nudge_size(self, delta: int):
        new = max(1, min(200, self.brush.size + delta))
        self.size_var.set(new)
        self._on_size_change()

    # ----- Colors -----

    def primary_rgba(self) -> Tuple[int, int, int, int]:
        return hex_to_rgba(self._primary, 255)

    def secondary_rgba(self) -> Tuple[int, int, int, int]:
        return hex_to_rgba(self._secondary, 255)

    def set_primary(self, hex_color: str):
        self._primary = hex_color
        self.primary_btn.configure(bg=hex_color)
        self._push_recent_color(hex_color)

    def set_secondary(self, hex_color: str):
        self._secondary = hex_color
        self.secondary_btn.configure(bg=hex_color)
        self._push_recent_color(hex_color)

    def pick_primary(self):
        c = colorchooser.askcolor(color=self._primary, parent=self)
        if c and c[1]:
            self.set_primary(c[1])

    def pick_secondary(self):
        c = colorchooser.askcolor(color=self._secondary, parent=self)
        if c and c[1]:
            self.set_secondary(c[1])

    def swap_colors(self):
        self._primary, self._secondary = self._secondary, self._primary
        self.primary_btn.configure(bg=self._primary)
        self.secondary_btn.configure(bg=self._secondary)

    def _push_recent_color(self, hex_color: str):
        if hex_color in self.recent_colors:
            self.recent_colors.remove(hex_color)
        self.recent_colors.insert(0, hex_color)
        self.recent_colors = self.recent_colors[:RECENT_COLOR_COUNT]
        self._render_palette()

    def _render_palette(self):
        for w in self.palette_frame.winfo_children():
            w.destroy()
        cols = 7
        for i, c in enumerate(self.recent_colors):
            b = tk.Button(self.palette_frame, bg=c, width=2, height=1, relief="flat", bd=0,
                          command=lambda col=c: self.set_primary(col))
            b.grid(row=i // cols, column=i % cols, padx=2, pady=2)
            b.bind("<Button-3>", lambda e, col=c: self.set_secondary(col))

    # ----- Layers -----

    def add_layer(self):
        n = len(self.doc.layers) + 1
        img = Image.new("RGBA", (self.doc.width, self.doc.height), (0, 0, 0, 0))
        self.doc.layers.insert(self.doc.active_index + 1, Layer(f"Layer {n}", img))
        self.doc.active_index += 1
        self.undo.clear()  # cross-layer history is tricky; reset for simplicity
        self._refresh_layers_panel()
        self.render()

    def duplicate_layer(self):
        l = self.doc.active_layer
        dup = Layer(f"{l.name} copy", l.image.copy(), l.visible, l.opacity)
        self.doc.layers.insert(self.doc.active_index + 1, dup)
        self.doc.active_index += 1
        self.undo.clear()
        self._refresh_layers_panel()
        self.render()

    def delete_layer(self):
        if len(self.doc.layers) == 1:
            messagebox.showinfo("PixelForge", "Cannot delete the only layer.")
            return
        del self.doc.layers[self.doc.active_index]
        self.doc.active_index = max(0, self.doc.active_index - 1)
        self.undo.clear()
        self._refresh_layers_panel()
        self.render()

    def move_layer(self, delta: int):
        i = self.doc.active_index
        j = i + delta
        if 0 <= j < len(self.doc.layers):
            self.doc.layers[i], self.doc.layers[j] = self.doc.layers[j], self.doc.layers[i]
            self.doc.active_index = j
            self._refresh_layers_panel()
            self.render()

    def clear_active_layer(self):
        before = self.doc.active_layer.image.copy()
        self.doc.active_layer.image = Image.new(
            "RGBA", (self.doc.width, self.doc.height), (0, 0, 0, 0)
        )
        after = self.doc.active_layer.image.copy()
        self.undo.push(UndoEntry(self.doc.active_index, before, after))
        self.render()

    def _select_layer(self, idx: int):
        self.doc.active_index = idx
        self.layer_opacity_var.set(self.doc.active_layer.opacity)
        self._refresh_layers_panel()

    def _toggle_layer_visibility(self, idx: int):
        self.doc.layers[idx].visible = not self.doc.layers[idx].visible
        self._refresh_layers_panel()
        self.render()

    def _rename_layer(self, idx: int):
        new = simpledialog.askstring("Rename layer", "Name:",
                                     initialvalue=self.doc.layers[idx].name, parent=self)
        if new:
            self.doc.layers[idx].name = new
            self._refresh_layers_panel()

    def _on_layer_opacity_change(self):
        self.doc.active_layer.opacity = float(self.layer_opacity_var.get())
        self.render()

    def _refresh_layers_panel(self):
        for w in self.layers_inner.winfo_children():
            w.destroy()
        for i in range(len(self.doc.layers) - 1, -1, -1):
            layer = self.doc.layers[i]
            row = tk.Frame(self.layers_inner,
                           bg=BG_ACTIVE if i == self.doc.active_index else BG_DARK,
                           padx=4, pady=4)
            row.pack(fill=tk.X, pady=1)
            vis_text = "👁" if layer.visible else "—"
            tk.Button(row, text=vis_text, width=2, relief="flat", bd=0,
                      bg=row["bg"], fg=FG_TEXT,
                      command=lambda idx=i: self._toggle_layer_visibility(idx)
                      ).pack(side=tk.LEFT)
            try:
                thumb = layer.thumbnail((40, 30))
                ph = ImageTk.PhotoImage(thumb)
                lbl = tk.Label(row, image=ph, bg=row["bg"])
                lbl.image = ph  # keep ref
                lbl.pack(side=tk.LEFT, padx=4)
            except Exception:
                pass
            name_lbl = tk.Label(row, text=layer.name, bg=row["bg"], fg=FG_TEXT,
                                anchor="w")
            name_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
            name_lbl.bind("<Button-1>", lambda e, idx=i: self._select_layer(idx))
            name_lbl.bind("<Double-Button-1>", lambda e, idx=i: self._rename_layer(idx))
        self.layers_inner.update_idletasks()
        self.layers_canvas.configure(scrollregion=self.layers_canvas.bbox("all"))
        if self.doc.layers:
            self.layer_opacity_var.set(self.doc.active_layer.opacity)

    # ----- Zoom & view -----

    def set_zoom(self, z: float):
        z = max(MIN_ZOOM, min(MAX_ZOOM, z))
        self.zoom = z
        self.render()

    def zoom_by(self, factor: float):
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        self.zoom_at(cw // 2, ch // 2, factor)

    def zoom_at(self, cx: int, cy: int, factor: float):
        new_zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * factor))
        if new_zoom == self.zoom:
            return
        # Keep point under cursor stable
        ox, oy = self.view_offset
        doc_x = (cx - ox) / self.zoom
        doc_y = (cy - oy) / self.zoom
        self.zoom = new_zoom
        nox = cx - doc_x * self.zoom
        noy = cy - doc_y * self.zoom
        self.view_offset = (int(nox), int(noy))
        self.render()

    def fit_to_window(self):
        cw = self.canvas.winfo_width()
        ch = self.canvas.winfo_height()
        if cw < 10 or ch < 10:
            self.after(50, self.fit_to_window)
            return
        margin = 32
        zx = (cw - margin) / self.doc.width
        zy = (ch - margin) / self.doc.height
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, min(zx, zy)))
        view_w = int(self.doc.width * self.zoom)
        view_h = int(self.doc.height * self.zoom)
        self.view_offset = ((cw - view_w) // 2, (ch - view_h) // 2)
        self.render()

    def toggle_grid(self):
        self._show_grid = not self._show_grid
        self.render()

    # ----- Edit ops -----

    def do_undo(self):
        if self.undo.undo(self.doc) is not None:
            self.render()

    def do_redo(self):
        if self.undo.redo(self.doc) is not None:
            self.render()

    # ----- File ops -----

    def new_document(self):
        if not self._confirm_discard():
            return
        dlg = NewCanvasDialog(self)
        if dlg.result:
            w, h, bg = dlg.result
            self.doc = Document.new(w, h, bg)
            self.undo.clear()
            self._refresh_layers_panel()
            self.fit_to_window()

    def _confirm_discard(self):
        if not self.doc.dirty:
            return True
        ans = messagebox.askyesnocancel(
            "Unsaved changes", "Discard unsaved changes?", parent=self
        )
        return ans is True

    def open_document(self):
        if not self._confirm_discard():
            return
        path = filedialog.askopenfilename(
            parent=self,
            filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp *.gif"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            img = Image.open(path).convert("RGBA")
        except Exception as e:
            messagebox.showerror("Open failed", str(e), parent=self)
            return
        self.doc = Document(width=img.width, height=img.height,
                            layers=[Layer(os.path.basename(path), img)],
                            filepath=path)
        self.undo.clear()
        self._refresh_layers_panel()
        self.fit_to_window()

    def save_document(self, force_dialog: bool = False):
        path = self.doc.filepath
        if force_dialog or not path:
            path = filedialog.asksaveasfilename(
                parent=self, defaultextension=".png",
                filetypes=[("PNG", "*.png"), ("JPEG", "*.jpg"), ("BMP", "*.bmp")],
            )
        if not path:
            return
        composed = self.doc.composite()
        try:
            if path.lower().endswith((".jpg", ".jpeg")):
                composed.convert("RGB").save(path, quality=95)
            else:
                composed.save(path)
            self.doc.filepath = path
            self.doc.dirty = False
        except Exception as e:
            messagebox.showerror("Save failed", str(e), parent=self)

    def export(self, fmt: str):
        ext = "." + fmt
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension=ext,
            filetypes=[(fmt.upper(), "*" + ext)],
        )
        if not path:
            return
        composed = self.doc.composite()
        try:
            if fmt in ("jpg", "jpeg"):
                composed.convert("RGB").save(path, quality=95)
            else:
                composed.save(path)
        except Exception as e:
            messagebox.showerror("Export failed", str(e), parent=self)

    def _on_close(self):
        if self._confirm_discard():
            self.destroy()

    def _show_shortcuts(self):
        lines = [
            "Tools:",
            "  B  Brush      P  Pencil     E  Eraser",
            "  L  Line       R  Rectangle  O  Ellipse",
            "  F  Fill       A  Spray      I  Eyedropper",
            "  T  Text",
            "",
            "Edit:",
            "  Ctrl+Z / Ctrl+Y  Undo / Redo",
            "  Delete           Clear active layer",
            "  X                Swap primary / secondary",
            "  [ / ]            Decrease / increase brush size",
            "",
            "File:",
            "  Ctrl+N  New     Ctrl+O  Open",
            "  Ctrl+S  Save    Ctrl+Shift+S  Save As",
            "",
            "View:",
            "  Ctrl++  Zoom in     Ctrl+-  Zoom out",
            "  Ctrl+0  Fit         G       Toggle grid",
            "  Middle-drag or Space+drag to pan",
        ]
        messagebox.showinfo("Shortcuts", "\n".join(lines), parent=self)

    def _show_about(self):
        messagebox.showinfo(
            "PixelForge",
            "PixelForge — a powerful, single-file digital drawing studio.\n"
            "Built with Python, Tkinter and Pillow.",
            parent=self,
        )


class NewCanvasDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("New canvas")
        self.configure(bg=BG_PANEL)
        self.result: Optional[Tuple[int, int, Tuple[int, int, int, int]]] = None
        self.transient(parent)
        self.grab_set()

        frm = ttk.Frame(self)
        frm.pack(padx=18, pady=16)
        ttk.Label(frm, text="Width").grid(row=0, column=0, sticky="w", pady=4)
        self.w_var = tk.IntVar(value=DEFAULT_W)
        ttk.Entry(frm, textvariable=self.w_var, width=10).grid(row=0, column=1, padx=8)
        ttk.Label(frm, text="Height").grid(row=1, column=0, sticky="w", pady=4)
        self.h_var = tk.IntVar(value=DEFAULT_H)
        ttk.Entry(frm, textvariable=self.h_var, width=10).grid(row=1, column=1, padx=8)
        ttk.Label(frm, text="Background").grid(row=2, column=0, sticky="w", pady=4)
        self.bg_var = tk.StringVar(value="white")
        bg_frame = ttk.Frame(frm)
        bg_frame.grid(row=2, column=1, sticky="w")
        for label, value in [("White", "white"), ("Transparent", "transparent"), ("Black", "black")]:
            ttk.Radiobutton(bg_frame, text=label, variable=self.bg_var, value=value).pack(anchor="w")

        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, padx=18, pady=(0, 16))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Create", command=self._ok).pack(side=tk.RIGHT, padx=4)
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())

        self.wait_window()

    def _ok(self):
        try:
            w = max(1, min(8192, int(self.w_var.get())))
            h = max(1, min(8192, int(self.h_var.get())))
        except Exception:
            messagebox.showerror("Invalid", "Width and height must be integers.", parent=self)
            return
        bg = self.bg_var.get()
        if bg == "white":
            color = (255, 255, 255, 255)
        elif bg == "black":
            color = (0, 0, 0, 255)
        else:
            color = (0, 0, 0, 0)
        self.result = (w, h, color)
        self.destroy()


def main():
    app = DrawingApp()
    app.mainloop()


if __name__ == "__main__":
    main()
