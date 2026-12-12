"""imagegen.py — roz NAYI bhagwan ki image (Cloudflare Workers AI, free plan) — poori tarah apne aap.

Flow:
  1. deity ke hisaab se alag-alag prompt (bhagwan x scene x roshni x kapde/baal ki hawa) — har baar naya mel.
  2. Cloudflare par FLUX.2 klein 4B (khadi 9:16 image). Na chale to FLUX.1 schnell (square). Na chale to None
     => agent.py purani photo istemal karta hai (reel kabhi nahi rukti).
  3. Quality gate: khaali/kaali/dhundli image reject, 2 koshish tak naya seed.

Secrets (GitHub): CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN  (reels.yml mein env mein jode hain).
Sirf wahi bhagwan jinki AI image banti hai jo PROMPTS mein hain. Zinda insaan / asli santon ki tasveer AI se kabhi nahi.
"""
from __future__ import annotations

import base64
import io
import os
import random
import time

import numpy as np
import requests
from PIL import Image

ACCOUNT = "CLOUDFLARE_ACCOUNT_ID"
TOKEN = "CLOUDFLARE_API_TOKEN"
MODEL_VERTICAL = "@cf/black-forest-labs/flux-2-klein-4b"      # width/height ke saath (multipart)
MODEL_SQUARE = "@cf/black-forest-labs/flux-1-schnell"          # fallback (square)
W, H = 864, 1536                                                 # 9:16, 16 ka multiple; baad mein 1080x1920 tak upscale

# ------------------------------------------------------------------ prompt library
STYLE = [
    "highly detailed devotional digital painting, soft expressive painterly brush strokes, rich but gentle colours",
    "cinematic devotional illustration, luminous soft lighting, delicate painterly texture",
    "serene spiritual fine-art painting, smooth gradients, graceful flowing forms",
    "dreamy pastel devotional artwork, soft glow, elegant detailed ornaments",
]
LIGHT = [
    "soft golden-hour light", "gentle pastel dawn sky", "calm moonlit blue evening", "warm glowing sunrise haze",
    "soft lavender and peach sky", "misty morning light", "serene twilight glow",
]
# kapde/baal ki hawa — motion ke liye zaroori (cloth + hair free-flowing, sirf yahi hilenge)
WIND = [
    "long flowing white silk scarves and cloth billowing gracefully in the wind, long hair gently flowing in the breeze",
    "flowing dupatta and long cloth ends fluttering in the soft wind, hair strands drifting in the breeze",
    "billowing silk drapery and ribbons floating in the wind, long locks of hair flowing with the wind",
]
COMPOSITION = (
    "breathtaking vertical portrait composition, single divine figure centered, head and upper body fully inside the frame, "
    "luminous soft atmospheric background of clouds and mist, loose flowing garments with clear open space around them, no clutter"
)
SAFETY = "respectful, divine, peaceful, no text, no letters, no watermark, no logo, anatomically correct hands and face, one figure only"

