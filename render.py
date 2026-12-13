"""
render.py — devotional reel video banane wala engine.

Output: 1080x1920 (9:16), 30fps, H.264 MP4 — Instagram Reels ke specs ke hisaab se.

Har reel mein:
  - Bhagwan ki photo pe slow zoom/pan (Ken Burns) — portrait photo full-screen,
    landscape/square photo ek sunehre frame (card) mein, peeche blur background
  - Photo na ho to: ghoomta hua mandala + bada "ॐ" (generative style)
  - Sunehri roshni (glow) jo dheere-dheere saans leti hai
  - Upar uthte diye jaise chamakte kan (particles)
  - Upar mantra (Devanagari), neeche chhoti line (jaise "रोज़ भक्ति के लिए फ़ॉलो करें")
  - Shuru/aakhir mein fade

Audio: by default ek khamosh (silent) track lagta hai — gaana Instagram library se
attach hota hai. "mp3" mode mein tumhari MP3 ka hissa video mein jud jaata hai.

--- v2 upgrade (video-craft skill ke rules se) -------------------------------------
  * Role-based easing: aana = expo/power4 out (lambi tail), jaana = power3 in (chhota),
    camera = sine in-out. Zoom ab log-interpolation (har frame barabar multiple).
  * Hook: mantra pehle frame se dikhta hai (floor 50%) aur ~0.75 s mein expo-out se
    upar uthta hai (slide-up). Neeche wali line thodi der baad (stagger).
  * Pattern interrupt: har ~2-4 s (anuniform) halka punch-in + roshni ka flash + kano
    ka burst. Gaana ho to BPM/beat se snap hota hai (estimate_beats). Calm mood mein
    bahut halka aur kam.
  * Seamless loop (theme["loop"], default True): aakhri frame == pehla frame
    (zoom/pan cosine cycle, mandala 3.75 deg ke multiple, glow aur kan integer cycles).
  * Color: halka S-curve + garam grade + bloom (theme["grade"], theme["bloom"]).
    Film grain ffmpeg mein jodta hai (frame ke andar nahi) — theme["grain"] (default 2; 0 = band).
  * Audio: loudnorm (~ -14 LUFS), optional soft bell SFX (theme["sfx"]=True).
  * QA: qa_report(mp4) (loudness, black frames, loop error) aur contact_sheet().
  * v3 (motion): beat-punch band (theme["hits"] default False). Ab MoviePic jaisa organic
    camera: dheema push + anuniform (par loop-safe) drift, halka rotation aur saans jaisa
    zoom; subject aur background alag speed pe (halka parallax, theme["depth"]); ghoomti
    sunehri light-leak (theme["leak"]). theme["organic"]=False se purana motion.
  Purane arguments aur theme keys waise hi kaam karte hain. theme["loop"]=False,
  theme["grade"]=0, theme["bloom"]=0, theme["grain"]=0 se purana look wapas.
"""
from __future__ import annotations

import math
import os
import random
import shutil
import subprocess
import tempfile
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, features

try:                       # v4: "living photo" — sirf kapde/baal hawa mein (windfx.py, OpenCV chahiye)
    import windfx as _windfx
except Exception:          # noqa: BLE001  (opencv na ho to purana motion chalega)
    _windfx = None

W, H = 1080, 1920
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(BASE_DIR, "assets", "fonts")
FONT_TITLE = os.path.join(FONT_DIR, "YatraOne-Regular.ttf")
FONT_BODY = os.path.join(FONT_DIR, "TiroDevanagariHindi-Regular.ttf")
PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")

HAS_RAQM = features.check_feature("raqm")

# Text ki jagah (Instagram ka UI upar ~150px aur neeche ~400px dhak leta hai)
TOP_TEXT_Y = 270      # upar wale mantra ka center
BOTTOM_TEXT_Y = 1455  # neeche wali line ka center
CARD_CENTER_Y = 905   # landscape/square photo ke frame ka center
CARD_MAX_H = 1000


# ============================================================ helpers
def hex_rgb(value) -> tuple[int, int, int]:
    if isinstance(value, (tuple, list)):
        return tuple(int(v) for v in value[:3])
    v = value.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))


def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    layout = ImageFont.Layout.RAQM if HAS_RAQM else ImageFont.Layout.BASIC
    return ImageFont.truetype(path, size, layout_engine=layout)


def _text_w(font, text: str) -> int:
    l, _, r, _ = font.getbbox(text)
    return r - l


def _ease(u: float) -> float:
    """sine in-out — camera/move ke liye."""
    u = min(max(u, 0.0), 1.0)
    return 0.5 - 0.5 * math.cos(math.pi * u)


def _ease_out(u: float) -> float:
    """power4 out — cheez aati hai: shuru mein tez, lambi naram tail."""
    u = min(max(u, 0.0), 1.0)
    return 1.0 - (1.0 - u) ** 4


def _ease_in(u: float) -> float:
    """power3 in — cheez jaati hai: dheere shuru, tez nikal."""
    u = min(max(u, 0.0), 1.0)
    return u ** 3


LOOP_STEP_DEG = 3.75   # mandala ki rings (12/16/24/32 + 48 dots) 3.75 deg ke multiple pe khud jaisi dikhti hain
TEXT_FLOOR = 0.5       # loop mein hook text kabhi 50% se kam nahi (cover frame pe bhi dikhe)
TEXT_RISE = 22         # text itne pixel neeche se upar uthta hai


_GRID = None


def _grid():
    global _GRID
    if _GRID is None:
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        _GRID = (xx, yy)
    return _GRID


def _radial(cx, cy, rx, ry) -> np.ndarray:
    xx, yy = _grid()
    return np.exp(-(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2)).astype(np.float32)


def _vignette(strength: float = 1.0, bands: bool = True) -> np.ndarray:
    xx, yy = _grid()
    r = np.sqrt(((xx - W / 2) / (W * 0.78)) ** 2 + ((yy - H / 2) / (H * 0.62)) ** 2)
    s = np.clip((r - 0.55) / 0.75, 0, 1)
    v = 1.0 - 0.62 * strength * (s * s * (3 - 2 * s))
    # text padhne layak rahe isliye upar/neeche halki dark band
    top = 1.0 - 0.42 * np.clip(1.0 - yy / 560.0, 0, 1) ** 1.6
    bot = 1.0 - 0.50 * np.clip((yy - 1250.0) / 670.0, 0, 1) ** 1.4
    if not bands:               # text nahi hai to upar/neeche andhera nahi
        return v.astype(np.float32)
    return (v * top * bot).astype(np.float32)


