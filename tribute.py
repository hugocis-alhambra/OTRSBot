#!/usr/bin/env python3
"""
tribute.py — Generador de tarjetas conmemorativas para analistas.
Crea un PNG elegante con un diseño clásico aleatorio, nombre y rango de fechas.

Uso:
    python tribute.py "Nombre Apellido" "enero 2024" "marzo 2026"
    python tribute.py "Nombre Apellido" "2024-01-15" "2026-03-03"

También se puede importar:
    from tribute import generate_tribute
    generate_tribute("Nombre Apellido", "enero 2024", "marzo 2026")
"""

import random
import os
import sys
import math
from PIL import Image, ImageDraw, ImageFont, ImageFilter

WIDTH, HEIGHT = 800, 1100

# ── Paletas de colores ────────────────────────────────────────────────
SCHEMES = [
    {  # Navy + Gold
        "bg1": (15, 22, 40), "bg2": (30, 45, 70),
        "accent": (212, 175, 55), "accent2": (255, 215, 80),
        "text": (240, 240, 235), "sil": (212, 175, 55),
    },
    {  # Burgundy + Gold
        "bg1": (40, 12, 16), "bg2": (70, 28, 35),
        "accent": (200, 160, 80), "accent2": (240, 200, 110),
        "text": (235, 225, 210), "sil": (200, 160, 80),
    },
    {  # Dark green + Cream
        "bg1": (14, 30, 20), "bg2": (30, 55, 38),
        "accent": (180, 200, 140), "accent2": (210, 230, 170),
        "text": (230, 240, 225), "sil": (180, 200, 140),
    },
    {  # Slate + Silver
        "bg1": (22, 22, 35), "bg2": (42, 42, 58),
        "accent": (185, 185, 210), "accent2": (215, 215, 240),
        "text": (230, 230, 240), "sil": (185, 185, 210),
    },
    {  # Bronze
        "bg1": (32, 20, 12), "bg2": (55, 38, 22),
        "accent": (210, 170, 100), "accent2": (240, 200, 130),
        "text": (240, 230, 215), "sil": (210, 170, 100),
    },
    {  # Midnight blue + Rose gold
        "bg1": (10, 10, 28), "bg2": (25, 22, 48),
        "accent": (200, 150, 130), "accent2": (230, 180, 160),
        "text": (235, 230, 228), "sil": (200, 150, 130),
    },
]

# ── Frases aleatorias ─────────────────────────────────────────────────
QUOTES = [
    "Per aspera ad astra",
    "Veni, vidi, vici",
    "Carpe diem",
    "Dum spiro, spero",
    "Ad maiora natus sum",
    "Fortes fortuna adiuvat",
    "Non ducor, duco",
    "Semper fidelis",
    "Virtus in actione",
    "Labor omnia vincit",
    "Memento vivere",
    "Audentes fortuna iuvat",
]