PROMPTS = {
    "shiv": {
        "who": "Lord Shiva, calm blue-grey skin, third eye on forehead, crescent moon in matted hair, serpent around neck, trident, rudraksha beads",
        "scenes": ["meditating peacefully in lotus pose on a Himalayan peak above the clouds",
                   "standing in serene stillness with folded hands, snow mountains far behind",
                   "gracefully dancing the cosmic dance of Nataraja, one leg raised, arms spread",
                   "sitting in deep meditation under a starry night sky with a glowing halo",
                   "blessing with a raised palm, Ganga river flowing from his hair, soft mist"],
    },
    "hanuman": {
        "who": "Lord Hanuman, golden-orange skin, devotional crown, gada mace, garland of flowers, strong gentle face full of devotion",
        "scenes": ["dancing joyfully in mid-air with arms raised in devotion",
                   "kneeling with folded hands in deep devotion, looking upward",
                   "flying through the sky carrying a glowing mountain",
                   "standing tall with the mace resting on his shoulder, a golden sun halo behind his head",
                   "sitting in humble prayer with eyes closed, chanting Ram's name"],
    },
    "krishna": {
        "who": "Lord Krishna, soft blue skin, peacock feather crown, bansuri flute, yellow pitambar dhoti, gentle smile, flower garland",
        "scenes": ["playing the flute under a blossoming kadamba tree in Vrindavan",
                   "standing in graceful tribhanga pose holding the flute, cows resting in the distance",
                   "dancing on a moonlit riverbank with the flute, lotus flowers on the water",
                   "sitting with a butter pot, playful loving smile, soft golden light",
                   "blessing with a raised hand in a field of flowers at dawn"],
    },
    "radha": {
        "who": "Goddess Radha, fair graceful beauty, lotus-pink lehenga and dupatta, gold ornaments, flowers in hair, gentle eyes",
        "scenes": ["standing in a blossoming Vrindavan garden holding a lotus",
                   "dancing gracefully with her long dupatta flying in the breeze",
                   "sitting by a moonlit lotus pond with a soft glow",
                   "walking on a flower path at dawn, long hair and veil flowing"],
    },
    "ram": {
        "who": "Lord Rama, gentle blue-tinted skin, golden crown, bow and arrow, saffron and yellow dhoti, calm noble face, flower garland",
        "scenes": ["standing nobly with bow in hand, golden sunrise over Ayodhya",
                   "sitting peacefully in a serene forest ashram with a soft halo",
                   "blessing with a raised palm, sacred glowing aura, soft clouds",
                   "standing by a river at dawn with the bow lowered, calm and compassionate"],
    },
    "ganesh": {
        "who": "Lord Ganesha, elephant head with gentle eyes, one tusk, red and golden dhoti, modak in hand, lotus flower, kind smile",
        "scenes": ["sitting on a lotus throne, blessing with a raised hand, soft golden glow",
                   "dancing joyfully with a plate of modak, flower petals floating around",
                   "standing peacefully with folded hands, pastel sunrise sky",
                   "sitting calmly under a flowering tree, a little mouse beside him"],
    },
    "durga": {
        "who": "Goddess Durga, radiant divine mother, red and gold saree, many arms holding lotus, conch and trident, gold crown, gentle fearless face, a calm lion beside her",
        "scenes": ["standing on a lotus with a calm lion, glowing golden halo",
                   "blessing with a raised hand in a sky of rose and gold clouds",
                   "sitting on a lotus throne surrounded by diyas and flower petals",
                   "standing at dawn with her red saree flowing in the wind"],
    },
    "vishnu": {
        "who": "Lord Vishnu, deep blue skin, four arms with conch, chakra, mace and lotus, golden crown, yellow dhoti, calm serene face",
        "scenes": ["resting peacefully on the serpent Shesha in a calm cosmic ocean, lotus blooming",
                   "standing on a lotus with a soft golden halo, pastel clouds",
                   "sitting serenely on a lotus with all four hands in blessing posture",
                   "standing at sunrise on a floating cloud, silk cloth flowing"],
    },
    "lakshmi": {
        "who": "Goddess Lakshmi, golden-pink glow, red and gold saree, lotus flowers, gold ornaments, serene gentle face, soft golden coins glowing",
        "scenes": ["standing on a pink lotus with golden light pouring from her hands",
                   "sitting on a lotus surrounded by soft elephants and floating petals",
                   "blessing with a raised palm, her saree and dupatta flowing in the breeze",
                   "standing in a calm pond of lotuses at dawn, warm golden mist"],
    },
}
# in sab ke liye AI image kabhi nahi (zinda insaan / asli santon ki tasveer / khaas murti): purani photo hi chalegi
NEVER_AI = {"premanand", "sai", "sanwariya", "khatushyam", "general"}


def build_prompt(deity: str, seed: int) -> str | None:
    d = PROMPTS.get(deity)
    if not d or deity in NEVER_AI:
        return None
    rnd = random.Random(seed)
    return ", ".join([
        d["who"], rnd.choice(d["scenes"]), rnd.choice(STYLE), rnd.choice(LIGHT),
        rnd.choice(WIND), COMPOSITION, SAFETY,
    ])[:1900]


