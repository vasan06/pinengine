"""Procedural editorial artwork and a restricted vector renderer."""

import math
import random
import re
from pathlib import Path

import numpy as np
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont

PALETTES = {
    "ultraviolet": ("#8a54ff", "#efadff", "#340783"),
    "ember": ("#fb613d", "#ffc47f", "#540f23"),
    "jade": ("#46e598", "#ebffb2", "#06381f"),
    "ice": ("#36bdfb", "#d4f8ff", "#132762"),
    "candy": ("#ff83b6", "#ffe6a4", "#4e165d"),
}


def rgb(color):
    return ImageColor.getrgb(color)


class Canvas:
    def __init__(self, size, palette, seed, category=""):
        self.image = Image.new("RGB", size, "#060609")
        self.draw = ImageDraw.Draw(self.image)
        self.w, self.h = size
        self.a, self.b, self.c = PALETTES[palette]
        self.rng = random.Random(seed)
        self.seed = seed
        self.category = category
        self.k = self.w / 1000

    def xy(self, x, y):
        return (round(x * self.w), round(y * self.h))

    def box(self, x, y, w, h):
        return (*self.xy(x, y), *self.xy(x + w, y + h))

    def line(self, pts, fill, width=1):
        self.draw.line(
            [self.xy(*p) for p in pts],
            fill=fill,
            width=max(1, round(width * self.k)),
            joint="curve",
        )

    def polygon(self, pts, fill):
        self.draw.polygon([self.xy(*p) for p in pts], fill=fill)

    def ellipse(self, x, y, w, h, fill=None, outline=None, width=1):
        self.draw.ellipse(
            self.box(x, y, w, h),
            fill=fill,
            outline=outline,
            width=max(1, round(width * self.k)),
        )

    def text(self, x, y, text, size, fill, face="sans", anchor="la"):
        names = {
            "sans": ("DejaVuSans-Bold.ttf", "arialbd.ttf"),
            "serif": ("DejaVuSerif.ttf", "georgia.ttf"),
            "mono": ("DejaVuSansMono.ttf", "consola.ttf"),
        }
        pixels = max(8, round(size * self.k))
        for name in names[face]:
            try:
                font = ImageFont.truetype(name, pixels)
                break
            except OSError:
                font = ImageFont.load_default(size=pixels)
        self.draw.text(self.xy(x, y), text, font=font, fill=fill, anchor=anchor)

    def glow(self, x, y, color=None, strength=1.0, radius=0.22):
        # The light field is continuous. All composition edges are drawn at master size.
        gx, gy = np.meshgrid(np.linspace(0, 1, 680), np.linspace(0, 1, 950))
        mix = np.minimum(
            1, np.exp(-((gx - x) ** 2 + (gy - y) ** 2 * 1.9) / radius**2) * strength
        )
        noise = np.random.default_rng(self.seed).normal(0, 0.85, gx.shape)
        relief = (
            np.asarray(rgb(color or self.c))[None, None, :] * mix[:, :, None]
            + noise[:, :, None]
        )
        glow = Image.fromarray(np.uint8(np.clip(relief, 0, 255))).resize(
            self.image.size, Image.Resampling.BICUBIC
        )
        self.image = ImageChops.add(self.image, glow)
        self.draw = ImageDraw.Draw(self.image)

    def stars(self, count, y_end=0.95):
        for _ in range(count):
            x, y = self.rng.uniform(0.06, 0.94), self.rng.uniform(0.06, y_end)
            r = self.rng.choice((0.0005, 0.0009, 0.0016, 0.002))
            self.ellipse(
                x,
                y,
                r,
                r * self.w / self.h,
                self.rng.choice(("#514c66", "#a9a3bd", self.b)),
            )

    def mix(self, value):
        a, b = rgb(self.a), rgb(self.b)
        return tuple(round(u * (1 - value) + v * value) for u, v in zip(a, b))


def orbit(c, title):
    x, y = c.rng.uniform(0.39, 0.59), c.rng.uniform(0.42, 0.56)
    c.glow(x, y, strength=1.2)
    c.stars(290)
    tilt = c.rng.uniform(-0.54, 0.54)
    for i in range(51):
        r = 0.12 + i * 0.0052
        phase = i * c.rng.uniform(0.013, 0.027)
        center_x = x + 0.047 * math.sin(i * 0.17)
        center_y = y + 0.098 * math.cos(i * 0.09)
        pts = []
        for j in range(181):
            theta = math.tau * j / 180 + phase
            dx = r * math.cos(theta)
            dy = (r * 0.46 + 0.045 * math.sin(i * 0.12)) * math.sin(theta)
            pts.append(
                (
                    center_x + dx * math.cos(tilt) - dy * math.sin(tilt),
                    center_y + (dx * math.sin(tilt) + dy * math.cos(tilt)) * 0.79,
                )
            )
        c.line(pts, c.mix(0.48 + 0.47 * math.sin(i * 0.22)), 1.1 if i % 7 else 2.4)
    for i in range(5):
        xx, yy = x + c.rng.uniform(-0.23, 0.23), y + c.rng.uniform(-0.15, 0.15)
        c.ellipse(xx, yy, 0.008, 0.008 * c.w / c.h, c.b)
        c.line([(xx - 0.01, yy + 0.003), (xx + 0.018, yy + 0.003)], c.a)


