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
    "breathtaking vertical chest-up portrait, single divine figure centered, head and shoulders fully inside the frame, "
    "both arms and hands completely out of frame and not visible, "
    "luminous soft atmospheric background of clouds and mist, loose flowing garments and long hair with clear open space around them, no clutter"
)
SAFETY = "respectful, divine, peaceful, no text, no letters, no watermark, no logo, no hands, no fingers visible, symmetrical beautiful face, one figure only"

PROMPTS = {
    # NOTE: AI ke haath/ungliyan aksar galat aate hain => sabhi scenes "chest-up portrait" hain, haath frame ke bahar.
    "shiv": {
        "who": "Lord Shiva, calm blue-grey skin, third eye on forehead, crescent moon in long matted hair, serpent resting around his neck, rudraksha beads",
        "scenes": ["eyes gently closed in deep meditation, snow-capped Himalayan peaks and mist behind him",
                   "serene face with a faint smile, the sacred river Ganga flowing from his matted hair",
                   "glowing halo behind his head under a starry night sky",
                   "gazing calmly into the golden dawn, long hair streaming in the wind"],
    },
    "hanuman": {
        "who": "Lord Hanuman, golden-orange skin, ornate devotional crown, flower garland, gentle strong face full of devotion",
        "scenes": ["looking upward in devotion with a golden sun halo behind his head",
                   "serene face with eyes softly closed, chanting Ram's name, saffron sky behind him",
                   "gazing proudly into the distance above the clouds",
                   "calm powerful presence against a pastel lavender and gold sky"],
    },
    "krishna": {
        "who": "Lord Krishna, soft blue skin, peacock feather crown, flower garland, yellow silk garment, gentle mischievous smile",
        "scenes": ["smiling softly under a blossoming kadamba tree in Vrindavan",
                   "gazing dreamily with a moonlit river and lotus flowers behind him",
                   "serene face in soft golden light, a peacock feather glowing in his crown",
                   "calm loving expression against a pastel dawn sky"],
    },
    "radha": {
        "who": "Goddess Radha, fair graceful beauty, lotus-pink dupatta, gold ornaments, flowers in her hair, gentle eyes",
        "scenes": ["in a blossoming Vrindavan garden, soft pink petals floating around her",
                   "by a moonlit lotus pond with a gentle glow",
                   "looking down shyly with a soft smile, golden light on her face",
                   "walking on a flower path at dawn, veil and long hair flowing"],
    },
    "ram": {
        "who": "Lord Rama, gentle blue-tinted skin, golden crown, flower garland, calm noble compassionate face, quiver visible over his shoulder",
        "scenes": ["golden sunrise over Ayodhya behind him, serene noble expression",
                   "peaceful forest ashram background with a soft glowing halo",
                   "calm gaze with sacred glowing aura and soft clouds",
                   "by a river at dawn, gentle and compassionate"],
    },
    "ganesh": {
        "who": "Lord Ganesha, elephant head with gentle kind eyes, one tusk, golden crown, red and golden cloth, lotus flowers beside him",
        "scenes": ["soft golden glow behind him, kind smiling expression",
                   "pastel sunrise sky, flower petals floating around him",
                   "calm peaceful presence under a flowering tree",
                   "glowing lotus petals drifting around his face in warm light"],
    },
    "durga": {
        "who": "Goddess Durga, radiant divine mother, red and gold saree, gold crown with jewels, gentle fearless face",
        "scenes": ["glowing golden halo behind her head, calm powerful gaze",
                   "sky of rose and gold clouds, red silk flowing in the wind",
                   "surrounded by soft diya light and flower petals",
                   "at dawn with her red saree and long hair flowing in the wind"],
    },
    "vishnu": {
        "who": "Lord Vishnu, deep blue skin, golden crown, yellow silk cloth, lotus garland, calm serene face",
        "scenes": ["resting under a gentle golden halo, pastel clouds behind him",
                   "serene face with a calm cosmic ocean glowing behind him",
                   "soft sunrise sky, lotus petals floating around",
                   "calm presence on a floating cloud, silk cloth flowing"],
    },
    "lakshmi": {
        "who": "Goddess Lakshmi, golden-pink glow, red and gold saree, lotus flowers, gold ornaments, serene gentle face",
        "scenes": ["surrounded by pink lotuses with golden light around her",
                   "soft golden coins of light floating around, gentle smile",
                   "her saree and dupatta flowing in the breeze, warm golden mist",
                   "calm pond of lotuses at dawn behind her"],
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


def _vision_ok(img: Image.Image, model: str, log=print) -> bool:
    """Claude se image check: galat/extra ungliyan, bigdi hui shakl, text/watermark, ek se zyada figure. Kuch bhi dikkat => False.
    Claude call fail ho to image ko rok nahi dete (True)."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key or not model:
        return True
    try:
        im = img.copy()
        im.thumbnail((896, 896))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        body = {
            "model": model, "max_tokens": 200,
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.b64encode(buf.getvalue()).decode()}},
                {"type": "text", "text": (
                    "Quality-check this AI-generated devotional painting for a social media video. Reply ONLY JSON: "
                    '{"hands_visible": true/false, "hand_defect": true/false, "face_defect": true/false, '
                    '"text_or_watermark": true/false, "multiple_figures": true/false, "reason": "short"}. '
                    "hand_defect = any visible hand with wrong finger count (not exactly 5), fused/extra/missing fingers or malformed hand. "
                    "face_defect = badly distorted, melted or asymmetric face/eyes. If no hand is visible, hand_defect=false.")}]}],
        }
        r = requests.post("https://api.anthropic.com/v1/messages", json=body, timeout=45,
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        if r.status_code != 200:
            log(f"[imagegen] vision-check chala nahi (HTTP {r.status_code}) — image ko rok nahi raha")
            return True
        txt = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
        import json as _json
        res = _json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
        bad = bool(res.get("hand_defect") or res.get("face_defect") or res.get("text_or_watermark") or res.get("multiple_figures"))
        if bad:
            log(f"[imagegen] vision-check ne reject kiya: {str(res.get('reason'))[:100]}")
        return not bad
    except Exception as e:      # noqa: BLE001
        log(f"[imagegen] vision-check error ({str(e)[:80]}) — image ko rok nahi raha")
        return True


def generate(deity: str, seed: int, out_dir: str, log=print, qa_model: str | None = None) -> str | None:
    """Nayi image banao, out_dir mein JPEG save karo, path lautao. Kuch bhi galat ho to None."""
    prompt = build_prompt(deity, seed)
    if not prompt or not have_keys() or _QUOTA_HIT:
        return None
    os.makedirs(out_dir, exist_ok=True)
    for attempt in range(3):
        s = (seed * 131 + attempt * 7919) % 2_000_000_000
        for (model, vertical) in ((MODEL_VERTICAL, True), (MODEL_SQUARE, False)):
            try:
                t0 = time.time()
                raw = _call(model, prompt, s, vertical)
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                if min(img.size) < 512 or not _quality_ok(img):
                    log(f"[imagegen] {model.split('/')[-1]} ki image quality-gate se reject (try {attempt + 1})")
                    continue
                if qa_model and not _vision_ok(img, qa_model, log):
                    break                      # doosre model se nahi, naya seed se dobara (agla attempt)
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
