"""windfx.py — "living photo" motion: sirf KAPDE aur BAAL hawa mein lehrate hain, baaki sab (chehra, body, background) bilkul sthir.

Kaise:
  1. Photo mein se "subject" (bhagwan + unke kapde) ka mask nikalte hain (texture-saliency, simple OpenCV).
  2. Us mask ke KINARE ki patli patti (silhouette ke paas) hi hilti hai — andar ka body/chehra nahi.
  3. Us patti mein bhi sirf wahi pixel jo kapde jaise (chamakdaar, kam rang) ya baal jaise (gehre) hain.
     Rangeen cheezein (skin, gehne, taj) kabhi nahi hilti.
  4. Chehre wale hisse (upar-beech) par hamesha 0 motion.
  5. Hawa = dheeme travelling waves; poori reel mein poore integer cycles => loop seamless.

Sirf numpy + OpenCV. cv2 na ho to ye module import hi nahi hota (render.py purane motion pe wapas aa jata hai).
"""
import math

import cv2
import numpy as np

LOW = 4        # weight/displacement low-res pe (1/4) — sasta aur smooth


def _ss(x, a, b):
    u = np.clip((x - a) / (b - a), 0.0, 1.0)
    return u * u * (3 - 2 * u)


def subject_mask(small_bgr: np.ndarray) -> np.ndarray:
    """0..1 float mask: kahan 'bhagwan + kapde' hain (background nahi). small_bgr ~ 270x480."""
    h, w = small_bgr.shape[:2]
    g = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    tex = cv2.GaussianBlur(np.sqrt(gx * gx + gy * gy), (0, 0), max(2.0, w * 0.012))
    # rang ka fark bhi (background aksar halka aur ek-rang ka hota hai)
    lab = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    bg_col = np.median(np.concatenate([lab[:6].reshape(-1, 3), lab[-6:].reshape(-1, 3),
                                       lab[:, :6].reshape(-1, 3), lab[:, -6:].reshape(-1, 3)]), axis=0)
    cdist = np.linalg.norm(lab - bg_col, axis=2)
    score = 0.65 * tex / (np.percentile(tex, 95) + 1e-6) + 0.35 * cdist / (np.percentile(cdist, 95) + 1e-6)
    thr = max(0.30, float(np.percentile(score, 45)))
    m = (score > thr).astype(np.uint8)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(3, w // 22) | 1,) * 2)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    # sabse bada connected hissa (subject) — chhote dhabbe hatao
    n, lab_i, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 1:
        biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        m = (lab_i == biggest).astype(np.uint8)
    return m.astype(np.float32)


def build_weights(img_bgr: np.ndarray, strength: float = 1.0):
    """Returns (w_low, info). w_low: low-res 0..1 float weight map; info: debug numbers."""
    H, W = img_bgr.shape[:2]
    lw, lh = W // LOW, H // LOW
    small = cv2.resize(img_bgr, (lw, lh), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV).astype(np.float32)
    sat, val = hsv[..., 1] / 255.0, hsv[..., 2] / 255.0
    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    tex = cv2.GaussianBlur(np.sqrt(cv2.Sobel(g, cv2.CV_32F, 1, 0) ** 2 + cv2.Sobel(g, cv2.CV_32F, 0, 1) ** 2),
                           (0, 0), max(1.5, lw * 0.008))
    tex = np.clip(tex / (np.percentile(tex, 96) + 1e-6), 0, 1)

    S = subject_mask(small)
    area = float(S.mean())
    yy, xx = np.mgrid[0:lh, 0:lw].astype(np.float32)
    xn, yn = xx / lw, yy / lh
    odd = lambda v: max(3, int(v)) | 1                                  # noqa: E731
    # kapde jaisa: chamakdaar + kam rang + bada tukda (chhote phool/dhabbe/outline hat jaate hain)
    cloth_b = ((_ss(val, 0.62, 0.86) * (1 - _ss(sat, 0.16, 0.30)) * _ss(tex, 0.08, 0.30)) > 0.30).astype(np.uint8)
    cloth_b = cv2.morphologyEx(cloth_b, cv2.MORPH_OPEN,
                               cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (odd(lw * 0.035),) * 2))
    # baal jaisa: bahut gehra + kam rang + BADA gucha, sirf sir ke aas-paas (upar) aur dono taraf; patli lakeerein nahi
    hair_b = ((val < 0.24) & (sat < 0.55)).astype(np.uint8)
    hair_b = cv2.morphologyEx(hair_b, cv2.MORPH_OPEN,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (odd(lw * 0.06),) * 2))
    hair_zone = ((yn < 0.55) & (np.abs(xn - 0.5) > 0.10)).astype(np.float32)
    cand = np.clip(cloth_b.astype(np.float32) + 0.8 * hair_b.astype(np.float32) * hair_zone, 0, 1)
    cand = cv2.GaussianBlur(cand, (0, 0), lw * 0.006)

    # silhouette ke KINARE ki patli patti (andar ka body nahi)
    d_in = cv2.distanceTransform((S > 0.5).astype(np.uint8), cv2.DIST_L2, 3)
    band = 1.0 - _ss(d_in, lw * 0.03, lw * 0.11)                  # kinara = 1, andar = 0
    outside = cv2.GaussianBlur(S, (0, 0), lw * 0.03)             # mask ke baahar thoda (udte sire)
    band = np.clip(band * (S > 0.5) + 0.6 * outside * (S <= 0.5), 0, 1)

    # chehra/sir: upar-beech mein motion 0 (sir ke baal door tak jaayein to theek, par chehra nahi)
    face = 1 - np.exp(-(((xn - 0.5) / 0.20) ** 2 + ((yn - 0.20) / 0.13) ** 2) ** 1.5)
    outer = 0.35 + 0.65 * np.clip(np.abs(xn - 0.5) * 2.0, 0, 1)   # sire jitne bahar, utna zyada
    low_bias = 0.55 + 0.45 * _ss(yn, 0.15, 0.55)                  # kapde aam taur par neeche/kamar ke paas

    w = cand * band * face * outer * low_bias * strength
    w = cv2.GaussianBlur(w, (0, 0), lw * 0.012)
    p = float(np.percentile(w, 99.5)) if w.max() > 0 else 1.0
    w = np.clip(w / (p + 1e-6), 0, 1)
    # SAFETY: agar hilne wali jagah mein rangeen (skin/gehne) pixel zyada hain to motion ghata do
    colorful = ((sat > 0.40) & (val > 0.30)).astype(np.float32)
    leak = float((w * colorful).sum() / (w.sum() + 1e-6))
    if leak > 0.20:
        w *= max(0.0, 1.0 - (leak - 0.20) * 4.0)
    if area < 0.08 or area > 0.9:      # mask bharosemand nahi (khaali ya poori photo) => motion bahut kam
        w *= 0.25
    elif area > 0.55:                  # bhari hui scene (badal/pahad/pani): galat cheez hilne ka darr => kam motion
        w *= 0.5
    return w.astype(np.float32), {"subject_area": round(area, 3), "weight_mean": round(float(w.mean()), 4),
                                  "colorful_leak": round(leak, 3)}