# ── Carga de fuentes ──────────────────────────────────────────────────
def _load_font(size, bold=False):
    """Intenta cargar una fuente serif elegante del sistema."""
    candidates = [
        "C:/Windows/Fonts/georgia.ttf",
        "C:/Windows/Fonts/georgiab.ttf" if bold else "C:/Windows/Fonts/georgia.ttf",
        "C:/Windows/Fonts/times.ttf",
        "C:/Windows/Fonts/timesbd.ttf" if bold else "C:/Windows/Fonts/times.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
    ]
    if bold:
        bold_candidates = [
            "C:/Windows/Fonts/georgiab.ttf",
            "C:/Windows/Fonts/timesbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        ]
        candidates = bold_candidates + candidates

    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


# ═══════════════════════════════════════════════════════════════════════
#  FONDOS Y TEXTURAS
# ═══════════════════════════════════════════════════════════════════════

def _draw_gradient_bg(img, c1, c2):
    """Degradado vertical suave."""
    draw = ImageDraw.Draw(img)
    for y in range(HEIGHT):
        frac = y / HEIGHT
        r = int(c1[0] + (c2[0] - c1[0]) * frac)
        g = int(c1[1] + (c2[1] - c1[1]) * frac)
        b = int(c1[2] + (c2[2] - c1[2]) * frac)
        draw.line([(0, y), (WIDTH, y)], fill=(r, g, b, 255))


def _draw_texture(img, accent, intensity=12):
    """Patrón de líneas cruzadas sutil en el fondo."""
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    step = 40
    alpha = intensity
    c = accent + (alpha,)
    for x in range(-HEIGHT, WIDTH, step):
        od.line([(x, 0), (x + HEIGHT, HEIGHT)], fill=c, width=1)
    for x in range(0, WIDTH + HEIGHT, step):
        od.line([(x, 0), (x - HEIGHT, HEIGHT)], fill=c, width=1)
    return Image.alpha_composite(img, overlay)


def _draw_vignette(img, strength=80):
    """Viñeta radial oscura en bordes."""
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    cx, cy = WIDTH // 2, HEIGHT // 2
    max_r = math.sqrt(cx * cx + cy * cy)
    for ring in range(int(max_r), 0, -4):
        frac = ring / max_r
        if frac > 0.55:
            alpha = int(strength * ((frac - 0.55) / 0.45) ** 1.5)
            alpha = min(alpha, 255)
            od.ellipse(
                [cx - ring, cy - ring, cx + ring, cy + ring],
                outline=(0, 0, 0, alpha), width=4,
            )
    return Image.alpha_composite(img, overlay)


def _draw_particles(img, accent, count=50):
    """Partículas/estrellas aleatorias flotando."""
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for _ in range(count):
        x = random.randint(50, WIDTH - 50)
        y = random.randint(50, HEIGHT - 50)
        size = random.uniform(1, 3.5)
        alpha = random.randint(30, 120)
        c = accent + (alpha,)
        od.ellipse([x - size, y - size, x + size, y + size], fill=c)
    return Image.alpha_composite(img, overlay)


# ═══════════════════════════════════════════════════════════════════════
#  DISEÑOS DE SILUETAS CLÁSICAS
# ═══════════════════════════════════════════════════════════════════════

def _draw_obelisk(draw, cx, cy, size, color):
    """Obelisco monumental con detalles."""
    s = size
    hw = s * 0.12
    base_w = s * 0.20

    # Shadow
    shadow = [(c[0] * 0.3, c[1] * 0.3) for c in [
        (cx - hw * 0.6 + 4, cy - s * 0.44 + 4),
        (cx + 4, cy - s * 0.50 + 4),
        (cx + hw * 0.6 + 4, cy - s * 0.44 + 4),
        (cx + hw + 4, cy + s * 0.42 + 4),
        (cx - hw + 4, cy + s * 0.42 + 4),
    ]]
    # Main shaft
    shaft = [
        (cx - hw * 0.6, cy - s * 0.44),
        (cx, cy - s * 0.50),
        (cx + hw * 0.6, cy - s * 0.44),
        (cx + hw, cy + s * 0.42),
        (cx - hw, cy + s * 0.42),
    ]
    draw.polygon(shaft, fill=color)

    # Carved lines on shaft
    accent_dark = tuple(max(0, c - 40) for c in color)
    for i in range(1, 8):
        y_line = cy - s * 0.35 + i * s * 0.09
        x_left = cx - hw + (hw * 0.02 * i)
        x_right = cx + hw - (hw * 0.02 * i)
        draw.line([(x_left, y_line), (x_right, y_line)], fill=accent_dark, width=1)

    # Pyramidion highlight
    pyr = [
        (cx - hw * 0.3, cy - s * 0.44),
        (cx, cy - s * 0.50),
        (cx, cy - s * 0.35),
        (cx - hw * 0.3, cy - s * 0.35),
    ]
    highlight = tuple(min(255, c + 25) for c in color)
    draw.polygon(pyr, fill=highlight)

    # Bases
    draw.rectangle([cx - base_w, cy + s * 0.42, cx + base_w, cy + s * 0.46], fill=color)
    draw.rectangle([cx - base_w * 1.15, cy + s * 0.46, cx + base_w * 1.15, cy + s * 0.49], fill=color)
    draw.rectangle([cx - base_w * 1.3, cy + s * 0.49, cx + base_w * 1.3, cy + s * 0.52], fill=color)


def _draw_columns(draw, cx, cy, size, color):
    """Templo clásico con tres columnas y frontón."""
    s = size
    col_w = s * 0.05
    col_h = s * 0.50
    spacing = s * 0.22
    cap_h = s * 0.035
    base_h = s * 0.035
    beam_h = s * 0.045
    top_y = cy - s * 0.32

    highlight = tuple(min(255, c + 20) for c in color)

    for sign in (-1, 0, 1):
        x = cx + sign * spacing
        # Base
        draw.rectangle(
            [x - col_w * 1.5, top_y + col_h + cap_h,
             x + col_w * 1.5, top_y + col_h + cap_h + base_h],
            fill=color,
        )
        # Shaft
        draw.rectangle(
            [x - col_w, top_y + cap_h, x + col_w, top_y + col_h + cap_h],
            fill=color,
        )
        # Fluting (vertical lines on column)
        for f in range(-2, 3):
            fx = x + f * col_w * 0.35
            draw.line(
                [(fx, top_y + cap_h + 5), (fx, top_y + col_h + cap_h - 5)],
                fill=highlight, width=1,
            )
        # Capital
        draw.rectangle(
            [x - col_w * 1.6, top_y, x + col_w * 1.6, top_y + cap_h],
            fill=color,
        )

    # Arquitrabe
    left_edge = cx - spacing - col_w * 1.6
    right_edge = cx + spacing + col_w * 1.6
    draw.rectangle([left_edge, top_y - beam_h, right_edge, top_y], fill=color)

    # Frontón triangular
    tri = [
        (left_edge, top_y - beam_h),
        (cx, top_y - beam_h - s * 0.12),
        (right_edge, top_y - beam_h),
    ]
    draw.polygon(tri, fill=color)

    # Inner tympanum (slightly darker/lighter triangle)
    inset = s * 0.04
    tri_inner = [
        (left_edge + inset * 2, top_y - beam_h),
        (cx, top_y - beam_h - s * 0.12 + inset),
        (right_edge - inset * 2, top_y - beam_h),
    ]
    draw.polygon(tri_inner, fill=highlight)

    # Steps at bottom
    step_y = top_y + col_h + cap_h + base_h
    for i in range(3):
        sw = spacing + col_w * 1.5 + i * s * 0.04
        sh = s * 0.02
        draw.rectangle(
            [cx - sw, step_y + i * sh, cx + sw, step_y + (i + 1) * sh],
            fill=color,
        )


def _draw_bust(draw, cx, cy, size, color):
    """Busto clásico sobre pedestal con detalle."""
    s = size
    highlight = tuple(min(255, c + 20) for c in color)

    # Pedestal
    ped_w = s * 0.22
    ped_h = s * 0.14
    ped_top = cy + s * 0.20
    draw.rectangle([cx - ped_w, ped_top, cx + ped_w, ped_top + ped_h], fill=color)
    draw.rectangle([cx - ped_w * 1.15, ped_top + ped_h, cx + ped_w * 1.15, ped_top + ped_h + s * 0.035], fill=color)
    draw.rectangle([cx - ped_w * 1.3, ped_top + ped_h + s * 0.035, cx + ped_w * 1.3, ped_top + ped_h + s * 0.06], fill=color)

    # Plaque on pedestal
    plaque_m = s * 0.04
    draw.rectangle(
        [cx - ped_w + plaque_m, ped_top + plaque_m,
         cx + ped_w - plaque_m, ped_top + ped_h - plaque_m],
        outline=highlight, width=1,
    )

    # Shoulders
    sh_top = ped_top - s * 0.10
    shoulders = [
        (cx - s * 0.08, sh_top),
        (cx + s * 0.08, sh_top),
        (cx + s * 0.22, ped_top),
        (cx - s * 0.22, ped_top),
    ]
    draw.polygon(shoulders, fill=color)

    # Draping lines
    for i in range(3):
        dy = sh_top + i * s * 0.03 + s * 0.02
        draw.arc(
            [cx - s * 0.18 + i * s * 0.02, dy,
             cx + s * 0.18 - i * s * 0.02, dy + s * 0.04],
            start=0, end=180, fill=highlight, width=1,
        )

    # Neck
    neck_h = s * 0.07
    neck_w = s * 0.05
    draw.rectangle([cx - neck_w, sh_top - neck_h, cx + neck_w, sh_top], fill=color)

    # Head (ellipse)
    head_rx = s * 0.09
    head_ry = s * 0.11
    head_cy = sh_top - neck_h - head_ry * 0.80
    draw.ellipse(
        [cx - head_rx, head_cy - head_ry, cx + head_rx, head_cy + head_ry],
        fill=color,
    )

    # Hair suggestion
    draw.arc(
        [cx - head_rx * 1.1, head_cy - head_ry * 1.15,
         cx + head_rx * 1.1, head_cy - head_ry * 0.3],
        start=200, end=340, fill=highlight, width=2,
    )


def _draw_star_medal(draw, cx, cy, size, color):
    """Medalla ceremonial con estrella y anillo."""
    s = size * 0.40
    highlight = tuple(min(255, c + 30) for c in color)

    # Ribbon at top
    ribbon_w = s * 0.40
    ribbon_h = s * 0.80
    draw.polygon([
        (cx - ribbon_w, cy - s * 1.2),
        (cx - ribbon_w * 0.3, cy - s * 0.5),
        (cx, cy - s * 0.7),
        (cx + ribbon_w * 0.3, cy - s * 0.5),
        (cx + ribbon_w, cy - s * 1.2),
    ], fill=color)

    # Outer ring
    ring_r = s * 1.1
    ring_w = int(s * 0.12)
    draw.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r], fill=color)
    bg_approx = tuple(max(0, c - 60) for c in color)
    inner_ring = ring_r - ring_w
    draw.ellipse([cx - inner_ring, cy - inner_ring, cx + inner_ring, cy + inner_ring], fill=bg_approx)

    # Star
    points = 8
    inner_r = s * 0.42
    outer_r = s * 0.85
    star_pts = []
    for i in range(points * 2):
        angle = math.pi * i / points - math.pi / 2
        r = outer_r if i % 2 == 0 else inner_r
        star_pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    draw.polygon(star_pts, fill=color)

    # Inner circle with highlight
    cr = inner_r * 0.65
    draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=highlight)

    # Dot in center
    draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=bg_approx)