# ============================================================ text layers
class TextLayer:
    """Pre-rendered text: sunehra gradient + dark outline + bahar glow."""

    def __init__(self, text: str, font_path: str, max_size: int, min_size: int,
                 center_y: int, fill_top=(255, 236, 170), fill_bottom=(240, 170, 60),
                 glow=(255, 150, 40), glow_strength=0.85, max_width=940,
                 two_line_max: int | None = None, two_line_shift: int = 0):
        text = " ".join(text.split())
        words = text.split(" ")
        size, lines, font = max_size, [text], _font(font_path, max_size)
        for size in range(max_size, min_size - 1, -4):
            font = _font(font_path, size)
            lines = [text]
            if _text_w(font, text) > max_width and len(words) > 1:
                best = None
                for i in range(1, len(words)):
                    a, b = " ".join(words[:i]), " ".join(words[i:])
                    m = max(_text_w(font, a), _text_w(font, b))
                    if best is None or m < best[0]:
                        best = (m, [a, b])
                lines = best[1]
            if len(lines) > 1 and two_line_max and size > two_line_max:
                continue  # do line wala text thoda chhota (upar jagah kam hai)
            if max(_text_w(font, ln) for ln in lines) <= max_width:
                break
        if len(lines) > 1:
            center_y += two_line_shift

        line_h = int(size * 1.32)
        widest = max(_text_w(font, ln) for ln in lines)
        pad = max(10, min(int(size * 0.55), (W - widest) // 2))
        tw = min(W, widest + 2 * pad)
        th = line_h * len(lines) + 2 * pad
        mask = Image.new("L", (tw, th), 0)
        d = ImageDraw.Draw(mask)
        for i, ln in enumerate(lines):
            d.text((tw / 2, pad + line_h * (i + 0.5)), ln, font=font, fill=255, anchor="mm")

        m = np.asarray(mask, dtype=np.float32) / 255.0
        outline_px = max(3, min(size // 22, 7)) * 2 + 1
        outline = np.asarray(mask.filter(ImageFilter.MaxFilter(outline_px)), dtype=np.float32) / 255.0
        glow_m = np.asarray(mask.filter(ImageFilter.GaussianBlur(max(6, size * 0.2))), dtype=np.float32) / 255.0
        glow_m = np.clip(glow_m * 1.6, 0, 1) * glow_strength
        # text ke peeche halki parchhai — chamkili/safed photo pe bhi akshar saaf padhe jaayein
        shade = mask.filter(ImageFilter.MaxFilter(max(3, (size // 6) | 1))).filter(ImageFilter.GaussianBlur(max(8, size * 0.45)))
        self.shade = np.clip(np.asarray(shade, dtype=np.float32) / 255.0 * 1.4, 0, 1) * 0.6

        grad = np.linspace(0, 1, th, dtype=np.float32)[:, None, None]
        fill = np.array(fill_top, np.float32) * (1 - grad) + np.array(fill_bottom, np.float32) * grad
        fill = np.broadcast_to(fill, (th, tw, 3))
        dark = np.array((45, 12, 4), np.float32)
        glow_c = np.array(glow, np.float32)

        # parat-dar-parat: glow -> outline -> text
        a_glow = glow_m * 0.75
        rgb = glow_c * a_glow[..., None]
        alpha = a_glow.copy()
        a_out = outline * 0.85
        rgb = rgb * (1 - a_out[..., None]) + dark * a_out[..., None]
        alpha = alpha * (1 - a_out) + a_out
        rgb = rgb * (1 - m[..., None]) + fill * m[..., None]
        alpha = alpha * (1 - m) + m

        self.premult = rgb.astype(np.float32)   # already alpha-weighted
        self.alpha = alpha.astype(np.float32)
        self.x = (W - tw) // 2
        self.y = int(center_y - th / 2)
        self.w, self.h = tw, th
        self.inner_top = self.y + pad              # asli akshar yahan se...
        self.inner_bottom = self.y + th - pad      # ...yahan tak
        self.size = size
        self.lines = lines

    def composite(self, frame: np.ndarray, strength: float, dy: int = 0):
        if strength <= 0:
            return
        oy = self.y + int(dy)
        y0, x0 = max(0, oy), max(0, self.x)
        y1, x1 = min(H, oy + self.h), min(W, self.x + self.w)
        if y1 <= y0 or x1 <= x0:
            return
        sy, sx = y0 - oy, x0 - self.x
        a = self.alpha[sy:sy + (y1 - y0), sx:sx + (x1 - x0)] * strength
        p = self.premult[sy:sy + (y1 - y0), sx:sx + (x1 - x0)] * strength
        reg = frame[y0:y1, x0:x1]
        sh = self.shade[sy:sy + (y1 - y0), sx:sx + (x1 - x0)] * strength
        reg *= (1 - sh)[..., None]
        reg *= (1 - a)[..., None]
        reg += p


# ============================================================ particles
class Particles:
    """Upar uthte chamakte kan (diye ki chingari jaise)."""

    def __init__(self, rng: random.Random, colors, count=70, strength=1.0, speed_mult=1.0,
                 loop_T: float | None = None):
        self.sprites = {}
        for r in (2, 3, 4, 6, 9):
            s = r * 6 + 1
            c = s // 2
            yy, xx = np.mgrid[0:s, 0:s].astype(np.float32)
            dd = np.sqrt((xx - c) ** 2 + (yy - c) ** 2)
            g = np.exp(-(dd / r) ** 2 * 1.6) + 0.35 * np.exp(-(dd / (r * 2.2)) ** 2)
            self.sprites[r] = (g / g.max()).astype(np.float32)
        cols = [np.array(hex_rgb(c), np.float32) for c in colors]
        self.p = []
        for _ in range(count):
            self.p.append(dict(
                x0=rng.uniform(0, W), y0=rng.uniform(0, H + 80),
                speed=rng.uniform(35, 120) * speed_mult, amp=rng.uniform(8, 42),
                freq=rng.uniform(0.08, 0.32), tw=rng.uniform(0.5, 1.7),
                ph=rng.uniform(0, 6.283), ph2=rng.uniform(0, 6.283),
                inten=rng.uniform(0.35, 1.0) * strength,
                r=rng.choices([2, 3, 4, 6, 9], weights=[30, 30, 20, 12, 5])[0],
                col=rng.choice(cols),
            ))
        if loop_T:
            # seamless loop: har kan ka path T second mein poore integer cycles karta hai
            span = H + 80
            for q in self.p:
                k = max(1, round(q["speed"] * loop_T / span))
                q["speed"] = k * span / loop_T
                q["freq"] = max(1, round(q["freq"] * loop_T)) / loop_T
                q["tw"] = max(1, round(q["tw"] * loop_T)) / loop_T

    def draw(self, frame: np.ndarray, t: float, boost: float = 0.0):
        gain = 1.0 + boost
        for q in self.p:
            spr = self.sprites[q["r"]]
            s = spr.shape[0]
            y = (q["y0"] - q["speed"] * t) % (H + 80) - 40
            x = q["x0"] + q["amp"] * math.sin(6.283 * q["freq"] * t + q["ph"])
            b = q["inten"] * (0.55 + 0.45 * math.sin(6.283 * q["tw"] * t + q["ph2"])) * gain
            ix, iy = int(x) - s // 2, int(y) - s // 2
            x0, y0 = max(0, ix), max(0, iy)
            x1, y1 = min(W, ix + s), min(H, iy + s)
            if x1 <= x0 or y1 <= y0:
                continue
            sub = spr[y0 - iy:y1 - iy, x0 - ix:x1 - ix]
            frame[y0:y1, x0:x1] += sub[..., None] * (q["col"] * b)


# ============================================================ backgrounds
def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    return ImageOps.fit(img, (w, h), method=Image.LANCZOS, centering=(0.5, 0.45))


def _rounded_mask(w, h, r) -> Image.Image:
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=255)
    return m


class KenBurns:
    """Photo ke andar dheere zoom + pan (subpixel smooth)."""

    def __init__(self, img: Image.Image, out_w: int, out_h: int, rng: random.Random, zoom=0.13,
                 loop: bool = False, orng: random.Random | None = None, depth: bool = False):
        aspect = out_w / out_h
        iw, ih = img.size
        if iw / ih > aspect:
            win_h, win_w = ih, ih * aspect
        else:
            win_w, win_h = iw, iw / aspect
        # source ko itna chhota karo ki max zoom pe ~1:1 pixel ho (fast + sharp)
        scale = min(1.0, (out_w * (1 + zoom) * 1.05) / win_w)
        if scale < 1.0:
            img = img.resize((max(1, int(iw * scale)), max(1, int(ih * scale))), Image.LANCZOS)
            iw, ih = img.size
            win_w, win_h = win_w * scale, win_h * scale
        self.img, self.out = img, (out_w, out_h)
        self.iw, self.ih, self.win_w, self.win_h = iw, ih, win_w, win_h
        zin = rng.random() < 0.6
        self.loop = loop
        self.zoom = zoom
        self.z0, self.z1 = (1.0, 1.0 + zoom) if zin else (1.0 + zoom, 1.0)
        # pan: thoda sa kisi disha mein (chehra beech mein rahe isliye halka)
        self.p0 = (rng.uniform(-0.25, 0.25), rng.uniform(-0.35, 0.05))
        self.p1 = (rng.uniform(-0.25, 0.25), rng.uniform(-0.35, 0.05))
        # --- v3: organic (insaani) camera — alag Random se, taaki purana seed behaviour na toote
        self.org = None
        self.depth_mask = None
        if orng is not None:
            ph = lambda: orng.uniform(0, 2 * math.pi)  # noqa: E731
            self.org = dict(
                kx=(2, 3, 5), ax=(0.55, 0.30, 0.15), phx=[ph() for _ in range(3)],
                ky=(3, 2, 4), ay=(0.50, 0.30, 0.20), phy=[ph() for _ in range(3)],
                kr=(3, 5), phr=[ph(), ph()], kz=4, phz=ph(),
                amp_x=orng.uniform(0.016, 0.024), amp_y=orng.uniform(0.010, 0.016),
                amp_r=orng.uniform(0.40, 0.65), amp_z=orng.uniform(0.004, 0.008))
            self.margin = 1.018      # rotation/drift ke liye extra overscan (kone khaali na dikhein)
            if depth:
                mw, mh = 270, 480
                yy, xx = np.mgrid[0:mh, 0:mw].astype(np.float32)
                r = np.sqrt(((xx / mw - 0.5) / 0.34) ** 2 + ((yy / mh - 0.44) / 0.42) ** 2)
                t = np.clip((r - 0.55) / 0.6, 0, 1)
                m = 1.0 - t * t * (3 - 2 * t)                    # subject = andar, background = bahar (naram kinara)
                self.depth_mask = Image.fromarray((m * 255).astype(np.uint8))
                self.mask_scale = (mw / self.iw, mh / self.ih)

    def _aff(self, cx, cy, s, th, ow, oh, k=(1.0, 1.0)):
        c, sn = math.cos(th), math.sin(th)
        a, b = s * c, -s * sn
        d, e = s * sn, s * c
        cc = cx - (a * ow / 2 + b * oh / 2)
        ff = cy - (d * ow / 2 + e * oh / 2)
        return (a * k[0], b * k[0], cc * k[0], d * k[1], e * k[1], ff * k[1])

    def frame(self, u: float, punch: float = 0.0) -> np.ndarray:
        if self.loop:
            # cosine cycle: u=0 aur u=1 pe bilkul same frame (seamless loop)
            e = 0.5 - 0.5 * math.cos(2 * math.pi * u)
            z = (1.0 + self.zoom) ** e if self.z0 < self.z1 else (1.0 + self.zoom) ** (1.0 - e)
        else:
            e = _ease(u)
            z = self.z0 * (self.z1 / self.z0) ** e      # log interpolation: har frame same multiple
        z *= 1.0 + punch
        ox = oy = th = 0.0
        if self.org:
            o = self.org
            tau = 2 * math.pi
            ox = o["amp_x"] * sum(a * math.sin(tau * k * u + p) for a, k, p in zip(o["ax"], o["kx"], o["phx"]))
            oy = o["amp_y"] * sum(a * math.sin(tau * k * u + p) for a, k, p in zip(o["ay"], o["ky"], o["phy"]))
            th = math.radians(o["amp_r"] * (0.6 * math.sin(tau * o["kr"][0] * u + o["phr"][0])
                                            + 0.4 * math.sin(tau * o["kr"][1] * u + o["phr"][1])))
            z *= self.margin * (1.0 + o["amp_z"] * math.sin(tau * o["kz"] * u + o["phz"]))
        ww, wh = self.win_w / z, self.win_h / z
        pe = e if not self.loop else (0.5 - 0.5 * math.cos(2 * math.pi * u))
        px = self.p0[0] + (self.p1[0] - self.p0[0]) * pe
        py = self.p0[1] + (self.p1[1] - self.p0[1]) * pe
        cx = self.iw / 2 + px * (self.iw - ww) / 2 + ox * ww
        cy = self.ih / 2 + py * (self.ih - wh) / 2 + oy * wh
        cx = min(max(cx, ww / 2), self.iw - ww / 2)
        cy = min(max(cy, wh / 2), self.ih - wh / 2)
        ow, oh = self.out
        if not self.org:     # purana (v1/v2) motion — bilkul waisa hi
            data = (ww / ow, 0, cx - ww / 2, 0, wh / oh, cy - wh / 2)
            im = self.img.transform(self.out, Image.AFFINE, data, resample=Image.BILINEAR)
            return np.asarray(im, dtype=np.float32)
        s = ww / ow
        fg = self.img.transform(self.out, Image.AFFINE, self._aff(cx, cy, s, th, ow, oh), resample=Image.BILINEAR)
        if self.depth_mask is None:
            return np.asarray(fg, dtype=np.float32)
        # background: zyada zoom + zyada hilna (parallax) — subject kam hilta hai
        zb = 1.045
        wwb, whb = ww / zb, wh / zb
        cxb = self.iw / 2 + px * 1.8 * (self.iw - wwb) / 2 + ox * 2.0 * wwb
        cyb = self.ih / 2 + py * 1.8 * (self.ih - whb) / 2 + oy * 2.0 * whb
        cxb = min(max(cxb, wwb / 2), self.iw - wwb / 2)
        cyb = min(max(cyb, whb / 2), self.ih - whb / 2)
        bg = self.img.transform(self.out, Image.AFFINE, self._aff(cxb, cyb, wwb / ow, th * 1.3, ow, oh),
                                resample=Image.BILINEAR)
        mk = self.depth_mask.transform(self.out, Image.AFFINE,
                                       self._aff(cx, cy, s, th, ow, oh, self.mask_scale), resample=Image.BILINEAR)
        m = (np.asarray(mk, dtype=np.float32) / 255.0)[..., None]
        return np.asarray(bg, dtype=np.float32) * (1 - m) + np.asarray(fg, dtype=np.float32) * m


def _mandala(size: int, rng: random.Random) -> np.ndarray:
    S = size * 2  # 2x bana ke chhota karenge (smooth edges)
    m = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(m)
    c = S / 2
    rings = [
        (0.20, 12, 0.11, 0.035, 150),
        (0.32, 16, 0.13, 0.035, 120),
        (0.45, 24, 0.12, 0.028, 95),
        (0.58, 32, 0.10, 0.022, 70),
    ]
    off = rng.uniform(0, 1)
    for (rad, n, length, width, alpha) in rings:
        R, L, Wd = rad * S / 2, length * S / 2, width * S / 2
        for k in range(n):
            a = 2 * math.pi * (k + off * 0.5) / n
            pts = []
            for j in range(13):  # lens (patta) shape
                v = j / 12
                rr = R + (v - 0.5) * L
                ww = math.sin(math.pi * v) * Wd
                pts.append((rr, ww))
            for j in range(12, -1, -1):
                v = j / 12
                rr = R + (v - 0.5) * L
                ww = -math.sin(math.pi * v) * Wd
                pts.append((rr, ww))
            poly = [(c + p[0] * math.cos(a) - p[1] * math.sin(a),
                     c + p[0] * math.sin(a) + p[1] * math.cos(a)) for p in pts]
            d.polygon(poly, outline=alpha, width=4)
        d.ellipse((c - R - L / 1.6, c - R - L / 1.6, c + R + L / 1.6, c + R + L / 1.6),
                  outline=int(alpha * 0.6), width=3)
    for k in range(48):  # bindu ring
        a = 2 * math.pi * k / 48
        R = 0.66 * S / 2
        x, y = c + R * math.cos(a), c + R * math.sin(a)
        d.ellipse((x - 7, y - 7, x + 7, y + 7), fill=110)
    m = m.resize((size, size), Image.LANCZOS).filter(ImageFilter.GaussianBlur(0.8))
    return m



# ============================================================ v2 helpers: hits, bloom, grade
def _plan_hits(rng: random.Random, seconds: float, calm: bool, beat_times=None, loop: bool = True):
    """Pattern-interrupt ke waqt (anuniform gap). Gaana ho to nazdeeki beat pe snap.
    Pehla hit hook text ke baad (>=1.4 s), aakhri hit end se ~1.6 s pehle (loop seam saaf rahe)."""
    gap_lo, gap_hi = (5.0, 8.0) if calm else (2.2, 4.0)
    hits, t = [], 1.4 + rng.uniform(0.0, 0.8)
    last_allowed = seconds - 1.6
    while t <= last_allowed:
        tt = t
        if beat_times is not None and len(beat_times):
            bt = np.asarray(beat_times, np.float32)
            j = int(np.argmin(np.abs(bt - t)))
            if abs(float(bt[j]) - t) <= 0.3:
                tt = float(bt[j])
        if 1.2 <= tt <= last_allowed and (not hits or tt - hits[-1][0] >= 1.5):
            hits.append((tt, rng.uniform(0.7, 1.0)))
        t += rng.uniform(gap_lo, gap_hi)
    return hits


def _punch_at(hits, t: float) -> float:
    """Har hit pe turant jhatka, phir naram decay (critically-damped jaisa). 0..~1"""
    p = 0.0
    k = 9.0
    for (th, s) in hits:
        dt = t - th
        if 0.0 <= dt < 1.6:
            p += s * (1.0 + k * dt) * math.exp(-k * dt)
    return min(p, 1.2)


def _bloom(f: np.ndarray, strength: float) -> None:
    """Chamakdaar hisse ki halki roshni failti hai (1/8 resolution pe, sasta)."""
    if strength <= 0:
        return
    small = f.reshape(H // 8, 8, W // 8, 8, 3).mean(axis=(1, 3))
    lum = small.mean(axis=2)
    m = np.clip((lum - 175.0) / 80.0, 0, 1) ** 1.2
    bright = np.clip(small * m[..., None], 0, 255).astype(np.uint8)
    im = Image.fromarray(bright).filter(ImageFilter.GaussianBlur(5)).resize((W, H), Image.BILINEAR)
    f += np.asarray(im, np.float32) * strength


def _grade(f: np.ndarray, amount: float) -> None:
    """Halka S-curve (contrast) + garam split-tone. In-place, `amount` 0..1."""
    if amount <= 0:
        return
    x = np.clip(f * (1.0 / 255.0), 0.0, 1.0)
    s = x * x * (3.0 - 2.0 * x)                       # smoothstep S-curve
    x += (s - x) * (0.38 * amount)
    lum = x.mean(axis=2, keepdims=True)
    warm_hi = np.array([1.045, 1.005, 0.94], np.float32)   # highlights thode garam
    warm_lo = np.array([1.0, 0.985, 1.03], np.float32)     # shadows mein halka thandak (depth)
    tint = warm_lo + (warm_hi - warm_lo) * lum
    x *= 1.0 + (tint - 1.0) * amount
    f[...] = np.clip(x, 0.0, 1.0) * 255.0


# ============================================================ main renderer
class Reel:
    def __init__(self, photo: str | None, top_text: str, bottom_text: str = "",
                 seconds: float = 30, fps: int = 30, seed: int = 0, theme: dict | None = None,
                 beat_times=None):
        self.rng = random.Random(seed)
        self.seconds, self.fps = float(seconds), int(fps)
        theme = theme or {}
        self.loop = bool(theme.get("loop", True))
        self.grade_amt = float(theme.get("grade", 0.6))
        self.bloom_amt = float(theme.get("bloom", 0.28))
        self.organic = bool(theme.get("organic", True))
        if theme.get("live", True) and _windfx is None:
            print("[render] ⚠ windfx.py / opencv nahi mila — hawa wala motion BAND, purana halka motion chal raha hai "
                  "(windfx.py aur requirements.txt repo mein upload karo)")
        want_live = bool(theme.get("live", True)) and _windfx is not None
        self.lw = None
        self.leak_amt = float(theme.get("leak", 0.10)) if self.organic else 0.0
        orng = random.Random(seed * 104729 + 7)
        self.lk = [orng.uniform(0, 6.283) for _ in range(3)]
        okb = random.Random(seed * 104729 + 11) if self.organic else None
        self.glow_col = np.array(hex_rgb(theme.get("glow", "#ffb347")), np.float32)
        pcols = theme.get("particles", ["#ffd27a", "#ffb04a", "#fff1c9"])
        self.vig = _vignette()
        self.mode = "mantra-art"
        # "calm" = shaant/dhyaan wale bhajan: dheema zoom, kam aur dheeme kan, lambi saans wali roshni
        calm = bool(theme.get("calm"))
        self.calm = calm
        self.punch_zoom = 0.016 if calm else 0.045
        self.punch_flash = 0.03 if calm else 0.08
        self.hits = _plan_hits(random.Random(seed * 7919 + 13), self.seconds, calm, beat_times, self.loop) \
            if theme.get("hits", False) else []
        self.kb = None
        self.card = None
        self.mandala = None
        self.top = TextLayer(top_text, FONT_TITLE, 112, 64, TOP_TEXT_Y, glow=tuple(self.glow_col),
                             two_line_max=88, two_line_shift=18) if top_text else None
        self.bottom = TextLayer(bottom_text, FONT_BODY, 56, 38, BOTTOM_TEXT_Y,
                                fill_top=(255, 246, 225), fill_bottom=(255, 214, 150),
                                glow=(0, 0, 0), glow_strength=0.9, max_width=900) if bottom_text else None

        if photo:
            img = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
            iw, ih = img.size
            if iw / ih <= 0.72:
                self.mode = "full"
                self.kb = KenBurns(img, W, H, self.rng, zoom=0.08 if calm else 0.13, loop=self.loop,
                                   orng=okb, depth=bool(theme.get("depth", True)))
                if want_live:
                    try:
                        self.lw = _windfx.LiveWind(img, W, H, self.seconds, seed=seed,
                                                   strength=float(theme.get("wind", 1.0)),
                                                   amp=float(theme.get("wind_amp", 0.034)))
                    except Exception as e:      # noqa: BLE001
                        print(f"[render] live wind fail ({type(e).__name__}: {str(e)[:120]}) — purana motion")
                        self.lw = None
                self.static = None
                glow_y = 700
            else:
                self.mode = "card"
                cw = 960
                ch = int(round(cw * ih / iw))
                # card upar-neeche ke text se takraye nahi
                lim_top = (self.top.inner_bottom + 34) if self.top else 330
                lim_bot = (self.bottom.inner_top - 34) if self.bottom else 1500
                ch = max(540, min(CARD_MAX_H, ch, lim_bot - lim_top))
                cy = min(max(CARD_CENTER_Y, lim_top + ch / 2), lim_bot - ch / 2)
                self.card_box = (60, int(cy - ch / 2), cw, ch)
                self.kb = KenBurns(img, cw, ch, self.rng, zoom=0.05 if calm else 0.07, loop=self.loop,
                                   orng=okb, depth=False)
                if want_live:
                    try:
                        self.lw = _windfx.LiveWind(img, cw, ch, self.seconds, seed=seed,
                                                   strength=float(theme.get("wind", 1.0)),
                                                   amp=float(theme.get("wind_amp", 0.034)))
                    except Exception as e:      # noqa: BLE001
                        print(f"[render] live wind fail ({type(e).__name__}: {str(e)[:120]}) — purana motion")
                        self.lw = None
                self.card_mask = np.asarray(_rounded_mask(cw, ch, 34), np.float32)[..., None] / 255.0
                bg = _cover(img, W // 4, H // 4).filter(ImageFilter.GaussianBlur(10)).resize((W, H), Image.BILINEAR)
                bg = np.asarray(bg, np.float32) * 0.42
                bg = bg * np.array([1.05, 0.92, 0.80], np.float32)  # garam rang
                # card ke neeche parchhai (shadow)
                x, y, cw_, ch_ = self.card_box
                sh = Image.new("L", (W, H), 0)
                ImageDraw.Draw(sh).rounded_rectangle((x + 6, y + 22, x + cw_ + 6, y + ch_ + 22), 40, fill=210)
                sh = np.asarray(sh.filter(ImageFilter.GaussianBlur(28)), np.float32) / 255.0
                self.static = bg * (1 - 0.75 * sh[..., None])
                # sunehri border
                border = Image.new("L", (W, H), 0)
                ImageDraw.Draw(border).rounded_rectangle((x - 3, y - 3, x + cw_ + 2, y + ch_ + 2), 37, outline=255, width=5)
                b = np.asarray(border, np.float32) / 255.0
                bglow = np.asarray(Image.fromarray((b * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(14)), np.float32) / 255.0
                self.border_add = (b[..., None] * np.array([235, 190, 105], np.float32)
                                   + bglow[..., None] * self.glow_col * 0.9)
                self.border_mul = 1 - b[..., None] * 0.9
                glow_y = cy - ch / 4
        if self.mode == "mantra-art":
            bgc = hex_rgb(theme.get("bg", "#7a1d0e"))
            r = _radial(W / 2, CARD_CENTER_Y, W * 0.75, H * 0.55)
            inner = np.array(bgc, np.float32)
            outer = np.array((18, 4, 8), np.float32)
            self.static = outer + (inner - outer) * r[..., None]
            self.mandala = _mandala(1040, self.rng)
            self.om = TextLayer("ॐ", FONT_TITLE, 520, 300, CARD_CENTER_Y - 10, glow=tuple(self.glow_col),
                                glow_strength=1.0, max_width=1000)
            self.mandala_speed = self.rng.choice([-1, 1]) * self.rng.uniform(4, 8) * (0.5 if calm else 1.0)  # degree/sec
            if self.loop:   # kul ghumav 3.75 deg ka integer multiple => aakhri frame == pehla frame
                steps = max(1, round(abs(self.mandala_speed) * self.seconds / LOOP_STEP_DEG))
                self.mandala_speed = math.copysign(steps * LOOP_STEP_DEG / self.seconds, self.mandala_speed)
            glow_y = CARD_CENTER_Y

        if self.lw is not None:      # living photo: photo ko jaisi hai waisi rakho (glow/bloom band, halka grade+vignette)
            self.bloom_amt = float(theme.get("bloom", 0.0))
            self.grade_amt = float(theme.get("grade", 0.15))
            self.vig = _vignette(0.30, bands=bool(top_text or bottom_text))
        if self.lw is None and not (top_text or bottom_text):
            self.vig = _vignette(0.6, bands=False)      # text nahi => bina text-band wala vignette
        self.glow = _radial(W / 2, glow_y, W * 0.55, H * 0.30)[..., None] * self.glow_col
        self.glow_period = self.rng.uniform(6.0, 8.0) if calm else self.rng.uniform(3.5, 5.5)
        if self.loop:   # glow ki saans poore integer baar => seamless
            self.glow_period = self.seconds / max(1, round(self.seconds / self.glow_period))
        self.particles = Particles(self.rng, pcols, count=self.rng.randint(28, 42) if calm else self.rng.randint(55, 85),
                                   strength=0.8 if calm else 1.0, speed_mult=0.45 if calm else 1.0,
                                   loop_T=self.seconds if self.loop else None)

    # -------------------------------------------------------------- one frame
    def _text_anim(self, t: float, start: float, dur: float, floor: float):
        """(strength, dy): aana = power4 out (slide-up), loop mein aakhir mein power3 in se wapas floor tak."""
        a = _ease_out((t - start) / dur)
        if self.loop:
            a_out = _ease_in((t - (self.seconds - 0.7)) / 0.7)
            a *= 1.0 - a_out
        strength = floor + (1.0 - floor) * a
        return strength, int(round((1.0 - a) * TEXT_RISE))

    def _leak(self, f: np.ndarray, u: float) -> None:
        """Ghoomti hui sunehri light-leak (loop-safe): badi naram roshni jo frame mein tairti hai."""
        if self.leak_amt <= 0:
            return
        mw, mh = W // 4, H // 4
        tau = 2 * math.pi
        cx = mw * (0.5 + 0.45 * math.sin(tau * u + self.lk[0]))
        cy = mh * (0.40 + 0.30 * math.sin(tau * 2 * u + self.lk[1]))
        yy, xx = np.mgrid[0:mh, 0:mw].astype(np.float32)
        blob = np.exp(-(((xx - cx) / (mw * 0.55)) ** 2 + ((yy - cy) / (mh * 0.30)) ** 2))
        im = Image.fromarray((blob * 255).astype(np.uint8)).resize((W, H), Image.BILINEAR)
        k = self.leak_amt * (0.75 + 0.25 * math.sin(tau * 3 * u + self.lk[2])) / 255.0
        f += (np.asarray(im, np.float32) * k)[..., None] * np.array([255, 185, 105], np.float32)

    def frame(self, t: float) -> np.ndarray:
        u = t / self.seconds
        punch = _punch_at(self.hits, t)
        live = self.lw is not None
        if live:
            punch = 0.0
        if self.mode == "full":
            f = self.lw.frame(t) if live else self.kb.frame(u, punch * self.punch_zoom)
        else:
            f = self.static.copy()
            if self.mode == "card":
                x, y, cw, ch = self.card_box
                card = self.lw.frame(t) if live else self.kb.frame(u, punch * self.punch_zoom)
                reg = f[y:y + ch, x:x + cw]
                reg *= (1 - self.card_mask)
                reg += card * self.card_mask
            else:  # mantra-art
                ang = self.mandala_speed * t
                m = np.asarray(self.mandala.rotate(ang, resample=Image.BILINEAR), np.float32) / 255.0
                s = m.shape[0]
                x0, y0 = (W - s) // 2, int(CARD_CENTER_Y - s / 2)
                xa, xb = max(0, x0), min(W, x0 + s)
                f[y0:y0 + s, xa:xb] += m[:, xa - x0:xb - x0, None] * (np.array([255, 196, 110], np.float32)
                                                                      * 0.7 * (1.0 + 0.5 * punch))

        pulse = 0.20 if live else 0.20 + 0.09 * math.sin(2 * math.pi * t / self.glow_period) + self.punch_flash * punch
        if not live:
            f += self.glow * pulse
        if not live:
            self._leak(f, u)
        if self.mode == "card":
            f *= self.border_mul
            f += self.border_add * (0.85 + 0.15 * math.sin(2 * math.pi * t / self.glow_period) + 0.5 * punch)
        if self.mode == "mantra-art":
            self.om.composite(f, min(1.0, 0.9 + 0.1 * math.sin(2 * math.pi * t / self.glow_period) + 0.1 * punch))
        if not live:               # live photo mein kuch aur udna nahi chahiye
            self.particles.draw(f, t, boost=0.9 * punch)
        _bloom(f, self.bloom_amt)
        _grade(f, self.grade_amt)
        f *= self.vig[..., None]

        calm = self.calm
        if self.loop:
            t_top, d_top = (0.15, 1.4) if calm else (0.0, 0.75)
            t_bot, d_bot = (0.9, 1.4) if calm else (0.35, 0.75)
            if self.top:
                s, dy = self._text_anim(t, t_top, d_top, TEXT_FLOOR)
                self.top.composite(f, s, dy)
            if self.bottom:
                s, dy = self._text_anim(t, t_bot, d_bot, 0.0)
                self.bottom.composite(f, s, dy)
        else:   # purana behaviour (fade through black)
            if self.top:
                self.top.composite(f, _ease((t - 0.3) / (1.8 if calm else 1.0)))
            if self.bottom:
                self.bottom.composite(f, _ease((t - (1.6 if calm else 1.0)) / (1.8 if calm else 1.0)))
            fade = min(1.0, t / 0.6, (self.seconds - t) / 0.8)
            if fade < 1.0:
                f *= max(0.0, fade)
        np.clip(f, 0, 255, out=f)
        return f.astype(np.uint8)

    def still(self, t: float) -> Image.Image:
        return Image.fromarray(self.frame(t))


def find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg nahi mila — GitHub Actions workflow isse install karta hai; local PC pe ffmpeg install karo.")
    return exe


# ============================================================ v2: beats + SFX
def estimate_beats(path: str, start: float = 0.0, seconds: float = 30.0) -> dict | None:
    """Gaane ke us hisse (start..start+seconds) ka BPM aur beat-times (video ke time mein).
    Onset-envelope ki autocorrelation se. Bharosa kam ho (conf < 2.0) to None."""
    sr, hop = 8000, 80                      # hop 80 = 10 ms
    raw = subprocess.run([find_ffmpeg(), "-v", "error", "-ss", f"{start:.2f}", "-t", f"{seconds:.2f}", "-i", path,
                          "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32)
    n = len(x) // hop
    if n < 400:
        return None
    env = np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1))
    le = np.log1p(env / (env.max() + 1e-9) * 100.0)
    on = np.maximum(0.0, np.diff(le, prepend=le[0]))
    on = on - on.mean()
    ac = np.correlate(on, on, "full")[n - 1:]
    lo, hi = 38, 80                         # 75..158 BPM (100 frames/s)
    seg = ac[lo:hi + 1]
    k = int(np.argmax(seg)) + lo
    conf = float(ac[k] / (np.mean(np.abs(seg)) + 1e-9))
    if conf < 2.0 or k <= lo or k >= hi:
        return None
    y0, y1, y2 = ac[k - 1], ac[k], ac[k + 1]
    den = (y0 - 2 * y1 + y2)
    lag = k + (0.5 * (y0 - y2) / den if abs(den) > 1e-12 else 0.0)      # parabolic refine
    onp = np.maximum(on, 0.0)
    best_off, best_sc = 0.0, -1.0
    for off in np.arange(0.0, lag, 0.5):
        idx = np.round(off + lag * np.arange(int((n - off) / lag))).astype(int)
        idx = idx[idx < n]
        sc = float(onp[idx].sum())
        if sc > best_sc:
            best_off, best_sc = float(off), sc
    beats = [float((best_off + lag * i) / 100.0) for i in range(int((n - best_off) / lag))]
    return {"bpm": float(6000.0 / lag), "beats": beats, "conf": float(conf)}


def _bell(sr: int, dur: float, f0: float) -> np.ndarray:
    t = np.arange(int(sr * dur), dtype=np.float32) / sr
    y = np.zeros_like(t)
    for ratio, amp, decay in ((1.0, 1.0, 2.4), (2.76, 0.55, 3.4), (5.40, 0.30, 5.2), (8.93, 0.16, 8.0)):
        y += amp * np.sin(2 * np.pi * f0 * ratio * t) * np.exp(-decay * t)
    y *= np.minimum(1.0, t / 0.004)                     # 4 ms attack (click na ho)
    return y / (np.abs(y).max() + 1e-9)


def make_sfx(path: str, seconds: float, hits, sr: int = 44100) -> None:
    """Halki mandir-ghanti (pentatonic: Sa Re Ga Pa) — hook text land hone pe aur har punch pe. -> stereo WAV."""
    out = np.zeros((int(seconds * sr), 2), np.float32)
    notes = [523.25, 587.33, 659.25, 784.0]
    events = [(0.28, 1.0, notes[0])] + [(th, 0.55 * s, notes[(i + 1) % 4]) for i, (th, s) in enumerate(hits)]
    for (t0, g, f0) in events:
        b = _bell(sr, 2.6, f0) * g
        i0 = int(t0 * sr)
        seg = out[i0:i0 + len(b)]
        seg += (b[:len(seg), None] * np.array([0.95, 1.0], np.float32))
    tail = int(0.35 * sr)
    out[-tail:] *= np.linspace(1, 0, tail, dtype=np.float32)[:, None]
    out *= 0.16 / (np.abs(out).max() + 1e-9) * 1.0       # ~ -16 dBFS peak: gaane/voice ke neeche
    pcm = (np.clip(out, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def _render_reel_impl(out_path: str, photo: str | None, top_text: str, bottom_text: str = "",
                      seconds: float = 30, fps: int = 30, seed: int = 0, theme: dict | None = None,
                      audio_mp3: str | None = None, audio_start: float = 0.0) -> dict:
    """Poori reel MP4 banao (v2). Return: info dict (mode, seconds, size, bpm, hits, loop)."""
    theme = dict(theme or {})
    beats, bpm = None, None
    if audio_mp3 and theme.get("hits", False):
        try:
            bi = estimate_beats(audio_mp3, audio_start, seconds)
            if bi:
                beats, bpm = bi["beats"], round(bi["bpm"], 1)
        except Exception:
            beats = None           # beat nahi mila to bhi reel banegi (anuniform interrupts)
    reel = Reel(photo, top_text, bottom_text, seconds, fps, seed, theme, beat_times=beats)
    n = int(round(seconds * fps))
    grain = int(theme.get("grain", 2))
    use_sfx = bool(theme.get("sfx", False))
    sfx_path = None
    cmd = [find_ffmpeg(), "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-"]
    if audio_mp3:
        cmd += ["-ss", f"{audio_start:.2f}", "-t", f"{seconds:.2f}", "-i", audio_mp3]
    else:
        cmd += ["-f", "lavfi", "-t", f"{seconds:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
    if use_sfx:
        sfx_path = os.path.join(tempfile.gettempdir(), f"reel_sfx_{os.getpid()}.wav")
        make_sfx(sfx_path, seconds, reel.hits)
        cmd += ["-i", sfx_path]

    fades = (f"afade=t=in:st=0:d=0.8,afade=t=out:st={max(0.0, seconds - 1.5):.2f}:d=1.5")
    music = f"loudnorm=I=-14:TP=-1.5:LRA=11,{fades}" if audio_mp3 else None
    if use_sfx:
        base = f"[1:a:0]{music}[m];" if music else "[1:a:0]anull[m];"
        cmd += ["-filter_complex", base + "[m][2:a:0]amix=inputs=2:duration=first:normalize=0[a]", "-map", "0:v", "-map", "[a]"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a:0"]
        if music:
            cmd += ["-af", music]
    if grain > 0:
        cmd += ["-filter:v", f"noise=alls={grain}:allf=t"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", "6M", "-bufsize", "12M", "-pix_fmt", "yuv420p",
            "-profile:v", "high", "-g", str(fps * 2),
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
            "-t", f"{seconds:.2f}", "-movflags", "+faststart", out_path]

    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for i in range(n):
            proc.stdin.write(reel.frame(i / fps).tobytes())
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode("utf-8", "replace")
    code = proc.wait()
    if sfx_path and os.path.exists(sfx_path):
        os.remove(sfx_path)
    if code != 0:
        raise RuntimeError(f"ffmpeg fail hua: {err[-800:]}")
    return {"mode": reel.mode, "seconds": seconds, "bytes": os.path.getsize(out_path),
            "loop": reel.loop, "bpm": bpm, "hits": [round(h[0], 2) for h in reel.hits]}


LEGACY_THEME = {"loop": False, "grade": 0, "bloom": 0, "grain": 0, "hits": False, "sfx": False,
                "organic": False, "depth": False, "leak": 0, "live": False}


def render_reel(out_path: str, photo: str | None, top_text: str, bottom_text: str = "",
                seconds: float = 30, fps: int = 30, seed: int = 0, theme: dict | None = None,
                audio_mp3: str | None = None, audio_start: float = 0.0) -> dict:
    """Poori reel MP4 banao. v2 effects mein koi bhi galti ho to apne aap purane (v1) look pe
    wapas aa jaata hai, taaki bot ki posting kabhi na ruke."""
    try:
        return _render_reel_impl(out_path, photo, top_text, bottom_text, seconds, fps, seed, theme,
                                 audio_mp3, audio_start)
    except Exception as e:                      # noqa: BLE001
        print(f"[render] v2 fail hua ({type(e).__name__}: {str(e)[:200]}) — purane look se dobara bana raha hu")
        legacy = dict(theme or {})
        legacy.update(LEGACY_THEME)
        info = _render_reel_impl(out_path, photo, top_text, bottom_text, seconds, fps, seed, legacy,
                                 audio_mp3, audio_start)
        info["fallback"] = True
        return info


# ============================================================ v2: QA tools
def contact_sheet(reel: "Reel", out_png: str, n: int = 12, cols: int = 6, thumb_w: int = 216) -> str:
    """Reel ke n frames ek tile mein — sabse pehle ye dekho (text, safe area, loop, punch)."""
    th = int(thumb_w * H / W)
    rows = math.ceil(n / cols)
    sheet = Image.new("RGB", (cols * thumb_w, rows * th), (20, 20, 20))
    for i in range(n):
        t = (reel.seconds - 1e-3) * i / max(1, n - 1)
        im = reel.still(t).resize((thumb_w, th), Image.LANCZOS)
        sheet.paste(im, ((i % cols) * thumb_w, (i // cols) * th))
    sheet.save(out_png)
    return out_png


def qa_report(path: str) -> dict:
    """Video ke baad ka check: loudness (LUFS/LRA/true-peak), kaale frames, aur loop error
    (pehle aur aakhri frame ka antar; ~0-3 achha)."""
    ff = find_ffmpeg()
    rep: dict = {}
    r = subprocess.run([ff, "-nostats", "-i", path, "-af", "ebur128=peak=true", "-vn", "-f", "null", "-"],
                       capture_output=True, text=True)
    tail = r.stderr.split("Summary:")[-1]
    import re
    for key, pat in (("lufs", r"I:\s+(-?[\d.]+) LUFS"), ("lra", r"LRA:\s+([\d.]+) LU"), ("true_peak_db", r"Peak:\s+(-?[\d.]+) dBFS")):
        m = re.search(pat, tail)
        rep[key] = float(m.group(1)) if m else None
    r = subprocess.run([ff, "-nostats", "-i", path, "-vf", "blackdetect=d=0.1:pic_th=0.98", "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    rep["black_segments"] = len(re.findall(r"black_start", r.stderr))
    pr = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
                         "-show_entries", "stream=nb_read_frames,duration", "-of", "default=nw=1", path],
                        capture_output=True, text=True).stdout
    nf = int(re.search(r"nb_read_frames=(\d+)", pr).group(1))
    rep["frames"] = nf
    raw = subprocess.run([ff, "-v", "error", "-i", path, "-vf", f"select='eq(n,0)+eq(n,{nf - 1})',scale=216:384",
                          "-vsync", "0", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    fsz = 216 * 384 * 3
    if len(raw) >= 2 * fsz:
        a = np.frombuffer(raw[:fsz], np.uint8).astype(np.float32)
        b = np.frombuffer(raw[fsz:2 * fsz], np.uint8).astype(np.float32)
        rep["loop_error"] = round(float(np.abs(a - b).mean()), 2)
    return rep


def list_photos(folder: str) -> list[str]:
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.join(folder, f) for f in os.listdir(folder)
                  if f.lower().endswith(PHOTO_EXTS) and not f.startswith("."))


_HOOK_CACHE: dict = {}


def find_hook_starts(path: str, seconds: float, top: int = 3, lo_s: float | None = None,
                     hi_s: float | None = None) -> list[float]:
    """Gaane ke sabse jandaar (loud/energetic) hisson ke start-second — chorus aksar yahi hota hai.
    Har reel mein in top hisson mein se ek lagta hai, taaki har baar same 30 sec na ho."""
    key = (path, os.path.getmtime(path), seconds, lo_s, hi_s)
    if key in _HOOK_CACHE:
        return _HOOK_CACHE[key]
    sr = 4000
    raw = subprocess.run([find_ffmpeg(), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr),
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.int16).astype(np.float32)
    n, w = len(x) // sr, int(round(seconds))
    if n <= w + 2:
        res = [0.0]
    else:
        e = np.sqrt((x[:n * sr].reshape(n, sr) ** 2).mean(axis=1))  # har second ki loudness
        cs = np.concatenate([[0.0], np.cumsum(e)])
        win = (cs[w:] - cs[:-w]) / w                                # window [i, i+w) ki average
        lo, hi = min(5, n - w), n - w                               # pehle 5 sec (intro) chhodo
        if lo_s is not None:                                        # sirf saaf hissa (songs.json "mp3_range")
            lo = int(min(max(0, lo_s), n - w))
        if hi_s is not None:
            hi = int(max(lo, min(n - w, hi_s - w)))
        order = np.argsort(win[lo:hi + 1])[::-1] + lo
        picks: list[int] = []
        for c in order:
            if all(abs(int(c) - p) >= w * 0.6 for p in picks):
                picks.append(int(c))
            if len(picks) >= top:
                break
        best = win[picks[0]]
        res = [float(p) for p in picks if win[p] >= 0.85 * best]
    _HOOK_CACHE[key] = res
    return res


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="render.py QA helpers")
    ap.add_argument("--qa", metavar="MP4", help="video ka loudness/black/loop check")
    ap.add_argument("--sheet", nargs=3, metavar=("PHOTO", "TOP_TEXT", "OUT_PNG"), help="contact sheet banao (photo ho to)")
    ap.add_argument("--seconds", type=float, default=30)
    a = ap.parse_args()
    if a.qa:
        print(json.dumps(qa_report(a.qa), indent=2))
    if a.sheet:
        ph, tt, outp = a.sheet
        print(contact_sheet(Reel(ph if ph != "-" else None, tt, "रोज़ भक्ति के लिए फ़ॉलो करें", a.seconds, 30, 1, {}), outp))