def terrain(c, title):
    sunx = c.rng.uniform(0.28, 0.72)
    horizon = c.rng.uniform(0.48, 0.64)
    c.glow(sunx, horizon - 0.18, c.c, 1.22, 0.32)
    c.stars(260, horizon)
    rad = c.rng.uniform(0.10, 0.17)
    c.ellipse(sunx - rad, horizon - 0.33, 2 * rad, 2 * rad * c.w / c.h, c.b)
    for j in range(5):
        base = horizon + 0.07 * j
        control = [c.rng.uniform(-0.08, 0.02) for _ in range(15)]
        points = [(i / 14, base + z) for i, z in enumerate(control)]
        fill = tuple(round(v * f) for v, f in zip(rgb(c.c), (0.77 - j * 0.138,) * 3))
        c.polygon([*points, (1, 1), (0, 1)], fill)
        c.line(points, c.mix(0.16 * j) if j < 2 else "#464052", 1.4 if j < 2 else 0.7)
        for i in range(1, 14, 2):
            x, y = points[i]
            c.line(
                [(x, y + 0.01), (max(0, x - 0.11 - 0.02 * j), y + 0.08)], "#302b40", 1.0
            )
    vanish = c.rng.uniform(0.35, 0.63)
    c.polygon([(vanish, 0.71), (vanish + 0.012, 0.71), (0.83, 1), (0.19, 1)], "#100e19")
    c.line([(vanish, 0.71), (0.37, 1)], c.a, 1)
    c.line([(vanish + 0.01, 0.71), (0.64, 1)], c.a, 1)


def ribbon(c, title):
    pivot = c.rng.uniform(0.34, 0.67)
    c.glow(pivot, 0.46, strength=1.1)
    c.stars(105)
    phase = c.rng.uniform(0, math.tau)
    lobes = c.rng.choice((2, 3, 4, 5))
    for i in range(110):
        points = []
        for t in np.linspace(0, math.tau, 290):
            r = 0.245 + 0.075 * math.sin(lobes * t + phase + i * 0.042) + i * 0.0008
            points.append(
                (
                    pivot + r * math.cos(t) + 0.046 * math.sin(i * 0.06),
                    0.51 + r * math.sin(t) * 0.75 + 0.051 * math.cos(i * 0.059),
                )
            )
        c.line(points, c.mix(0.5 + 0.49 * math.cos(i * 0.16)), 0.85 if i % 5 else 1.7)


def grid(c, title):
    c.glow(0.52, 0.24, strength=0.60)
    c.text(0.105, 0.085, "FIELD NOTES", 24, c.a, "mono")
    c.text(0.10, 0.145, title.upper().split(" / ")[0][:18], 49, c.b, "sans")
    c.text(0.105, 0.212, "DATE   ______________________", 18, "#b7bfd0", "mono")
    mode = {"planners": 0, "practice": 1, "study": 2}.get(c.category, c.seed % 3)
    if mode == 0:
        rows = [
            ("MON", 0.30),
            ("TUE", 0.388),
            ("WED", 0.476),
            ("THU", 0.564),
            ("FRI", 0.652),
            ("SAT", 0.740),
            ("SUN", 0.828),
        ]
        for label, y in rows:
            c.text(0.11, y, label, 19, c.a, "mono")
            for x in (0.258, 0.545):
                c.line([(x, y + 0.012), (x + 0.34, y + 0.012)], "#586479")
                c.line([(x, y + 0.042), (x + 0.34, y + 0.042)], "#3a455a")
    else:
        c.text(
            0.11, 0.30, "PRACTICE LOG" if mode == 1 else "FOCUS NOTES", 21, c.a, "mono"
        )
        for i in range(12):
            y = 0.365 + 0.045 * i
            if mode == 1:
                for j in range(8):
                    x = 0.12 + 0.095 * j
                    c.draw.rounded_rectangle(
                        c.box(x, y, 0.035, 0.022),
                        radius=round(c.k * 3),
                        outline="#526279",
                        width=max(1, round(c.k)),
                    )
            else:
                c.line([(0.11, y), (0.88, y)], "#506078", 1)
    c.line([(0.105, 0.925), (0.89, 0.925)], c.a)