def _draw_laurel(draw, cx, cy, size, color):
    """Corona de laurel con cinta."""
    s = size * 0.40
    n_leaves = 16
    highlight = tuple(min(255, c + 15) for c in color)

    for side in (-1, 1):
        for i in range(n_leaves):
            frac = i / (n_leaves - 1)
            angle = -math.pi * 0.10 + frac * math.pi * 1.20
            px = cx + side * s * 0.72 * math.cos(angle)
            py = cy - s * 0.85 + s * 0.90 * math.sin(angle) * 0.9

            la = angle + side * math.pi * 0.28
            lw = s * 0.055
            ll = s * 0.15

            # Main leaf
            leaf_pts = []
            for t in range(16):
                ta = 2 * math.pi * t / 16
                lx = ll * math.cos(ta)
                ly = lw * math.sin(ta)
                rx = lx * math.cos(la) - ly * math.sin(la) + px
                ry = lx * math.sin(la) + ly * math.cos(la) + py
                leaf_pts.append((rx, ry))
            draw.polygon(leaf_pts, fill=color)

            # Midrib (center line of leaf)
            tip_x = px + ll * 0.7 * math.cos(la)
            tip_y = py + ll * 0.7 * math.sin(la)
            draw.line([(px, py), (tip_x, tip_y)], fill=highlight, width=1)

        # Branch/stem
        for i in range(n_leaves - 1):
            frac1 = i / (n_leaves - 1)
            frac2 = (i + 1) / (n_leaves - 1)
            a1 = -math.pi * 0.10 + frac1 * math.pi * 1.20
            a2 = -math.pi * 0.10 + frac2 * math.pi * 1.20
            p1 = (cx + side * s * 0.72 * math.cos(a1),
                  cy - s * 0.85 + s * 0.90 * math.sin(a1) * 0.9)
            p2 = (cx + side * s * 0.72 * math.cos(a2),
                  cy - s * 0.85 + s * 0.90 * math.sin(a2) * 0.9)
            draw.line([p1, p2], fill=highlight, width=2)

    # Bottom ribbon crossing
    rw = max(4, int(s * 0.10))
    draw.line([(cx - s * 0.15, cy + s * 0.55), (cx + s * 0.15, cy + s * 0.70)], fill=color, width=rw)
    draw.line([(cx + s * 0.15, cy + s * 0.55), (cx - s * 0.15, cy + s * 0.70)], fill=color, width=rw)
    # Ribbon ends
    draw.polygon([
        (cx - s * 0.20, cy + s * 0.70),
        (cx - s * 0.10, cy + s * 0.70),
        (cx - s * 0.15, cy + s * 0.85),
    ], fill=color)
    draw.polygon([
        (cx + s * 0.10, cy + s * 0.70),
        (cx + s * 0.20, cy + s * 0.70),
        (cx + s * 0.15, cy + s * 0.85),
    ], fill=color)