# ------------------------------------------------------------------ Cloudflare client
_QUOTA_HIT = False      # aaj ka free quota khatam => baaki reels mein dobara koshish nahi (purani photo chalegi)


def have_keys() -> bool:
    return bool(os.environ.get(ACCOUNT, "").strip() and os.environ.get(TOKEN, "").strip())


def _call(model: str, prompt: str, seed: int, vertical: bool, timeout: int = 120) -> bytes | None:
    acc, tok = os.environ[ACCOUNT].strip(), os.environ[TOKEN].strip()
    url = f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/{model}"
    headers = {"Authorization": f"Bearer {tok}"}
    if vertical:      # FLUX.2 models ko multipart/form-data chahiye
        files = {"prompt": (None, prompt), "width": (None, str(W)), "height": (None, str(H)), "seed": (None, str(seed))}
        r = requests.post(url, headers=headers, files=files, timeout=timeout)
    else:
        r = requests.post(url, headers=headers, json={"prompt": prompt, "steps": 6, "seed": seed}, timeout=timeout)
    ctype = r.headers.get("content-type", "")
    if r.status_code != 200:
        if r.status_code == 429 or "4006" in r.text:
            global _QUOTA_HIT
            _QUOTA_HIT = True
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
    if ctype.startswith("image/"):
        return r.content
    data = r.json()
    if data.get("success") is False:
        raise RuntimeError(f"API error: {str(data.get('errors'))[:200]}")
    res = data.get("result", data)
    b64 = res.get("image") if isinstance(res, dict) else None
    if not b64:
        raise RuntimeError(f"image nahi mili: {str(data)[:160]}")
    return base64.b64decode(b64)


def _quality_ok(img: Image.Image) -> bool:
    """Bahut mota gate: khaali / bilkul kaali / bilkul safed / bahut flat image nahi chalegi."""
    a = np.asarray(img.convert("L").resize((96, 170)), np.float32)
    if a.std() < 22 or a.mean() < 25 or a.mean() > 240:
        return False
    gy, gx = np.gradient(a)
    return float(np.hypot(gx, gy).mean()) > 2.0          # kuch detail (edges) hona chahiye


def generate(deity: str, seed: int, out_dir: str, log=print) -> str | None:
    """Nayi image banao, out_dir mein JPEG save karo, path lautao. Kuch bhi galat ho to None."""
    prompt = build_prompt(deity, seed)
    if not prompt or not have_keys() or _QUOTA_HIT:
        return None
    os.makedirs(out_dir, exist_ok=True)
    for attempt in range(2):
        s = (seed * 131 + attempt * 7919) % 2_000_000_000
        for (model, vertical) in ((MODEL_VERTICAL, True), (MODEL_SQUARE, False)):
            try:
                t0 = time.time()
                raw = _call(model, prompt, s, vertical)
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                if min(img.size) < 512 or not _quality_ok(img):
                    log(f"[imagegen] {model.split('/')[-1]} ki image quality-gate se reject (try {attempt + 1})")
                    continue
                # 9:16 ho to 1080x1920 tak upscale (taaki reel mein soft na dikhe); square ho to jaisi hai waisi
                if abs(img.width / img.height - 9 / 16) < 0.02:
                    img = img.resize((1080, 1920), Image.LANCZOS)
                path = os.path.join(out_dir, f"{deity}_{seed}_{attempt}.jpg")
                img.save(path, quality=93)
                log(f"[imagegen] {deity}: nayi image ({model.split('/')[-1]}, {img.width}x{img.height}, {time.time() - t0:.0f}s)")
                return path
            except Exception as e:      # noqa: BLE001
                log(f"[imagegen] {model.split('/')[-1]} fail: {str(e)[:160]}")
                if _QUOTA_HIT:
                    log("[imagegen] free quota khatam — baaki reels purani photos se banengi")
                    return None
        time.sleep(2)
    return None