def poster(c, title):
    c.glow(0.64, 0.48, strength=0.75)
    t = c.rng.uniform(0.46, 0.67)
    for i in range(15):
        margin = i * 0.028
        c.line(
            [(0.1 + margin, 0.81), (t, 0.24 + margin), (0.90 - margin, 0.81)],
            c.mix(i / 18),
            2,
        )
    words = title.upper().split(" / ")[0].split()
    if len(words) < 2:
        words += ["STUDY"]
    for i, word in enumerate(words[:4]):
        c.text(
            0.11,
            0.34 + i * 0.119,
            word[:16],
            min(122, 930 / max(len(word), 7)),
            c.b,
            "serif",
        )
    c.text(0.112, 0.885, "A NOTE TO KEEP", 24, c.a, "mono")


def scene(c, title):
    c.glow(0.49, 0.41, strength=1.12)
    c.stars(170, 0.66)
    c.ellipse(0.42, 0.214, 0.28, 0.28 * c.w / c.h, c.b)
    for layer in range(3):
        points = [
            (i / 12, 0.51 + layer * 0.111 + c.rng.uniform(-0.07, 0.05))
            for i in range(13)
        ]
        c.polygon([*points, (1, 1), (0, 1)], ("#24132e", "#160c24", "#0c0916")[layer])
        c.line(points, c.a, 1)
    x = c.rng.uniform(0.29, 0.62)
    if c.category == "cartoons" or (
        c.category not in ("anime", "cinema") and c.seed % 2
    ):
        # Original rounded character in a silhouette, with balanced facial spacing.
        c.polygon(
            [
                (x - 0.105, 0.644),
                (x - 0.11, 0.543),
                (x - 0.025, 0.582),
                (x + 0.026, 0.582),
                (x + 0.11, 0.54),
                (x + 0.104, 0.644),
            ],
            c.a,
        )
        c.ellipse(x - 0.091, 0.668, 0.183, 0.158, "#1d132d", c.a, 2)
        c.ellipse(x - 0.129, 0.593, 0.259, 0.136, c.a)
        for side in (-1, 1):
            c.ellipse(x + side * 0.053 - 0.012, 0.646, 0.024, 0.018, "#17101e")
        c.ellipse(x - 0.012, 0.675, 0.024, 0.010, c.b)
    else:
        # An illustrated night observatory.
        c.polygon(
            [
                (x - 0.13, 0.78),
                (x - 0.13, 0.62),
                (x, 0.55),
                (x + 0.137, 0.62),
                (x + 0.137, 0.78),
            ],
            "#120e1d",
        )
        c.line([(x - 0.16, 0.64), (x, 0.55), (x + 0.16, 0.64)], c.a, 5)
        for j in range(3):
            c.draw.rectangle(c.box(x - 0.083 + j * 0.07, 0.655, 0.029, 0.044), fill=c.b)
        c.line([(x, 0.55), (x + 0.063, 0.505)], c.b, 4)
    for i in range(18):
        c.line(
            [(c.rng.random(), 0.84 + i * 0.007), (c.rng.random(), 0.845 + i * 0.007)],
            "#271d38",
        )


COMPOSITIONS = {f.__name__: f for f in (orbit, terrain, ribbon, grid, poster, scene)}


def render(algorithm, palette, seed, size, title, category=""):
    canvas = Canvas(size, palette, seed, category)
    COMPOSITIONS[algorithm](canvas, title)
    return canvas.image


def fingerprint(image):
    # 64-bit DCT perceptual hash, independent of image resolution.
    data = np.asarray(
        image.convert("L").resize((32, 32), Image.Resampling.LANCZOS), dtype=float
    )
    indices = np.arange(32)
    basis = np.cos(np.pi / 32 * np.arange(8)[:, None] * (indices + 0.5))
    low = (basis @ data @ basis.T).ravel()
    bits = low > np.median(low[1:])
    return f"{sum(int(bit) << i for i, bit in enumerate(bits)):016x}"