def _draw_shield(draw, cx, cy, size, color):
    """Escudo heráldico con ornamento."""
    s = size * 0.42
    highlight = tuple(min(255, c + 20) for c in color)

    # Shield shape
    pts = []
    pts.append((cx - s * 0.85, cy - s * 0.75))
    pts.append((cx + s * 0.85, cy - s * 0.75))
    steps = 16
    for i in range(steps):
        frac = i / (steps - 1)
        x = cx + s * 0.85 * math.cos(frac * math.pi * 0.5)
        y = cy - s * 0.75 + s * 1.65 * frac
        pts.append((x, y))
    pts.append((cx, cy + s * 0.95))
    for i in range(steps):
        frac = i / (steps - 1)
        x = cx - s * 0.85 * math.cos((1 - frac) * math.pi * 0.5)
        y = cy + s * 0.95 - s * 1.65 * frac
        pts.append((x, y))
    draw.polygon(pts, fill=color)

    # Inner border
    inner_pts = []
    m = 0.12
    inner_pts.append((cx - s * (0.85 - m), cy - s * (0.75 - m)))
    inner_pts.append((cx + s * (0.85 - m), cy - s * (0.75 - m)))
    for i in range(steps):
        frac = i / (steps - 1)
        x = cx + s * (0.85 - m) * math.cos(frac * math.pi * 0.5)
        y = cy - s * (0.75 - m) + s * (1.65 - m * 2) * frac
        inner_pts.append((x, y))
    inner_pts.append((cx, cy + s * (0.95 - m)))
    for i in range(steps):
        frac = i / (steps - 1)
        x = cx - s * (0.85 - m) * math.cos((1 - frac) * math.pi * 0.5)
        y = cy + s * (0.95 - m) - s * (1.65 - m * 2) * frac
        inner_pts.append((x, y))
    draw.polygon(inner_pts, outline=highlight, width=2)

    # Cross
    bg_approx = tuple(max(0, c - 50) for c in color)
    cross_w = s * 0.07
    draw.rectangle([cx - cross_w, cy - s * 0.45, cx + cross_w, cy + s * 0.35], fill=bg_approx)
    draw.rectangle([cx - s * 0.35, cy - cross_w, cx + s * 0.35, cy + cross_w], fill=bg_approx)

    # 4 dots in quadrants
    dot_r = s * 0.04
    for dx, dy in [(-0.18, -0.25), (0.18, -0.25), (-0.18, 0.15), (0.18, 0.15)]:
        draw.ellipse([cx + s * dx - dot_r, cy + s * dy - dot_r,
                      cx + s * dx + dot_r, cy + s * dy + dot_r], fill=bg_approx)


