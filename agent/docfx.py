"""Documentary graphics for Dark History long videos (news-documentary style) - truth only.

  * 3D globe: spins to the place of the story and zooms in; a journey is drawn as a line
  * real old newspaper clippings (Library of Congress / Wikimedia Commons, only free licences / public
    domain) with the key line highlighted in yellow (found with OCR on the real page); in the documentary
    the camera pushes in and the highlighter + a red ring are drawn when the narrator SAYS the key word,
    and a stamp with the page's own printing date lands on it (no other stamp - nothing untrue on a page)
  * fact cards (exact dates and numbers from the narration that the Wikipedia article also has), landing
    like a stamp with a thump the moment the number is said
  * chapter cards
  * real statements from the Wikipedia article, read in a second voice, with a "read aloud" card
  * real photos of real people (free licence only) with a name card

Nothing is invented: no fake interviews, no fake news tickers, no footage from other channels.
studio.py calls bind(studio) once; every helper here then uses its http/run/log/font.
"""
import html
import json
import math
import os
import re
import shutil
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

S = None  # the studio module (set by bind)


def bind(studio):
    global S
    S = studio


W, H = 1920, 1080
GOLD, WHITE, DIM, RED = (232, 186, 92), (246, 243, 236), (175, 172, 165), (214, 58, 48)
ANTON = [os.path.expanduser("~/.local/share/fonts/Anton-Regular.ttf")]
REGULAR = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def _font(paths, size, fallback_bold=True):
    for p in paths:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return S.font(size) if (S and fallback_bold) else ImageFont.load_default()


def big_font(size):
    return _font(ANTON, size)


def body_font(size):
    return _font(REGULAR, size)


def _wrap(draw, text, fnt, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=fnt) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


# ---------------------------------------------------------------- overlay cards (transparent PNGs)

def chapter_card(n, title, path):
    """'CHAPTER 2' + the chapter title, in the upper part of the frame (captions sit in the middle)."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    band = Image.new("RGBA", (W, 330), (0, 0, 0, 0))
    bd = ImageDraw.Draw(band)
    for y in range(330):  # soft dark band
        a = int(190 * (1 - abs(y - 165) / 165) ** 0.6)
        bd.line([(0, y), (W, y)], fill=(6, 8, 12, a))
    img.alpha_composite(band, (0, 130))
    d = ImageDraw.Draw(img)
    f1, f2 = body_font(34), big_font(92)
    label = f"CHAPTER {n}"
    lw = d.textlength(label, font=f1) + 10 * len(label)
    x = (W - lw) / 2
    for ch in label:  # letter-spaced label
        d.text((x, 175), ch, font=f1, fill=GOLD)
        x += d.textlength(ch, font=f1) + 10
    lines = _wrap(d, title.upper(), f2, W - 360)[:2]
    y = 228
    for ln in lines:
        d.text(((W - d.textlength(ln, font=f2)) / 2, y), ln, font=f2, fill=WHITE)
        y += 104
    d.line([(W / 2 - 120, 160), (W / 2 + 120, 160)], fill=GOLD, width=3)
    d.line([(W / 2 - 120, y + 18), (W / 2 + 120, y + 18)], fill=GOLD, width=3)
    img.save(path)
    return path


def fact_card(big, label, path, source="Source: Wikipedia"):
    """A date or number card, big and centred in the upper half (the captions sit in the middle of the
    screen): a huge gold figure, what it is, and the source - readable on a phone in one second."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = 215
    while size > 120 and d.textlength(big, font=big_font(size)) > W - 360:
        size -= 10
    f1, f2, f3 = big_font(size), body_font(66), body_font(36)
    label = label.strip()
    while len(label) > 8 and d.textlength(label, font=f2) > W - 360:
        label = label[:-1]
    label = label.rstrip(" ,;:-")
    rows = [(big, f1, GOLD, 30), (label, f2, WHITE, 18), (source, f3, DIM, 0)]
    boxes = [d.textbbox((0, 0), t, font=f) for t, f, _, _ in rows]
    bw = max(b[2] - b[0] for b in boxes) + 160
    bh = sum(b[3] - b[1] + gap for b, (_, _, _, gap) in zip(boxes, rows)) + 2 * 38
    x0, y0 = (W - bw) / 2, max(24, 425 - bh)  # ends above the middle captions
    d.rounded_rectangle([x0, y0, x0 + bw, y0 + bh], radius=22, fill=(8, 10, 14, 215))
    d.rectangle([x0 + 40, y0, x0 + bw - 40, y0 + 8], fill=GOLD)
    y = y0 + 38
    for (t, f, col, gap), b in zip(rows, boxes):
        d.text(((W - (b[2] - b[0])) / 2 - b[0], y - b[1]), t, font=f, fill=col)
        y += b[3] - b[1] + gap
    img.save(path)
    return path


def name_card(name, desc, path):
    """Lower third for a real person: name + Wikipedia's own short description."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f1, f2 = big_font(66), body_font(32)
    desc = desc[:80]
    bw = max(d.textlength(name.upper(), font=f1), d.textlength(desc, font=f2)) + 80
    x0, y0 = 96, 812
    d.rectangle([x0, y0, x0 + bw, y0 + 150], fill=(8, 10, 14, 190))
    d.rectangle([x0, y0, x0 + 10, y0 + 150], fill=GOLD)
    d.text((x0 + 38, y0 + 12), name.upper(), font=f1, fill=WHITE)
    if desc:
        d.text((x0 + 40, y0 + 100), desc, font=f2, fill=DIM)
    img.save(path)
    return path


def silhouette_card(name, path):
    """A real person with no free-licence photo: a plain grey head-and-shoulders shape on a calm dark
    background, their name on a plate and 'No photo available'. Deliberately NOT a mugshot (no height
    lines, no number board, no police look) - victims and innocent people must never look like suspects.
    Everything important sits in the middle 2/3 of the frame, so the centre close-up keeps it."""
    img = Image.new("RGB", (W, H), (18, 20, 24))
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse([W / 2 - 620, 40, W / 2 + 620, 1000], fill=255)
    glow = glow.filter(ImageFilter.GaussianBlur(160))
    img = Image.composite(Image.new("RGB", (W, H), (46, 50, 58)), img, glow)
    shape = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(shape)
    cx = W // 2
    d.ellipse([cx - 112, 205, cx + 112, 470], fill=255)                     # head
    d.rectangle([cx - 52, 440, cx + 52, 520], fill=255)                     # neck
    d.rounded_rectangle([cx - 270, 495, cx + 270, 760], radius=150, fill=255)  # shoulders
    shape = shape.filter(ImageFilter.GaussianBlur(3))
    img = Image.composite(Image.new("RGB", (W, H), (92, 97, 106)), img, shape)
    canvas = img.convert("RGBA")
    d = ImageDraw.Draw(canvas)
    f1, f2 = big_font(64), body_font(28)
    name = (name or "").strip().upper()[:40]
    while len(name) > 4 and d.textlength(name, font=f1) > W - 560:
        name = name[:-1]
    label = "NO PHOTO AVAILABLE"
    lab_w = d.textlength(label, font=f2) + 6 * len(label)
    bw = max(d.textlength(name, font=f1), lab_w) + 120
    x0, y0 = (W - bw) / 2, 690
    d.rounded_rectangle([x0, y0, x0 + bw, y0 + 158], radius=14, fill=(10, 12, 16, 235))
    d.rectangle([x0, y0 + 152, x0 + bw, y0 + 158], fill=GOLD)
    d.text(((W - d.textlength(name, font=f1)) / 2, y0 + 16), name, font=f1, fill=WHITE)
    x = (W - lab_w) / 2
    for ch in label:  # letter-spaced, quiet grey
        d.text((x, y0 + 106), ch, font=f2, fill=DIM)
        x += d.textlength(ch, font=f2) + 6
    canvas.convert("RGB").save(path, quality=94)
    return path


def quote_card(name, year, path):
    """Top-left label while a real statement is read in a second voice."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f0, f1, f2 = big_font(120), big_font(54), body_font(30)
    who = f"{name.upper()}{', ' + str(year) if year else ''}"
    note = "Statement, read aloud"
    bw = max(d.textlength(who, font=f1), d.textlength(note, font=f2)) + 170
    x0, y0 = 80, 70
    d.rounded_rectangle([x0, y0, x0 + bw, y0 + 150], radius=16, fill=(8, 10, 14, 185))
    d.text((x0 + 26, y0 - 6), "“", font=f0, fill=GOLD)
    d.text((x0 + 120, y0 + 18), who, font=f1, fill=WHITE)
    d.text((x0 + 122, y0 + 96), note, font=f2, fill=DIM)
    img.save(path)
    return path