def preview(image, size=(1000, 1500)):
    # Letterbox instead of cropping artwork or provider marks.
    background = Image.new("RGB", size, "#09090d")
    copy = image.convert("RGB")
    copy.thumbnail(size, Image.Resampling.LANCZOS)
    background.paste(copy, ((size[0] - copy.width) // 2, (size[1] - copy.height) // 2))
    return background


def save_jpeg(image, path):
    image.save(
        Path(path),
        format="JPEG",
        quality=92,
        optimize=True,
        icc_profile=image.info.get("icc_profile"),
    )


NUM = re.compile(r"-?(?:\d+(?:\.\d+)?|\.\d+)")
COLORS = re.compile(r"#[\da-fA-F]{3}(?:[\da-fA-F]{3})?|[a-zA-Z]{1,20}")
SHAPES = {
    "rect": {"x", "y", "width", "height"},
    "circle": {"cx", "cy", "r"},
    "ellipse": {"cx", "cy", "rx", "ry"},
    "line": {"x1", "x2", "y1", "y2"},
    "polygon": {"points"},
    "polyline": {"points"},
}


def vector(svg, size):
    """Render a narrow SVG subset without network, filesystem or browser access."""
    if len(svg) > 65_536:
        raise ValueError("SVG exceeds size limit")
    try:
        root = ElementTree.fromstring(svg)
    except (ElementTree.ParseError, DefusedXmlException):
        raise ValueError("Invalid SVG") from None
    tag = lambda node: node.tag.removeprefix("{http://www.w3.org/2000/svg}")
    if (
        tag(root) != "svg"
        or set(root.attrib) - {"viewBox", "width", "height"}
        or len(root) > 260
    ):
        raise ValueError("Unsupported SVG document")
    view = root.get("viewBox", "0 0 1000 1500").replace(",", " ").split()
    if len(view) != 4 or not all(NUM.fullmatch(x) for x in view):
        raise ValueError("Invalid viewBox")
    vx, vy, vw, vh = map(float, view)
    if (
        not all(math.isfinite(v) and abs(v) <= 100_000 for v in (vx, vy, vw, vh))
        or min(vw, vh) < 1
    ):
        raise ValueError("Invalid viewBox bounds")
    scale = min(size[0] / vw, size[1] / vh)
    image = Image.new("RGB", size, "#09090d")
    draw = ImageDraw.Draw(image)
    offset_x = (size[0] - vw * scale) / 2
    offset_y = (size[1] - vh * scale) / 2

    def xy(x, y):
        return (round((x - vx) * scale + offset_x), round((y - vy) * scale + offset_y))

    for node in root:
        kind = tag(node)
        if (
            kind not in SHAPES
            or len(node)
            or set(node.attrib) - (SHAPES[kind] | {"fill", "stroke", "stroke-width"})
        ):
            raise ValueError("Unsupported SVG element or attribute")

        def number(key, default="0"):
            value = node.get(key, default)
            if not NUM.fullmatch(value) or abs(float(value)) > 100_000:
                raise ValueError("Invalid SVG coordinate")
            return float(value)

        def color(key, default):
            value = node.get(key, default)
            if value == "none":
                return None
            if not COLORS.fullmatch(value):
                raise ValueError("Unsupported SVG colour")
            return rgb(value)

        fill, stroke = color("fill", "#000"), color("stroke", "none")
        width = max(1, min(round(number("stroke-width", "1") * scale), max(size)))
        if kind == "rect":
            x, y, w, h = [number(k) for k in ("x", "y", "width", "height")]
            draw.rectangle(
                (*xy(x, y), *xy(x + w, y + h)), fill=fill, outline=stroke, width=width
            )
        elif kind in ("circle", "ellipse"):
            x, y = number("cx"), number("cy")
            rx, ry = (
                (number("r"), number("r"))
                if kind == "circle"
                else (number("rx"), number("ry"))
            )
            draw.ellipse(
                (*xy(x - rx, y - ry), *xy(x + rx, y + ry)),
                fill=fill,
                outline=stroke,
                width=width,
            )
        elif kind == "line":
            draw.line(
                [xy(number("x1"), number("y1")), xy(number("x2"), number("y2"))],
                fill=stroke,
                width=width,
            )
        else:
            points = node.get("points", "").replace(",", " ").split()
            if (
                len(points) < 4
                or len(points) % 2
                or not all(
                    NUM.fullmatch(p) and abs(float(p)) <= 100_000 for p in points
                )
            ):
                raise ValueError("Invalid SVG points")
            coords = [xy(float(x), float(y)) for x, y in zip(points[::2], points[1::2])]
            if kind == "polygon":
                draw.polygon(coords, fill=fill, outline=stroke, width=width)
            else:
                draw.line(coords, fill=stroke, width=width)
    return image


def local_svg(seed, palette):
    rng = random.Random(seed)
    a, b, c = PALETTES[palette]
    x, y = rng.randrange(390, 610), rng.randrange(570, 850)
    circles = "".join(
        f'<circle cx="{x + int(70 * math.sin(i * 0.31))}" cy="{y + int(70 * math.cos(i * 0.29))}" r="{62 + i * 9}" fill="none" stroke="{[a, b, c][i % 3]}" stroke-width="3"/>'
        for i in range(32)
    )
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 1500"><rect width="1000" height="1500" fill="#08090f"/>{circles}</svg>'