def _draw_sword(draw, cx, cy, size, color):
    """Espada vertical con guardamano."""
    s = size
    highlight = tuple(min(255, c + 25) for c in color)

    blade_w = s * 0.03
    blade_h = s * 0.55

    # Blade
    blade = [
        (cx - blade_w, cy - blade_h * 0.5),
        (cx, cy - blade_h * 0.6),  # tip
        (cx + blade_w, cy - blade_h * 0.5),
        (cx + blade_w * 0.8, cy + blade_h * 0.2),
        (cx - blade_w * 0.8, cy + blade_h * 0.2),
    ]
    draw.polygon(blade, fill=color)

    # Fuller (center line)
    draw.line([(cx, cy - blade_h * 0.50), (cx, cy + blade_h * 0.15)], fill=highlight, width=1)

    # Guard (cross piece)
    guard_w = s * 0.18
    guard_h = s * 0.025
    gy = cy + blade_h * 0.2
    draw.ellipse([cx - guard_w, gy - guard_h, cx + guard_w, gy + guard_h], fill=color)
    # Guard ends (pommel decorations)
    for sign in (-1, 1):
        gx = cx + sign * guard_w * 0.9
        draw.ellipse([gx - s * 0.02, gy - s * 0.02, gx + s * 0.02, gy + s * 0.02], fill=highlight)

    # Grip
    grip_w = s * 0.025
    grip_h = s * 0.12
    draw.rectangle([cx - grip_w, gy, cx + grip_w, gy + grip_h], fill=color)
    # Grip wrapping
    for i in range(5):
        wy = gy + i * grip_h * 0.2 + grip_h * 0.05
        draw.line([(cx - grip_w, wy), (cx + grip_w, wy)], fill=highlight, width=1)

    # Pommel
    pommel_r = s * 0.04
    draw.ellipse([cx - pommel_r, gy + grip_h - pommel_r * 0.3,
                  cx + pommel_r, gy + grip_h + pommel_r * 1.7], fill=color)
    draw.ellipse([cx - pommel_r * 0.4, gy + grip_h + pommel_r * 0.3,
                  cx + pommel_r * 0.4, gy + grip_h + pommel_r * 1.1], fill=highlight)