def evidence_card(caption, path, w=W, h=H):
    """Top-left label on a real photo or document of the case: 'REAL PICTURE' + what it shows.
    A 9:16 Short (h > w): the label sits lower, under YouTube's own top bar, and long captions are cut."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f1, f2 = body_font(28), big_font(46)
    caption = caption[:60]
    label = "REAL PICTURE  ·  WIKIMEDIA COMMONS"  # a photo, painting, map or document of the time - not AI
    while len(caption) > 8 and d.textlength(caption.upper(), font=f2) > w - 230:
        caption = caption[:-1]
    caption = caption.rstrip(" ,;:-")
    bw = max(d.textlength(label, font=f1), d.textlength(caption.upper(), font=f2)) + 70
    x0, y0 = (80, 70) if h <= w else (60, int(h * 0.13))
    d.rounded_rectangle([x0, y0, x0 + bw, y0 + 120], radius=14, fill=(8, 10, 14, 190))
    d.rectangle([x0, y0 + 14, x0 + 8, y0 + 106], fill=RED)
    d.text((x0 + 34, y0 + 14), label, font=f1, fill=GOLD)
    d.text((x0 + 34, y0 + 52), caption.upper(), font=f2, fill=WHITE)
    img.save(path)
    return path


SLAM_N = 6  # frames of the stamp-like landing (0.2 s at 30 fps)


def slam_frames(png):
    """Frames of a card landing like a stamp: 1.5x -> 1x around its own centre, fading in fast.
    Returns an ffmpeg image-sequence pattern."""
    card = Image.open(png).convert("RGBA")
    box = card.getbbox()
    if not box:
        return None
    part = card.crop(box)
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    stem = Path(png).with_suffix("")
    for j in range(SLAM_N):
        u = (j + 1) / SLAM_N
        z = 1 + 0.5 * (1 - u) ** 2
        p = part.resize((max(1, int(part.width * z)), max(1, int(part.height * z))), Image.BILINEAR)
        if u < 0.5:
            p.putalpha(p.getchannel("A").point(lambda v, a=u * 2: int(v * a)))
        fr = Image.new("RGBA", card.size, (0, 0, 0, 0))
        fr.alpha_composite(p, (int(max(0, cx - p.width / 2)), int(max(0, cy - p.height / 2))))
        fr.save(f"{stem}_slam{j:02d}.png")
    return f"{stem}_slam%02d.png"


def apply_overlays(clip, overlays, dur, out):
    """Burns timed transparent cards onto one scene clip (fade in / out). overlays: [(png, t0, t1)] or
    [(png, t0, t1, 'slam')]: a card that comes down like a stamp at t0 (big -> its size in 0.2 s)."""
    ins, fc, last, k = ["-i", clip], "", "0:v", 0
    for ov in overlays:
        png, t0, t1 = ov[:3]
        t1 = min(t1, dur - 0.05)
        if t1 - t0 < 0.8:
            continue
        if len(ov) > 3 and ov[3] == "slam":
            try:
                frames = slam_frames(png)
            except Exception as e:
                S.log(f"Stamp animation skipped: {str(e)[:120]}")
                frames = None
            if frames:
                # while the card is up, the picture behind it goes soft and a little darker
                fc += (f"[{last}]split[sa{k}][sb{k}];[sb{k}]boxblur=20:2,eq=brightness=-0.10,format=rgba,"
                       f"fade=t=in:st={t0:.3f}:d=0.2:alpha=1,fade=t=out:st={t1 - 0.35:.2f}:d=0.35:alpha=1[sl{k}];"
                       f"[sa{k}][sl{k}]overlay=0:0[sk{k}];")
                last = f"sk{k}"
                k += 1
                ins += ["-framerate", str(S.FPS), "-i", frames]
                fc += (f"[{k}:v]format=rgba,setpts=PTS+{t0:.3f}/TB[o{k}];"
                       f"[{last}][o{k}]overlay=0:0:eof_action=pass[b{k}];")
                last = f"b{k}"
                t0 = t0 + SLAM_N / S.FPS
                k += 1
                ins += ["-loop", "1", "-t", f"{dur:.3f}", "-i", png]
                fc += (f"[{k}:v]format=rgba,fade=t=out:st={t1 - 0.35:.2f}:d=0.35:alpha=1[o{k}];"
                       f"[{last}][o{k}]overlay=0:0:eof_action=pass:enable='gte(t,{t0:.3f})'[b{k}];")
                last = f"b{k}"
                continue
        k += 1
        ins += ["-loop", "1", "-t", f"{dur:.3f}", "-i", png]
        fc += (f"[{k}:v]format=rgba,fade=t=in:st={t0:.2f}:d=0.35:alpha=1,"
               f"fade=t=out:st={t1 - 0.35:.2f}:d=0.35:alpha=1[o{k}];"
               f"[{last}][o{k}]overlay=0:0:eof_action=pass[b{k}];")
        last = f"b{k}"
    if not k:
        return clip
    fc += f"[{last}]format=yuv420p[v]"
    S.run(["ffmpeg", "-y", *ins, "-filter_complex", fc, "-map", "[v]", "-t", f"{dur:.3f}", "-r", S.FPS,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-an", out])
    return out


# ---------------------------------------------------------------- 3D globe / map

LAND_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_land.geojson"
LAND = {"polys": None}


def land_polys(cache_dir):
    """Coastlines of the world (Natural Earth, public domain), downloaded once per run."""
    if LAND["polys"] is not None:
        return LAND["polys"]
    f = Path(cache_dir) / "ne_110m_land.geojson"
    try:
        if not f.exists():
            body, _ = S.http(LAND_URL, raw=True, timeout=60)
            f.write_bytes(body)
        gj = json.loads(f.read_text(encoding="utf-8"))
    except Exception as e:
        S.log(f"Globe: coastlines not available ({e})")
        LAND["polys"] = []
        return []
    polys = []
    for feat in gj.get("features", []):
        g = feat.get("geometry") or {}
        parts = [g["coordinates"]] if g.get("type") == "Polygon" else g.get("coordinates", [])
        for poly in parts:
            if poly and len(poly[0]) > 3:
                polys.append([(lat, lon) for lon, lat in poly[0]])
    LAND["polys"] = polys
    return polys


def _proj(lat, lon, lat0, lon0, R, cx, cy):
    p, l, p0, l0 = map(math.radians, (lat, lon, lat0, lon0))
    cosc = math.sin(p0) * math.sin(p) + math.cos(p0) * math.cos(p) * math.cos(l - l0)
    x = R * math.cos(p) * math.sin(l - l0)
    y = R * (math.cos(p0) * math.sin(p) - math.sin(p0) * math.cos(p) * math.cos(l - l0))
    if cosc < 0:  # behind the globe: pushed onto its edge
        n = math.hypot(x, y) or 1
        x, y = x * R / n, y * R / n
    return cx + x, cy - y, cosc >= 0


def _slerp(a, b, t):
    """Point at fraction t of the great circle from a to b (lat, lon in degrees)."""
    (la1, lo1), (la2, lo2) = [tuple(map(math.radians, p)) for p in (a, b)]
    v1 = (math.cos(la1) * math.cos(lo1), math.cos(la1) * math.sin(lo1), math.sin(la1))
    v2 = (math.cos(la2) * math.cos(lo2), math.cos(la2) * math.sin(lo2), math.sin(la2))
    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(v1, v2))))
    om = math.acos(dot)
    if om < 1e-6:
        return a
    s1, s2 = math.sin((1 - t) * om) / math.sin(om), math.sin(t * om) / math.sin(om)
    v = [s1 * x + s2 * y for x, y in zip(v1, v2)]
    return math.degrees(math.atan2(v[2], math.hypot(v[0], v[1]))), math.degrees(math.atan2(v[1], v[0]))


def _ang(a, b):
    (la1, lo1), (la2, lo2) = [tuple(map(math.radians, p)) for p in (a, b)]
    c = math.sin(la1) * math.sin(la2) + math.cos(la1) * math.cos(la2) * math.cos(lo1 - lo2)
    return math.acos(max(-1.0, min(1.0, c)))


def _ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def globe_frame(lat0, lon0, R, polys, pins, route=None, route_frac=0.0, label="", label_alpha=1.0):
    cx, cy = W / 2, H / 2
    img = Image.new("RGB", (W, H), (4, 6, 11))
    d = ImageDraw.Draw(img, "RGBA")
    for k in range(14, 0, -1):  # atmosphere glow
        r = R + k * 5
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(60, 110, 170, 6))
    d.ellipse([cx - R, cy - R, cx + R, cy + R], fill=(14, 30, 52))
    for g in range(-60, 90, 30):  # graticule
        pts = [_proj(g, lo, lat0, lon0, R, cx, cy) for lo in range(-180, 181, 4)]
        seg = [(x, y) for x, y, v in pts if v]
        if len(seg) > 1:
            d.line(seg, fill=(90, 130, 170, 40), width=1)
    for lo in range(-180, 180, 30):
        pts = [_proj(la, lo, lat0, lon0, R, cx, cy) for la in range(-90, 91, 4)]
        seg = [(x, y) for x, y, v in pts if v]
        if len(seg) > 1:
            d.line(seg, fill=(90, 130, 170, 40), width=1)
    for poly in polys:
        pts = [_proj(la, lo, lat0, lon0, R, cx, cy) for la, lo in poly]
        if not any(v for _, _, v in pts):
            continue
        xy = [(x, y) for x, y, _ in pts]
        d.polygon(xy, fill=(66, 84, 70), outline=(140, 160, 135))
    if route:
        n = max(2, int(len(route) * route_frac))
        seg = [_proj(la, lo, lat0, lon0, R, cx, cy) for la, lo in route[:n]]
        xy = [(x, y) for x, y, v in seg if v]
        if len(xy) > 1:
            d.line(xy, fill=(214, 58, 48, 90), width=16)
            d.line(xy, fill=(255, 210, 120, 255), width=6)
    for (la, lo, name, alpha) in pins:
        x, y, v = _proj(la, lo, lat0, lon0, R, cx, cy)
        if not v or alpha <= 0:
            continue
        a = int(255 * alpha)
        for k, rr in enumerate((46, 30, 16)):
            d.ellipse([x - rr, y - rr, x + rr, y + rr], outline=(214, 58, 48, int(a * (0.3 + 0.25 * k))), width=4)
        d.ellipse([x - 9, y - 9, x + 9, y + 9], fill=(255, 220, 140, a))
        if name:
            f = big_font(54)
            tw = d.textlength(name.upper(), font=f)
            bx = min(max(40, x + 40), W - tw - 80)
            d.rounded_rectangle([bx - 18, y - 92, bx + tw + 18, y - 22], radius=10, fill=(8, 10, 14, int(200 * alpha)))
            d.text((bx, y - 90), name.upper(), font=f, fill=(246, 243, 236, a))
    if label and label_alpha > 0:
        f = body_font(26)
        d.text((60, H - 60), label, font=f, fill=(175, 172, 165, int(255 * label_alpha)))
    return img


def globe_clip(place, dur, out, work, route=None):
    """place: (lat, lon, name). route: optional [(lat, lon, name), (lat, lon, name)] journey.
    Spins the globe to the place and zooms in; a journey is drawn as a growing line."""
    polys = land_polys(work)
    if not polys:
        return None
    fdir = Path(work) / f"{Path(out).stem}_frames"
    shutil.rmtree(fdir, ignore_errors=True)
    fdir.mkdir(parents=True)
    fps = 15
    n = max(8, int(math.ceil(dur * fps)))
    lat, lon, name = place
    if route:
        a, b = (route[0][0], route[0][1]), (route[1][0], route[1][1])
        path_pts = [_slerp(a, b, k / 120) for k in range(121)]
        mid = _slerp(a, b, 0.5)
        span = max(_ang(a, b), 0.05)
        r_end = min(1500.0, 0.36 * H / math.sin(min(span / 2 + 0.12, 1.4)))
        start = (mid[0] - 15, mid[1] - 50)
    else:
        path_pts, mid, r_end = None, (lat, lon), 1500.0
        start = (lat - 20, lon - 70)
    for k in range(n):
        t = k / max(1, n - 1)
        rot = _ease(t / 0.55)
        la0 = start[0] + (mid[0] - start[0]) * rot
        lo0 = start[1] + (((mid[1] - start[1]) + 540) % 360 - 180) * rot
        zoom = _ease((t - 0.45) / 0.45)
        R = 400 + (r_end - 400) * zoom
        if route:
            pins = [(route[0][0], route[0][1], route[0][2], _ease((t - 0.3) / 0.1)),
                    (route[1][0], route[1][1], route[1][2], _ease((t - 0.85) / 0.1))]
            img = globe_frame(la0, lo0, R, polys, pins, path_pts, _ease((t - 0.35) / 0.5),
                              "Map: Natural Earth (public domain) - Places: Wikipedia", _ease((t - 0.2) / 0.2))
        else:
            img = globe_frame(la0, lo0, R, polys, [(lat, lon, name, _ease((t - 0.7) / 0.15))], None, 0,
                              "Map: Natural Earth (public domain) - Location: Wikipedia", _ease((t - 0.2) / 0.2))
        img.save(fdir / f"{k:04d}.png")
    S.run(["ffmpeg", "-y", "-framerate", fps, "-i", fdir / "%04d.png", "-vf", f"fps={S.FPS},format=yuv420p",
           "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", out])
    shutil.rmtree(fdir, ignore_errors=True)
    return out


def wiki_coords(title):
    """(lat, lon) of a Wikipedia article (the article's own coordinates), or None."""
    q = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "coordinates", "titles": title,
                                "redirects": 1, "colimit": 1})
    try:
        for p in S.http("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values():
            c = (p.get("coordinates") or [None])[0]
            if c:
                return float(c["lat"]), float(c["lon"])
    except Exception as e:
        S.log(f"Coordinates for '{title}' failed: {e}")
    return None


# ---------------------------------------------------------------- newspaper clippings

def ocr_lines(img_path):
    """Lines of text with their boxes, read by Tesseract OCR from the real page image."""
    if not shutil.which("tesseract"):
        return []
    try:
        tsv = S.run(["tesseract", img_path, "stdout", "--psm", "3", "tsv"], timeout=600)
    except Exception as e:
        S.log(f"OCR failed: {str(e)[:150]}")
        return []
    lines = {}
    for row in tsv.splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or not c[11].strip():
            continue
        try:
            conf = float(c[10])
        except ValueError:
            continue
        if conf < 40:
            continue
        key = (c[2], c[3], c[4])
        x, y, w, h = map(int, c[6:10])
        ln = lines.setdefault(key, {"words": [], "boxes": [], "box": [x, y, x + w, y + h]})
        ln["words"].append(c[11])
        ln["boxes"].append([x, y, x + w, y + h])
        b = ln["box"]
        ln["box"] = [min(b[0], x), min(b[1], y), max(b[2], x + w), max(b[3], y + h)]
    return [{"text": " ".join(v["words"]), "box": v["box"], "words": list(zip(v["words"], v["boxes"]))}
            for v in lines.values()]


def _norm(w):
    return re.sub(r"[^a-z0-9]", "", (w or "").lower())


def _key_line(lines, keywords, min_hits=1):
    """The OCR line with most key words, and in it the box of the rarest-looking key word (or None)."""
    kws = [k.lower() for k in keywords if len(k) >= 4]
    best = None
    for ln in lines:
        t = ln["text"].lower()
        hits = sum(1 for k in kws if k in t)
        if hits >= min_hits and (not best or (hits, len(t)) > best[0]):
            best = ((hits, len(t)), ln)
    if not best:
        return None, None, None
    ln = best[1]
    word, wbox, rank = None, None, None
    for w, box in ln.get("words") or []:  # the longest key word OCR read as one word (ties: the first given)
        n = _norm(w)
        k = next((k for k in sorted(kws, key=len, reverse=True) if len(n) >= 4 and (k in n or n in k)), None)
        if k and (rank is None or (len(k), -kws.index(k)) > rank):
            word, wbox, rank = k, box, (len(k), -kws.index(k))
    return ln, word, wbox


def _stamp_img(label, scale=1.0):
    """A red rubber stamp (uneven ink, slightly turned) - only ever with a true label, e.g. the page's date."""
    f = big_font(int(64 * scale))
    tmp = ImageDraw.Draw(Image.new("L", (1, 1)))
    l, t, r, b = tmp.textbbox((0, 0), label, font=f)  # measured, whatever font is installed
    pad = int(26 * scale)
    w, h = (r - l) + 2 * pad, (b - t) + 2 * pad
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lw = max(3, int(7 * scale))
    d.rounded_rectangle([lw, lw, w - lw, h - lw], radius=int(12 * scale), outline=(178, 30, 34, 235), width=lw)
    d.text((pad - l, pad - t), label, font=f, fill=(178, 30, 34, 235))
    import random
    rnd = random.Random(label)
    ink = Image.new("L", img.size, 255)  # worn ink: small gaps
    di = ImageDraw.Draw(ink)
    for _ in range(int(w * h / 900)):
        x, y, r = rnd.randrange(w), rnd.randrange(h), rnd.randint(1, max(2, int(4 * scale)))
        di.ellipse([x - r, y - r, x + r, y + r], fill=rnd.randint(40, 170))
    a = ImageChops.multiply(img.getchannel("A"), ink.filter(ImageFilter.GaussianBlur(0.8)))
    img.putalpha(a)
    return img.rotate(7, expand=True, resample=Image.BICUBIC)


TILT = -1.2  # degrees the paper clipping lies turned on the desk


class Clipping:
    """A real page laid on a dark desk as a paper clipping; the key line can be marked step by step:
    hl (0-1) = how far the yellow highlighter has run, circle (0-1) = how much of the red ring around the
    key word is drawn (an underline when OCR gave no word box), stamp_k (0-1) = how far the stamp has come
    down. `scale` renders bigger so the camera can move in without blur."""

    def __init__(self, page, ln, wbox, caption, stamp=None, scale=1.0):
        img = Image.open(page).convert("RGB")
        self.scale, self.caption, self.stamp = scale, caption, stamp
        x0, y0, x1, y1 = ln["box"]
        cw = int(min(img.width, max((x1 - x0) * 1.6, 900)))
        ch = int(min(img.height, cw * 0.62))
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        left = int(min(max(0, cx - cw / 2), img.width - cw))
        top = int(min(max(0, cy - ch / 2), img.height - ch))
        crop = img.crop((left, top, left + cw, top + ch))
        pw = int(1500 * scale)
        k = pw / crop.width
        if crop.height * k > 860 * scale:
            k = 860 * scale / crop.height
        self.paper = crop.resize((int(crop.width * k), int(crop.height * k)), Image.LANCZOS)
        tr = lambda b: [(b[0] - left) * k, (b[1] - top) * k, (b[2] - left) * k, (b[3] - top) * k]  # noqa: E731
        self.line, self.word, self.tr = tr(ln["box"]), (tr(wbox) if wbox else None), tr
        # free space to the next word on each side, so the ring goes round this word only
        self.gaps = (None, None)
        if wbox and ln.get("words"):
            others = [b for _, b in ln["words"] if list(b) != list(wbox)]
            gl = [wbox[0] - b[2] for b in others if b[2] <= wbox[0] + 2 and b[1] < wbox[3] and b[3] > wbox[1]]
            gr = [b[0] - wbox[2] for b in others if b[0] >= wbox[2] - 2 and b[1] < wbox[3] and b[3] > wbox[1]]
            self.gaps = (max(0, min(gl)) * k if gl else None, max(0, min(gr)) * k if gr else None)
        Wc, Hc = int(W * scale), int(H * scale)
        self.size = (Wc, Hc)
        desk = img.resize((Wc, Hc)).filter(ImageFilter.GaussianBlur(18 * scale)).point(lambda v: int(v * 0.28))
        pwid, phei = self.paper.size
        sh = Image.new("RGBA", (pwid + int(60 * scale), phei + int(60 * scale)), (0, 0, 0, 0))
        o = int(30 * scale)
        ImageDraw.Draw(sh).rectangle([o, o, pwid + o, phei + o], fill=(0, 0, 0, 170))
        sh = sh.filter(ImageFilter.GaussianBlur(16 * scale)).rotate(TILT, expand=True)
        # the paper lies a little turned; it is turned ONCE and the marks are drawn on it at the turned spots
        self.rpaper = self.paper.convert("RGBA").rotate(TILT, expand=True, resample=Image.BICUBIC)
        rw = self.rpaper.size
        self.pos = ((Wc - rw[0]) // 2, (Hc - int(60 * scale) - rw[1]) // 2)
        self.desk = desk.convert("RGBA")
        self.desk.alpha_composite(sh, (self.pos[0] - int(18 * scale), self.pos[1] - int(10 * scale)))
        d = ImageDraw.Draw(self.desk)
        d.rectangle([0, Hc - int(64 * scale), Wc, Hc], fill=(8, 10, 14, 220))
        d.text((int(40 * scale), Hc - int(50 * scale)), caption[:120], font=body_font(int(28 * scale)),
               fill=(230, 226, 215))
        self.stamp_img = _stamp_img(stamp, scale) if stamp else None
        self._cache = {}

    def rp(self, x, y):
        """A point on the flat paper -> the same point on the turned paper (PIL's own rotate maths)."""
        a = math.radians(-TILT)
        dx, dy = x - self.paper.width / 2, y - self.paper.height / 2
        return (self.rpaper.width / 2 + dx * math.cos(a) - dy * math.sin(a),
                self.rpaper.height / 2 + dx * math.sin(a) + dy * math.cos(a))

    def target(self):
        """Where the key line is on the canvas (for the camera)."""
        x0, y0, x1, y1 = self.word or self.line
        x, y = self.rp((x0 + x1) / 2, (y0 + y1) / 2)
        return self.pos[0] + x, self.pos[1] + y

    def _ring(self, u):
        """Strokes [(points, width)] of the ring round the key word once fraction u of it is drawn.
        A rounded box (superellipse) whose sides run down the middle of the space to the next word, so it
        never touches the neighbours (the line gets thinner in a tight gap). It is tall
        enough that the inner edge of the line clears the word's corners."""
        s = self.scale
        a0, b0, a1, b1 = self.word
        hh = (b1 - b0) / 2
        ml, mr = [None if g is None else max(g / 2, 2.0) for g in self.gaps]
        # a side with no word next to it gets a little more room than the other side, not a lot (even look)
        ml = ml if ml is not None else (mr + 4 * s if mr is not None else hh)
        mr = mr if mr is not None else ml + 4 * s
        lw = max(2, min(int(6 * s), int(min(ml, mr) * 0.45)))
        n = 6.0
        rx = (a1 - a0 + ml + mr) / 2
        cx, cy = (a0 - ml + a1 + mr) / 2, (b0 + b1) / 2
        hw, rxi = max(a1 - cx, cx - a0), rx - lw / 2 - 1
        q = min(0.97, (hw / rxi) ** n) if rxi > hw else 0.97
        ry = min(hh / (1 - q) ** (1 / n) + lw / 2 + 3 * s, 2.4 * hh + lw)

        def path(t0, t1, ryy, dy):
            out, steps = [], max(2, int(abs(t1 - t0) / 3))
            for j in range(steps + 1):
                th = math.radians(t0 + (t1 - t0) * j / steps)
                c, sn = math.cos(th), math.sin(th)
                out.append(self.rp(cx + rx * math.copysign(abs(c) ** (2 / n), c),
                                   cy + dy + ryy * math.copysign(abs(sn) ** (2 / n), sn)))
            return out

        sweep = 400 * u
        strokes = [(path(200, 200 + sweep, ry, 0), lw)]
        if sweep > 300:  # the pen goes round a second time, a little lower and looser (same sides)
            strokes.append((path(200, 200 + sweep - 300, ry * 1.07, 2 * s), max(2, lw - 2)))
        return strokes

    def frame(self, hl=1.0, circle=1.0, stamp_k=0.0):
        key = (round(hl, 3), round(circle, 3), round(stamp_k, 3))
        if key in self._cache:
            return self._cache[key]
        s = self.scale
        paper = self.rpaper
        x0, y0, x1, y1 = self.line
        pad = max(6 * s, (y1 - y0) / 4)
        if hl > 0:  # highlighter: a yellow band multiplied onto the paper, running left to right
            mark = Image.new("RGBA", paper.size, (255, 255, 255, 255))
            xe = x0 - pad + (x1 - x0 + 2 * pad) * _ease(hl)
            ImageDraw.Draw(mark).polygon([self.rp(x0 - pad, y0 - pad), self.rp(xe, y0 - pad), self.rp(xe, y1 + pad),
                                          self.rp(x0 - pad, y1 + pad)], fill=(255, 226, 60, 255))
            paper = ImageChops.multiply(paper, mark)
        else:
            paper = paper.copy()
        d = ImageDraw.Draw(paper)
        red, lw = (200, 30, 30, 235), max(3, int(6 * s))
        if circle > 0 and self.word:  # a ring round the word: a bit more than one turn, two strokes
            for pts, wid in self._ring(_ease(circle)):
                if len(pts) > 1:
                    d.line(pts, fill=red, width=wid, joint="curve")
        elif circle > 0:  # no word box: a red underline drawn under the line
            yy = y1 + pad + 4 * s
            d.line([self.rp(x0, yy), self.rp(x0 + (x1 - x0) * _ease(circle), yy)], fill=red, width=lw)
        if self.stamp_img is not None and stamp_k > 0:
            k = 1.0 + 0.6 * (1 - _ease(stamp_k))  # comes down from above, lands at full size
            st = self.stamp_img.resize((max(1, int(self.stamp_img.width * k)), max(1, int(self.stamp_img.height * k))))
            if stamp_k < 1:
                st.putalpha(st.getchannel("A").point(lambda v: int(v * _ease(stamp_k * 1.6))))
            # just above the end of the key line, so it is in the shot when the camera is close
            sw, sh = self.stamp_img.size
            cx, cy = self.rp(min(self.paper.width - sw / 2 - 20 * s, x1 - sw * 0.2),
                             max(sh / 2 + 10 * s, y0 - pad - sh * 0.6))
            paper.alpha_composite(st, (int(max(0, cx - st.width / 2)), int(max(0, cy - st.height / 2))))
        canvas = self.desk.copy()
        canvas.alpha_composite(paper, self.pos)
        out = canvas.convert("RGB")
        if all(v in (0.0, 1.0) for v in key):  # settled states repeat for many frames; moving ones never
            self._cache[key] = out
        return out


def highlight_clipping(page, keywords, out, caption, min_hits=1, lines=None, stamp=None):
    """Finds the line with the key words on the real page, crops around it, marks it with a yellow
    highlighter (+ a red ring round the key word) and lays the clipping on a dark desk. Returns what an
    animated version needs ({page, line, word, caption, stamp}) or False if the words are not on the page."""
    lines = ocr_lines(page) if lines is None else lines
    ln, word, wbox = _key_line(lines, keywords, min_hits)
    if not ln:
        return False
    Clipping(page, ln, wbox, caption, stamp).frame(1.0, 1.0, 1.0).save(out, quality=94)
    return {"page": str(page), "line": ln, "word": word, "wbox": wbox, "caption": caption, "stamp": stamp,
            "still": str(out)}


def doc_clip(doc, dur, t_word, out, fps=None):
    """The clipping as a moving shot: the camera slowly pushes in on the key line; when the narrator says the
    key word the highlighter runs and the ring is drawn; a true stamp (e.g. the page's date) lands 0.7 s
    later. A scene longer than 6 s cuts once to a closer shot (one framing never stays more than ~6 s).
    Returns (out, [(time, 'scribble'|'stamp')]) for the sound effects."""
    import subprocess
    fps = fps or S.FPS
    c = Clipping(doc["page"], doc["line"], doc.get("wbox"), doc["caption"], doc.get("stamp"), scale=1.5)
    n = max(2, int(round(dur * fps)))
    t_word = min(max(0.4, t_word), max(0.4, dur - 1.2))
    t_stamp = t_word + 0.7 if doc.get("stamp") else None
    cut = round(dur / 2 * fps) / fps if dur > 6.0 else None
    tx, ty = c.target()
    Wc, Hc = c.size
    p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                          "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                          "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    try:
        for f in range(n):
            t = f / fps
            hl = (t - t_word + 0.15) / 0.55
            ring = (t - t_word) / 0.5
            sk = (t - t_stamp) / 0.14 if t_stamp else 0.0
            img = c.frame(max(0.0, min(1.0, hl)), max(0.0, min(1.0, ring)), max(0.0, min(1.0, sk)))
            if cut is not None and t >= cut:  # second shot: closer on the key line, still drifting in
                u = (t - cut) / max(0.1, dur - cut)
                z, pull = 1.32 + 0.1 * u, 0.85
            else:
                u = t / (cut or dur)
                z, pull = 1.0 + 0.16 * _ease(u), 0.7 * _ease(u)
            shake = 0.0
            if t_stamp and 0 <= t - t_stamp - 0.14 < 0.16:  # the stamp's hit shakes the camera a little
                shake = 6 * math.sin((t - t_stamp) * 90)
            cx = Wc / 2 + (tx - Wc / 2) * pull + 12 * math.sin(t * 0.7) + shake
            cy = Hc / 2 + (ty - Hc / 2) * pull + 8 * math.cos(t * 0.5)
            w, h = Wc / z, Hc / z
            x0 = min(max(0, cx - w / 2), Wc - w)
            y0 = min(max(0, cy - h / 2), Hc - h)
            p.stdin.write(img.crop((int(x0), int(y0), int(x0 + w), int(y0 + h))).resize((W, H), Image.BILINEAR)
                          .tobytes())
    finally:
        p.stdin.close()
        p.wait()
    if p.returncode:
        raise RuntimeError(f"ffmpeg failed on the clipping animation ({p.returncode})")
    cues = [(t_word, "scribble")] + ([(t_stamp + 0.12, "stamp")] if t_stamp else [])
    return out, cues


def word_time(scenes, durs, i, words, frac=0.35):
    """When (seconds from the start of scene i) the narrator says the first of `words` in that scene's
    line: from the real voice timing when known, else by its position in the line."""
    line = scenes[i]["ur"].split()
    keys = [_norm(w) for w in words if _norm(w)]
    k = next((j for j, w in enumerate(line) if any(len(_norm(w)) >= 2 and (key == _norm(w) or
             (len(key) >= 4 and (key in _norm(w) or _norm(w).startswith(key[:5])))) for key in keys)), None)
    start = sum(durs[:i])
    times = (S.WORD_TIMES or {}).get(i) if S else None
    if k is not None and times and len(times) == len(line) and times[k]:
        return max(0.0, min(durs[i] - 0.3, times[k][0] - start))
    if k is not None:
        return durs[i] * k / max(1, len(line))
    return durs[i] * frac


def loc_pages(keywords, year):
    """Real newspaper pages from Chronicling America (Library of Congress) for the year; only pages up
    to 1928 (public domain in the US)."""
    if year > 1928:
        return []
    q = urllib.parse.urlencode({"q": " ".join(keywords), "dates": f"{year}/{year}", "fo": "json", "c": 8})
    try:
        data = S.http(f"https://www.loc.gov/collections/chronicling-america/?{q}", timeout=60)
    except Exception as e:
        S.log(f"Chronicling America search failed: {str(e)[:150]}")
        return []
    out = []
    for r in data.get("results", []):
        date = str(r.get("date") or "")
        if not date[:4].isdigit() or int(date[:4]) > 1928:
            continue
        urls = [u for u in r.get("image_url") or [] if "iiif" in u or u.endswith(".jpg")]
        if not urls:
            continue
        u = urls[-1].split("#")[0]
        u = re.sub(r"/full/[^/]+/0/default\.jpg", "/full/2000,/0/default.jpg", u)
        paper = re.split(r"\s*[\[(,]", str(r.get("title") or "Newspaper"))[0].strip().title()
        out.append({"url": u, "date": date[:10], "paper": paper or "Newspaper"})
    return out


def newspaper_clipping(name, year, keywords, out, work):
    """(path, credit) of a highlighted real clipping about the story, or None."""
    tries, stamps = [], {}
    for p in loc_pages(keywords, year)[:5]:
        tries.append((p["url"], f"{p['paper']}, {p['date']} - Chronicling America, Library of Congress",
                      f"{p['paper']}, {p['date']} - Chronicling America, Library of Congress (public domain)"))
        stamps[p["url"]] = date_stamp(p["date"])  # the page's own printing date - the only stamp we put on it
    used = set()
    word = (keywords or [name])[0]
    # Wikimedia Commons: free-licence / public-domain newspaper scans of any year
    for q in (f"{name} newspaper {year}", f"{name} front page", f"{word} {year} newspaper", f"{word} headline"):
        for _ in range(2):
            got = S.commons(q, used, match=False)  # newspaper scans: checked by their own rule below
            if not got:
                break
            used.add(got[0])
            if re.search(r"newspaper|herald|times|gazette|tribune|journal|front page|headline|news|post|"
                         r"chronicle|daily|evening|world|sun\b|mirror|express|telegraph", got[1], re.I):
                tries.append((got[0], got[1].split(" - ")[0][:90] + " - Wikimedia Commons", got[1]))
    if not tries:
        S.log(f"Newspaper: no free page found for {name} ({year})")
    for k, (url, caption, credit) in enumerate(tries[:8]):
        page = Path(work) / f"news_{Path(out).stem}_{k}.jpg"
        try:
            S.download(url, page)
            Image.open(page).convert("RGB").save(page, quality=95)
        except Exception as e:
            S.log(f"Newspaper page download failed: {str(e)[:120]}")
            continue
        doc = highlight_clipping(page, keywords, out, caption, stamp=stamps.get(url))
        if doc:
            S.log(f"Newspaper clipping: {caption}")
            return out, credit, doc
    return None


def date_stamp(date):
    """'1912-04-15' -> '15 APR 1912' (None when the date is not a full, real date)."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", date or "")
    if not m or not 1 <= int(m.group(2)) <= 12:
        return None
    return f"{int(m.group(3))} {MONTHS[int(m.group(2)) - 1][:3].upper()} {m.group(1)}"


# ---------------------------------------------------------------- real people (free photo + name card)

def person_photo(title, out):
    """(path, name, description, credit) for a real person's Wikipedia article - only when the photo is
    on Wikimedia Commons with a free licence (local 'fair use' photos are skipped)."""
    q = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "pageimages|description",
                                "piprop": "name", "titles": title, "redirects": 1})
    try:
        page = next(iter(S.http("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values()))
    except Exception as e:
        S.log(f"Person '{title}' lookup failed: {e}")
        return None
    fname, desc = page.get("pageimage"), page.get("description") or ""
    if not fname or "missing" in page:
        return None
    q = urllib.parse.urlencode({"action": "query", "format": "json", "titles": f"File:{fname}",
                                "prop": "imageinfo", "iiprop": "url|extmetadata", "iiurlwidth": 1400})
    try:
        fp = next(iter(S.http("https://commons.wikimedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values()))
    except Exception:
        return None
    ii = (fp.get("imageinfo") or [None])[0]
    if not ii:  # not on Commons (e.g. a non-free local file)
        return None
    meta = ii.get("extmetadata", {})
    lic = meta.get("LicenseShortName", {}).get("value", "")
    if not any(k in lic.lower() for k in S.OK_LICENSES) or "-nd" in lic.lower() or " nc" in lic.lower():
        return None
    try:
        S.download(ii.get("thumburl") or ii["url"], out)
        Image.open(out).convert("RGB").save(out, quality=94)
    except Exception:
        return None
    artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))[:60].strip() or "Unknown"
    return out, page.get("title", title), desc, f"{fname} - {artist} ({lic}), Wikimedia Commons"


# ---------------------------------------------------------------- the case's own real photos

JUNK_FILE = re.compile(r"icon|logo|flag|symbol|wiki|edit[-_ ]|question[-_ ]book|ambox|padlock|portal|crystal|"
                       r"nuvola|disambig|stub|signature|coat[-_ ]of[-_ ]arms|seal[-_ ]of|locator|location[-_ ]map|"
                       r"blank|placeholder|commons|button|arrow|star[-_ ]|\.svg$|\.gif$|\.tiff?$|\.webm$|\.ogg$", re.I)
EVIDENCE_STOP = {"file", "jpg", "jpeg", "png", "photo", "photograph", "image", "picture", "taken", "shows", "showing",
                 "view", "copy", "original", "public", "domain", "circa", "unknown", "author", "source", "own", "work",
                 "description", "english", "with", "from", "this", "that", "which", "into", "after", "before", "near"}


def _words(s):
    return {w for w in re.findall(r"[a-z]{4,}", (s or "").lower()) if w not in EVIDENCE_STOP and w not in S.STOP}


def _file_key(s):
    """File names and wikitext in one spelling (_ or space, %20, &amp;, upper or lower case)."""
    return re.sub(r"[\s_]+", " ", html.unescape(urllib.parse.unquote(s or ""))).lower()


def case_images(title, limit=40):
    """Real photos and documents used in the story's own Wikipedia article that are on Wikimedia Commons with a
    free licence (local 'fair use' files are not on Commons, so they never come back): [{url, caption,
    words, credit, lead, wide}]."""
    q = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "images|pageimages|revisions",
                                "piprop": "name", "rvprop": "content", "rvslots": "main",
                                "imlimit": 60, "titles": title, "redirects": 1})
    try:
        page = next(iter(S.http("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values()))
    except Exception as e:
        S.log(f"Case photos lookup failed: {str(e)[:150]}")
        return []
    lead = (page.get("pageimage") or "").replace("_", " ")
    names = [i["title"] for i in page.get("images") or [] if not JUNK_FILE.search(i.get("title", ""))]
    # only pictures the article's own text puts there: 'images' also lists the ones that navigation boxes and
    # portal links bring in (a 1990 computer, the Computing icon, was shown as a 'real picture' of a murder case)
    try:
        body = _file_key(page["revisions"][0]["slots"]["main"]["*"])
    except (KeyError, IndexError, TypeError):
        body = ""
    own = [n for n in names if _file_key(n.split(":", 1)[-1]) in body or n.split(":", 1)[-1] == lead]
    if len(own) < len(names):
        S.log(f"Pictures from navigation boxes left out: {len(names) - len(own)}")
    names = own[:limit]
    if not names:
        return []
    q = urllib.parse.urlencode({"action": "query", "format": "json", "titles": "|".join(names[:50]),
                                "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1920})
    try:
        pages = S.http("https://commons.wikimedia.org/w/api.php?" + q, timeout=40)["query"]["pages"].values()
    except Exception as e:
        S.log(f"Case photos licence check failed: {str(e)[:150]}")
        return []
    out = []
    for p in pages:
        ii = (p.get("imageinfo") or [None])[0]
        if not ii or "missing" in p:
            continue
        if ii.get("mime") not in ("image/jpeg", "image/png") or ii.get("width", 0) < 500 or ii.get("height", 0) < 380:
            continue
        meta = ii.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if not any(k in lic.lower() for k in S.OK_LICENSES) or "-nd" in lic.lower() or " nc" in lic.lower():
            continue
        fname = p["title"].replace("File:", "")
        desc = re.sub(r"<[^>]+>", " ", meta.get("ImageDescription", {}).get("value", ""))
        desc = re.sub(r"\s+", " ", desc).strip()[:300]
        clean = re.sub(r"\.(jpe?g|png)$", "", fname, flags=re.I).replace("_", " ")
        clean = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", clean)  # 'SomertonManCode' -> 'Somerton Man Code'
        clean = re.sub(r"\b(?:restored|retouched|cropped|edited|crop|LOC|stbd|port|bw|hq|hd)\b|\(\s*\)|\b\d+\b",
                       " ", clean, flags=re.I)
        clean = re.sub(r"\s+", " ", clean).strip(" -_,.()")
        first = re.split(r"(?<=[a-z])[.;]\s", desc)[0].strip(" .")
        if 8 <= len(first) <= 52:
            caption = first  # the photo's own description says best what it shows
        elif 4 <= len(clean) <= 48 and len(re.findall(r"[A-Za-z]{3,}", clean)) >= 2:
            caption = clean
        else:
            cut = first[:52].rsplit(" ", 1)[0].rstrip(" ,;:-") if len(first) > 52 else ""
            caption = cut if len(cut) >= 12 else "From the historical record"
        caption = re.sub(r"\(\s*[A-Za-z]*-?\s*\)", "", caption)
        caption = re.sub(r"(?:\s+(?:in|of|the|from|a|an|at|on|to|and|with|by|for))+\s*$", "", caption,
                         flags=re.I).strip(" ,;:-")
        artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))[:60].strip() or "Unknown"
        out.append({"url": ii.get("thumburl") or ii["url"], "caption": caption, "words": _words(f"{clean} {desc}"),
                    "credit": f"{fname} - {artist} ({lic}), Wikimedia Commons", "lead": fname == lead,
                    "wide": ii["width"] >= ii["height"]})
    out.sort(key=lambda c: (not c["lead"], not c["wide"]))
    return out


def case_evidence(story, scenes, durs, work, offline, max_n=10, short=False):
    """Puts the case's own real photos on the scenes that talk about what they show (before the AI pictures
    are made, so no AI picture is wasted): the article's main photo on the very first line when it does not
    give the answer away, the others where the narration names what they show (rare shared words), at most
    one per scene and never two in a row. Returns credits.
    short=True (a 9:16 Short): never on the hook (the big question is on screen there), vertical label, and
    at least one real picture whenever the article has one (the lead photo on the best-matching line)."""
    if offline or not story.get("wikipedia"):
        return []
    imgs = case_images(story["wikipedia"])
    if not imgs:
        S.log("No free-licence photos in the article - no real evidence shots")
        return []
    if short:
        imgs.sort(key=lambda c: (not c["lead"], c["wide"]))  # a tall photo fills a vertical Short best
    work = Path(work)
    texts = [_words(" ".join([s.get("ur", ""), s.get("archive", ""), s.get("query", "")])) for s in scenes]
    df = {}
    for t in texts:
        for w in t:
            df[w] = df.get(w, 0) + 1
    common = {w for w, n in df.items() if n > max(3, len(scenes) * 0.3)}  # the topic's own name etc.
    try:
        late = S.answer_tokens(story)
    except Exception:
        late = set()
    story_start = _first(scenes, lambda s: not any(s.get(k) for k in SPECIAL))
    taken, credits, placed = set(), [], 0

    def free(i):
        if short:
            return 1 <= i < len(scenes) and not {i - 1, i, i + 1} & taken and durs[i] >= 2.0
        return (0 <= i < len(scenes) and i not in taken and i - 1 not in taken and i + 1 not in taken
                and durs[i] >= 3.0 and not scenes[i].get("quote") and not scenes[i].get("outro")
                and i not in (story_start, (story_start or 0) + 1))
    cw, ch = (1080, 1920) if short else (W, H)

    def put(i, img):
        p = work / f"evidence_{i:03d}.jpg"
        try:
            S.download(img["url"], p)
            Image.open(p).convert("RGB").save(p, quality=94)
        except Exception as e:
            S.log(f"Evidence photo download failed: {str(e)[:120]}")
            return False
        # a real document or printed page: mark the line the narration talks about with a highlighter
        try:
            lines = [ln for ln in ocr_lines(str(p)) if len(re.findall(r"[A-Za-z]{3,}", ln["text"])) >= 3]
            if len(lines) >= 4:
                hl = work / f"evidence_{i:03d}_hl.jpg"
                doc = highlight_clipping(str(p), sorted(_words(scenes[i].get("ur", "")) - common), hl,
                                         img["caption"], min_hits=2, lines=lines)
                if doc:
                    p = hl
                    scenes[i]["doc"] = doc  # the documentary animates it (ring drawn on the spoken word)
                    S.log(f"Document line highlighted on scene {i}")
        except Exception as e:
            S.log(f"Document highlight skipped: {str(e)[:120]}")
        scenes[i].update(asset=p, kind="image", asset2=None, ai_pic=False, ai_made=False, evidence=True,
                         evidence_lead=img["lead"])
        scenes[i].setdefault("overlays", []).append((evidence_card(img["caption"], work / f"card_ev{i}.png", cw, ch),
                                                     0.3, min(durs[i] - 0.2, 4.3)))
        credits.append(img["credit"])
        taken.add(i)
        S.log(f"Real evidence on scene {i}: {img['caption']}")
        return True

    rest = list(imgs)
    # the first thing seen: the real thing itself (LEMMiNO-style), unless it would give the answer away
    lead = next((c for c in imgs if c["lead"]), None)
    if not short and lead and scenes and scenes[0].get("cold_open") and not (lead["words"] & late):
        if put(0, lead):
            rest.remove(lead)
            placed += 1
    # the others where the narration talks about what they show
    pairs = []
    for img in rest:
        key = img["words"] - common
        for i, t in enumerate(texts):
            score = sum(1.0 / df[w] for w in key & t)
            if score >= 1.0:
                pairs.append((score, i, id(img), img))
    done = set()
    for score, i, k, img in sorted(pairs, key=lambda x: -x[0]):
        if placed >= max_n:
            break
        if k in done or not free(i) or scenes[i].get("teaser"):
            continue
        if put(i, img):
            done.add(k)
            placed += 1
    if short and not placed:  # a Short always shows at least one real picture when the article has one
        spots = [i for i in range(1, len(scenes)) if free(i)]
        for img in [c for c in imgs if not (c["words"] & late)][:3]:
            if not spots:
                break
            i = max(spots, key=lambda j: (len((img["words"] - common) & texts[j]), -j))
            if put(i, img):
                placed += 1
                break
            spots.remove(i)
    S.log(f"Real evidence shots: {placed} (of {len(imgs)} free photos in the article)")
    return credits


# ---------------------------------------------------------------- facts on screen

DATE_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)? (" + "|".join(MONTHS) + r"),? (1[0-9]{3}|20[0-2][0-9])\b|"
                     r"\b(" + "|".join(MONTHS) + r") (\d{1,2})(?:st|nd|rd|th)?,? (1[0-9]{3}|20[0-2][0-9])\b")
NUM_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d{2,6})\s+(people|passengers|crew members|crew|men|women|children|"
                    r"dead|deaths|victims|survivors|lives|soldiers|sailors|miles|kilometres|kilometers|feet|metres|"
                    r"meters|tons|tonnes|days|hours|minutes|buildings|homes|houses|ships|aircraft|bodies)\b", re.I)


def _date_in(day, month, year, full):
    pats = [rf"\b{day}(?:st|nd|rd|th)? {month},? {year}\b", rf"\b{month} {day}(?:st|nd|rd|th)?,? {year}\b"]
    return any(re.search(p, full) for p in pats)


def find_fact(line, full):
    """('15 APRIL 1912', 'what the date is') / ('1,517', 'PEOPLE') when the line has an exact date or count
    that the Wikipedia article also has; else None."""
    m = DATE_RE.search(line)
    if m:
        day, month, year = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(4), m.group(6))
        if _date_in(day, month, year, full):
            return f"{int(day)} {month.upper()} {year}", "Date"
    m = NUM_RE.search(line)
    if m:
        num, what = m.group(1), m.group(2)
        if int(num.replace(",", "")) >= 10 and not re.fullmatch(r"1[0-9]{3}|20[0-2][0-9]", num) and \
                re.search(rf"\b{re.escape(num)}\b", full):
            return num, what.upper()
    return None


# ---------------------------------------------------------------- the package for one video

SPECIAL = ("teaser", "cold_open", "outro", "quote")


def _first(scenes, pred, start=0):
    return next((i for i in range(start, len(scenes)) if pred(scenes[i])), None)


def enhance(story, scenes, durs, work, offline):
    """Decides the documentary graphics for every scene (after the normal footage was found):
    sets sc['asset'] / sc['kind'] for globe, newspaper and person photos, and sc['overlays'] for cards.
    Returns extra credits for the description. Any single problem only skips that one graphic."""
    work = Path(work)
    credits, busy = [], {i for i, s in enumerate(scenes) if s.get("evidence")}  # real case photos stay
    full = story.get("full_facts") or ""
    for sc in scenes:
        sc.setdefault("overlays", [])
    story_start = _first(scenes, lambda s: not any(s.get(k) for k in SPECIAL))

    def ok(i, need=3.5):
        return i is not None and i not in busy and durs[i] >= need and not scenes[i].get("quote")

    # chapter cards: first real scene of every chapter (upper part of the frame, captions stay readable)
    titles = [c.get("title", "") for c in story.get("chapters", [])]
    for c, title in enumerate(titles):
        i = _first(scenes, lambda s: s.get("chapter") == c and not any(s.get(k) for k in SPECIAL))
        if i is not None:
            png = chapter_card(c + 1, title, work / f"card_ch{c}.png")
            scenes[i]["overlays"].append((png, 0.15, min(3.4, durs[i])))
    if offline:
        return credits

    # globe: zoom to the place where the story happens, at the start of the story
    place = story.get("place") or {}
    coords = wiki_coords(story.get("wikipedia") or "") if story.get("wikipedia") else None
    if not coords and place.get("wikipedia"):
        coords = wiki_coords(place["wikipedia"])
    if coords and ok(story_start):
        try:
            p = globe_clip((coords[0], coords[1], place.get("name") or ""), durs[story_start],
                           work / f"globe_{story_start:03d}.mp4", work)
            if p:
                scenes[story_start].update(asset=p, kind="video", asset2=None, ai_pic=False, ai_made=False)
                busy.add(story_start)
                credits.append("Map: Natural Earth (public domain)")
                S.log(f"Globe: zoom to {place.get('name') or story.get('wikipedia')} {coords}")
        except Exception as e:
            S.log(f"Globe failed: {str(e)[:200]}")
    # journey line on the globe, on the scene that first names the destination
    route = story.get("route") or {}
    if route.get("from_wikipedia") and route.get("to_wikipedia"):
        a, b = wiki_coords(route["from_wikipedia"]), wiki_coords(route["to_wikipedia"])
        to_word = (route.get("to") or "").split(",")[0].strip().lower()
        i = _first(scenes, lambda s: to_word and to_word in s["ur"].lower() and not any(s.get(k) for k in SPECIAL),
                   (story_start or 0) + 1)
        if a and b and ok(i) and _ang(a, b) > 0.02:
            try:
                p = globe_clip((b[0], b[1], route.get("to", "")), durs[i], work / f"route_{i:03d}.mp4", work,
                               route=[(a[0], a[1], route.get("from", "")), (b[0], b[1], route.get("to", ""))])
                if p:
                    scenes[i].update(asset=p, kind="video", asset2=None, ai_pic=False, ai_made=False)
                    busy.add(i)
                    S.log(f"Globe: journey {route.get('from')} -> {route.get('to')}")
            except Exception as e:
                S.log(f"Journey map failed: {str(e)[:200]}")

    # real people: their free-licence photo + a name card the first time the story names them
    for k, person in enumerate((story.get("people") or [])[:4]):
        last = person.get("name", "").split()[-1].lower() if person.get("name") else ""
        if len(last) < 3:
            continue
        i = _first(scenes, lambda s: re.search(rf"\b{re.escape(last)}\b", s["ur"].lower()) and
                   not any(s.get(x) for x in SPECIAL), 0)
        if not ok(i, 3.0):
            continue
        try:
            got = person_photo(person.get("wikipedia") or person["name"], work / f"person_{k}.jpg")
        except Exception as e:
            S.log(f"Photo lookup for {person.get('name')} failed: {str(e)[:120]}")
            continue  # unknown whether a photo exists: nothing is shown in its place
        if not got:
            # no free photo: a plain silhouette with the name - never an AI face, never a mugshot
            if (os.getenv("SILHOUETTES") or "on") != "off":
                try:
                    p = silhouette_card(person["name"], work / f"silhouette_{k}.jpg")
                    scenes[i].update(asset=p, kind="image", asset2=None, ai_pic=False, ai_made=False,
                                     silhouette=True)
                    busy.add(i)
                    S.log(f"No free-licence photo for {person.get('name')} - silhouette with name plate")
                except Exception as e:
                    S.log(f"Silhouette for {person.get('name')} skipped: {str(e)[:120]}")
            else:
                S.log(f"No free-licence photo for {person.get('name')} - name card skipped")
            continue
        path, name, desc, credit = got
        scenes[i].update(asset=path, kind="image", asset2=None, ai_pic=False, ai_made=False)
        start = 3.6 if scenes[i]["overlays"] else 0.4
        scenes[i]["overlays"].append((name_card(name, desc, work / f"card_name{k}.png"), start, start + 4.0))
        credits.append(credit)
        busy.add(i)
        S.log(f"Person card: {name} ({desc})")

    # a real newspaper clipping (public domain / free licence) with the key line highlighted
    year = story.get("year")
    if year:
        news_words = re.compile(r"newspaper|headline|reported|the news|front page|the press|papers|telegraph", re.I)
        i = _first(scenes, lambda s: news_words.search(s["ur"]) and not any(s.get(x) for x in SPECIAL),
                   (story_start or 0) + 2)
        if not ok(i):
            mid = len(scenes) // 3
            i = _first(scenes, lambda s: not any(s.get(x) for x in SPECIAL) and scenes.index(s) not in busy, mid)
        if ok(i):
            try:
                got = newspaper_clipping(story.get("topic", ""), int(year), story.get("news_words") or [],
                                         work / f"news_{i:03d}.jpg", work)
                if got:
                    scenes[i].update(asset=got[0], kind="image", asset2=None, ai_pic=False, ai_made=False)
                    if len(got) > 2 and got[2]:
                        scenes[i]["doc"] = got[2]
                    credits.append(got[1])
                    busy.add(i)
                else:
                    S.log("No real newspaper page with the story's words was found - clipping skipped")
            except Exception as e:
                S.log(f"Newspaper clipping failed: {str(e)[:200]}")

    # fact cards: exact dates and counts the article confirms (max 8, spaced out)
    n, last_i = 0, -10
    for i, sc in enumerate(scenes):
        if n >= 8 or any(sc.get(k) for k in ("outro", "quote")) or i - last_i < 4:
            continue
        start = max([ov[2] for ov in sc["overlays"]], default=0.2) + 0.2  # after a chapter / name card
        if durs[i] - start < 2.5:
            continue
        got = find_fact(sc["ur"], full)
        if got:
            png = fact_card(got[0], got[1], work / f"card_fact{i}.png")
            # the card slams down like a stamp the moment the date / number is said (not before other cards end)
            said = word_time(scenes, durs, i, got[0].replace(",", "").split()[:2], frac=0.3)
            t0 = min(max(start, said - 0.05), max(start, durs[i] - 2.6))
            sc["overlays"].append((png, t0, min(durs[i] - 0.2, t0 + 4.6), "slam"))
            sc.setdefault("sfx_at", []).append((t0, "stamp"))
            n, last_i = n + 1, i
    if n:
        S.log(f"Fact cards: {n}")
    # statements read aloud: the speaker's own free-licence photo when there is one, and a card with who
    # said it and when
    for i, sc in enumerate(scenes):
        q = sc.get("quote")
        if q and q.get("speaker"):
            try:
                got = person_photo(q.get("wikipedia") or q["speaker"], work / f"speaker_{i}.jpg")
                if got and got[1].split()[-1].lower() == q["speaker"].split()[-1].lower():
                    sc.update(asset=got[0], kind="image", asset2=None, ai_pic=False, ai_made=False)
                    credits.append(got[3])
            except Exception as e:
                S.log(f"Speaker photo failed: {str(e)[:120]}")
        if q:
            sc["overlays"].append((quote_card(q.get("speaker", ""), q.get("year", ""), work / f"card_q{i}.png"),
                                   0.2, durs[i] - 0.1))
    return credits


# ---------------------------------------------------------------- living AI pictures (documentaries)

STYLE = ("cinematic still from a 1950s historical documentary reenactment, shot on grainy 35mm film, muted "
         "desaturated colours with a faint sepia tint, soft vignette, dramatic low-key chiaroscuro lighting, "
         "atmospheric haze, realistic, wide 16:9 composition with the main subject in the middle band of the frame "
         "(top and bottom edges are cropped), no text, no letters, no writing, no signs, no newspaper headlines, "
         "no captions, no watermark, no modern objects")
MOTIONS = ("rain", "snow", "fog", "smoke", "fire", "waves", "none")
NAME_RE = re.compile(r"\b([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?)\s+([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?)\b")
NOT_NAMES = {"World War", "Second World", "First World", "Royal Navy", "Royal Air", "Air Force", "United States",
             "Great Britain", "New York", "South America", "North Atlantic", "Middle East", "Red Cross"}


def ai_prompt(sc, people=(), setting="", vertical=False):
    """The picture prompt for one scene: the writer's detailed prompt (or the line itself), no real person's
    name in it, real people only from behind / in silhouette, one shared old-film look for the whole video."""
    base = (sc.get("prompt") or sc.get("ur") or "").strip()
    line = sc.get("ur", "")
    names = {n for n in people if n}
    names |= {m.group(0) for m in NAME_RE.finditer(line + " " + base) if m.group(0) not in NOT_NAMES}
    person = False
    for n in sorted(names, key=len, reverse=True):
        for part in {n, n.split()[-1]}:
            if len(part) >= 3 and re.search(rf"\b{re.escape(part)}\b", base + " " + line):
                person = True
                base = re.sub(rf"\b{re.escape(part)}(?:'s)?\b", "a figure", base)
    rule = (" The people are seen only from behind or in silhouette, their faces hidden in shadow - never a "
            "recognisable face." if person else " Any people are anonymous figures of that time.")
    style = STYLE
    if vertical:  # Shorts: a tall frame - the sides get cropped
        style = style.replace("wide 16:9 composition with the main subject in the middle band of the frame "
                              "(top and bottom edges are cropped)",
                              "tall 9:16 vertical composition with the main subject in the centre of the frame "
                              "(left and right edges are cropped)")
    return (f"{base}.{(' Era and place: ' + setting + '.') if setting else ''}{rule} Style: {style}")[:1900]


def motion_for(sc):
    """The living detail for the picture: what the writer chose, else what the words suggest."""
    m = (sc.get("motion") or "").strip().lower()
    if m in MOTIONS and m != "none":
        return m
    t = f"{sc.get('prompt', '')} {sc.get('ur', '')}".lower()
    for key, words in (("rain", r"rain|storm|downpour"), ("snow", r"snow|blizzard|winter|frozen|ice\b"),
                       ("fire", r"fire|flame|burn|blaze|inferno|explosion"), ("smoke", r"smoke|ash|chimney"),
                       ("waves", r"sea\b|ocean|waves|ship|boat|harbou?r|water|river|tide|submarine"),
                       ("fog", r"fog|mist|night|dark|shadow|dawn|dusk")):
        if re.search(words, t):
            return key
    return "none"


def _tex(kind, work):
    """Transparent effect layers, made once per video: drifting fog / smoke, falling rain / snow, rising
    embers. Rain, snow and embers repeat seamlessly every screen height."""
    path = Path(work) / f"tex_{kind}.png"
    if path.exists():
        return path
    import random
    rnd = random.Random(kind)
    if kind in ("fog", "smoke"):
        h = H + 240
        noise = Image.effect_noise((W * 2 // 48, h // 48), 70).resize((W * 2, h), Image.BICUBIC)
        noise = noise.filter(ImageFilter.GaussianBlur(60))
        lo, top = (128, 75) if kind == "fog" else (124, 95)
        alpha = noise.point(lambda v: max(0, min(255, int((v - lo) * 1.6))) if v > lo else 0)
        alpha = alpha.point(lambda v: min(v, top))
        col = (205, 208, 215) if kind == "fog" else (120, 116, 112)
        img = Image.new("RGBA", (W * 2, h), col + (0,))
        img.putalpha(alpha)
        img.save(path)
        return path
    tile = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    if kind == "rain":
        for _ in range(900):
            x, y, ln = rnd.randint(0, W), rnd.randint(0, H), rnd.randint(30, 70)
            for dy in (0, -H):  # drawn twice so the tile repeats without a seam
                d.line([(x, y + dy), (x - ln * 0.22, y + dy + ln)], fill=(210, 220, 235, rnd.randint(45, 95)), width=2)
    elif kind == "snow":
        for _ in range(650):
            x, y, r = rnd.randint(0, W), rnd.randint(0, H), rnd.uniform(1.2, 3.8)
            for dy in (0, -H, H):
                d.ellipse([x - r, y + dy - r, x + r, y + dy + r], fill=(240, 240, 245, rnd.randint(130, 210)))
        tile = tile.filter(ImageFilter.GaussianBlur(0.8))
    else:  # embers
        for _ in range(170):
            x, y, r = rnd.randint(0, W), rnd.randint(0, H), rnd.uniform(1.0, 2.8)
            for dy in (0, -H, H):
                d.ellipse([x - r, y + dy - r, x + r, y + dy + r], fill=(255, rnd.randint(120, 190), 60, rnd.randint(120, 230)))
        tile = tile.filter(ImageFilter.GaussianBlur(0.6))
    img = Image.new("RGBA", (W, H * 2), (0, 0, 0, 0))
    img.alpha_composite(tile, (0, 0))
    img.alpha_composite(tile, (0, H))
    img.save(path)
    return path


def animate_ai(frame, dur, idx, out, motion, work, w=W, h=H):
    """Brings one AI picture to life: a slow camera push / pull with parallax (the ground glides faster than
    the sky), a gentle sway on water, and a light effect layer - rain, snow, fog, smoke or rising embers.
    w x h: 1920x1080 for documentaries, 1080x1920 for Shorts."""
    fps = S.FPS
    n = max(2, int(math.ceil(dur * fps)))
    d = 1 if idx % 2 == 0 else -1
    big_w, big_h = int(w * 1.5), int(h * 1.5)
    top, bot = d * 0.010 * big_w, d * 0.034 * big_w
    persp = (f"perspective=x0='{top:.1f}*on/{n}':y0=0:x1='W+{top:.1f}*on/{n}':y1=0:"
             f"x2='{bot:.1f}*on/{n}':y2=H:x3='W+{bot:.1f}*on/{n}':y3=H:eval=frame")
    z = f"1.12+0.10*on/{n}" if idx % 3 != 1 else f"1.22-0.10*on/{n}"
    sway_x = f"+18*sin(on/{fps}*0.9)" if motion == "waves" else ""
    sway_y = f"+10*sin(on/{fps}*0.7)" if motion == "waves" else ""
    zp = (f"zoompan=z='{z}':x='iw/2-(iw/zoom/2){sway_x}':y='ih/2-(ih/zoom/2){sway_y}':d=1:"
          f"s={w}x{h}:fps={fps}")
    fc = f"[0:v]scale={big_w}:{big_h},{persp},{zp}"
    if motion == "fire":
        fc += ",eq=brightness='0.03*sin(2*PI*t*2.1)+0.02*sin(2*PI*t*5.3)':eval=frame"
    fc += "[b]"
    ins = ["-loop", "1", "-framerate", fps, "-t", f"{dur + 0.2:.3f}", "-i", frame]
    layer = {"rain": ("rain", "0", f"'-{h}+mod(t*760,{h})'"), "snow": ("snow", "'14*sin(t*0.8)'", f"'-{h}+mod(t*85,{h})'"),
             "fog": ("fog", "'-t*26'", "-120"), "smoke": ("smoke", "'-t*14'", "'-120-t*9'"),
             "fire": ("embers", "0", f"'-mod(t*115,{h})'")}.get(motion)
    if layer:
        tex = _tex(layer[0], work)
        ins += ["-loop", "1", "-framerate", fps, "-t", f"{dur + 0.2:.3f}", "-i", tex]
        # the layer is sized to this frame: falling layers repeat every frame height (seamless tile)
        size = f"{max(w, W)}:{2 * h}" if layer[0] in ("rain", "snow", "embers") else f"{2 * max(w, W)}:{h + 240}"
        fc += (f";[1:v]scale={size},format=rgba[t];[b][t]overlay=x={layer[1]}:y={layer[2]}:eval=frame:"
               "format=auto[c];[c]format=yuv420p[v]")
    else:
        fc += ";[b]format=yuv420p[v]"
    S.run(["ffmpeg", "-y", *ins, "-filter_complex", fc, "-map", "[v]", "-frames:v", n,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-an", out])
    return out


# ---------------------------------------------------------------- real statements in the article

QUOTE_RE = re.compile(r"[\"“]([^\"“”]{40,420})[\"”]")


def quote_candidates(full, limit=12):
    """Quoted passages in the article (8-70 words) with the paragraph they stand in."""
    out, seen = [], set()
    for p in full.split("\n"):
        for m in QUOTE_RE.finditer(p):
            q = m.group(1).strip()
            if 8 <= len(q.split()) <= 70 and q.lower() not in seen:
                seen.add(q.lower())
                out.append({"quote": q, "para": p.strip()})
    out.sort(key=lambda c: -len(c["quote"]))
    return out[:limit]