class LiveWind:
    """frame(t) -> float32 RGB (out_h, out_w, 3). Camera bilkul fixed."""

    def __init__(self, pil_img, out_w: int, out_h: int, seconds: float, seed: int = 0, strength: float = 1.0,
                 amp: float = 0.034, f1: float = 0.7, f2: float = 1.3):
        from PIL import Image, ImageOps
        self.W, self.H = int(out_w), int(out_h)
        img = ImageOps.fit(pil_img.convert("RGB"), (self.W, self.H), method=Image.LANCZOS, centering=(0.5, 0.45))
        self.rgb = np.asarray(img)                                   # (H, W, 3) uint8
        bgr = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2BGR)
        self.w_low, self.info = build_weights(bgr, strength)
        self.lh, self.lw = self.w_low.shape
        yy, xx = np.mgrid[0:self.lh, 0:self.lw].astype(np.float32)
        self.xn, self.yn = xx / self.lw, yy / self.lh
        rnd = np.random.RandomState(seed % (2 ** 31))
        self.ph = rnd.uniform(0, 2 * math.pi, 4)
        self.T = float(seconds)
        # poore integer cycles per reel => seamless loop (gusts: dheere + thoda tez)
        self.k1 = max(1, round(self.T * float(f1)))        # lehar 1 (Hz)
        self.k2 = max(1, round(self.T * float(f2)))        # lehar 2 (tez phadphadahat)
        self.k3 = max(1, round(self.T * 0.10))             # gust (dheemi saans)
        self.A = amp * self.W            # pixels (full-res)
        gx, gy = np.meshgrid(np.arange(self.W, dtype=np.float32), np.arange(self.H, dtype=np.float32))
        self.gx, self.gy = gx, gy
        self.active = self.w_low.max() > 0.02

    def frame(self, t: float) -> np.ndarray:
        if not self.active:
            return self.rgb.astype(np.float32)
        tau = 2 * math.pi
        u = t / self.T
        x, y = self.xn, self.yn
        # hawa ek taraf se: x ke saath travelling waves + dheemi gust (amplitude modulation)
        gust = 0.75 + 0.25 * math.sin(tau * self.k3 * u + self.ph[3])
        s1 = np.sin(tau * (1.6 * y + 0.9 * x) - tau * self.k1 * u + self.ph[0])
        s2 = np.sin(tau * (3.4 * y - 1.7 * x) - tau * self.k2 * u + self.ph[1])
        dx = (s1 + 0.45 * s2) * gust
        dy = 0.35 * np.sin(tau * (2.2 * x + 1.1 * y) - tau * self.k1 * u + self.ph[2]) * gust
        dxf = cv2.resize(dx * self.w_low, (self.W, self.H), interpolation=cv2.INTER_LINEAR) * self.A
        dyf = cv2.resize(dy * self.w_low, (self.W, self.H), interpolation=cv2.INTER_LINEAR) * self.A
        mapx = (self.gx + dxf).astype(np.float32)
        mapy = (self.gy + dyf).astype(np.float32)
        out = cv2.remap(self.rgb, mapx, mapy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        return out.astype(np.float32)