SILHOUETTES = [
    ("Obelisco", _draw_obelisk),
    ("Templo Clásico", _draw_columns),
    ("Busto Imperial", _draw_bust),
    ("Medalla de Honor", _draw_star_medal),
    ("Corona de Laurel", _draw_laurel),
    ("Escudo Heráldico", _draw_shield),
    ("Espada Ceremonial", _draw_sword),
]


# ═══════════════════════════════════════════════════════════════════════
#  ELEMENTOS DECORATIVOS
# ═══════════════════════════════════════════════════════════════════════

def _draw_ornamental_border(draw, w, h, color, accent2):
    """Borde triple con esquinas ornamentales y detalles."""
    m1 = 16
    m2 = 28
    m3 = 36

    draw.rectangle([m1, m1, w - m1, h - m1], outline=color, width=2)
    draw.rectangle([m2, m2, w - m2, h - m2], outline=color, width=1)
    draw.rectangle([m3, m3, w - m3, h - m3], outline=color, width=1)

    # Corner ornaments (L-shaped brackets)
    bracket = 30
    bw = 3
    for x, sx in [(m1, 1), (w - m1, -1)]:
        for y, sy in [(m1, 1), (h - m1, -1)]:
            # Diamond
            dm = 10
            diamond = [(x, y - dm), (x + dm, y), (x, y + dm), (x - dm, y)]
            draw.polygon(diamond, fill=accent2)
            # Inner dot
            draw.ellipse([x - 3, y - 3, x + 3, y + 3], fill=color)

    # Mid-edge flourishes (small circles on each side midpoint)
    for pos in [(w // 2, m1), (w // 2, h - m1), (m1, h // 2), (w - m1, h // 2)]:
        draw.ellipse([pos[0] - 5, pos[1] - 5, pos[0] + 5, pos[1] + 5], fill=accent2)
        draw.ellipse([pos[0] - 2, pos[1] - 2, pos[0] + 2, pos[1] + 2], fill=color)


def _draw_ornamental_divider(draw, cx, y, length, color, accent2):
    """Separador decorativo con filigranas."""
    half = length // 2

    # Center diamond
    dm = 7
    draw.polygon([(cx, y - dm), (cx + dm, y), (cx, y + dm), (cx - dm, y)], fill=accent2)
    draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3] if False else [cx - 2, y - 2, cx + 2, y + 2], fill=color)

    # Lines emanating from center
    draw.line([(cx - dm - 4, y), (cx - half, y)], fill=color, width=2)
    draw.line([(cx + dm + 4, y), (cx + half, y)], fill=color, width=2)

    # End flourishes
    for sign in (-1, 1):
        ex = cx + sign * half
        draw.ellipse([ex - 3, y - 3, ex + 3, y + 3], fill=accent2)

    # Small dots along the line
    for i in range(1, 4):
        for sign in (-1, 1):
            dx = cx + sign * (dm + 4 + i * (half - dm - 4) // 4)
            draw.ellipse([dx - 1, y - 1, dx + 1, y + 1], fill=accent2)


def _draw_stars_row(draw, cx, y, color, accent2, n=5, spacing=24):
    """Fila de estrellas decorativas de 4 puntas."""
    for i in range(n):
        sx = cx + (i - n // 2) * spacing
        sz = 7 if i == n // 2 else 5
        c = accent2 if i == n // 2 else color
        _draw_4point_star(draw, sx, y, sz, c)


def _draw_4point_star(draw, cx, cy, size, color):
    """Estrella de 4 puntas elegante."""
    pts = [
        (cx, cy - size), (cx + size * 0.25, cy - size * 0.25),
        (cx + size, cy), (cx + size * 0.25, cy + size * 0.25),
        (cx, cy + size), (cx - size * 0.25, cy + size * 0.25),
        (cx - size, cy), (cx - size * 0.25, cy - size * 0.25),
    ]
    draw.polygon(pts, fill=color)


def _centered_text(draw, y, text, font, fill):
    """Dibuja texto centrado horizontalmente. Devuelve el bbox."""
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    x = (WIDTH - tw) // 2
    draw.text((x, y), text, fill=fill, font=font)
    return bbox


# ═══════════════════════════════════════════════════════════════════════
#  GENERADOR PRINCIPAL
# ═══════════════════════════════════════════════════════════════════════

def generate_tribute(name, date_from, date_to, output_path=None):
    """
    Genera una tarjeta conmemorativa PNG.

    Args:
        name:        Nombre completo del analista.
        date_from:   Fecha de inicio (texto libre, e.g. "enero 2024").
        date_to:     Fecha de fin (texto libre, e.g. "marzo 2026").
        output_path: Ruta de salida. Si None, se guarda en tributes/.

    Returns:
        Ruta del archivo generado.
    """
    scheme = random.choice(SCHEMES)
    sil_name, sil_fn = random.choice(SILHOUETTES)
    quote = random.choice(QUOTES)

    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 255))

    accent = scheme["accent"]
    accent2 = scheme["accent2"]
    text_c = scheme["text"]
    sil_c = scheme["sil"]

    # ── Fondo: degradado + textura + viñeta ───────────────────────────
    _draw_gradient_bg(img, scheme["bg1"], scheme["bg2"])
    img = _draw_texture(img, accent, intensity=8)
    img = _draw_vignette(img, strength=90)
    img = _draw_particles(img, accent, count=40)

    draw = ImageDraw.Draw(img)

    # ── Borde ornamental ──────────────────────────────────────────────
    _draw_ornamental_border(draw, WIDTH, HEIGHT, accent, accent2)

    # ── Fuentes ───────────────────────────────────────────────────────
    font_header = _load_font(16, bold=True)
    font_title = _load_font(32, bold=True)
    font_name = _load_font(44, bold=True)
    font_date = _load_font(22)
    font_quote = _load_font(19)
    font_label = _load_font(14)
    font_footer = _load_font(15)

    # ── Encabezado ────────────────────────────────────────────────────
    y = 55
    _draw_stars_row(draw, WIDTH // 2, y, accent, accent2, n=7, spacing=20)

    y = 75
    _centered_text(draw, y, "HONORIS  CAUSA", font_title, accent2)

    y = 118
    _draw_ornamental_divider(draw, WIDTH // 2, y, 420, accent, accent2)

    # ── Subtítulo ─────────────────────────────────────────────────────
    y = 140
    _centered_text(draw, y, "En reconocimiento a su servicio y dedicación", font_label, text_c)

    # ── Glow detrás de silueta ────────────────────────────────────────
    sil_cy = 405
    sil_size = 370

    glow = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for r in range(120, 0, -2):
        alpha = int(18 * (1 - r / 120))
        gd.ellipse(
            [WIDTH // 2 - r * 2.2, sil_cy - r * 2.2,
             WIDTH // 2 + r * 2.2, sil_cy + r * 2.2],
            fill=sil_c + (alpha,),
        )
    img = Image.alpha_composite(img, glow)
    draw = ImageDraw.Draw(img)

    # ── Silueta central ───────────────────────────────────────────────
    sil_fn(draw, WIDTH // 2, sil_cy, sil_size, sil_c)

    # ── "Se otorga a" ─────────────────────────────────────────────────
    y = 640
    _draw_ornamental_divider(draw, WIDTH // 2, y, 380, accent, accent2)

    y = 665
    _centered_text(draw, y, "Se otorga a", font_label, accent)

    # ── Nombre ────────────────────────────────────────────────────────
    name_y = 700
    name_upper = name.upper()
    _centered_text(draw, name_y, name_upper, font_name, text_c)

    # ── Línea bajo nombre ─────────────────────────────────────────────
    bbox = draw.textbbox((0, 0), name_upper, font=font_name)
    nw = bbox[2] - bbox[0]
    name_x = (WIDTH - nw) // 2
    line_y = name_y + (bbox[3] - bbox[1]) + 8
    draw.line([(name_x, line_y), (name_x + nw, line_y)], fill=accent, width=1)

    # ── Fecha de servicio ─────────────────────────────────────────────
    date_y = line_y + 25
    _centered_text(draw, date_y, "Periodo de servicio", font_label, accent)

    date_y2 = date_y + 28
    date_text = f"{date_from}  ·  {date_to}"
    _centered_text(draw, date_y2, date_text, font_date, accent2)

    # ── Separador ─────────────────────────────────────────────────────
    sep_y = date_y2 + 50
    _draw_ornamental_divider(draw, WIDTH // 2, sep_y, 280, accent, accent2)

    # ── Cita ──────────────────────────────────────────────────────────
    quote_y = sep_y + 25
    quote_display = f"« {quote} »"
    _centered_text(draw, quote_y, quote_display, font_quote, text_c)

    # ── Tipo de monumento ─────────────────────────────────────────────
    mon_y = quote_y + 40
    _centered_text(draw, mon_y, f"— {sil_name} —", font_label, accent)

    # ── Footer ────────────────────────────────────────────────────────
    footer_y = HEIGHT - 95
    _draw_ornamental_divider(draw, WIDTH // 2, footer_y - 15, 320, accent, accent2)

    _draw_stars_row(draw, WIDTH // 2, footer_y + 10, accent, accent2, n=3, spacing=35)

    _centered_text(draw, footer_y + 30, "OneseQ  ·  Security Operations Center", font_footer, text_c)

    # ── Guardar ───────────────────────────────────────────────────────
    if output_path is None:
        safe = name.strip().replace(" ", "_").lower()
        output_path = os.path.join("tributes", f"{safe}_tribute.png")

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

    final = Image.new("RGB", img.size, (0, 0, 0))
    final.paste(img, mask=img.split()[3])
    final.save(output_path, "PNG", optimize=True)

    print(f"✦ Tributo generado: {output_path}")
    print(f"  Diseño: {sil_name} | Cita: {quote}")
    return output_path


# ═══════════════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("Uso: python tribute.py \"Nombre Apellido\" \"enero 2024\" \"marzo 2026\"")
        print()
        print("Ejemplo:")
        print("  python tribute.py \"Luis Albarrán\" \"septiembre 2023\" \"marzo 2026\"")
        sys.exit(1)

    name_arg = sys.argv[1]
    from_arg = sys.argv[2]
    to_arg = sys.argv[3]
    out_arg = sys.argv[4] if len(sys.argv) > 4 else None

    generate_tribute(name_arg, from_arg, to_arg, out_arg)
