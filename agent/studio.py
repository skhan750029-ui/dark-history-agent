#!/usr/bin/env python3
"""
Dark History studio (v2) - one run a day makes and uploads:
  * on Monday and Thursday: 1 long documentary (16:9, 8-11 min) on a big famous topic
  * 2 YouTube Shorts (9:16), each its own complete true story on a different topic (5 rotating styles:
    on this day / vanished / strange accident / the night the... / hidden truth), not cut from the video

Pipeline: trending topic (YouTube + Wikipedia + anniversaries) -> story checked against Wikipedia
(3-4 free AI requests) -> narration (Google Chirp HD voice, spoken in long passages) -> real video
clips (Pexels, Pixabay, Wikimedia Commons film; archive photos only for named people/places) ->
edit (dust, grain, vignette) -> music with ducking -> thumbnail -> YouTube upload (Shorts later).

Secrets (GitHub -> Settings -> Secrets -> Actions) - all free tiers:
  GROQ_API_KEY                     AI writer (free). Fallbacks: GEMINI_API_KEY (free-tier project),
                                   OPENROUTER_API_KEY (":free" models), CF_ACCOUNT_ID + CF_API_TOKEN
  GOOGLE_TTS_KEY                   Google Text-to-Speech API key (voice)
  PEXELS_API_KEY / PIXABAY_API_KEY free stock videos (needed for video clips)
  YT_API_KEY                       YouTube Data API key for trending topics (optional)
  YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN   YouTube upload
Variables (optional): CHANNEL_NAME, PRIVACY, TTS_VOICE, TTS_RATE, LONG_MINUTES, SHORTS_COUNT

Usage:
  python agent/studio.py                 # full run
  python agent/studio.py --offline --script samples/x.json --no-upload   # local test
"""
import argparse
import base64
import datetime as dt
import html
import json
import math
import os
import random
import re
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docfx  # noqa: E402  documentary graphics (globe, newspaper clippings, cards, real photos)



class _Here:  # gives docfx this module's helpers (http, run, log, font, ...) however studio was loaded
    def __getattr__(self, k):
        return globals()[k]


docfx.bind(_Here())

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "out"
MUSIC_DIR = ROOT / "assets" / "music"
UA = ("DarkHistoryStudio/2.1 (https://github.com/skhan750029-ui/dark-history-agent; "
      "educational history channel) python-urllib")

CHANNEL = os.getenv("CHANNEL_NAME", "Dark History")
PRIVACY = (os.getenv("PRIVACY") or "public").strip().lower()
LONG_MINUTES = float(os.getenv("LONG_MINUTES") or 11)
# 3 Shorts a day. YouTube API quota (10,000 units/day): 4 uploads x 1,600 + captions 400 + thumbnail 50 +
# playlist 100 + comment 50 = ~7,000 units, so 3 Shorts + the documentary fit with room to spare.
SHORTS_COUNT = int(os.getenv("SHORTS_COUNT") or 3)
SHORT_MIN, SHORT_MAX = 35.0, 44.5  # Shorts length in seconds
LANG = (os.getenv("NARRATION_LANG") or "en").strip().lower()   # "en" = English narration, "ur" = Urdu
TTS_VOICES = [v for v in [os.getenv("TTS_VOICE")] + (
    ["en-US-Chirp3-HD-Enceladus", "en-US-Chirp3-HD-Charon", "en-US-Chirp3-HD-Iapetus", "en-US-Studio-Q"] if LANG == "en" else
    ["ur-IN-Chirp3-HD-Charon", "ur-IN-Chirp3-HD-Orus", "ur-IN-Chirp3-HD-Fenrir", "ur-IN-Wavenet-B"]) if v]
W, H, FPS = 1920, 1080, 30

FONT_LATIN = ["/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
URDU_FONT_NAME = "DejaVu Sans" if LANG == "en" else "Noto Naskh Arabic"


def log(*a):
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}]", *a, flush=True)


def font(size):
    for p in FONT_LATIN:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def run(cmd, timeout=3600):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(map(str, cmd[:8]))}...\n{r.stderr[-2500:]}")
    return r.stdout


def duration(path):
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "default=nw=1:nk=1", path]).strip())


def http(url, data=None, headers=None, method=None, timeout=120, raw=False):
    h = {"User-Agent": UA}
    h.update(headers or {})
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if raw:
            return body, r.headers
        return json.loads(body) if body else {}


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "video"


# =============================================================== 1. STORY (AI writer)

# Free AI writers only, tried in this order: Groq free tier -> Gemini free tier -> OpenRouter ":free"
# models -> Cloudflare Workers AI (free daily allowance). Model names are read from each provider at run
# time, so a retired model can never 404 the whole run again. A model that answers 403/404 is dropped,
# a provider that answers 401/402 (bad key / billing) is switched off, and a 429 waits exactly as long as
# the API asks before retrying (or moves on when that wait is longer than LLM_MAX_WAIT).

MAX_WAIT = float(os.getenv("LLM_MAX_WAIT") or 90)
LLM_STATE = {"dead": set(), "models": None, "budget": {}, "last": 0.0, "calls": 0, "ok": None}

GROQ_PREFER = ["openai/gpt-oss-120b", "moonshotai/kimi-k2", "qwen/qwen3-32b", "llama-4-maverick",
               "openai/gpt-oss-20b", "llama-4-scout", "llama-3.3-70b"]
OPENROUTER_PREFER = ["deepseek/deepseek-chat", "deepseek/deepseek-v3", "openai/gpt-oss-120b",
                     "meta-llama/llama-3.3-70b", "qwen/qwen3-235b", "moonshotai/kimi-k2", "google/gemma-3-27b",
                     "mistralai/mistral-small"]
CF_MODELS = ["@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/meta/llama-4-scout-17b-16e-instruct",
             "@cf/mistralai/mistral-small-3.1-24b-instruct"]
SKIP_MODEL = re.compile(r"whisper|tts|guard|safeguard|compound|embed|vision|image|audio|live|orpheus|playai|"
                        r"allam|instant|\b[1-9]b\b|-[1-9]b|nano|robotics|computer-use", re.I)


def parse_secs(v):
    """'20', '7.66s', '2m59.5s', '1h2m3s', '350ms' -> seconds (None if unreadable)."""
    v = str(v or "").strip()
    try:
        return float(v)
    except ValueError:
        pass
    if re.fullmatch(r"[\d.]+ms", v):
        return float(v[:-2]) / 1000
    parts = re.findall(r"([\d.]+)(h|m|s)", v)
    return sum(float(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in parts) if parts else None


def retry_after(e, body):
    """How long a 429 answer asks us to wait (Retry-After, Groq reset headers, Gemini retryDelay)."""
    hdr = e.headers or {}
    for k in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        s = parse_secs(hdr.get(k))
        if s is not None:
            return s
    m = re.search(rb'"retryDelay":\s*"([\d.]+)s"', body) or re.search(rb"try again in ([\dhms.]+)", body)
    return parse_secs(m.group(1).decode()) if m else None


def rank(ids, prefer):
    score = lambda m: next((i for i, p in enumerate(prefer) if p in m), len(prefer))
    return sorted((m for m in ids if not SKIP_MODEL.search(m)), key=score)


def provider_models():
    """[(provider, model)] in the order we try them, looked up once per run."""
    if LLM_STATE["models"] is not None:
        return LLM_STATE["models"]
    out = []
    if os.getenv("GROQ_API_KEY"):
        try:
            data = http("https://api.groq.com/openai/v1/models", timeout=30,
                        headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"})["data"]
            ids = [m["id"] for m in data if m.get("active", True)]
        except Exception as e:
            log(f"Groq model list failed ({e}) - using defaults")
            ids = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
        ids = rank(ids, GROQ_PREFER)[:5]
        if os.getenv("GROQ_MODEL"):
            ids = [os.getenv("GROQ_MODEL")] + [m for m in ids if m != os.getenv("GROQ_MODEL")]
        out += [("groq", m) for m in ids]
    if os.getenv("GEMINI_API_KEY"):
        try:
            data = http("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200&key="
                        + os.environ["GEMINI_API_KEY"], timeout=30).get("models", [])
            ids = [m["name"] for m in data if "generateContent" in m.get("supportedGenerationMethods", [])
                   and "flash" in m["name"] and not SKIP_MODEL.search(m["name"])]

            def ver(n):
                v = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
                return (-float(v.group(1)) if v else 0, "lite" in n, "preview" in n or "exp" in n)
            ids = sorted(ids, key=ver)[:4]
        except urllib.error.HTTPError as e:
            log(f"Gemini key not usable (HTTP {e.code}) - skipping Gemini")
            ids = []
        except Exception as e:
            log(f"Gemini model list failed: {e}")
            ids = []
        out += [("gemini", m) for m in ids]
    if os.getenv("OPENROUTER_API_KEY"):
        try:
            data = http("https://openrouter.ai/api/v1/models", timeout=30)["data"]
            free = [m["id"] for m in data if m["id"].endswith(":free")
                    and str(m.get("pricing", {}).get("prompt")) in ("0", "0.0")
                    and str(m.get("pricing", {}).get("completion")) in ("0", "0.0")]
            out += [("openrouter", m) for m in rank(free, OPENROUTER_PREFER)[:4]]
        except Exception as e:
            log(f"OpenRouter model list failed: {e}")
    if os.getenv("CF_ACCOUNT_ID") and os.getenv("CF_API_TOKEN"):
        out += [("cloudflare", m) for m in CF_MODELS]
    log("AI writers: " + ", ".join(f"{p}:{m.split('/')[-1]}" for p, m in out))
    LLM_STATE["models"] = out
    return out


def chat_call(provider, model, prompt, max_tokens, json_mode):
    msgs = [{"role": "user", "content": prompt}]
    if provider == "groq":
        body = {"model": model, "temperature": 0.8, "max_completion_tokens": max_tokens, "messages": msgs}
        if "gpt-oss" in model:
            body["reasoning_effort"] = "low"  # thinking tokens count against the free per-minute budget
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        raw, hdr = http("https://api.groq.com/openai/v1/chat/completions", body, raw=True, timeout=300,
                        headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"})
        rem = hdr.get("x-ratelimit-remaining-tokens")
        if rem and rem.isdigit():
            reset = parse_secs(hdr.get("x-ratelimit-reset-tokens")) or 0
            LLM_STATE["budget"][model] = (int(rem), time.time() + reset)
        return json.loads(raw)["choices"][0]["message"]["content"] or ""
    if provider == "gemini":
        body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.8}}
        if json_mode:
            body["generationConfig"]["responseMimeType"] = "application/json"
        r = http(f"https://generativelanguage.googleapis.com/v1beta/{model}:generateContent?key="
                 + os.environ["GEMINI_API_KEY"], body, timeout=300)
        return "".join(p.get("text", "") for p in r["candidates"][0]["content"]["parts"])
    if provider == "openrouter":
        body = {"model": model, "temperature": 0.8, "max_tokens": max_tokens, "messages": msgs}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = http("https://openrouter.ai/api/v1/chat/completions", body, timeout=300,
                 headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}", "X-Title": CHANNEL})
        return r["choices"][0]["message"]["content"] or ""
    r = http(f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT_ID']}/ai/run/{model}",
             {"messages": msgs, "max_tokens": max_tokens, "temperature": 0.8}, timeout=300,
             headers={"Authorization": f"Bearer {os.environ['CF_API_TOKEN']}"})
    out = r.get("result", {}).get("response")
    return json.dumps(out) if isinstance(out, (dict, list)) else (out or "")


def pace(model, prompt, max_tokens):
    """Space requests out and wait for Groq's per-minute token budget before sending, not after a 429."""
    gap = time.time() - LLM_STATE["last"]
    if gap < 3:
        time.sleep(3 - gap)
    rem, reset_at = LLM_STATE["budget"].get(model, (None, 0))
    if rem is not None and rem < len(prompt) / 3.5 + max_tokens and reset_at > time.time():
        w = min(MAX_WAIT, reset_at - time.time() + 1)
        log(f"Waiting {w:.0f}s for {model} token budget")
        time.sleep(w)


def llm(prompt, json_mode=True, max_tokens=4000):
    tried = []
    for provider, model in provider_models():
        if provider in LLM_STATE["dead"] or model in LLM_STATE["dead"]:
            continue
        jm = json_mode
        for attempt in range(4):
            pace(model, prompt, max_tokens)
            try:
                txt = chat_call(provider, model, prompt, max_tokens, jm)
                LLM_STATE["last"] = time.time()
                LLM_STATE["calls"] += 1
                if txt.strip():
                    if LLM_STATE["ok"] != model:
                        log(f"AI writer ok: {provider} {model}")
                    LLM_STATE["ok"] = model
                    return txt
                log(f"{provider} {model}: empty answer")
                break
            except urllib.error.HTTPError as e:
                LLM_STATE["last"] = time.time()
                body = e.read()[:800]
                tried.append(f"{model.split('/')[-1]}:{e.code}")
                if e.code == 429:
                    wait = retry_after(e, body)
                    if wait is None:
                        wait = 15 * (attempt + 1)
                    if wait <= MAX_WAIT and attempt < 3:
                        log(f"{provider} {model}: 429 rate limit, waiting {wait:.0f}s then retrying")
                        time.sleep(wait + 1)
                        continue
                    log(f"{provider} {model}: rate limit needs {wait:.0f}s - trying the next free model")
                    break
                if e.code in (400, 422) and jm:  # some free models don't support JSON mode
                    jm = False
                    continue
                if e.code in (401, 402):
                    LLM_STATE["dead"].add(provider)
                    log(f"{provider}: HTTP {e.code} {body[:180]!r} - switched off for this run")
                    break
                if e.code >= 500 and attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                if e.code in (403, 404):
                    LLM_STATE["dead"].add(model)
                log(f"{provider} {model}: HTTP {e.code} {body[:180]!r}")
                break
            except Exception as e:
                LLM_STATE["last"] = time.time()
                tried.append(f"{model.split('/')[-1]}:err")
                log(f"{provider} {model}: {str(e)[:150]}")
                break
    if not provider_models():
        raise RuntimeError("Add GROQ_API_KEY (free) in GitHub secrets")
    raise RuntimeError(f"All free AI writers failed: {', '.join(tried[-10:])}")


def extract_json(txt):
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, re.S)
    s = m.group(1) if m else txt[txt.find("{"): txt.rfind("}") + 1]
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        s2 = re.sub(r",\s*([}\]])", r"\1", s)  # trailing commas
        return json.loads(s2)


def ask_json(prompt, keys=(), max_tokens=4000):
    for attempt in range(2):
        raw = llm(prompt, json_mode=True, max_tokens=max_tokens)
        try:
            obj = extract_json(raw)
        except Exception as e:
            log(f"JSON broken ({e}), asking once more")
            continue
        if all(k in obj for k in keys):
            return obj
        log(f"JSON missing keys {keys}, retry {attempt + 1}")
    raise RuntimeError("AI writer did not return usable JSON")


# ---------------------------------------------------------------- trending topics (free public data)

DARK = re.compile(r"disaster|murder|killing|killer|myster|disappear|vanish|curse|ghost|haunt|shipwreck|"
                  r"sinking|sank|wreck|explosion|plague|epidemic|famine|execut|assassinat|expedition|cannibal|"
                  r"cult\b|tragedy|catastroph|collapse|poison|witch|hoax|unsolved|unexplained|kidnap|siege|mutiny|"
                  r"abandoned|experiment|crash|flood|eruption|stampede|lost |prison|asylum|"
                  r"tomb|mummy|pirate|serial|hanged|burned|buried|torture|inquisition", re.I)
NOT_STORY = re.compile(r"footballer|cricketer|singer|rapper|actor|actress|\bfilm\b|television|tv series|season|"
                       r"album|song|video game|election|politician|company|tournament|league|\bcup\b|\bband\b|"
                       r"wrestler|youtuber|player|musician|episode|novel|comic|franchise|streamer", re.I)
OLD = re.compile(r"\b(1[0-9]{3}|200[0-5])\b|\bBC\b|century|ancient|medieval|historic", re.I)
# Topics tied to conflicts that are still alive today (or mass atrocities): never offered to the writer.
SENSITIVE = re.compile(r"israel|palestin|gaza|west bank|zionis|hamas|hezbollah|nakba|ukrain|crimea|chechn|kashmir|"
                       r"partition of india|armenian|kurd|rohingya|uyghur|tibet|taiwan|korean war|troubles|\bIRA\b|"
                       r"holocaust|genocide|ethnic cleansing|pogrom|terror|jihad|isis|taliban|al-qaeda|sectarian|"
                       r"apartheid|lynch|slave|"
                       # racial, religious or political violence: hurts ad revenue and isn't the channel's style
                       r"massacre|atrocit|race riot|racial|racist|\bmob\b|ku klux|\bkkk\b|klan|white supremac|"
                       r"neo-?nazi|civil rights|segregat|\briots?\b|uprising|insurrection|coup\b|revolution|"
                       r"mass shooting|shooting|gunman|school shooting|hostage|bombing campaign|"
                       r"religious|sectarian|church burning|mosque|synagogue|temple attack|"
                       r"election|politic|communis|fascis|militia|paramilitary|death squad", re.I)


# terrorism / cartel or militant attacks (e.g. a bomb planted on a plane): never a topic, even when trending
TERROR = re.compile(r"terroris|terrorist|cartel|hijack|militant|insurgen|guerrill|suicide bomb|car bomb|"
                    r"letter bomb|planted (?:a |the )?bomb|bomb (?:was |had been )?planted|destroyed by a bomb|"
                    r"bomb (?:on board|exploded on|aboard)|mid-?air bombing|bombing of (?:a |the )?(?:flight|plane|"
                    r"airliner|train|bus)", re.I)


def yt_trending(limit=15):
    """Dark-history videos with the most views in the last 3 weeks = topics already working in the niche."""
    key = os.getenv("YT_API_KEY") or os.getenv("GOOGLE_TTS_KEY")
    if not key:
        return []
    after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=21)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = {}
    for q in ["dark history", "history mystery documentary", "disturbing history"]:
        url = "https://www.googleapis.com/youtube/v3/search?" + urllib.parse.urlencode({
            "part": "snippet", "type": "video", "order": "viewCount", "publishedAfter": after, "q": q,
            "maxResults": 15, "relevanceLanguage": "en", "key": key})
        try:
            for it in http(url, timeout=30).get("items", []):
                found.setdefault(it["id"]["videoId"], html.unescape(it["snippet"]["title"]))
        except urllib.error.HTTPError as e:
            log(f"YouTube trend search off (HTTP {e.code}) - add a YT_API_KEY secret with YouTube Data API enabled")
            break
        except Exception as e:
            log(f"YouTube trend search failed: {e}")
            break
    if not found:
        return []
    views = {}
    try:
        url = "https://www.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode(
            {"part": "statistics", "id": ",".join(list(found)[:50]), "key": key})
        views = {v["id"]: int(v["statistics"].get("viewCount", 0)) for v in http(url, timeout=30).get("items", [])}
    except Exception as e:
        log(f"YouTube view counts failed: {e}")
    rows = sorted(found.items(), key=lambda kv: -views.get(kv[0], 0))
    return [(t, views.get(v, 0)) for v, t in rows[:limit]]


def wiki_trending(limit=12):
    """History articles people are reading most on Wikipedia in the last 2 days."""
    views = {}
    for back in (1, 2):
        d = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=back)
        try:
            arts = http(f"https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/"
                        f"{d:%Y/%m/%d}", timeout=30)["items"][0]["articles"]
        except Exception as e:
            log(f"Wikipedia top views {d:%Y-%m-%d} failed: {e}")
            continue
        for a in arts[:500]:
            t = a["article"].replace("_", " ")
            if ":" not in t and t != "Main Page":
                views[t] = views.get(t, 0) + a["views"]
    desc, names = {}, list(views)
    for k in range(0, len(names), 50):
        q = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "description",
                                    "titles": "|".join(names[k:k + 50])})
        try:
            time.sleep(0.3)
            for p in http("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values():
                desc[p["title"]] = p.get("description", "")
        except Exception as e:
            log(f"Wikipedia descriptions failed: {e}")
    hits = [(t, desc.get(t, ""), v) for t, v in views.items()
            if DARK.search(f"{t} {desc.get(t, '')}") and not NOT_STORY.search(desc.get(t, ""))
            and OLD.search(f"{t} {desc.get(t, '')}") and not SENSITIVE.search(f"{t} {desc.get(t, '')}")]
    return sorted(hits, key=lambda h: -h[2])[:limit]


def on_this_day(days=4, limit=10):
    """Dark events whose anniversary falls in the next few days (people search them on the date)."""
    out = []
    for k in range(days):
        d = dt.date.today() + dt.timedelta(days=k)
        try:
            evs = http(f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/{d:%m}/{d:%d}",
                       timeout=30).get("events", [])
        except Exception as e:
            log(f"On-this-day {d} failed: {e}")
            continue
        for ev in evs:
            if ev.get("year", 3000) > 1995 or not DARK.search(ev.get("text", "")):
                continue
            pages = ev.get("pages") or [{}]
            pg = next((p for p in pages if DARK.search(p.get("description", "") + p.get("title", ""))), pages[0])
            title = (pg.get("normalizedtitle") or pg.get("title", "")).replace("_", " ")
            if SENSITIVE.search(" ".join([ev.get("text", ""), title] + [p.get("description", "") for p in pages])):
                continue
            out.append((title, f"{d:%d %b} {ev['year']}: {ev['text']}"))
    return out[:limit]


def trend_signals():
    yt, wk, od = yt_trending(), wiki_trending(), on_this_day()
    log(f"Trend signals: {len(yt)} YouTube, {len(wk)} Wikipedia, {len(od)} anniversaries")
    lines = []
    if yt:
        lines.append("Dark-history videos with the most views on YouTube in the last 3 weeks (proven demand - "
                     "never copy them, pick the same KIND of story or a fresh one they did not cover):")
        lines += [f"- {t} ({v:,} views)" for t, v in yt]
    if wk:
        lines.append("Real history articles people are reading most on Wikipedia right now:")
        lines += [f"- {t} - {d} ({v:,} views in 2 days)" for t, d, v in wk]
    if od:
        lines.append("Dark anniversaries in the next days (a video on the anniversary gets extra search traffic):")
        lines += [f"- {t} - {d}" for t, d in od]
    return "\n".join(lines)


def wiki_extract(title, chars=4500):
    """Plain-text Wikipedia article for the chosen story - the facts the narration must follow."""
    if not title:
        return ""
    try:
        q = urllib.parse.urlencode({"action": "query", "format": "json", "list": "search", "srsearch": title,
                                    "srlimit": 1})
        hits = http("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["search"]
        if not hits:
            return ""
        q = urllib.parse.urlencode({"action": "query", "format": "json", "prop": "extracts", "explaintext": 1,
                                    "redirects": 1, "titles": hits[0]["title"]})
        txt = next(iter(http("https://en.wikipedia.org/w/api.php?" + q, timeout=30)["query"]["pages"].values()
                        )).get("extract", "")
    except Exception as e:
        log(f"Wikipedia facts failed: {e}")
        return ""
    cut = re.search(r"\n==\s*(See also|References|Notes|Further reading|External links|In popular culture)\s*==", txt)
    txt = re.sub(r"\n{2,}", "\n", txt[:cut.start()] if cut else txt)
    LAST_WIKI["title"] = hits[0]["title"]
    log(f"Facts source: Wikipedia '{hits[0]['title']}' ({len(txt)} chars)")
    return txt[:chars]


# =============================================================== TOPIC CHOICE (views first)
# ~70% famous evergreen topics people search for every day (agent/dark_topics.json), ~30% trending ones.
# Before a topic is used, YouTube is asked how many views other channels' videos on it get: only topics
# with a proven record (hundreds of thousands of views) are taken. A topic never repeats within 6 months.

DARK_TOPICS_FILE = Path(__file__).resolve().parent / "dark_topics.json"
REPEAT_DAYS = int(os.getenv("TOPIC_REPEAT_DAYS") or 183)
# documentaries only on big, famous topics with a record of hundreds of thousands of views (3 a week get
# few views on small topics); Shorts keep their own 5 styles
EVERGREEN_SHARE = float(os.getenv("EVERGREEN_SHARE") or 1.0)
MIN_TOP_VIEWS = int(os.getenv("MIN_TOP_VIEWS") or 500_000)   # best video on the topic
MIN_100K_VIDEOS = int(os.getenv("MIN_100K_VIDEOS") or 3)     # and several videos over 100k views
YT_CHECKS = {"left": int(os.getenv("YT_VIEW_CHECKS") or 6), "off": False}  # 100 quota units per new check
GENERIC = {"mystery", "curse", "history", "death", "what", "really", "true", "story", "lost", "disappearance",
           "murder", "murders", "disaster", "sinking", "event", "incident", "the", "ghost", "ship", "treasure"}
LAST_WIKI = {"title": ""}


def topic_log():
    f = DATA / "topics_log.csv"
    if not f.exists():
        return []
    import csv
    with open(f, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


# ---------------------------------------------------------------- weekly plan + thumbnail words
# Documentaries on Monday and Thursday only (LONG_DAYS, owner's choice 6 Dec: fewer, better documentaries);
# every day 3 Shorts. A "day" is the daily
# slot from 13:00 UTC (GitHub often starts the run hours late, even after midnight UTC).
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def long_days():
    raw = (os.getenv("LONG_DAYS") or "mon,thu").lower()
    if raw.strip() == "all":
        return set(range(7))
    return {i for i, n in enumerate(DAY_NAMES) if n[:3].lower() in raw}


def long_video_day(now=None):
    return video_day(now or dt.datetime.now(dt.timezone.utc), 13).weekday() in long_days()


def next_long_day_name(now=None):
    """The day of the NEXT documentary after today's slot (for 'Next time on ..., this Wednesday')."""
    d = video_day(now or dt.datetime.now(dt.timezone.utc), 13)
    for k in range(1, 8):
        if (d + dt.timedelta(days=k)).weekday() in long_days():
            return DAY_NAMES[(d + dt.timedelta(days=k)).weekday()]
    return "next week"


THUMB_STOP = {"the", "a", "an", "of", "in", "on", "at", "to", "and", "or", "is", "was", "it", "who", "what", "why",
              "how", "his", "her", "their", "no", "not"}
# words the last thumbnails used before the history was kept (e.g. 'HIDDEN' appeared again and again)
THUMB_SEED = ["hidden"]


def recent_thumb_words(n=10):
    """Words on the last n documentaries' thumbnails (never used again)."""
    rows = [r.get("thumb_text", "") for r in topic_log()][-n:]
    words = {norm_word(w) for r in rows for w in r.split()} - THUMB_STOP - {""}
    if sum(1 for r in rows if r) < n:
        words |= set(THUMB_SEED)
    return words


def fresh_thumb_text(outline):
    """Thumbnail text with no word from the last 10 thumbnails: asks the AI again once, then drops the
    repeated words; never empty."""
    banned = recent_thumb_words()
    cur = " ".join(text(outline.get("thumbnail_text")).split()[:3])  # 0-3 clear words on the thumbnail
    rep = lambda t: [w for w in t.split() if norm_word(w) in banned]
    if not rep(cur) and cur:
        return cur
    log(f"Thumbnail text '{cur}' repeats a recent word ({', '.join(rep(cur))}) - asking for a new one")
    try:
        got = ask_json(f"""Write new thumbnail text (1-3 short, plain English words, capitals) for the YouTube documentary
"{outline['title']}". It adds curiosity, does not repeat a word of the title, and uses NONE of these words:
{', '.join(sorted(banned))}.
Return ONLY JSON: {{"thumbnail_text": "..."}}""", keys=("thumbnail_text",), max_tokens=200)
        new = " ".join(text(got.get("thumbnail_text")).split()[:3])
        if new and not rep(new):
            return new
    except Exception as e:
        log(f"New thumbnail text failed: {e}")
    kept = [w for w in cur.split() if norm_word(w) not in banned]
    if len(kept) >= 2:
        return " ".join(kept)
    year = re.search(r"\b1[0-9]{3}\b|\b20[0-2][0-9]\b", outline.get("description", "") or "")
    return " ".join((kept + ([year.group(0)] if year else ["THE", "TRUTH"]))[:3])[:40] or "THE TRUTH"


# a topic told in a Short can become a documentary 30 days later (and the other way round)
CROSS_GAP_DAYS = int(os.getenv("CROSS_GAP_DAYS") or 30)


def logged_topics(rows, days):
    """Topic names + Wikipedia titles of log rows from the last `days` days."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    out = []
    for r in rows:
        try:
            if dt.datetime.fromisoformat(r["date"]) >= since:
                out += [r.get("topic", ""), r.get("wikipedia", "")]
        except (KeyError, ValueError, TypeError):
            continue
    return [t for t in out if t]


def used_topics():
    """Topics a DOCUMENTARY may not take: old topics (topics_done.txt, from before the 6-month rule), every
    documentary of the last 6 months, and every Short of the last 30 days."""
    f = DATA / "topics_done.txt"
    old = [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()] if f.exists() else []
    return old + logged_topics(topic_log(), REPEAT_DAYS) + logged_topics(shorts_log(), CROSS_GAP_DAYS)


def pick_mode(extra_kinds=()):
    """'evergreen' until ~70% of the last 10 videos are famous topics, otherwise 'trending'."""
    forced = (os.getenv("TOPIC_MODE") or "").strip().lower()
    if forced in ("evergreen", "trending"):
        return forced
    if EVERGREEN_SHARE >= 1:  # documentaries: only big famous topics people search for (owner's choice)
        return "evergreen"
    kinds = ([r.get("kind") for r in topic_log()] + list(extra_kinds))[-10:]
    if not kinds:
        return "evergreen"
    share = kinds.count("evergreen") / len(kinds)
    return "evergreen" if share < EVERGREEN_SHARE else "trending"


def view_cache():
    f = DATA / "topic_views.csv"
    out = {}
    if f.exists():
        import csv
        with open(f, encoding="utf-8", newline="") as fh:
            for r in csv.reader(fh):
                if len(r) >= 5:
                    out[r[0].lower()] = r  # later lines win
    return out


def topic_word(query):
    """The word a video title must contain to count as a video about this topic (usually the name)."""
    words = [w for w in re.findall(r"[a-z0-9']+", query.lower()) if len(w) >= 4 and w not in GENERIC]
    return words[0] if words else query.lower().split()[0]


def yt_demand(query):
    """Views other channels get on this topic: {"top", "n100k", "titles"} or None when YouTube can't be asked.
    Results are kept 60 days in data/topic_views.csv so the daily quota is hardly touched."""
    hit = view_cache().get(query.lower())
    if hit:
        try:
            if (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(hit[1])).days < 60:
                return {"top": int(hit[2]), "n100k": int(hit[3]), "titles": [t for t in hit[4].split(" | ") if t]}
        except ValueError:
            pass
    key = os.getenv("YT_API_KEY") or os.getenv("GOOGLE_TTS_KEY")
    if not key or YT_CHECKS["off"] or YT_CHECKS["left"] <= 0:
        return None
    YT_CHECKS["left"] -= 1
    try:
        url = "https://www.googleapis.com/youtube/v3/search?" + urllib.parse.urlencode({
            "part": "snippet", "type": "video", "order": "viewCount", "q": query, "maxResults": 20,
            "relevanceLanguage": "en", "key": key})
        items = http(url, timeout=30).get("items", [])
        want = topic_word(query)
        titles = {it["id"]["videoId"]: html.unescape(it["snippet"]["title"]) for it in items}
        # real videos about the topic only: no fan edits / Shorts compilations riding on the name
        titles = {v: t for v, t in titles.items() if want in t.lower()
                  and not re.search(r"#shorts|#edit|\bedits?\b|#viral|#fyp|sleeping sun|you are my enemy", t, re.I)}
        views = {}
        if titles:
            url = "https://www.googleapis.com/youtube/v3/videos?" + urllib.parse.urlencode(
                {"part": "statistics", "id": ",".join(titles), "key": key})
            views = {v["id"]: int(v["statistics"].get("viewCount", 0)) for v in http(url, timeout=30).get("items", [])}
    except urllib.error.HTTPError as e:
        YT_CHECKS["off"] = True
        log(f"YouTube views check off (HTTP {e.code}) - add a YT_API_KEY secret with YouTube Data API v3 enabled")
        return None
    except Exception as e:
        log(f"YouTube views check failed for '{query}': {e}")
        return None
    ranked = sorted(titles, key=lambda v: -views.get(v, 0))
    d = {"top": views.get(ranked[0], 0) if ranked else 0, "n100k": sum(1 for v in ranked if views.get(v, 0) >= 100_000),
         "titles": [titles[v] for v in ranked[:5]]}
    import csv
    with open(DATA / "topic_views.csv", "a", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerow([query, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), d["top"],
                                 d["n100k"], " | ".join(t.replace("|", "/") for t in d["titles"])])
    log(f"YouTube views for '{query}': best {d['top']:,}, {d['n100k']} videos over 100k")
    return d


def proven(d):
    return bool(d) and d["top"] >= MIN_TOP_VIEWS and d["n100k"] >= MIN_100K_VIDEOS


def series_list():
    return json.loads(DARK_TOPICS_FILE.read_text(encoding="utf-8")).get("series") or {}


def evergreen_pick(done, extra_series=()):
    """A famous topic from the series used least recently (series rotate), with a proven views record."""
    items = json.loads(DARK_TOPICS_FILE.read_text(encoding="utf-8"))["topics"]
    fresh = [dict(t, curated=True) for t in items if not is_used(t["name"], done)
             and not is_used(t["wikipedia"], done) and t["name"] not in REJECTED]
    if not fresh:
        raise RuntimeError("every evergreen topic was used in the last 6 months - add more to dark_topics.json")
    random.Random(dt.date.today().toordinal() + len(REJECTED)).shuffle(fresh)
    recent = [r.get("series", "") for r in topic_log()][-8:] + list(extra_series)
    last_at = lambda s: max((i for i, x in enumerate(recent) if x == s), default=-1)
    fresh.sort(key=lambda t: (recent.count(t.get("series", "")), last_at(t.get("series", ""))))
    best, unchecked = None, []
    for t in fresh[:12]:
        d = yt_demand(t["query"])
        if d is None:
            if YT_CHECKS["off"] or not (os.getenv("YT_API_KEY") or os.getenv("GOOGLE_TTS_KEY")):
                log(f"Views check unavailable - using the well-known topic {t['name']}")
                return {**t, "kind": "evergreen", "demand": None}
            unchecked.append(t)
            continue  # out of checks for today: only cached topics are compared
        if proven(d):
            return {**t, "kind": "evergreen", "demand": d}
        log(f"Famous topic '{t['name']}' skipped: best YouTube video only {d['top']:,} views")
        if not best or d["top"] > best["demand"]["top"]:
            best = {**t, "kind": "evergreen", "demand": d}
    # nothing proven among the checked ones: the strongest checked one only if it still has a big record
    if best and best["demand"]["top"] >= MIN_TOP_VIEWS // 2:
        log(f"No checked topic reached the views bar - taking the strongest: {best['name']}")
        return best
    if unchecked:  # not checked yet today (quota): every topic on the hand-picked list is a famous one
        return {**unchecked[0], "kind": "evergreen", "demand": None}
    raise RuntimeError("no famous topic with a big YouTube views record available today")


def trending_pick(done):
    """The AI proposes 4 stories from today's trend signals; the first with a proven views record wins."""
    avoid = "\n".join(f"- {t}" for t in done[-300:] + REJECTED) or "- (none yet)"
    series = series_list()
    series_lines = "\n".join(f"- {k}: {v}" for k, v in series.items())
    got = ask_json(f"""You choose topics for "{CHANNEL}", a YouTube channel of true dark and mysterious history.
TRENDING SIGNALS (free public data collected today):
{trend_signals() or '(no trend data today)'}

Propose 4 real, specific, verifiable dark-history stories that match these signals AND that many people
already search for on YouTube (a known name, event or place - not an obscure local incident). Our
audience loves: ship disasters, plane crashes, gangster and crime nights, city blackouts and fires,
secrets of past wars. Each story must fit one of our series:
{series_lines}
Not any of:
{avoid}
Skip living people, wars or political conflicts that are still going on, massacres of civilians, race
riots, mass shootings, terrorism and bomb attacks (e.g. a bomb on a plane), cartel or militant violence
and any racial, religious or political violence.
Return ONLY JSON: {{"topics": [{{"name": "short famous name of the story (2-4 words)",
"wikipedia": "exact English Wikipedia article title", "query": "what people type on YouTube to find it",
"series": "one series name from the list", "why": "which signal it matches"}}]}}""", keys=("topics",), max_tokens=1200)
    for c in got.get("topics") or []:
        if not isinstance(c, dict):
            continue
        c = {k: text(c.get(k)) for k in ("name", "wikipedia", "query", "series", "why")}
        if c["series"] not in series:
            c["series"] = "Unsolved Mysteries"
        c["name"] = c["name"] or c["wikipedia"]
        if (not c["name"] or is_used(c["name"], done) or SENSITIVE.search(f"{c['name']} {c['wikipedia']}")
                or TERROR.search(f"{c['name']} {c['wikipedia']} {c['why']}")):
            continue
        d = yt_demand(c["query"] or c["name"])
        if d is None and not YT_CHECKS["off"] and YT_CHECKS["left"] > 0:
            continue
        if d is None or proven(d):
            return {**c, "wikipedia": c["wikipedia"] or c["name"], "kind": "trending", "demand": d}
        log(f"Trending topic '{c['name']}' skipped: not enough views on YouTube (best {d['top']:,})")
    return None


def promised_topic(done):
    """The topic the last uploaded video promised ("Next time on Dark History: ..."), if still unused."""
    f = DATA / "next_topic.json"
    try:
        p = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None
    if p.get("name") and not is_used(p["name"], done) and p["name"] not in REJECTED:
        log(f"Topic promised by the last video: {p['name']}")
        # a promise is kept: it was screened when it was promised (or comes from the hand-picked list), so a
        # word in the AI's title can no longer throw it out
        curated = {t["name"].lower() for t in json.loads(DARK_TOPICS_FILE.read_text(encoding="utf-8"))["topics"]}
        p["curated"] = bool(p.get("checked") or p.get("curated") or p["name"].lower() in curated)
        p["promised"] = True
        return p
    return None


LONG_MIN_FACTS = int(os.getenv("LONG_MIN_FACTS") or 10000)  # a full video (8-11 min) needs a big article


def topic_problem(pick, full):
    """Why this topic can't be a documentary ('' if it can): too little to tell truthfully, or (for topics
    not from the hand-picked list) a sensitive or terrorism story."""
    if len(full) < LONG_MIN_FACTS:
        return f"Wikipedia article too short for a full video ({len(full)} characters, need {LONG_MIN_FACTS})"
    lead = full[:1500]
    if TERROR.search(lead):
        return "terrorism / cartel attack"
    if not pick.get("curated") and SENSITIVE.search(lead[:800]):
        return "sensitive topic"
    return ""


def choose_topic(done, extra_kinds=(), extra_series=(), use_promise=True):
    pick = promised_topic(done) if use_promise else None
    if not pick:
        mode = pick_mode(extra_kinds)
        if mode == "trending":
            try:
                pick = trending_pick(done)
            except Exception as e:
                log(f"Trending topic search failed: {e}")
            if not pick:
                log("No trending topic with a proven views record today - using a famous evergreen topic")
        pick = pick or evergreen_pick(done, extra_series)
    pick.setdefault("series", "Unsolved Mysteries")
    d = pick.get("demand")
    log(f"Topic ({pick['kind']}, series {pick['series']}): {pick['name']}"
        + (f" - best YouTube video {d['top']:,} views, {d['n100k']} over 100k" if d else " - views not checked"))
    return pick


def fit_title(title, name, angle=""):
    """A complete title of at most 60 characters that starts with the famous name (asks the AI to shorten a
    long one instead of cutting it mid-phrase)."""
    title = re.sub(r"\s+", " ", title).strip()
    for _ in range(2):
        if len(title) <= 60:
            return title
        try:
            got = ask_json(f"""Shorten this YouTube title to at most 55 characters. Keep it complete, truthful and
curious; it must start with "{name}: ". Angle of the video: {angle or '(see title)'}
Title: {title}
Return ONLY JSON: {{"title": "..."}}""", keys=("title",), max_tokens=300)
            new = text(got.get("title"))
            if new.lower().startswith(name.lower()):
                title = new
        except Exception as e:
            log(f"Title shortening failed: {e}")
            break
    if len(title) > 60:  # last resort: end at a natural break, never in the middle of a phrase
        head = title[:60]
        cut = max(head.rfind("?"), head.rfind("!"), head.rfind(". "))  # a whole sentence first
        if cut <= len(name) + 5:
            cut = max(head.rfind(" - "), head.rfind(","), head.rfind(":"))
        title = head[:cut + 1].rstrip(" ,-:") if cut > len(name) + 5 else name
    return title


# A documentary title whose hook is a technical cause ('The Coal Delay That Triggered the Blast', 'Did a
# Frozen Sensor Seal Its Fate?') reads like a report; our 2-38-view documentaries were mostly of this kind.
DRY_TITLE = re.compile(r"\b(?:trigger(?:ed|s)?|delay|sensor|temperature|factor|issues?|fault|malfunction|"
                       r"mechanism|deicing|de-icing|calculation|error|partnership)\b", re.I)


def human_title(title, name, angle, full):
    """Replaces a dry technical-cause title with one about a person, a moment or an irony - still true (each
    candidate brings words copied from the article; verify_title checks the winner again later)."""
    if not DRY_TITLE.search(title.split(":", 1)[-1]):
        return title
    try:
        got = ask_json(f"""This YouTube documentary title hooks on a dry technical cause: "{title}".
Write 3 new titles about a PERSON, a MOMENT or an IRONY of the same story instead, in plain words. Each starts
with "{name}: ", is under 60 characters, is completely true, never gives away the ending, and uses none of
these words: trigger, delay, sensor, temperature, factor, issue, fault, error. Styles that fit when true:
"The Night the ...", "What Killed ...", "The Man Who ...", "The Only ... Who ...", "Why Nobody ...".
Angle of the video: {angle or '-'}
FACTS:
{relevant_facts(full, angle or title, 5000)}
Return ONLY JSON: {{"titles": [{{"title": "...", "quote": "8-25 words copied EXACTLY from the FACTS that back it"}}]}}""",
                       keys=("titles",), max_tokens=700)
    except Exception as e:
        log(f"Title rewrite failed ({e}) - keeping '{title}'")
        return title
    for c in got.get("titles") or []:
        new = text((c or {}).get("title")) if isinstance(c, dict) else ""
        if (new.lower().startswith(name.lower()) and len(new) <= 60 and not DRY_TITLE.search(new.split(":", 1)[-1])
                and quote_found(text(c.get("quote")), full)):
            log(f"Title about a person/moment instead of a technical cause: '{title}' -> '{new}'")
            return new
    log(f"No better title found - keeping '{title}'")
    return title


def short_title(title, name):
    """A Shorts title: a secret / question ('The Night the Mob Came'), never starting with the famous name
    (that goes in the description and hashtags), at most 60 characters, never cut mid-word."""
    t = re.sub(r"\s+", " ", title or "").strip().strip('"')
    t = re.sub(rf"^\W*{re.escape(name)}\s*(?:[:\-–—|]\s*|'s\s+)?", "", t, flags=re.I).strip()
    t = re.sub(r"#\w+", "", t).strip()
    if len(t) > 60:
        t = t[:60].rsplit(" ", 1)[0].rstrip(" ,-:")
    return t[:1].upper() + t[1:] if t else ""


STOP = {"the", "and", "that", "this", "with", "from", "they", "were", "their", "which", "when", "what", "into",
        "after", "about", "there", "would", "could", "have", "been", "over", "only", "then", "than", "them",
        "chapter", "story", "night", "video", "while", "where", "these", "those", "some", "more", "most"}


def fact_paragraphs(full):
    """Article paragraphs (section headings '== X ==' are kept with the paragraph after them)."""
    out, head = [], ""
    for p in (full or "").split("\n"):
        p = p.strip()
        if not p:
            continue
        if re.fullmatch(r"=+\s*[^=]+?\s*=+", p):
            head = p.strip("= ").strip()
            continue
        out.append((head, p))
    return out


def fact_digest(full, limit=7000):
    """The whole article in short: the lead, then the start of every section (for planning the chapters)."""
    paras = fact_paragraphs(full)
    out, seen = [], set()
    for head, p in paras:
        if not head:
            out.append(p)
        elif head not in seen:
            seen.add(head)
            out.append(f"[{head}] {p[:450]}")
    txt = ""
    for p in out:
        if len(txt) + len(p) + 1 > limit:
            break
        txt += p + "\n"
    return txt.strip() or (full or "")[:limit]


def relevant_facts(full, about, limit=7000):
    """The article's lead + the paragraphs that share the most key words with `about` (a chapter plan,
    the narration or a title), in the article's own order."""
    paras = fact_paragraphs(full)
    if not paras:
        return (full or "")[:limit]
    words = {w for w in re.findall(r"[a-z0-9]{4,}", (about or "").lower()) if w not in STOP}
    lead = [i for i, (h, _) in enumerate(paras) if not h][:4]
    psets = [set(re.findall(r"[a-z0-9]{4,}", p.lower())) for _, p in paras]
    # rare words count most: a word found in almost every paragraph (the topic's own name, e.g.
    # 'operation', 'mincemeat') must not crowd out the one paragraph about 'frozen feet'
    df = {w: sum(1 for ps in psets if w in ps) for w in words}
    score = {i: sum(1.0 / df[w] for w in words & ps) for i, ps in enumerate(psets)}
    take, size = set(lead), sum(len(paras[i][1]) for i in lead)
    for i in sorted(score, key=lambda i: -score[i]):
        if i in take or score[i] == 0:
            continue
        if size + len(paras[i][1]) > limit:
            continue
        take.add(i)
        size += len(paras[i][1])
    return "\n".join((f"[{paras[i][0]}] " if paras[i][0] else "") + paras[i][1] for i in sorted(take))[:limit + 2000]


def fix_grammar(title):
    """Small title grammar fixes: a/an ('a Island' -> 'an Island', 'an Ship' -> 'a Ship'), double spaces,
    a space before ? or !."""
    t = re.sub(r"\s+", " ", title or "").strip()
    t = re.sub(r"\s+([?!:,])", r"\1", t)
    # 'an' before a vowel sound; not before 'one'/'uni'/'use'/'euro' (sound like 'w'/'y')
    t = re.sub(r"\b([Aa])\s+(?=(?![Oo]ne\b|[Uu]ni|[Uu]s[eu]|[Uu]to|[Ee]u)[AEIOUaeiou]|[Hh]our|[Hh]onou?r|[Hh]eir)",
               lambda m: m.group(1) + "n ", t)
    t = re.sub(r"\b([Aa])n\s+(?=(?:[Oo]ne\b|[Uu]ni|[Uu]s[eu]|[Ee]u)|(?![AEIOUaeiou]|[Hh]our|[Hh]onou?r|[Hh]eir)\w)",
               lambda m: m.group(1) + " ", t)
    return t


def exact_proof(title, facts, full, tries=2):
    """Asks for the sentence of the article that backs the title, copied exactly; True if it really is there."""
    for _ in range(tries):
        try:
            got = ask_json(f"""Copy, WORD FOR WORD, the one sentence (or part of it, 8-25 words) of the SOURCE FACTS
that shows this YouTube title is true. Do not change, shorten or paraphrase a single word.
TITLE: {title}
SOURCE FACTS:
{facts}
Return ONLY JSON: {{"quote": "...", "found": true or false}}""", keys=("quote",), max_tokens=400)
        except Exception as e:
            log(f"Proof request failed ({e})")
            return False
        if got.get("found") is False:
            return False
        if quote_found(text(got.get("quote")), full):
            log(f"Title proof found in the article: '{text(got.get('quote'))[:120]}'")
            return True
    return False


def verify_title(title, full, name, short=False):
    """The title must say only what the facts back up (with words copied from the article as proof).
    If not, the AI rewrites it and it is checked again; a title that cannot be backed up stops the upload."""
    rule = ("a secret / question title like 'The Night the ...' or 'What Killed ...', max 50 characters, NOT "
            f"starting with '{name}'" if short else
            f"it must start with '{name}: ', max 60 characters, Title Case, and after the name a gripping hook - "
            "best a question about the same idea ('Did Frozen Feet Almost Expose It?') or 'The Night the ...' / "
            "'What Killed ...' / 'The Man Who ...' - about a person, a moment or an irony; never a dry technical "
            "cause (trigger, delay, sensor, temperature, fault) and never a flat summary or result like "
            "'X Happened, Y Succeeds'")
    tries = 4
    for attempt in range(tries):
        # the facts about the title's own idea (the part after the famous name)
        facts = relevant_facts(full, title.split(":", 1)[-1], 7000)
        fresh = ("" if attempt < tries - 2 else
                 " If this idea cannot be backed, write a NEW title about the main story of the first FACTS "
                 "paragraph instead (another angle), still gripping and completely true.")
        try:
            got = ask_json(f"""Check this YouTube title against the SOURCE FACTS of a history channel.
TITLE: {title}
The title is NOT supported if it states or clearly implies something the facts do not say - a cause, a
result, a number, a "secret", a blame - or presents a theory as proven. A question is fine if the facts
discuss that question.
SOURCE FACTS (Wikipedia):
{facts}
Return ONLY JSON: {{"supported": true or false, "problem": "short reason if not supported",
"quote": "8-25 words copied EXACTLY from the SOURCE FACTS that back up the title",
"better_title": "only if not supported: keep the original title's curiosity (often by turning its claim into an honest question), completely true - {rule}.{fresh}"}}""",
                           keys=("supported",), max_tokens=800)
        except Exception as e:
            log(f"Title check failed ({e})")
            got = {}
        ok = got.get("supported") is True and quote_found(text(got.get("quote")), full)
        if got.get("supported") is True and not ok:
            # the checker agrees the title is true but its proof was not copied word for word: ask only for
            # the exact sentence again (the title itself is not thrown away)
            ok = exact_proof(title, facts, full)
        if ok:
            if attempt:
                log(f"Title backed by the facts after rewriting: '{title}'")
            fixed = fix_grammar(title)
            if fixed != title:
                log(f"Title grammar: '{title}' -> '{fixed}'")
            return fixed
        log(f"Title not backed by the facts: '{title}' ({text(got.get('problem'), 'no proof in the article')[:150]})")
        new = text(got.get("better_title"))
        if short:
            new = short_title(new, name)
        elif new and not new.lower().startswith(name.lower()):
            new = f"{name}: " + re.sub(rf"^\W*{re.escape(name)}\W*", "", new, flags=re.I)
        if not new or new == title or len(new) > 60:
            continue
        tail = new.split(":", 1)[-1]
        if not short and "," in tail and "?" not in tail:  # 'X Defrosted, Mission Succeeds': a flat summary
            log(f"Rewritten title '{new}' is a flat summary - asking again")
            continue
        title = new
    raise RuntimeError(f"title could not be backed by the facts - not uploading: '{title}'")


def quote_found(quote, facts):
    """The words (or almost all of them, in order) appear in the source text."""
    import difflib
    norm = lambda s: re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())).strip()
    q, f = norm(quote), norm(facts)
    if len(q.split()) < 4:
        return False
    if q in f:
        return True
    m = difflib.SequenceMatcher(None, f, q, autojunk=False).find_longest_match(0, len(f), 0, len(q))
    return m.size >= 0.8 * len(q)


def fact_check(scenes, facts, title=""):
    """One AI pass that compares every narration line (and the title) with the Wikipedia facts and rewrites
    any line with a name, date, number, place or event the facts do not support.
    Returns (lines fixed, corrected title or "")."""
    if not facts:
        return 0, ""
    numbered = "\n".join(f"{i}. {s['ur']}" for i, s in enumerate(scenes))
    title_part = (f"""TITLE: {title}
Also check the TITLE: if it states something the facts do not support (or a disputed theory as proven),
give a corrected title (same start before the colon, max 60 characters, Title Case, still gripping -
best as a question or "The Night the ..." / "What Killed ..." - never a flat list like "X and Y").
""" if title else "")
    try:
        got = ask_json(f"""You are the fact-checker of a history documentary. Compare EVERY numbered narration line
with the SOURCE FACTS. A line is wrong if it states a name, date, number, place, quote or event that the
facts do not support, or presents a legend or theory as proven fact. Dramatic wording is fine; invented
facts are not. For each wrong line give a corrected line of THE SAME LENGTH that only uses supported
facts (or clearly says "according to legend" / "one theory says"): keep the drama and the storytelling,
replace only the invented detail with a true detail from the facts. Never just shorten the line.
List ONLY lines that are really wrong - never a line that is fine or "acceptable".
Words in quotation marks (someone "said" / "whispered" / "wrote") are wrong unless the SOURCE FACTS have
those exact words - rewrite such a line without the quotation.
SOURCE FACTS (Wikipedia):
{facts}

NARRATION:
{numbered}
{title_part}Return ONLY JSON: {{"fixes": [{{"line": 3, "problem": "short reason", "text": "corrected line"}}],
"title_fix": "corrected title, or empty if the title is fine"}}
(an empty fixes list if everything is supported)""", keys=("fixes",), max_tokens=3000)
    except Exception as e:
        log(f"Fact check skipped: {e}")
        return 0, ""
    n, before = 0, sum(len(s["ur"].split()) for s in scenes)
    for fx in got.get("fixes") or []:
        try:
            i = int(fx.get("line"))
        except (TypeError, ValueError, AttributeError):
            continue
        new = text(fx.get("text"))
        if (0 <= i < len(scenes) and new and new.strip() != scenes[i]["ur"].strip()
                and 0.5 <= len(new) / max(1, len(scenes[i]["ur"])) <= 1.6):
            log(f"Fact fix line {i}: {text(fx.get('problem'))[:120]}")
            scenes[i]["ur"] = new
            n += 1
    log(f"Fact check: {n} line(s) corrected ({before} -> {sum(len(s['ur'].split()) for s in scenes)} words)")
    tfix = text(got.get("title_fix"))
    head = title.split(":")[0].strip().lower()
    if title and tfix and tfix != title and len(tfix) <= 60 and tfix.lower().startswith(head):
        log(f"Fact check: title changed from '{title}' to '{tfix}'")
        return n, tfix
    return n, ""


SPOKEN = re.compile(r"[\"“‘]([^\"“”‘’]{6,})[\"”’]")


def made_up_quotes(line, full):
    """Quoted words in a narration line (3+ words) that the article does not contain word for word."""
    bad = []
    for m in SPOKEN.finditer(line):
        q = m.group(1).strip(" ,.!?")
        if len(q.split()) >= 3 and not quote_found(q, full):
            bad.append(q)
    return bad


def fix_fake_quotes(scenes, full):
    """Nobody's words are invented: a line that puts words in quotation marks that the article does not
    have is rewritten as true narration without the quote (and, if that fails, the quote is dropped)."""
    bad = [i for i, s in enumerate(scenes) if not s.get("quote") and made_up_quotes(s["ur"], full)]
    if not bad:
        return 0
    numbered = "\n".join(f"{i}. {scenes[i]['ur']}" for i in bad)
    try:
        got = ask_json(f"""These narration lines put words in someone's mouth (in quotation marks) that the SOURCE
FACTS do not contain. Rewrite each line WITHOUT any quotation - tell what happened in the narrator's own
words, only with facts from the SOURCE FACTS, about the same length.
SOURCE FACTS:
{relevant_facts(full, numbered, 6000)}
LINES:
{numbered}
Return ONLY JSON: {{"lines": [{{"line": 3, "text": "rewritten line"}}]}}""", keys=("lines",), max_tokens=1500)
        fixes = {int(x["line"]): text(x.get("text")) for x in got.get("lines") or [] if isinstance(x, dict)}
    except Exception as e:
        log(f"Quote fix request failed ({e}) - dropping the made-up quotes")
        fixes = {}
    n, drop = 0, []
    for i in bad:
        new = fixes.get(i, "")
        if not new or made_up_quotes(new, full):  # still a fake quote: remove the quoted words
            new = re.sub(r"\s{2,}", " ", SPOKEN.sub("", scenes[i]["ur"]))
            new = re.sub(r"\s*\b(said|whispered|wrote|told \w+|replied|warned|added|declared)\s*[,:]?\s*([.!?]|$)",
                         ".", new)
            new = re.sub(r"\s+([.,!?])", r"\1", new).strip(" ,:")
        log(f"Made-up quote removed in line {i}: {scenes[i]['ur'][:90]}")
        n += 1
        if len(new.split()) < 5:  # nothing true left to say in this line: the line goes
            drop.append(i)
        else:
            scenes[i]["ur"] = new
    for i in reversed(drop):
        del scenes[i]
    return n


KEY_TOKEN = re.compile(r"\b(?:1[0-9]{3}|20[0-9]{2}|\d+(?:[.,]\d+)?|[A-Z][a-z]{2,}(?:[-'][A-Z]?[a-z]+)?)\b")


def answer_tokens(outline):
    """Names, years and numbers that first appear in the reveal chapter or later: saying them in the opening
    would give the answer away (e.g. 'DNA link to Carl Webb in 2022' in a Somerton Man opening)."""
    chs, rv = outline.get("chapters") or [], outline.get("reveal_chapter") or 0
    early = " ".join([outline.get("topic", ""), outline.get("title", "")]
                     + [c.get("title", "") + " " + c.get("summary", "") for c in chs[:rv]])
    late = " ".join(c.get("title", "") + " " + c.get("summary", "") for c in chs[rv:])
    seen = {t.lower() for t in KEY_TOKEN.findall(early)}
    # in the later chapters only real names count (a capital inside a sentence), plus every year / number
    names = re.findall(r"(?<=[a-z,;:'\"]\s)[A-Z][a-z]{2,}(?:[-'][A-Z]?[a-z]+)?\b", late)
    nums = re.findall(r"\b(?:1[0-9]{3}|20[0-9]{2}|\d+(?:[.,]\d+)?)\b", late)
    return {t.lower() for t in names + nums} - seen - STOP


def spoils(line, outline, late=None):
    late = answer_tokens(outline) if late is None else late
    return sorted({t for t in KEY_TOKEN.findall(line) if t.lower() in late})


def teaser_scenes(outline):
    """The documentary opening scene: the hook, up to 3 lines in that same early moment that raise the stakes,
    then the big question (about 30-40 s). A line that gives the answer away is left out. The fact check
    that follows checks them like every other line."""
    late = answer_tokens(outline)
    items = []
    for t in [t for t in outline.get("teaser") or [] if isinstance(t, dict) and text(t.get("text"))][:3]:
        bad = spoils(text(t["text"]), outline, late)
        if bad:
            log(f"Opening line left out - it gives the answer away ({', '.join(bad)}): {text(t['text'])[:100]}")
        else:
            items.append(t)
    q = text(outline.get("big_question"))
    if q and spoils(q, outline, late):
        log(f"Big question gives the answer away, using the central question instead: {q[:100]}")
        q = text(outline.get("question"))
    hook = text(outline.get("hook"))
    if hook and spoils(hook, outline, late):
        log(f"Hook gives the answer away, opening with the first scene line instead: {hook[:100]}")
        hook = ""
    if len(items) < 2 or not q:
        return []
    out = [{"ur": hook, "type": "video", "query": outline.get("hook_query") or "dark storm night",
            "query2": "dark storm night", "film": outline.get("hook_film", ""), "archive": "",
            "prompt": outline.get("thumbnail_prompt", "") or hook, "sfx": "dark drone", "hit": True, "chapter": 0,
            "teaser": True, "cold_open": True}] if hook else []
    out += [{"ur": text(t["text"]), "type": "video", "query": text(t.get("query")) or outline.get("hook_query") or
             "dark storm night", "query2": "dark storm night", "film": text(t.get("film")), "archive": "",
             "prompt": text(t.get("prompt")) or text(t["text"]), "sfx": "", "hit": False, "chapter": 0,
             "teaser": True} for t in items]
    out.append({"ur": q if q.endswith("?") else q.rstrip(".") + "?", "type": "video",
                "query": outline.get("hook_query") or "dark storm night", "query2": "dark fog night",
                "film": outline.get("hook_film", ""), "archive": "", "prompt": outline.get("thumbnail_prompt", ""),
                "sfx": "dark drone", "hit": True, "chapter": 0, "teaser": True})
    return out


LATER_WRITER = re.compile(r"\b(?:historian|biographer|scholar|academic|professor|author|writer|journalist|critic|"
                          r"researcher|commentator|novelist)s?\b|in (?:his|her|their) (?:book|history|account|study)|"
                          r"later wrote|wrote in (?:19|20)\d\d|described (?:it|the operation|the event) as", re.I)


SAY = r"(?:said|says|replied|wrote|writes|told|added|declared|remarked|recalled|stated|commented|warned|answered|noted|explained|asked|insisted|ordered|exclaimed)"


def speaker_ok(speaker, para, quote):
    """The article itself must give the words to this speaker: the person who 'replied' / 'said' / 'wrote'
    right before the quote (or right after it) is the speaker - not just someone named in the paragraph
    (Churchill's 'another swim' line must not go to Bevan, who is also in that paragraph)."""
    last = speaker.split()[-1].lower() if speaker else ""
    at = para.find(quote[:40])
    if not last or at < 0:
        return False
    window = para[max(0, at - 600):at]
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z\"“'])", window)
    before, after = sents[-1][-220:], para[at + len(quote): at + len(quote) + 90]  # the quote's own sentence
    verbs = list(re.finditer(rf"\b{SAY}\b", before))
    if verbs:  # 'Churchill replied that "..."' -> the capitalised word just before the last speech verb
        lead = before[:verbs[-1].start()]
        if re.search(r"\b(?:was|were|been|being)\s*$", lead):  # 'he was told: "..."' - the speaker isn't named
            return False
        caps = re.findall(r"\b([A-Z][a-z]+)\b", lead[-60:])
        if caps and caps[-1] in ("He", "She"):  # 'He added that "..."' -> the person the last sentence is about
            prev = sents[-2] if len(sents) > 1 else ""
            names = [w for w in re.findall(r"\b([A-Z][a-z]+)\b", prev)
                     if w not in ("The", "When", "In", "On", "At", "After", "Before", "During", "As", "His", "Her",
                                  "He", "She", "It", "They", "This", "That", "But", "And", "Two", "One", "Then")]
            return bool(names) and names[0].lower() == last
        return bool(caps) and caps[-1].lower() == last
    m = (re.match(rf"^[\W_]*{SAY}\s+((?:[A-Z][a-z]+\s*){{1,3}})", after)       # '"...", wrote Joseph Medill'
         or re.match(rf"^[\W_]*((?:[A-Z][a-z]+\s+){{1,3}}){SAY}\b", after))   # '"...", Medill wrote'
    if m:
        return m.group(1).split()[-1].lower() == last
    return last in before[-140:].lower()


def later_writer(speaker, para):
    """True when the paragraph presents the speaker as someone who wrote about the event later (a historian,
    author, journalist...) - their words are commentary, not a statement of a person in the story."""
    low = para.lower()
    for nm in {speaker.lower(), speaker.split()[-1].lower()}:
        for m in re.finditer(re.escape(nm), low):
            if LATER_WRITER.search(para[max(0, m.start() - 90): m.end() + 60]):
                return True
    return False


def doc_extras(outline, scenes, full, name):
    """One AI request, every answer checked against the article:
    place of the story (globe), journey (route line), real people (photo + name card), words a newspaper of
    the time printed (clipping), the year, and real statements quoted in the article (second voice)."""
    cands = docfx.quote_candidates(full)
    qlist = "\n".join(f"{k}. \"{c['quote']}\"\n   PARAGRAPH: {c['para'][:500]}" for k, c in enumerate(cands)) or "(none)"
    got = ask_json(f"""For the history documentary about "{name}", read the FACTS and answer ONLY from them.
FACTS (Wikipedia):
{relevant_facts(full, name, 6000)}

QUOTED PASSAGES in the article:
{qlist}

Return ONLY JSON:
{{"place": {{"name": "the town/sea/region where it happened, as named in the FACTS", "wikipedia": "its exact English Wikipedia article title"}},
"route": {{"from": "start place of a journey in the story (or empty if there is no journey)", "from_wikipedia": "...", "to": "destination", "to_wikipedia": "..."}},
"people": [{{"name": "full name of a real person central to the story, as written in the FACTS", "wikipedia": "exact Wikipedia article title of that person"}}],
"year": 1912,
"news_words": ["2-3 single words a newspaper of that time would print about it, e.g. the ship's or town's name"],
"quotes": [{{"n": 0, "speaker": "full name of the real person who said or wrote it (from its PARAGRAPH)", "year": "year they said it, from the PARAGRAPH, or empty", "gender": "male or female"}}]}}
Rules: max 4 people, max 3 quotes. A quote only if its PARAGRAPH clearly says WHO said or wrote it - never
guess a speaker; skip quotes by modern historians or writers about the event. Use empty values when unsure.""",
                   keys=("place",), max_tokens=1500)
    low = full.lower()
    seen = lambda s: bool(s) and s.lower() in low
    place = got.get("place") if isinstance(got.get("place"), dict) else {}
    outline["place"] = {"name": text(place.get("name")), "wikipedia": text(place.get("wikipedia"))} \
        if seen(text(place.get("name"))) else {}
    r = got.get("route") if isinstance(got.get("route"), dict) else {}
    outline["route"] = {k: text(r.get(k)) for k in ("from", "from_wikipedia", "to", "to_wikipedia")} \
        if seen(text(r.get("from"))) and seen(text(r.get("to"))) else {}
    people = [p for p in got.get("people") or [] if isinstance(p, dict) and seen(text(p.get("name")))]
    outline["people"] = [{"name": text(p["name"]), "wikipedia": text(p.get("wikipedia")) or text(p["name"])}
                         for p in people[:4]]
    try:
        year = int(str(got.get("year") or "").strip()[:4])
    except (TypeError, ValueError):
        year = 0
    if not (year and str(year) in full):  # the year from the article itself: first year in its opening
        m = re.search(r"\b(1[5-9][0-9]{2}|20[0-2][0-9])\b", full[:1500])
        year = int(m.group(1)) if m else 0
    outline["year"] = year
    outline["news_words"] = [w for w in (text(x) for x in got.get("news_words") or []) if seen(w)][:3] or \
        [topic_word(name)]
    outline["full_facts"] = full
    log(f"Documentary extras: place {outline['place'].get('name') or '-'}, journey "
        f"{(outline['route'].get('from') + ' -> ' + outline['route'].get('to')) if outline['route'] else '-'}, "
        f"people {', '.join(p['name'] for p in outline['people']) or '-'}, year {outline['year'] or '-'}")
    # real statements: word for word from the article, only with a named speaker in the same paragraph
    added = 0
    for q in got.get("quotes") or []:
        try:
            c = cands[int(q.get("n"))]
        except (TypeError, ValueError, IndexError, AttributeError):
            continue
        speaker = text(q.get("speaker"))
        last = speaker.split()[-1] if speaker else ""
        if len(last) < 3 or last.lower() not in c["para"].lower() or added >= 3:
            continue
        if not speaker_ok(speaker, c["para"], c["quote"]):
            log(f"Statement skipped: the article does not give these words to {speaker}")
            continue
        if later_writer(speaker, c["para"]):  # historians, authors, journalists writing about it later
            log(f"Statement skipped: {speaker} wrote about the event later (not a person of the story)")
            continue
        yr = text(q.get("year"))
        yr = yr if re.fullmatch(r"1[0-9]{3}|20[0-2][0-9]", yr) and yr in c["para"] else ""
        if yr and outline["year"] and int(yr) > outline["year"] + 10:
            log(f"Statement skipped: {speaker} said it in {yr}, long after the event")
            continue
        # after the scene that talks most about the same thing (never inside the teaser / ending)
        words = {w for w in re.findall(r"[a-z]{5,}", c["para"].lower())}
        best, score = None, 0
        for i, sc in enumerate(scenes):
            if sc.get("teaser") or sc.get("cold_open") or sc.get("outro") or sc.get("quote"):
                continue
            s = len(words & set(re.findall(r"[a-z]{5,}", sc["ur"].lower())))
            if s > score:
                best, score = i, s
        if best is None or score < 2:
            continue
        anchor = scenes[best]
        # picture: the footage of the scene it belongs to (docfx puts the speaker's own free photo on it
        # when one exists) - never a search for the speaker's name, which finds e.g. a Bentley car
        scenes.insert(best + 1, {"ur": c["quote"], "type": "video", "query": anchor.get("query", ""),
                                 "query2": anchor.get("query2", ""), "film": anchor.get("film", ""), "archive": "",
                                 "prompt": anchor.get("prompt", ""), "motion": anchor.get("motion", "none"),
                                 "sfx": anchor.get("sfx", "none"), "hit": False,
                                 "chapter": anchor["chapter"], "voice": "quote",
                                 "quote": {"speaker": speaker, "year": yr,
                                           "gender": "female" if text(q.get("gender")).lower() == "female" else "male"}})
        added += 1
        log(f"Statement read aloud: {speaker}{' (' + yr + ')' if yr else ''}: \"{c['quote'][:80]}...\"")


VISUAL_RULES = """The picture on screen MUST show what the narration of that scene says, in the era and
place of the story. This is a VIDEO documentary: almost every scene is a real moving video clip.
For every scene choose the visual:
- "type": "video" (real footage) - about 80% of scenes. Think like a documentary editor using stock
  footage: atmosphere, details and re-enactment shots that fit the era - stormy sea, old sailing ship,
  fog over water, snow forest, candle flame, old letter, hands writing with a quill, old book pages,
  lantern in the dark, rain on a window, burning fire, empty dark corridor, old map, ruins, cemetery,
  clock ticking, silhouette walking in fog, horse carriage, steam train, medieval castle.
  NEVER modern things (cities, cars, phones, offices, neon, concerts, modern people's faces).
  "archive" (a real historical photo/painting/map of a named person, place or object) - about 15%,
  only when the narration names a real person, ship, building or document. Never two "archive" in a row.
  "image" (AI picture) - at most 5%, only when nothing filmable fits.
- "query": 2-4 simple English words for stock-footage search of a clip that exists on Pexels/Pixabay
  (e.g. "stormy ocean night", "candle flame dark", "old ship sailing").
- "query2": a second, more general 2-3 word search in case the first finds nothing (e.g. "dark ocean").
- "film": real old film footage is the BEST visual. If the story happens after 1895, give "film" for
  as many scenes as possible: 2-4 English words to search Wikimedia Commons videos - the exact event if
  filmed ("Titanic 1912 film"), otherwise period footage of the same thing ("1950s newsreel airliner",
  "1920s steamship harbor", "World War II bomber"). Before 1895 or nothing fitting: "".
- The clip must SHOW what the line says (the object, place or action named in it), not just a mood.
- "archive": 2-5 English words to search Wikimedia Commons photos (names, places, years).
- "prompt": a DETAILED English prompt (25-45 words) for a painted-realistic picture of exactly what this
  line says: the subject and action, the era (year), the place, clothing and uniforms of that time, the
  light (dawn, lamplight, moonlight...), the weather and the mood. NEVER a named real person's face: show
  real people only from behind, in silhouette, as hands, or show the objects/places instead. Never write a
  real person's name in the prompt. No text, no gore.
- "motion": the living detail of the picture: "rain", "snow", "fog", "smoke", "fire", "waves" or "none"."""

SFX_RULES = """Sound design for every scene (like a real documentary editor):
- "sfx": the real background sound of what is on screen, 1-3 simple English words, e.g.
  "steam train", "snow wind", "heavy rain", "thunder storm", "ocean waves", "crackling fire",
  "clock ticking", "heartbeat", "footsteps wood", "door creak", "crowd murmur", "horse carriage",
  "church bells", "forest night", "dark drone". Use "none" only when silence is more powerful.
- "hit": true ONLY for a shocking reveal / twist / scary moment (about 1 in 6 scenes), else false."""

MODERN = {"city", "cities", "urban", "skyline", "concert", "neon", "party", "club", "car", "cars",
          "traffic", "phone", "smartphone", "computer", "laptop", "office", "business", "technology",
          "drone", "highway", "skyscraper", "festival", "disco", "led", "stage", "selfie", "airplane",
          "aircraft", "bridge", "nightlife", "lights", "fashion", "model", "woman", "man", "girl", "boy"}


def looks_modern(tags, query=""):
    """Modern things are rejected unless the scene asked for exactly that thing (e.g. 'military aircraft')."""
    words = set(re.split(r"[^a-z]+", (tags or "").lower()))
    return bool((words & MODERN) - set(re.split(r"[^a-z]+", query.lower())))


# Clips that make a documentary look cheap: always rejected, whatever the scene asked for.
BAD_CLIP = re.compile(r"cartoon|animat|anime|green.?screen|chroma|blue.?screen|\b3d\b|render|cgi|vector|"
                      r"illustrat|motion.?graphic|character|emoji|mascot|plasma|laser|hologram|futuristic|sci.?fi|"
                      r"glitch|particle|abstract|bokeh|loop(able)?\b|seamless|logo|\btext\b|\btitle|typograph|lettering|"
                      r"countdown|subscribe|banner|intro|outro|overlay|transition|template|mockup|screen\b|monitor|"
                      r"subway|metro|escalator|station|mall|airport|crowd|pedestrian|commuter|tourist|walking people|"
                      r"people walking|covid|corona|face mask|vr\b|robot|toy|kids?\b|children playing|wedding|"
                      r"yoga|fitness|workout|cooking|food|coffee|smiling|happy|cheerful|business|"
                      r"lava|liquid|ink\b|paint|macro|kaleidoscope|fractal|tunnel|light.?leak|lens.?flare|"
                      r"wallpaper|screensaver|visuali[sz]er|psychedelic|colou?rful|rainbow|disco|led\b|"
                      # today's offices and people at work: never right in a history film
                      r"meeting|colleague|co-?worker|teamwork|team work|corporate|start-?up|conference|laptop|"
                      r"computer|smartphone|tablet|cell ?phone|mobile phone|businessm[ae]n|businesswom[ae]n|"
                      r"employee|workplace|office (?:team|worker|work|desk|staff|building|interior)|coworking|"
                      r"blazer|headset|whiteboard|presentation|brainstorm|modern|contemporary|plastic bottle|"
                      r"water bottle|sneaker|jeans|t-?shirt|hoodie|headphone|earbud|car interior|parking", re.I)
# Archive films that carry a burned-in watermark / timecode from a reseller (e.g. "PF# ... PeriscopeFilm.com").
BURNED_IN = re.compile(r"periscope|timecode|time code|watermark|preview copy|stock footage library|"
                       r"criticalpast|british pathe|reuters|getty", re.I)
STOP = {"old", "dark", "the", "a", "an", "of", "in", "on", "at", "and", "with", "night", "scene", "shot",
        "footage", "video", "film", "clip", "close", "up", "view", "slow", "motion", "vintage", "historic",
        "historical", "cinematic", "dramatic", "moody", "background"}


def relevance(query, desc):
    """How many of the query's meaningful words (by 4-letter stem) appear in the clip's name/tags."""
    have = {w[:4] for w in re.split(r"[^a-z0-9]+", (desc or "").lower()) if len(w) > 2}
    want = {w[:4] for w in re.split(r"[^a-z0-9]+", query.lower()) if len(w) > 2 and w not in STOP}
    return len(want & have)


def clip_ok(desc, query):
    return not BAD_CLIP.search(desc or "") and not looks_modern(desc, query)


def is_used(topic, done):
    key = slugify(re.sub(r"\b(the|disappearance|mystery|tragedy|disaster)\b", "", topic.lower()))
    return any(t.strip().lower() == topic.strip().lower() or
               (len(key) >= 5 and (key in slugify(t) or slugify(t) in key)) for t in done)


def text(v, default=""):
    """AI fields sometimes come back as null, numbers or lists - always give back a clean string."""
    if isinstance(v, list):
        v = " ".join(str(x) for x in v if x)
    v = "" if v is None else str(v).strip()
    return v or default


def normalize_outline(o, n_ch=5):
    """Fills every field the rest of the pipeline reads, so a missing or oddly-shaped field in the AI
    answer gets a sensible default instead of a KeyError."""
    o["topic"] = text(o.get("topic")) or text(o.get("title")) or text(o.get("wikipedia"), "Dark History Story")
    o["title"] = text(o.get("title"), o["topic"])[:100]
    o["wikipedia"] = text(o.get("wikipedia"), o["topic"])
    o["thumbnail_text"] = text(o.get("thumbnail_text")) or " ".join(o["title"].split()[:3])
    o["setting"] = text(o.get("setting"))
    o["thumbnail_prompt"] = text(o.get("thumbnail_prompt"), f"{o['title']}, {o['setting']}".strip(", "))
    o["description"] = text(o.get("description"), f"The true story of {o['topic']}.")
    for k, default in (("tags", [o["topic"], "dark history", "history", "mystery"]),
                       ("hashtags", ["#history", "#mystery", "#darkhistory"])):
        v = o.get(k)
        v = [s.strip() for s in v.split(",")] if isinstance(v, str) else v
        o[k] = [text(x) for x in v if text(x)] if isinstance(v, list) and v else default
    o["hashtags"] = [h if h.startswith("#") else "#" + h.replace(" ", "") for h in o["hashtags"]]
    chs = o.get("chapters")
    if not isinstance(chs, list) or not chs:
        chs = [{} for _ in range(n_ch)]
    fixed = []
    for i, ch in enumerate(chs):
        ch = ch if isinstance(ch, dict) else {"title": text(ch)}
        title = text(ch.get("title")) or text(ch.get("name"), f"Part {i + 1}")
        summary = (text(ch.get("summary")) or text(ch.get("description")) or text(ch.get("content"))
                   or f"Part {i + 1} of the story of {o['topic']}: {title}.")
        fixed.append({**ch, "title": title, "summary": summary})
    o["chapters"] = fixed
    shorts = []
    for sh in o.get("shorts") if isinstance(o.get("shorts"), list) else []:
        sh = sh if isinstance(sh, dict) else {}
        try:
            c = min(max(int(sh.get("chapter", 0)), 0), len(fixed) - 1)
        except (TypeError, ValueError):
            c = 0
        shorts.append({"chapter": c, "title": text(sh.get("title"), fixed[c]["title"])[:90],
                       "hook": text(sh.get("hook")), "loop": text(sh.get("loop")), "angle": text(sh.get("angle"))})
    o["shorts"] = shorts or [{"chapter": c, "title": fixed[c]["title"], "hook": "", "loop": "", "angle": ""}
                             for c in sorted({0, min(2, len(fixed) - 1)})]
    o["hook"] = text(o.get("hook"))
    scored = []
    for h in o.get("hooks") if isinstance(o.get("hooks"), list) else []:
        try:
            if isinstance(h, dict) and text(h.get("text")):
                scored.append((float(h.get("score") or 0), text(h.get("text"))))
        except (TypeError, ValueError):
            continue
    if scored:  # the best-scoring cold open wins, even if the AI put a weaker one in "hook"
        best = max(scored)
        if best[0] >= 7 or not o["hook"]:
            o["hook"] = best[1]
    if len(o["title"]) > 60:  # keep it readable on a phone: cut at a word boundary
        cut = o["title"][:60].rsplit(" ", 1)[0].rstrip(" :,-–")
        o["title"] = cut if len(cut) >= 30 else o["title"][:60]
    title_words = {norm_word(w) for w in o["title"].split()}
    thumb = [w for w in o["thumbnail_text"].split() if norm_word(w) not in title_words]
    if len(thumb) >= 2 and len(thumb) < len(o["thumbnail_text"].split()):
        o["thumbnail_text"] = " ".join(thumb)  # thumbnail text must add curiosity, not repeat the title
    o["hook_query"] = text(o.get("hook_query"), "dark storm night")
    o["hook_film"] = text(o.get("hook_film"))
    try:
        o["reveal_chapter"] = min(max(int(o.get("reveal_chapter")), 1), len(fixed) - 1)
    except (TypeError, ValueError):
        o["reveal_chapter"] = max(1, int(len(fixed) * 0.75 + 0.5) - 1)  # biggest reveal at ~70-80% of the video
    return o


REJECTED = []  # topics turned down in this run (repeated / sensitive), so the retry picks another
FAILED_ANGLES = []  # angles whose title could not be backed by the article (the retry avoids them)
GREETING = re.compile(r"\b(welcome|hello|hi there|hey guys|assalam|salaam|in this video|in today's video|"
                      r"subscribe|my name is)\b", re.I)


def scene_list(ch):
    """Scenes from one chapter of the AI answer, accepting the usual variations of field names."""
    raw = ch.get("scenes") if isinstance(ch, dict) else ch
    out = []
    for sc in raw if isinstance(raw, list) else []:
        if isinstance(sc, str):
            sc = {"ur": sc}
        if not isinstance(sc, dict):
            continue
        sc["ur"] = text(sc.get("ur")) or text(sc.get("narration")) or text(sc.get("text"))
        if not sc["ur"]:
            continue
        sc["type"] = text(sc.get("type"), "video").lower()
        for k in ("query", "query2", "film", "archive", "prompt", "sfx"):
            sc[k] = text(sc.get(k))
        sc["query"] = sc["query"] or sc["query2"] or "dark fog night"
        sc["sfx"] = sc["sfx"] or "dark drone"
        sc["hit"] = sc.get("hit") in (True, "true", "True", 1)
        sc["motion"] = text(sc.get("motion"), "none").lower()
        out.append(sc)
    return out


def write_story(minutes):
    """3-4 AI requests in total: 1 outline (picks a trending topic) + the narration 2 chapters at a time."""
    done = used_topics()
    n_ch = max(4, round(minutes / 2.3))
    pick = choose_topic(done)
    name = pick["name"]
    # the NEXT video's topic is chosen now, so this video can honestly tell viewers what comes next
    # the NEXT topic is screened NOW (article size, terrorism, sensitive) so the promise can always be kept
    nxt, nxt_facts, skip = None, "", [name, pick.get("wikipedia", "")]
    for _ in range(3):
        try:
            cand = choose_topic(done + skip, extra_kinds=[pick["kind"]], extra_series=[pick["series"]],
                                use_promise=False)
            nfull = wiki_extract(cand["wikipedia"] or cand["name"], chars=60000)
        except Exception as e:
            log(f"Next topic not chosen ({e})")
            break
        why = topic_problem(cand, nfull)
        if why:
            log(f"Next topic '{cand['name']}' not promised: {why}")
            skip += [cand["name"], cand.get("wikipedia", "")]
            continue
        nxt, nxt_facts = {**cand, "checked": True}, nfull[:1500]
        break
    if not nxt:
        log("No next topic - the video ends with a plain subscribe line")
    # the WHOLE article: every chapter, the fact check and the title check get the parts they talk about
    # (before, only the first 8000 characters were used, so the later chapters had no facts and the AI
    # filled them from imagination)
    full = wiki_extract(pick["wikipedia"] or name, chars=60000)
    facts = full[:8000]
    why = topic_problem(pick, full)
    if why:
        REJECTED.append(name)
        raise RuntimeError(f"{name}: {why} - picking another topic")
    rivals = "\n".join(f'- "{t}"' for t in (pick.get("demand") or {}).get("titles", [])) or "- (not checked)"
    if pick["kind"] == "evergreen":
        kind_note = f"""This is a FAMOUS story that people search for on YouTube every day, so many viewers know the
basic version. Give it a NEW ANGLE that is still 100% true and HUMAN: the person at the centre of it, the
one moment everything turned, or a true irony or surprise ("the first ... was ...", "the only one who ...") -
not a dry technical cause (a sensor, a temperature, a delay, a design fault) unless that cause IS the famous
story. The angle MUST come from the FACTS below. The most viewed
videos on this topic (do NOT copy their angle or titles):
{rivals}"""
    else:
        kind_note = f"""This story is getting attention right now ({text(pick.get('why'), 'trending')}). Popular
videos on it (do NOT copy their angle or titles):
{rivals}"""
    outline_note = ("These angles were tried and could NOT be backed by the FACTS - choose a different one: "
                    + "; ".join(FAILED_ANGLES) if FAILED_ANGLES else "")
    for attempt in range(2):
        outline = ask_json(f"""You are the head writer of "{CHANNEL}", a faceless YouTube channel that tells
true dark and mysterious stories from real history (gripping narrator, suspense, cliffhangers, a final
twist). Today is {dt.date.today():%d %B %Y}.

TODAY'S STORY (already chosen - do not change it): {name} (Wikipedia: "{LAST_WIKI['title'] or pick['wikipedia']}")
{kind_note}

FACTS (Wikipedia, the whole article in short - the ONLY facts you may use; nothing from memory):
{fact_digest(full, 7000)}
{('NEXT VIDEO (already chosen, only for next_teaser): ' + nxt['name'] + chr(10) + 'NEXT VIDEO FACTS: ' + nxt_facts[:1200]) if nxt else ''}

Never invent facts; mark legends and theories clearly as legends/theories. Respect victims: no gore for
shock, no glorifying violence. The angle must NOT contradict what the FACTS say most historians or
investigators concluded: if the angle is a theory, the title asks it as a question or says "theory" -
never state a disputed theory as proven. {outline_note}

Plan a {minutes:.0f}-minute documentary with {n_ch} chapters, built like the best retention documentaries:
- COLD OPEN: the very first line drops the viewer INTO THE SCENE at the start of the story: the date or year,
  the place, a named person (if the FACTS name one) and what they are doing or what is at stake - max 25
  words, plain words, no decoration. No greeting, no "in this video", no channel name. Example of the tone:
  "January 1919, Boston. A steel tank holding millions of litres of molasses stands over a busy street."
- NEVER GIVE AWAY THE ANSWER at the start: no outcome, no culprit, no solution, no "later science showed",
  nothing from the reveal chapter. The opening builds the question; the answer is the reason to stay.
- Then the central QUESTION the video will answer.
- Every chapter ends on a cliffhanger; earlier chapters only hint at the answer.
- The BIGGEST reveal comes in chapter {max(1, int(n_ch * 0.75 + 0.5) - 1) + 1} of {n_ch} (70-80% into the video).
- Every chapter summary names exact people, exact dates and exact places - nothing vague.
HOOKS: write 5 cold-open candidates, one of each type: curiosity gap, bold claim, story open (drop into
the scene mid-action), shock fact, direct challenge ("You have heard this story wrong"). Score each 0-10,
2 points each for: understood in one listen (under 20 words) / creates a question or tension / specific
(name, date, place) / matches the title + thumbnail promise / true and verifiable. A hook that gives away the
answer scores 0. Use the best as "hook"; if none scores 7+, rewrite until one does.
OPENING SCENE (the first 30-40 seconds): the hook, then 3 short lines that stay IN THAT SAME MOMENT and raise
the stakes step by step (who is there, what is at risk, what goes wrong), the 3rd line a turn ("But this
time ...", "Then the signal stopped."), then the big question. These lines come from the FIRST chapters only -
never the outcome, never the answer, never anything from the reveal chapter or later. Every line must be
backed by the FACTS.
TITLE + THUMBNAIL are ONE pair: the title STARTS with the famous name exactly - "{name}: " - then the angle
(so people searching the name find it), under 60 characters in total. After the name, the title is about a
PERSON, a MOMENT or an IRONY, in plain words - styles that fit, when true: "The Night the ..." (e.g.
"Hindenburg: The Night the Sky Burned"), "What Killed ..." ("Dyatlov Pass: What Killed the Nine Hikers?"),
"The Man Who ..." / "The Woman Who ...", "The Only ... Who ...", "Why Nobody ...", or a surprising true fact.
NEVER a dry technical cause as the hook (no "trigger", "delay", "sensor", "temperature", "factor", "issue",
"fault" - "Halifax Explosion: The Coal Delay That Triggered the Blast" is the kind to avoid). Thumbnail text
2-4 words that do NOT repeat any title word and add a second piece of curiosity; together one clear promise
the video keeps.
Return ONLY JSON:
{{"comment_question": "one short question for viewers about THIS story that invites an answer in the comments (e.g. 'Had you heard of this case before?' or 'What do you think really happened?')",
  "next_teaser": "{('one short TRUE line (max 12 words) that makes people want the NEXT video, about: ' + nxt['name'] + ' - e.g. the night a whole town vanished') if nxt else ''}",
  "next_teaser_quote": "{'5-20 words copied EXACTLY from the NEXT VIDEO FACTS that support next_teaser' if nxt else ''}",
  "angle": "the new angle of this video in one sentence (little-known detail / newer theory / what really happened)",
  "angle_quote": "8-25 words copied EXACTLY from the FACTS that support the angle",
  "hooks": [{{"type": "curiosity gap", "text": "...", "score": 8}}, "... 5 in total"],
  "hook": "the best-scoring hook (rules above)",
  "teaser": [{{"text": "opening-scene line after the hook, max 14 words, same moment, raises the stakes - from the FIRST chapters, never the outcome or answer", "query": "2-4 English words for stock footage of that moment", "film": "2-4 words for real old film of it on Wikimedia Commons, or empty", "prompt": "25-45 word picture prompt of that moment: subject, era, place, clothing, light, mood - no real person's name or face"}}, "... 3 in total, the 3rd is the turn"],
  "big_question": "the one big question this video answers, max 14 words, ends with ?",
  "hook_query": "2-4 English words for the most dramatic stock-footage shot to open the video",
  "hook_film": "2-4 English words for real historical film of this event on Wikimedia Commons, or empty",
  "question": "the central question of the video",
  "title": "{name}: <angle>, under 60 chars in total, curiosity + truthful",
  "thumbnail_text": "1-3 short, plain English words (max 3!), none of them in the title, and NONE of these words used on our last thumbnails: {', '.join(sorted(recent_thumb_words())) or '-'}",
  "setting": "visual setting for all pictures: year/era, place, period details",
  "thumbnail_prompt": "English prompt for a dramatic photorealistic cinematic thumbnail image of the story's key moment, no text",
  "description": "English description: the FIRST 2 LINES carry the hook and the main search keyword (they show in search results), then a 3-5 line summary, then 'Sources:' with 2-4 real sources",
  "tags": ["8-15 English SEO tags mixing broad (dark history, unsolved mystery) and specific (event, place, year)"],
  "hashtags": ["#darkhistory", "#mystery", "one specific hashtag - 3 in total"],
  "chapters": [{{"title": "short English chapter name", "summary": "3-4 sentences of the facts this chapter tells, with exact names, dates, places"}}]
}}""", keys=("chapters",), max_tokens=4000)
        if quote_found(text(outline.get("angle_quote")), full):
            break
        log(f"Angle not backed by the facts ({text(outline.get('angle'))[:100]}) - asking again")
        outline_note = ("Your last angle was not backed by the FACTS. Choose an angle you can support with words "
                        "copied exactly from the FACTS.")
    else:
        log("Angle quote still not found in the facts - the fact check below will correct the narration")
    outline["topic"], outline["wikipedia"] = name, LAST_WIKI["title"] or pick["wikipedia"]
    outline["kind"], outline["trend_reason"] = pick["kind"], text(pick.get("why"))
    # the famous name first, so the video is found when people search it; never cut a title mid-phrase
    title = text(outline.get("title"), name)
    if not title.lower().startswith(name.lower()):
        title = f"{name}: " + (re.sub(rf"^\W*{re.escape(name)}\W*", "", title, flags=re.I) or title)
    outline["title"] = fit_title(human_title(title, name, text(outline.get("angle")), full), name,
                                 text(outline.get("angle")))
    outline = normalize_outline(outline, n_ch)
    outline["series"] = pick["series"]
    q = text(outline.get("comment_question"), f"Had you heard of {name} before this video?")
    outline["comment_question"] = q if q.endswith("?") else q.rstrip(".") + "?"
    # "Next time" line: must be true - backed by words from the next topic's Wikipedia article
    teaser = text(outline.get("next_teaser")).rstrip(".!") if nxt else ""
    if nxt and not (teaser and quote_found(text(outline.get("next_teaser_quote")), nxt_facts)):
        teaser = f"the true story of {nxt['name']}" if nxt else ""
    outline["next"] = ({k: nxt.get(k) for k in ("name", "wikipedia", "query", "series", "kind", "demand", "why",
                                                 "curated", "checked")}
                       | {"teaser": teaser}) if nxt else None
    src = f"https://en.wikipedia.org/wiki/{urllib.parse.quote(outline['wikipedia'].replace(' ', '_'))}"
    if "wikipedia.org" not in outline["description"]:
        outline["description"] = outline["description"].rstrip() + f"\n\nSource: {src}"
    outline["description"] = (outline["description"].rstrip() + f"\n\n{outline['comment_question']} "
                              "Tell us in the comments.\n\n" + f"Series: {pick['series']}"
                              + (f"\nNext documentary ({next_long_day_name()}): {teaser[:1].upper() + teaser[1:]}."
                                 if teaser else ""))
    outline["thumbnail_text"] = fresh_thumb_text(outline)
    if SENSITIVE.search(" ".join([outline["topic"], outline["title"], outline["wikipedia"]])) and not pick.get("curated"):
        REJECTED.append(name)
        raise RuntimeError(f"topic tied to a living conflict, picking another: {name}")
    log(f"Topic: {name} ({pick['kind']}) | {outline['title']} | angle: {text(outline.get('angle'))[:160]}")

    LANG_RULE = ("simple, clear spoken English like a gripping documentary narrator (short everyday "
                 "words, easy for non-native listeners; no complicated vocabulary)." if LANG == "en" else
                 "natural spoken Urdu (Urdu script, simple everyday Urdu like a popular storyteller; "
                 "English words only for names/places/terms).")
    chapters = outline["chapters"]
    words_per_ch = int(minutes * (150 if LANG == "en" else 135) / len(chapters))
    scenes, previous = [], ""

    reveal = outline["reveal_chapter"]

    def role(i):
        """What this chapter must do in the story arc."""
        if i == 0:
            r = (f"OPENS the video right after the cold open line \"{outline['hook']}\" (already spoken - do not "
                 f"repeat it). No greeting, no 'in this video', no channel name. Its first scene asks the "
                 f"central question: {text(outline.get('question'), 'what really happened?')}")
        elif i == reveal:
            r = "contains the BIGGEST REVEAL of the whole video - the answer the viewer has been waiting for"
        elif i < reveal:
            r = "only HINTS at the answer, adds a new clue or twist"
        else:
            r = "the aftermath: what happened next and what it means today"
        if i == len(chapters) - 1:
            r += ("; it ends with a chilling final thought (a 'next time' + subscribe line is added after it "
                  "automatically - do NOT ask viewers to like or subscribe yourself)")
        else:
            r += "; its LAST scene is a cliffhanger line (e.g. 'But the real truth was still hidden...')"
        return r

    n_sc = max(6, round(words_per_ch / 26))  # AI models follow a scene count far better than a word count

    def write_part(batch, note=""):
        """Narration for these chapters -> {chapter index: [scenes]} (missing chapters are simply absent)."""
        plan = "\n".join(f"{n + 1}. {chapters[i]['title']} - {chapters[i]['summary']}\n   ROLE: {role(i)}"
                         for n, i in enumerate(batch))
        ch_facts = relevant_facts(full, plan, 7000)  # the parts of the article these chapters are about
        part = ask_json(f"""You write the narration of chapters {batch[0] + 1}-{batch[-1] + 1} of {len(chapters)} of the
YouTube documentary "{outline['title']}" (story: {outline['topic']}).
Chapters to write now:
{plan}
Story so far (last lines): {previous[-500:] or '(start of the video)'}
FACTS (Wikipedia - the parts of the article about these chapters; if the chapter plan disagrees with
them, the facts win):
{ch_facts or '(none - only use facts you are sure of)'}
TRUTH RULE: every name, date, time, number, place, quote and event you write must be in these FACTS.
Where the facts give no detail, do NOT fill it with description - no made-up times of day, counts, words
someone said, weather, light, smells, heartbeats, ranks or thoughts. Tell what people DID and what was at
stake, in plain words; at most a few words of atmosphere. Never put words in anyone's mouth unless the
FACTS quote them.

LENGTH: EACH chapter has EXACTLY {n_sc} scenes, every scene 2 full sentences (about 26 words), so each
chapter is about {words_per_ch} words. Do not shorten - the video must run {minutes:.0f} minutes. {note}
Language: {LANG_RULE}
Write it the way a great narrator TALKS, not like an essay: varied sentence length, contractions
(it's, didn't), natural connectors (but, and then, so), a few direct questions to the viewer,
"..." only for real dramatic pauses (max one per scene), "!" rarely. No headings, no lists.
Follow each chapter's ROLE exactly. Every chapter names at least one exact person, one exact date
(day, month, year) and one exact place from the FACTS - never "a man", "one day", "somewhere".
{VISUAL_RULES}
{SFX_RULES}
Return ONLY JSON with one entry per chapter, in order:
{{"chapters": [{{"scenes": [{{"ur": "narration", "type": "video|archive|image", "query": "...", "query2": "...",
"film": "", "archive": "...", "prompt": "...", "motion": "none", "sfx": "...", "hit": false}}]}}]}}""",
                        max_tokens=min(6000, 1200 + int(len(batch) * words_per_ch * 5)))
        got = part.get("chapters")
        if not isinstance(got, list):  # answer came back as one flat {"scenes": [...]}
            got = [part] if len(batch) == 1 or "scenes" in part else []
        return {i: s for i, ch in zip(batch, got) if (s := scene_list(ch))}

    for b0 in range(0, len(chapters), 2):
        batch = list(range(b0, min(b0 + 2, len(chapters))))
        try:
            got = write_part(batch)
        except Exception as e:
            log(f"Chapters {batch[0] + 1}-{batch[-1] + 1} failed ({e}), writing them one by one")
            got = {}
        for i in batch:
            if i not in got:  # one extra request only for a chapter the AI skipped
                try:
                    got.update(write_part([i]))
                except Exception as e:
                    log(f"Chapter {i + 1} failed again: {e}")
            said = sum(len(sc["ur"].split()) for sc in got.get(i, []))
            if i in got and said < 0.65 * words_per_ch:  # far too short: one rewrite of just this chapter
                log(f"Chapter {i + 1} only {said} of ~{words_per_ch} words, asking for the full length")
                try:
                    longer = write_part([i], f"Your last version of this chapter had only {said} words - "
                                             f"write the full {n_sc} scenes this time.")
                    if sum(len(sc["ur"].split()) for sc in longer.get(i, [])) > said:
                        got[i] = longer[i]
                except Exception as e:
                    log(f"Longer chapter {i + 1} failed, keeping the short one: {e}")
            for sc in got.get(i, []):
                sc["chapter"] = i
                scenes.append(sc)
            log(f"Chapter {i + 1}: {len(got.get(i, []))} scenes")
        previous = " ".join(s["ur"] for s in scenes[-3:])
    if len({s["chapter"] for s in scenes}) < max(2, len(chapters) - 1):
        raise RuntimeError(f"Only {len({s['chapter'] for s in scenes})} of {len(chapters)} chapters written")
    # cold open: the hook line is always the very first thing heard, over the most dramatic shot
    opening = [s for s in scenes[:4] if s["chapter"] == 0]
    scenes = [s for s in scenes if s not in opening or not (GREETING.search(s["ur"]) or CHANNEL.lower() in s["ur"].lower())]
    teaser = teaser_scenes(outline)
    if teaser:  # opening scene: the hook, the stakes rising in that same moment, then the big question
        scenes = teaser + scenes
        log(f"Opening scene: {len(teaser)} lines ({sum(len(s['ur'].split()) for s in teaser)} words)")
    elif outline["hook"] and not spoils(outline["hook"], outline):
        scenes.insert(0, {"ur": outline["hook"], "type": "video", "query": outline["hook_query"],
                          "query2": "dark storm night", "film": outline["hook_film"], "archive": "", "prompt":
                          outline["thumbnail_prompt"], "sfx": "dark drone", "hit": True, "chapter": 0,
                          "cold_open": True})
    for i in range(len(chapters)):
        said = " ".join(s["ur"] for s in scenes if s["chapter"] == i)
        if said and not re.search(r"\b1[0-9]{3}\b|\b20[0-2][0-9]\b", said):
            log(f"Note: chapter {i + 1} has no exact year in it")
    said_all = " ".join(s["ur"] for s in scenes)
    _, tfix = fact_check(scenes, relevant_facts(full, said_all, 10000), outline["title"])
    fix_fake_quotes(scenes, full)  # words in quotation marks must be in the article word for word
    if tfix:
        outline["title"] = tfix
    # the title must be backed by the facts too - rewritten if not; no upload if it can't be fixed
    try:
        outline["title"] = verify_title(outline["title"], full, name)
    except RuntimeError:
        FAILED_ANGLES.append(text(outline.get("angle"))[:160])  # the next attempt picks another angle
        raise
    if scenes and scenes[0].get("cold_open"):
        outline["hook"] = scenes[0]["ur"]  # the Shorts and title checks use the corrected cold open
    # documentary extras (globe place, journey, real people, newspaper words, real statements) - all
    # checked against the article; the statements are inserted word for word, after the fact check
    try:
        doc_extras(outline, scenes, full, name)
    except Exception as e:
        log(f"Documentary extras skipped: {str(e)[:200]}")
    # last words of every video: a true "next time" + a reason to subscribe (added after the fact check,
    # which only knows this story's facts)
    nt = (outline.get("next") or {}).get("teaser")
    end = (f"Next time on {CHANNEL}, this {next_long_day_name()}: {nt}. Subscribe so you don't miss it." if nt else
           f"Subscribe to {CHANNEL} for the next true story history tried to forget.")
    last = scenes[-1] if scenes else {}
    scenes.append({"ur": end, "type": "video", "query": last.get("query") or "dark storm night",
                   "query2": "dark fog night", "film": "", "archive": "",
                   "prompt": last.get("prompt") or outline["thumbnail_prompt"], "motion": last.get("motion", "fog"),
                   "sfx": "dark drone", "hit": False, "chapter": last.get("chapter", len(chapters) - 1),
                   "outro": True})
    outline["scenes"] = scenes
    log(f"Story written with {LLM_STATE['calls']} AI requests")
    return outline


# =============================================================== 2. VOICE (Google TTS)
# The narration is spoken in long passages (a whole chapter part per request) instead of one request per
# sentence: the voice keeps its natural flow and intonation, and a video needs ~8 requests instead of ~80.
# Scene timings are then found by snapping each sentence boundary to the nearest real pause in the audio.

GEMINI_TTS = {"on": bool(os.getenv("GEMINI_API_KEY")) and (os.getenv("TTS_ENGINE") or "gemini") == "gemini"}
TTS_CHUNK_BYTES = int(os.getenv("TTS_CHUNK_BYTES") or 2800)
VOICE_USED = {}  # engine that spoke the documentary, so Short hook/loop lines use the same voice
VOICE_STYLE = (f"You are a famous {'English' if LANG == 'en' else 'Urdu'} dark-history storyteller on YouTube. "
               "Narrate this like you are telling it to a friend late at night: natural, warm and fluent, with "
               "real emotion and suspense, a confident relaxed pace (never slow, never like reading from paper), "
               "short pauses at '...', a lower, quieter voice for the scary parts and a direct questioning tone "
               "when asking the viewer.")


def speakable(text):
    """Small clean-ups that stop TTS from sounding robotic (ALL-CAPS spelled out, stacked marks)."""
    t = re.sub(r"\b([A-Z]{4,})\b", lambda m: m.group(1).capitalize(), text)
    t = re.sub(r"\.{4,}", "...", t)
    t = re.sub(r"([!?]){2,}", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def gemini_tts(text, path):
    key = os.environ["GEMINI_API_KEY"]
    voice = os.getenv("GEMINI_VOICE") or "Charon"
    last = None
    for model in [os.getenv("GEMINI_TTS_MODEL") or "gemini-2.5-flash-preview-tts"]:
        body = {"contents": [{"parts": [{"text": VOICE_STYLE + "\n\nText:\n" + text}]}],
                "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
        for attempt in range(4):
            try:
                r = http(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
                         body, timeout=300)
                data = r["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]
                pcm = Path(str(path) + ".pcm")
                pcm.write_bytes(base64.b64decode(data))
                run(["ffmpeg", "-y", "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", pcm,
                     "-af", "silenceremove=start_periods=1:start_threshold=-50dB,areverse,"
                            "silenceremove=start_periods=1:start_threshold=-50dB,areverse",
                     "-b:a", "192k", path])
                pcm.unlink(missing_ok=True)
                return
            except urllib.error.HTTPError as e:
                body_txt = e.read()[:300]
                last = f"HTTP {e.code} {body_txt!r}"
                if e.code in (401, 402, 403, 404):
                    GEMINI_TTS["on"] = False  # billing/key problem: don't keep asking
                    break
                if e.code in (429, 500, 503):
                    wait = retry_after(e, body_txt) or 10 * (attempt + 1)
                    if wait > MAX_WAIT:
                        break
                    time.sleep(wait + 1)
                    continue
                break
    raise RuntimeError(f"Gemini voice: {last}")


MARKUP = {"on": True}  # Chirp 3 HD pause tags; switched off for the run if the API refuses them


def with_pauses(text):
    """Short pause after every sentence (the slower, more cinematic read picked in the voice test)."""
    t = text.replace("[", "(").replace("]", ")")
    return re.sub(r"([.!?…])\s+(?=\S)", r"\1 [pause short] ", t)


EDGE_VOICE = os.getenv("EDGE_VOICE") or ("en-US-AndrewMultilingualNeural" if LANG == "en" else "ur-PK-AsadNeural")


def edge_tts_voice(text, path):
    """Free Microsoft neural voice (edge-tts, no key, no quota) - the backup when Google TTS fails or its
    free trial / billing stops, so the video is always made."""
    import asyncio
    import edge_tts
    rate = float(os.getenv("TTS_RATE") or 1.0)
    pct = f"{round((rate - 1) * 100):+d}%"
    last = None
    for attempt in range(4):
        try:
            asyncio.run(edge_tts.Communicate(text, EDGE_VOICE, rate=pct, pitch="-2Hz").save(str(path)))
            if Path(path).exists() and Path(path).stat().st_size > 1000:
                return
            last = "empty audio"
        except Exception as e:
            last = str(e)[:200]
        time.sleep(4 * (attempt + 1))
    raise RuntimeError(f"edge-tts failed: {last}")


def short_sentences(text, limit=180):
    """Google's voices refuse a sentence that is too long ('sentences that are too long'): a very long
    sentence is split at a comma, semicolon or dash (else at 'and' / 'but' / 'which') - only for the voice,
    the captions keep the written line."""
    out = []
    for sent in re.split(r"(?<=[.!?…])\s+", text):
        while len(sent) > limit:
            cut = -1
            for sep in ("; ", " - ", " – ", " — ", ", "):
                cut = max(cut, sent.rfind(sep, 40, limit))
            if cut < 0:
                m = list(re.finditer(r"\s(and|but|which|while|when|as|because)\s", sent[40:limit]))
                cut = 40 + m[-1].start() if m else sent.rfind(" ", 40, limit)
            if cut <= 0:
                break
            head = sent[:cut].rstrip(" ,;-–—")
            sent = sent[cut:].lstrip(" ,;-–—")
            out.append(head + ".")
            sent = sent[:1].upper() + sent[1:]
        out.append(sent)
    return " ".join(s for s in out if s)


def google_tts(text, path):
    key = os.environ["GOOGLE_TTS_KEY"]
    text = short_sentences(text)
    rate = float(os.getenv("TTS_RATE") or 1.0)  # Enceladus, picked from the voice samples, at normal pace
    last = None
    for voice in list(TTS_VOICES):
        for attempt in range(5):
            use_markup = MARKUP["on"] and "Chirp3" in voice
            body = {"input": {"markup": with_pauses(text)} if use_markup else {"text": text},
                    "voice": {"languageCode": "-".join(voice.split("-")[:2]), "name": voice},
                    "audioConfig": {"audioEncoding": "MP3", "speakingRate": rate, "sampleRateHertz": 24000}}
            try:
                r = http(f"https://texttospeech.googleapis.com/v1/text:synthesize?key={key}", body, timeout=180)
                Path(path).write_bytes(base64.b64decode(r["audioContent"]))
                if voice != TTS_VOICES[0]:  # remember a working voice for the rest of the video
                    TTS_VOICES.remove(voice)
                    TTS_VOICES.insert(0, voice)
                return
            except urllib.error.HTTPError as e:
                body_txt = e.read()[:300]
                last = f"{voice}: {e.code} {body_txt!r}"
                if e.code == 400 and use_markup:
                    MARKUP["on"] = False
                    log("TTS pause tags not accepted - using plain text")
                    continue
                if e.code in (429, 500, 503):
                    time.sleep(min(MAX_WAIT, retry_after(e, body_txt) or 6 * (attempt + 1)))
                    continue
                break
            except Exception as e:
                last = f"{voice}: {e}"
                time.sleep(3)
        log(f"TTS voice failed -> {last}")
    raise RuntimeError(f"Google TTS failed: {last}")


# a real statement from the article is read in a second, different voice (never the narrator's)
QUOTE_VOICES = {"male": (os.getenv("QUOTE_VOICE_MALE") or "en-GB-Chirp3-HD-Algenib", "en-GB-RyanNeural"),
                "female": (os.getenv("QUOTE_VOICE_FEMALE") or "en-GB-Chirp3-HD-Gacrux", "en-GB-SoniaNeural")}


def quote_tts(text, path, gender="male"):
    g_voice, e_voice = QUOTE_VOICES.get(gender, QUOTE_VOICES["male"])
    if os.getenv("GOOGLE_TTS_KEY"):
        saved = list(TTS_VOICES)
        try:
            TTS_VOICES[:] = [g_voice, g_voice.replace("en-GB", "en-US")]
            return google_tts(text, path)
        except Exception as e:
            log(f"Statement voice (Google) failed: {str(e)[:120]} - using the free second voice")
        finally:
            TTS_VOICES[:] = saved
    import asyncio
    import edge_tts
    asyncio.run(edge_tts.Communicate(text, e_voice, rate="-4%").save(str(path)))


def tts_chunks(scenes):
    """Groups scenes into passages: same chapter, same voice (a statement read aloud is its own passage)
    and under the TTS request size limit."""
    chunks, cur, size = [], [], 0
    for i, sc in enumerate(scenes):
        b = len(sc["ur"].encode()) + 1
        if cur and (scenes[cur[-1]]["chapter"] != sc["chapter"] or size + b > TTS_CHUNK_BYTES
                    or scenes[cur[-1]].get("voice") != sc.get("voice") or sc.get("voice")):
            chunks.append(cur)
            cur, size = [], 0
        cur.append(i)
        size += b
    return chunks + [cur] if cur else chunks


def pauses(path):
    """Middle points of the pauses in a narration file."""
    r = subprocess.run(["ffmpeg", "-i", str(path), "-af", "silencedetect=noise=-35dB:d=0.14", "-f", "null", "-"],
                       capture_output=True, text=True)
    st = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    en = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    return [(s + e) / 2 for s, e in zip(st, en)]


def split_points(texts, total, mids):
    """End time of each scene inside one continuous passage: expected spot from the text length,
    snapped to the nearest real pause so a cut never lands in the middle of a word."""
    lens = [len(t) + 2 for t in texts]
    ends, cum, prev = [], 0, 0.0
    for n in lens[:-1]:
        cum += n
        guess = total * cum / sum(lens)
        near = [m for m in mids if prev + 0.8 < m < total - 0.8]
        best = min(near, key=lambda m: abs(m - guess), default=None)
        t = best if best is not None and abs(best - guess) < 2.5 else max(guess, prev + 0.8)
        ends.append(min(t, total - 0.5))
        prev = ends[-1]
    return ends + [total]


def narrate(scenes, work, offline):
    """Speaks the whole story; writes work/voice.wav and returns the duration of every scene."""
    engines = ["offline"] if offline else (["gemini"] if GEMINI_TTS["on"] else []) + (
        ["google"] if os.getenv("GOOGLE_TTS_KEY") else []) + ["edge"]
    chunks = tts_chunks(scenes)
    for engine in engines:
        try:
            durs, wavs = [0.0] * len(scenes), []
            for k, idx in enumerate(chunks):
                text = " ".join(speakable(scenes[i]["ur"]) for i in idx)
                raw = work / f"vo_{k:03d}.mp3"
                if scenes[idx[0]].get("voice") == "quote" and engine != "offline":
                    quote_tts(text, raw, (scenes[idx[0]].get("quote") or {}).get("gender", "male"))
                elif engine == "offline":
                    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=f=180:r=24000", "-af", "volume=0.05",
                         "-t", f"{max(2.5, len(text) / 14):.2f}", raw])
                elif engine == "gemini":
                    gemini_tts(text, raw)
                elif engine == "edge":
                    edge_tts_voice(text, raw)
                else:
                    google_tts(text, raw)
                nxt = chunks[k + 1][0] if k + 1 < len(chunks) else None
                pad = 0.8 if nxt is not None and scenes[nxt]["chapter"] != scenes[idx[0]]["chapter"] else 0.25
                wav = work / f"vo_{k:03d}.wav"
                run(["ffmpeg", "-y", "-i", raw, "-af", f"apad=pad_dur={pad},aresample=44100", "-ac", "2", wav])
                total = duration(wav)
                ends = split_points([scenes[i]["ur"] for i in idx], total - pad, pauses(raw))
                ends[-1] = total
                prev = 0.0
                for i, e in zip(idx, ends):
                    durs[i], prev = e - prev, e
                wavs.append(wav)
            (work / "auds.txt").write_text("".join(f"file '{w.name}'\n" for w in wavs))
            run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", work / "auds.txt", "-c:a", "pcm_s16le",
                 work / "voice.wav"])
            log(f"Voice: {engine}, {len(chunks)} requests for {len(scenes)} scenes")
            VOICE_USED["engine"] = engine
            return durs
        except Exception as e:  # never mix two voices: the next engine redoes the whole narration
            log(f"Voice engine {engine} failed: {str(e)[:300]}")
    raise RuntimeError("No voice engine worked (check GOOGLE_TTS_KEY)")


# =============================================================== 3. VISUALS

OK_LICENSES = ("public domain", "pd", "cc0", "cc by", "cc-by", "no restrictions")


ARCHIVE_STOP = {"photo", "photograph", "image", "picture", "portrait", "archive", "historic", "historical", "old",
                "vintage", "black", "white", "with", "from", "the", "and", "near", "during", "after", "before"}


def archive_match(query, title):
    """A Commons photo must really be OF what the line names: its file title shares the query's key words
    (2 of them when the query has 2+), so 'Royal Marine boots' never brings an unrelated museum object and
    'Bentley Purchase' never brings a Bentley car."""
    key = {w for w in re.findall(r"[a-z]{3,}", query.lower()) if w not in ARCHIVE_STOP}
    if not key:
        return True
    have = set(re.findall(r"[a-z]{3,}", title.lower()))
    return len(key & have) >= min(2, len(key))


def commons(query, used, match=True):
    q = urllib.parse.quote(f"{query} filetype:bitmap")
    url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search"
           f"&gsrsearch={q}&gsrnamespace=6&gsrlimit=12&prop=imageinfo&iiprop=url|size|extmetadata&iiurlwidth=2400")
    pages = None
    for attempt in range(4):
        try:
            time.sleep(1.2)  # be polite to Wikimedia (avoids HTTP 429)
            pages = http(url, timeout=40).get("query", {}).get("pages", {})
            break
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(8 * (attempt + 1))
                continue
            log(f"Commons failed '{query}': {e}")
            return None
        except Exception as e:
            log(f"Commons failed '{query}': {e}")
            return None
    if pages is None:
        return None
    for p in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        ii = (p.get("imageinfo") or [{}])[0]
        if ii.get("width", 0) < 800 or ii.get("height", 0) < 500:
            continue
        meta = ii.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if not any(k in lic.lower() for k in OK_LICENSES) or "-nd" in lic.lower() or " nc" in lic.lower():
            continue
        src = ii.get("thumburl") or ii.get("url")
        if not src or src in used or src.lower().endswith((".svg", ".gif", ".tif", ".tiff")):
            continue
        desc = re.sub(r"<[^>]+>", " ", meta.get("ImageDescription", {}).get("value", ""))[:300]
        if match and not archive_match(query, f"{p['title']} {desc}"):
            continue
        artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))[:60].strip() or "Unknown"
        return src, f"{p['title'].replace('File:', '')} - {artist} ({lic}), Wikimedia Commons"
    return None


VID_CACHE, VID_OFF = {}, set()  # one search per query (results reused), sources off after a 429


def pexels_search(query):
    key = os.getenv("PEXELS_API_KEY")
    if not key or "pexels" in VID_OFF:
        return []
    url = ("https://api.pexels.com/videos/search?orientation=landscape&size=medium&per_page=40&query="
           + urllib.parse.quote(query))
    try:
        vids = http(url, headers={"Authorization": key}, timeout=40).get("videos", [])
    except urllib.error.HTTPError as e:
        log(f"Pexels failed '{query}': {e}")
        if e.code == 429:
            VID_OFF.add("pexels")
        return []
    except Exception as e:
        log(f"Pexels failed '{query}': {e}")
        return []
    out = []
    for v in vids:
        slug = (v.get("url") or "").rstrip("/").split("/")[-1]  # e.g. waves-crashing-on-rocks-1234
        desc = " ".join([re.sub(r"[-\d]+", " ", slug)] + [str(t) for t in v.get("tags") or []])
        if v.get("duration", 0) < 4 or not clip_ok(desc, query):
            continue
        files = [f for f in v.get("video_files", []) if f.get("width") and 1280 <= f["width"] <= 2560
                 and f.get("file_type") == "video/mp4"]
        if files:
            f = sorted(files, key=lambda f: f["width"])[0]
            out.append((f"px{v['id']}", f["link"], f"Video by {v.get('user', {}).get('name', 'Pexels')} on Pexels",
                        desc))
    return out


def pixabay_search(query):
    key = os.getenv("PIXABAY_API_KEY")
    if not key or "pixabay" in VID_OFF:
        return []
    url = (f"https://pixabay.com/api/videos/?key={key}&safesearch=true&video_type=film&per_page=40&q="
           + urllib.parse.quote(query[:100]))
    try:
        hits = http(url, timeout=40).get("hits", [])
    except urllib.error.HTTPError as e:
        log(f"Pixabay failed '{query}': {e}")
        if e.code == 429:
            VID_OFF.add("pixabay")
        return []
    except Exception as e:
        log(f"Pixabay failed '{query}': {e}")
        return []
    out = []
    for v in hits:
        desc = v.get("tags") or ""
        if v.get("type", "film") != "film" or v.get("duration", 0) < 4 or not clip_ok(desc, query):
            continue
        files = v.get("videos", {})
        for size in ("medium", "large", "small"):
            f = files.get(size) or {}
            if f.get("url") and 1200 <= (f.get("width") or 0) <= 2600:
                out.append((f"pb{v['id']}", f["url"], f"Video by {v.get('user', 'Pixabay')} on Pixabay", desc))
                break
    return out


def stock_video(queries, used, alt=0):
    """Best-matching unused clip: for each query (most specific first) the clip whose name/tags share the
    most words with it. A clip must share at least 2 of the query's words (or its only word) - an archive
    photo or a re-used matching clip is better than footage that only shares one loose word with the line."""
    sources = [("px", pexels_search), ("pb", pixabay_search)]
    if alt % 2:
        sources.reverse()
    for q in [q for q in queries if q]:
        need = min(2, relevance(q, q))  # the query's own meaningful words, capped at 2
        best, score = None, need - 1
        for tag, fn in sources:
            if (tag, q) not in VID_CACHE:
                VID_CACHE[(tag, q)] = fn(q)
            for c in VID_CACHE[(tag, q)]:
                s = relevance(q, c[3])
                if c[0] not in used and s > score:
                    best, score = c, s
        if best and score >= max(1, need):
            return best
    return None


def commons_video(query, used, dur, out, need=1):
    """Real historical film (newsreels etc.) from Wikimedia Commons, cut straight from the file."""
    q = urllib.parse.quote(f"{query} filetype:video")
    url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search"
           f"&gsrsearch={q}&gsrnamespace=6&gsrlimit=8&prop=imageinfo&iiprop=url|size|extmetadata")
    try:
        time.sleep(1.2)
        pages = http(url, timeout=40).get("query", {}).get("pages", {})
    except Exception as e:
        log(f"Commons video failed '{query}': {e}")
        return None
    for p in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        src = ii.get("url")
        if (not src or src in used or ii.get("width", 0) < 400
                or not any(k in lic.lower() for k in OK_LICENSES) or "-nd" in lic.lower() or " nc" in lic.lower()):
            continue
        about = p.get("title", "") + " " + re.sub(r"<[^>]+>", " ", meta.get("ImageDescription", {}).get("value", ""))
        credit_txt = re.sub(r"<[^>]+>", " ", meta.get("Artist", {}).get("value", "") + " "
                            + meta.get("Credit", {}).get("value", ""))
        if relevance(query, about) < need or BAD_CLIP.search(p.get("title", "")) or BURNED_IN.search(about + credit_txt):
            continue
        length = float(ii.get("duration") or 0)
        start = length * 0.12 if length > dur * 2 else 0  # skip title cards at the start of old films
        try:
            run(["ffmpeg", "-y", "-user_agent", UA, "-ss", f"{start:.1f}", "-i", src, "-t", f"{dur + 1:.2f}",
                 "-an", "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", out], timeout=300)
            if duration(out) < min(3, dur):
                continue
        except Exception as e:
            log(f"Commons film skip {p.get('title')}: {str(e)[:120]}")
            continue
        artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))[:60].strip() or "Unknown"
        return src, f"{p['title'].replace('File:', '')} - {artist} ({lic}), Wikimedia Commons"
    return None


def pixabay_image(query, used):
    key = os.getenv("PIXABAY_API_KEY")
    if not key:
        return None
    url = (f"https://pixabay.com/api/?key={key}&safesearch=true&per_page=20&orientation=horizontal"
           f"&min_width=1600&q=" + urllib.parse.quote(query[:100]))
    try:
        hits = http(url, timeout=40).get("hits", [])
    except Exception as e:
        log(f"Pixabay image failed '{query}': {e}")
        return None
    for h in hits:
        src = h.get("largeImageURL")
        if src and src not in used and not looks_modern(h.get("tags")):
            return src, f"Image by {h.get('user', 'Pixabay')} on Pixabay"
    return None


SETTING = ""
AI_OFF = {"off": False}
SYNTHETIC = {"on": True}  # safe default until gather_visuals has seen what is really in the video


# Long documentaries: every scene is an AI picture made from its own line (one cinematic old-film look),
# brought to life by docfx.animate_ai; real archive film/photos only when they surely match the line.
# Shorts keep real footage. LONG_VISUALS = stock switches documentaries back to stock clips.
LONG_VISUALS = (os.getenv("LONG_VISUALS") or "ai").strip().lower()
SHORT_VISUALS = (os.getenv("SHORT_VISUALS") or "ai").strip().lower()  # Shorts too (owner's choice, 2 Dec)
# Cloudflare's free 10,000 neurons a day make only ~73 pictures (4 Dec: the documentary took 73 and the
# Shorts got none). A documentary uses at most this many, spread evenly, so ~7 are left for each Short.
LONG_AI_MAX = int(os.getenv("LONG_AI_MAX") or max(20, 73 - 7 * SHORTS_COUNT))


def ai_ready():
    return bool(os.getenv("CF_ACCOUNT_ID") and os.getenv("CF_API_TOKEN")) and not AI_OFF["off"]


def ai_image(prompt, path, seed, force=False, styled=False):
    # Outside the documentaries AI pictures stay OFF unless the repository variable AI_PICTURES = on.
    if not force and (os.getenv("AI_PICTURES") or "off").strip().lower() != "on":
        return False
    acc, tok = os.getenv("CF_ACCOUNT_ID"), os.getenv("CF_API_TOKEN")
    if not (acc and tok) or AI_OFF["off"]:
        return False
    full = (prompt if styled else
            prompt + (f". Setting: {SETTING}" if SETTING else "") + ", photorealistic cinematic film still, dramatic "
            "moody lighting, 35mm film, high detail, muted colors, 16:9 composition")[:2000]
    for model in [os.getenv("CF_IMAGE_MODEL") or "@cf/black-forest-labs/flux-1-schnell"]:
        for attempt in range(3):
            try:
                r = http(f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/{model}",
                         {"prompt": full, "steps": 4},
                         headers={"Authorization": f"Bearer {tok}"}, timeout=120)
                img = r.get("result", {}).get("image")
                if img:
                    Path(path).write_bytes(base64.b64decode(img))
                    Image.open(path).convert("RGB").save(path, quality=95)
                    return True
            except urllib.error.HTTPError as e:
                msg = e.read()[:200]
                log(f"AI image HTTP {e.code}: {msg!r}")
                if b"daily free allocation" in msg:
                    AI_OFF["off"] = True
                    log("Cloudflare daily free limit reached - no more AI pictures today")
                    return False
                if e.code == 429:
                    time.sleep(10 * (attempt + 1))
                    continue
                return False
            except Exception as e:
                log(f"AI image failed: {e}")
                time.sleep(3)
    return False


def placeholder(path, label, seed):
    rnd = random.Random(seed)
    img = Image.new("RGB", (1600, 900), (14, 12, 11))
    d = ImageDraw.Draw(img)
    for _ in range(45):
        x, y, r = rnd.randint(0, 1600), rnd.randint(0, 900), rnd.randint(80, 420)
        c = rnd.randint(25, 75)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(c + 18, c + 4, c - 8))
    img = img.filter(ImageFilter.GaussianBlur(55))
    d = ImageDraw.Draw(img)
    for i, line in enumerate(textwrap.wrap(label.upper(), 26)[:3]):
        d.text((800, 420 + i * 70), line, font=font(56), fill=(210, 200, 180), anchor="mm")
    img.save(path, quality=92)


def download(url, path):
    body, _ = http(url, raw=True, timeout=180)
    Path(path).write_bytes(body)


NO_TEXT = ("A picture with absolutely no text, letters, writing, signs, labels, posters or newspapers anywhere "
           "in it. ")


def fake_text(path):
    """True when OCR reads 2+ word-like groups of letters in an AI picture: AI 'writing' is gibberish
    ('PELASY YNTIDE RIUDE', '....a ficre Update.') and makes the video look fake. Without tesseract: False."""
    try:
        words = [w for ln in docfx.ocr_lines(str(path)) for w in ln["text"].split()
                 if re.fullmatch(r"[A-Za-z]{4,}[.,:;!?]?", w)]
    except Exception:
        return False
    return len(words) >= 2


def gather_visuals(scenes, work, offline, durs, ai=False, people=(), vertical=False, setting=None, ai_max=None):
    """Shorts: real video clips for almost every scene; archive photos only for named people/places, AI
    pictures only as a last resort.
    Documentaries (ai=True): an AI picture made from each line; real archive film / photos only when they
    surely match the line; stock clips only if the AI pictures stop working.
    ai_max: at most this many AI pictures, spread evenly over the scenes (the rest get real footage)."""
    used_img, used_vid, credits = set(), set(), []
    stats = {"film": 0, "video": 0, "archive": 0, "image": 0, "ai": 0}
    for i, sc in enumerate(scenes):
        want = sc.get("type", "video")
        if sc.get("evidence") and sc.get("asset"):  # the case's own real photo was already put here
            stats["archive"] += 1
            continue
        # even spread: by scene i at most ai_max * (i + 1) / n pictures may have been made
        ai_turn = ai and (ai_max is None or stats["ai"] < math.ceil(ai_max * (i + 1) / len(scenes)))
        if ai and not ai_turn:
            order = ["archive", "film", "video", "image"] if want == "archive" else ["film", "video", "archive", "image"]
        elif ai:
            order = (["archive", "film", "ai", "video", "image"] if want == "archive"
                     else ["film", "ai", "video", "image"])
        else:
            order = {"video": ["film", "video", "archive", "image"], "archive": ["archive", "film", "video", "image"],
                     "image": ["video", "image", "archive"]}.get(want, ["film", "video", "archive", "image"])
            if i > 0 and scenes[i - 1].get("kind") == "image" and "video" in order:  # never two stills in a row
                order = ["film", "video"] + [k for k in order if k not in ("film", "video")]
        if not sc.get("prompt"):
            sc["prompt"] = sc.get("query") or sc.get("archive") or ""
        sc["asset"], sc["kind"] = None, None
        if not offline:
            for kind in order:
                try:
                    if kind == "film" and sc.get("film"):
                        p = work / f"h_{i:03d}.mp4"
                        got = commons_video(sc["film"], used_vid, durs[i], p, need=2 if ai else 1)
                        if got:
                            used_vid.add(got[0])
                            credits.append(got[1])
                            sc["asset"], sc["kind"] = p, "video"
                    elif kind == "ai":
                        if ai_ready():
                            p = work / f"ai_{i:03d}.jpg"
                            prompt = docfx.ai_prompt(sc, people, SETTING if setting is None else setting, vertical)
                            made = ai_image(prompt, p, 2000 + i, force=True, styled=True)
                            if made and fake_text(p):  # AI 'writing' is gibberish - one new try, then none
                                log(f"Scene {i}: AI picture has fake writing in it - making a new one")
                                made = (ai_image(NO_TEXT + prompt, p, 5000 + i, force=True, styled=True)
                                        and not fake_text(p))
                                if not made:
                                    log(f"Scene {i}: still fake writing - real footage instead")
                            if made:
                                sc["asset"], sc["kind"], sc["ai_made"], sc["ai_pic"] = p, "image", True, True
                                sc["motion"] = docfx.motion_for(sc)
                    elif kind == "video":
                        q = sc.get("query") or ""
                        got = stock_video([q, sc.get("query2"), " ".join(q.split()[:2])], used_vid, i)
                        if got:
                            p = work / f"v_{i:03d}.mp4"
                            download(got[1], p)
                            used_vid.add(got[0])
                            credits.append(got[2])
                            sc["asset"], sc["kind"] = p, "video"
                            # long scene: a second matching shot halfway, so the picture changes every ~4-6 s
                            two = durs[i] > 7.5 and stock_video([sc.get("query2"), q], used_vid, i + 1)
                            if two:
                                p2 = work / f"v_{i:03d}b.mp4"
                                download(two[1], p2)
                                used_vid.add(two[0])
                                credits.append(two[2])
                                sc["asset2"] = p2
                    elif kind == "image" and sc.get("prompt"):
                        p = work / f"i_{i:03d}.jpg"
                        if (not ai or ai_turn) and ai_image(sc["prompt"], p, 1000 + i) and not fake_text(p):
                            sc["asset"], sc["kind"], sc["ai_made"] = p, "image", True
                        elif sc.get("query"):
                            got = pixabay_image(sc["query"], used_img) or pixabay_image(" ".join(sc["query"].split()[:2]), used_img)
                            if got:
                                download(got[0], p)
                                Image.open(p).convert("RGB").save(p, quality=94)
                                used_img.add(got[0])
                                credits.append(got[1])
                                sc["asset"], sc["kind"] = p, "image"
                    elif kind == "archive":
                        q = sc.get("archive") or sc.get("query", "")
                        got = commons(q, used_img) if q else None
                        if got:
                            p = work / f"a_{i:03d}.jpg"
                            download(got[0], p)
                            Image.open(p).convert("RGB").save(p, quality=94)
                            used_img.add(got[0])
                            credits.append(got[1])
                            sc["asset"], sc["kind"] = p, "image"
                except Exception as e:
                    log(f"Scene {i} {kind} failed: {e}")
                if sc["asset"]:
                    stats[kind] += 1
                    break
        if not sc["asset"] and offline:
            p = work / f"p_{i:03d}.jpg"
            placeholder(p, sc.get("query") or sc.get("archive") or "history", i)
            sc["asset"], sc["kind"] = p, "image"
        if i % 10 == 0:
            log(f"Visuals {i + 1}/{len(scenes)}")
    real = [s for s in scenes if s.get("asset")]
    log(f"Visuals for {len(real)}/{len(scenes)} scenes - historical film {stats['film']}, stock video "
        f"{stats['video']}, archive photos {stats['archive']}, AI pictures from the script {stats['ai']}, "
        f"other pictures {stats['image']} (AI-made {sum(1 for s in scenes if s.get('ai_made'))})")
    if not offline and len(real) < max(5, 0.5 * len(scenes)):
        raise RuntimeError(f"Only {len(real)} real visuals found - refusing to make a low-quality video. "
                           "Add PEXELS_API_KEY / PIXABAY_API_KEY secrets.")
    found = [i for i, s in enumerate(scenes) if s.get("asset")]
    for i, sc in enumerate(scenes):  # fill gaps with the nearest matching footage, preferring the same chapter
        if not sc.get("asset"):
            j = min(found, key=lambda j: (scenes[j]["chapter"] != sc["chapter"], abs(j - i), j > i))
            sc["asset"], sc["kind"] = scenes[j]["asset"], scenes[j]["kind"]
            sc["ai_made"] = scenes[j].get("ai_made", False)
    # YouTube's "altered or synthetic content" label is needed only for realistic AI scenes (an AI voice
    # narrating real footage does not need it): set it only if an AI picture really is in the video
    n_ai = sum(1 for s in scenes if s.get("ai_made"))
    SYNTHETIC["on"] = n_ai > 0
    log(f"AI-made realistic pictures in the video: {n_ai} scene(s) -> synthetic-content label "
        f"{'ON' if SYNTHETIC['on'] else 'off'}")
    return list(dict.fromkeys(credits))


# =============================================================== 4. EDIT

def grade_img(img):
    img = ImageOps.autocontrast(img.convert("RGB"), cutoff=1)
    img = ImageEnhance.Color(img).enhance(0.75)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    tint = Image.new("RGB", img.size, (40, 52, 70))  # cool cinematic shadows
    return Image.blend(img, tint, 0.08)


def still_frame(src, out, w, h, fill=False):
    """fill=True (AI pictures): always fill the whole frame (square pictures are cropped to 16:9 instead of
    sitting between dark side bars)."""
    img = grade_img(Image.open(src))
    ia, ta = img.width / img.height, w / h
    if fill or max(ia, ta) / min(ia, ta) < 1.5:
        canvas = ImageOps.fit(img, (w * 2, h * 2), Image.LANCZOS, centering=(0.5, 0.42))
    else:  # very different aspect (e.g. portrait archive photo): blurred backdrop
        bg = ImageOps.fit(img, (w * 2, h * 2), Image.LANCZOS)
        bg = ImageEnhance.Brightness(bg.filter(ImageFilter.GaussianBlur(w // 25))).enhance(0.4)
        fg = ImageOps.contain(img, (int(w * 2 * 0.94), int(h * 2 * 0.94)), Image.LANCZOS)
        bg.paste(fg, ((w * 2 - fg.width) // 2, (h * 2 - fg.height) // 2))
        canvas = bg
    canvas = canvas.filter(ImageFilter.UnsharpMask(radius=2, percent=60, threshold=2))
    canvas.save(out, quality=94)


def animate_still(frame, dur, idx, out, w=W, h=H):
    """Ken Burns move + optional light flicker, so stills feel alive."""
    n = max(2, int(math.ceil(dur * FPS)))
    z1 = 1.14
    mode = idx % 6
    if mode == 0:
        z, x, y = f"1+{(z1 - 1) / n:.6f}*on", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif mode == 1:
        z, x, y = f"{z1}-{(z1 - 1) / n:.6f}*on", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif mode == 2:
        z, x, y = f"{z1}", f"(iw-iw/zoom)*on/{n}", "ih/2-(ih/zoom/2)"
    elif mode == 3:
        z, x, y = f"{z1}", f"(iw-iw/zoom)*(1-on/{n})", "ih/2-(ih/zoom/2)"
    elif mode == 4:
        z, x, y = f"1+{(z1 - 1) / n:.6f}*on", f"(iw-iw/zoom)*0.3", f"(ih-ih/zoom)*0.3"
    else:
        z, x, y = f"{z1}", "iw/2-(iw/zoom/2)", f"(ih-ih/zoom)*(1-on/{n})"
    vf = f"zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={w}x{h}:fps={FPS}"
    if idx % 3 == 1:  # candle/lantern style light flicker
        vf += ",eq=brightness='0.035*sin(2*PI*t*1.3)+0.02*sin(2*PI*t*3.7)':eval=frame"
    vf += ",format=yuv420p"
    run(["ffmpeg", "-y", "-loop", "1", "-i", frame, "-vf", vf, "-frames:v", n,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-an", out])


def video_clip(src, dur, out, w=W, h=H, idx=0):
    """Fits a real clip to the scene: a short clip plays in gentle slow motion instead of visibly looping,
    a long one starts at a different point each time it is used."""
    try:
        have = duration(src)
    except Exception:
        have = dur
    slow, start = "", 0.0
    if 0 < have < dur <= have * 1.8:
        slow = f"setpts={dur / have:.4f}*PTS,"
    elif have > dur + 1:
        start = (have - dur) * ((idx * 0.37) % 1)
    vf = (f"{slow}scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS},"
          "eq=saturation=0.78:contrast=1.06:brightness=-0.02,format=yuv420p")
    run(["ffmpeg", "-y", "-ss", f"{start:.2f}", "-stream_loop", "-1", "-i", src, "-t", f"{dur:.3f}", "-vf", vf,
         "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", out])


def make_dust(path, seconds=8):
    """Floating dust specks layer (screen-blended over the whole video)."""
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=black:s={W}x{H}:r={FPS}:d={seconds}",
         "-vf", "noise=c0s=60:allf=t,lutyuv=y='if(gt(val,247),255,0)':u=128:v=128,"
                "boxblur=2:1,scroll=v=-0.0006:h=0.0002,format=yuv420p",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", path])


def make_score(total, path, seed):
    """Original dark cinematic bed (no copyright): minor-key pads, swells and low hits."""
    rnd = random.Random(seed)
    root = rnd.choice([110.0, 116.54, 123.47, 130.81, 98.0])
    m3, p5, oc = root * 1.189, root * 1.498, root * 2
    pad = (f"0.18*sin(2*PI*{root}*t)+0.14*sin(2*PI*{m3 * 2:.2f}*t)*(0.6+0.4*sin(2*PI*0.05*t))"
           f"+0.12*sin(2*PI*{p5 * 2:.2f}*t)*(0.6+0.4*sin(2*PI*0.037*t+1))"
           f"+0.07*sin(2*PI*{oc * 2:.2f}*t)*(0.5+0.5*sin(2*PI*0.11*t))"
           f"+0.05*sin(2*PI*{m3 * 4:.2f}*t)*(0.5+0.5*sin(2*PI*0.07*t+2))")
    hits = f"0.5*sin(2*PI*48*t)*exp(-3*mod(t,{rnd.choice([7.5, 8.0, 9.6])}))"
    d = total + 2
    run(["ffmpeg", "-y",
         "-f", "lavfi", "-i", f"aevalsrc='{pad}':s=44100:d={d:.2f}",
         "-f", "lavfi", "-i", f"aevalsrc='{hits}':s=44100:d={d:.2f}",
         "-f", "lavfi", "-i", f"anoisesrc=color=pink:amplitude=0.06:d={d:.2f}:r=44100",
         "-filter_complex",
         "[0]aecho=0.8:0.7:420|780:0.35|0.25,lowpass=f=3200[p];[1]lowpass=f=160[h];"
         "[2]bandpass=f=900:w=600,volume=0.5[n];[p][h][n]amix=inputs=3:normalize=0,"
         f"afade=t=in:d=3,afade=t=out:st={max(0, total - 4):.2f}:d=4,loudnorm=I=-24:TP=-3,aresample=44100[a]",
         "-map", "[a]", "-ac", "2", "-c:a", "pcm_s16le", path])


MACLEOD = ["Darkest Child", "Long Note Two", "Long Note Four", "Ghost Story", "Unseen Horrors",
           "Lightless Dawn", "Gathering Darkness", "Echoes of Time v2", "Dark Fog", "Ossuary 6 - Air",
           "Spacial Winds", "Static Motion", "Dark Walk", "Mistake the Getaway"]
MUSIC_CREDIT = []


def fetch_music(work, seed):
    """Download one dark royalty-free track (Kevin MacLeod, incompetech.com, CC BY 4.0)."""
    names = MACLEOD[:]
    random.Random(seed).shuffle(names)
    for name in names:
        url = ("https://incompetech.com/music/royalty-free/mp3-royaltyfree/"
               + urllib.parse.quote(name) + ".mp3")
        try:
            body, hd = http(url, raw=True, timeout=90,
                            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            if len(body) > 300_000:
                p = work / "track.mp3"
                p.write_bytes(body)
                # the attribution incompetech.com asks for: title, artist, source, licence name + link
                MUSIC_CREDIT.append(f'Music: "{name}" Kevin MacLeod (incompetech.com)\n'
                                    "Licensed under Creative Commons: By Attribution 4.0 License\n"
                                    "http://creativecommons.org/licenses/by/4.0/")
                return p
        except Exception as e:
            log(f"Music download failed '{name}': {e}")
    return None


def pick_music(total, work, seed):
    tracks = sorted(MUSIC_DIR.glob("*.mp3")) + sorted(MUSIC_DIR.glob("*.wav")) if MUSIC_DIR.exists() else []
    out = work / "music.wav"
    t = random.Random(seed).choice(tracks) if tracks else fetch_music(work, seed)
    if t and tracks and t.with_suffix(".txt").exists():  # own track: credit text kept next to it
        MUSIC_CREDIT.append(t.with_suffix(".txt").read_text(encoding="utf-8").strip())
    if t:
        log(f"Music: {t.name} {MUSIC_CREDIT[-1:] }")
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-i", t, "-t", f"{total + 1:.2f}",
             "-af", f"loudnorm=I=-24:TP=-3,aresample=44100,"
                    f"afade=t=in:d=2,afade=t=out:st={max(0, total - 4):.2f}:d=4",
             "-ac", "2", "-ar", "44100", out])
    else:
        log("Music: generated score (add tracks to assets/music for real music)")
        make_score(total, out, seed)
    return out


# ---------------------------------------------------------------- sound effects
SYNTH = {
    "wind": "anoisesrc=c=pink:a=0.6:r=44100,bandpass=f=550:w=500,tremolo=f=0.17:d=0.8,lowpass=f=1800,volume=1.6",
    "rain": "anoisesrc=c=white:a=0.35:r=44100,highpass=f=900,lowpass=f=7000,volume=0.8",
    "sea": "anoisesrc=c=brown:a=0.8:r=44100,lowpass=f=1100,tremolo=f=0.11:d=0.9,volume=1.4",
    "fire": "aevalsrc='0.25*(random(0)-0.5)*lt(random(1),0.02)+0.04*(random(2)-0.5)':s=44100,highpass=f=300,lowpass=f=6000",
    "heartbeat": "aevalsrc='0.9*sin(2*PI*48*t)*exp(-22*mod(t,0.95))+0.7*sin(2*PI*44*t)*exp(-22*mod(t-0.28,0.95))*gte(mod(t,0.95),0.28)':s=44100,lowpass=f=200",
    "clock": "aevalsrc='0.5*sin(2*PI*2400*t)*exp(-400*mod(t,1))+0.35*sin(2*PI*1900*t)*exp(-400*mod(t-0.5,1))*gte(mod(t,1),0.5)':s=44100",
    "train": "aevalsrc='0.6*sin(2*PI*70*t)*exp(-30*mod(t,0.62))+0.5*sin(2*PI*90*t)*exp(-30*mod(t-0.16,0.62))*gte(mod(t,0.62),0.16)+0.06*(random(0)-0.5)':s=44100,lowpass=f=900",
    "drone": "aevalsrc='0.35*sin(2*PI*55*t)+0.25*sin(2*PI*82.4*t)*(0.6+0.4*sin(2*PI*0.07*t))+0.12*sin(2*PI*110.3*t)*(0.5+0.5*sin(2*PI*0.05*t+1))':s=44100,aecho=0.8:0.7:500:0.4",
    "crowd": "anoisesrc=c=pink:a=0.5:r=44100,bandpass=f=700:w=900,tremolo=f=3.1:d=0.3,volume=0.9",
    "forest": "anoisesrc=c=pink:a=0.3:r=44100,bandpass=f=400:w=300,volume=0.7",
}
SFX_MAP = [("train", "train"), ("locomotive", "train"), ("rail", "train"), ("snow", "wind"), ("wind", "wind"),
           ("blizzard", "wind"), ("storm", "rain"), ("rain", "rain"), ("thunder", "rain"), ("sea", "sea"),
           ("ocean", "sea"), ("wave", "sea"), ("ship", "sea"), ("river", "sea"), ("fire", "fire"),
           ("burn", "fire"), ("candle", "fire"), ("heart", "heartbeat"), ("clock", "clock"), ("tick", "clock"),
           ("crowd", "crowd"), ("people", "crowd"), ("market", "crowd"), ("forest", "forest"),
           ("night", "forest"), ("drone", "drone"), ("dark", "drone"), ("tension", "drone")]
SFX_CACHE = {}


def freesound(query, out):
    key = os.getenv("FREESOUND_API_KEY")
    if not key:
        return False
    try:
        url = ("https://freesound.org/apiv2/search/text/?page_size=8&fields=id,duration,previews,license&query="
               + urllib.parse.quote(query) + "&filter=" + urllib.parse.quote('license:"Creative Commons 0" duration:[4 TO 90]')
               + "&token=" + key)
        for r in http(url, timeout=40).get("results", []):
            prev = (r.get("previews") or {}).get("preview-hq-mp3")
            if prev:
                download(prev, out)
                return True
    except Exception as e:
        log(f"Freesound failed '{query}': {e}")
    return False


SFX_CREDITS = []


def commons_audio(query, out):
    """Real recorded sound effect from Wikimedia Commons (free licence), converted to wav."""
    q = urllib.parse.quote(f"{query} sound filetype:audio")
    url = ("https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search"
           f"&gsrsearch={q}&gsrnamespace=6&gsrlimit=10&prop=imageinfo&iiprop=url|size|extmetadata|mime")
    try:
        time.sleep(1.2)
        pages = http(url, timeout=40).get("query", {}).get("pages", {})
    except Exception as e:
        log(f"Commons audio failed '{query}': {e}")
        return False
    for pg in sorted(pages.values(), key=lambda p: p.get("index", 99)):
        ii = (pg.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if not any(k in lic.lower() for k in OK_LICENSES) or "-nd" in lic.lower() or " nc" in lic.lower():
            continue
        if not ii.get("url") or not (20_000 < ii.get("size", 0) < 25_000_000):
            continue
        if "midi" in (ii.get("mime") or ""):
            continue
        title = pg.get("title", "").lower()
        if re.search(r"xc\d{4,}", title) or not any(w in title for w in query.lower().split() if len(w) > 3):
            continue  # skip bird-song recordings and unrelated files
        try:
            raw = out.with_suffix(".src")
            download(ii["url"], raw)
            run(["ffmpeg", "-y", "-i", raw, "-t", "60", "-ac", "2", "-ar", "44100", out])
            raw.unlink(missing_ok=True)
            if duration(out) < 2.5:
                continue
            artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))[:50].strip() or "Unknown"
            SFX_CREDITS.append(f"Sound: {pg['title'].replace('File:', '')} - {artist} ({lic}), Wikimedia Commons")
            return True
        except Exception as e:
            log(f"Commons audio skip {pg.get('title')}: {e}")
    return False


def sfx_source(name, work):
    """Returns a looping-capable audio file for this sound name (cached), or None."""
    name = (name or "").strip().lower()
    if not name or name == "none":
        return None
    if name in SFX_CACHE:
        return SFX_CACHE[name]
    out = None
    p = work / f"fs_{slugify(name)}.mp3"
    w = work / f"cm_{slugify(name)}.wav"
    if freesound(name, p):
        out = p
    elif commons_audio(name, w) or commons_audio(" ".join(name.split()[-1:]), w):
        out = w
    else:
        kind = next((k for w, k in SFX_MAP if w in name), "drone")
        p = work / f"syn_{kind}.wav"
        if not p.exists():
            run(["ffmpeg", "-y", "-f", "lavfi", "-i", SYNTH[kind], "-t", "20", "-ac", "2", "-ar", "44100", p])
        out = p
    SFX_CACHE[name] = out
    return out


def make_hit(path):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i",
         "aevalsrc='0.9*sin(2*PI*42*t)*exp(-2.2*t)+0.5*sin(2*PI*31*t)*exp(-1.5*t)+0.25*(random(0)-0.5)*exp(-6*t)':s=44100:d=3.5",
         "-af", "lowpass=f=400,aecho=0.8:0.8:90|170:0.4|0.3", "-ac", "2", path])


def make_whoosh(path):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anoisesrc=c=pink:a=0.9:r=44100:d=1.2",
         "-af", "bandpass=f=1400:w=1800,volume='sin(PI*t/1.2)^3':eval=frame,highpass=f=250", "-ac", "2", path])


def make_stamp_sound(path):
    """A rubber stamp hitting paper on a desk: a short low thump + a dry slap."""
    run(["ffmpeg", "-y", "-f", "lavfi", "-i",
         "aevalsrc='0.9*sin(2*PI*70*t)*exp(-30*t)+0.6*(random(0)-0.5)*exp(-55*t)':s=44100:d=0.45",
         "-af", "lowpass=f=2500,highpass=f=40", "-ac", "2", path])


def make_scribble(path):
    """A red marker drawing a ring on paper: soft filtered noise with a stroke-like wobble, 0.5 s."""
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anoisesrc=c=white:a=0.5:r=44100:d=0.5",
         "-af", "bandpass=f=3200:w=2600,volume='0.6*(0.6+0.4*sin(2*PI*9*t))*sin(PI*t/0.5)':eval=frame",
         "-ac", "2", path])


def build_sfx(scenes, durs, work):
    """One background-sound track aligned with the narration: ambience per scene + hits + whooshes, and
    the sounds of what happens on screen at its exact moment (stamp thumps, marker on paper)."""
    hit, whoosh = work / "hit.wav", work / "whoosh.wav"
    make_hit(hit)
    make_whoosh(whoosh)
    cue_sounds = {}
    try:
        make_stamp_sound(work / "stamp.wav")
        make_scribble(work / "scribble.wav")
        cue_sounds = {"stamp": (work / "stamp.wav", 0.9), "scribble": (work / "scribble.wav", 0.5)}
    except Exception as e:
        log(f"Stamp / marker sounds skipped: {str(e)[:150]}")
    parts = []
    for i, (sc, du) in enumerate(zip(scenes, durs)):
        out = work / f"sfx_{i:03d}.wav"
        src = sfx_source(sc.get("sfx"), work)
        inputs, fc, mix = [], [], []
        if src:
            inputs += ["-stream_loop", "-1", "-i", src]
            fc.append(f"[0:a]atrim=0:{du:.3f},asetpts=PTS-STARTPTS,aresample=44100,"
                      f"loudnorm=I=-26:TP=-6,afade=t=in:d=0.6,afade=t=out:st={max(0, du - 0.6):.3f}:d=0.6[amb]")
            mix.append("[amb]")
        accents = []
        if sc.get("hit") in (True, "true", "True", 1):
            accents.append((hit, 0.9, 0.0))
        if i > 0 and scenes[i - 1]["chapter"] != sc["chapter"]:
            accents.append((whoosh, 0.6, 0.0))
        for at, what in sc.get("sfx_at") or []:  # on-screen events: stamp, marker ring
            if what in cue_sounds and 0 <= at < du - 0.1:
                accents.append((*cue_sounds[what], at))
        for k, (a, vol, at) in enumerate(accents):
            idx = inputs.count("-i")
            inputs += ["-i", a]
            delay = f"adelay={int(at * 1000)}|{int(at * 1000)}," if at > 0 else ""
            fc.append(f"[{idx}:a]{delay}volume={vol}[x{k}]")
            mix.append(f"[x{k}]")
        if not mix:
            run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", f"{du:.3f}", out])
        else:
            graph = ";".join(fc) + ";" + "".join(mix) + (f"amix=inputs={len(mix)}:duration=longest:normalize=0,"
                                                         f"apad,atrim=0:{du:.3f}[o]")
            run(["ffmpeg", "-y", *inputs, "-filter_complex", graph, "-map", "[o]", "-ac", "2", "-ar", "44100", out])
        parts.append(out)
    (work / "sfx.txt").write_text("".join(f"file '{p.name}'\n" for p in parts))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", work / "sfx.txt", "-c:a", "pcm_s16le", work / "sfx.wav"])
    used = sorted({str(sc.get("sfx")) for sc in scenes if sc.get("sfx") and sc.get("sfx") != "none"})
    log(f"Sound effects: {', '.join(used)[:300]}")
    return work / "sfx.wav"


def ass_time(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def caption_font():
    """Anton (bold condensed, free OFL font installed by the workflow) if present, else DejaVu Sans Bold."""
    if LANG != "en":
        return URDU_FONT_NAME, 1.0
    try:
        if "Anton" in subprocess.run(["fc-list", ":family"], capture_output=True, text=True).stdout:
            return "Anton", 1.0
    except Exception:
        pass
    return "DejaVu Sans", 0.8


KEY_WORDS = {"dead", "death", "died", "die", "killed", "kill", "murder", "murdered", "secret", "secretly", "never",
             "vanished", "missing", "disappeared", "poison", "poisoned", "truth", "nobody", "no", "curse", "cursed",
             "blood", "fire", "burned", "body", "bodies", "mystery", "hidden", "lie", "lied", "cover", "crash",
             "crashed", "exploded", "explosion", "drowned", "buried", "alive", "ghost", "terrifying", "shocking",
             "impossible", "forgotten", "first", "last", "only", "everyone", "gone", "screams", "silence"}
PLAIN_CAPS = {"I", "The", "A", "An", "But", "And", "So", "Then", "In", "On", "At", "It", "He", "She", "They",
              "We", "You", "This", "That", "What", "Why", "How", "When", "Where", "Who", "Nobody", "No", "Yes"}


def key_word(word, first):
    w = re.sub(r"[^\w']", "", word)
    if not w:
        return False
    if any(ch.isdigit() for ch in w) or w.lower() in KEY_WORDS:
        return True
    return w[:1].isupper() and not first and w not in PLAIN_CAPS  # names and places


def caption_text(words):
    """One caption chunk: pops in from 70% size, key words in yellow, ALL CAPS for English."""
    out = []
    for word, first in words:
        shown = word.replace("{", "(").replace("}", ")").replace("\\", "")
        shown = shown.upper() if LANG == "en" else shown
        out.append("{\\c&H00FFFF&}" + shown + "{\\c&HFFFFFF&}" if key_word(word, first) else shown)
    return "{\\fad(60,0)\\fscx70\\fscy70\\t(0,120,\\fscx100\\fscy100)}" + " ".join(out)


def caption_file(items, path, w, h, size):
    """items: (start, end, text, style). 'Cap' = big centred word-group captions, 'Top' = small headline."""
    fname, k = caption_font()
    size = int(size * k)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{fname},{size},&H00FFFFFF,&H0000FFFF,&H00000000,&H96000000,-1,0,0,0,100,100,1,0,1,{max(4, size // 14)},{max(2, size // 30)},5,{w // 12},{w // 12},0,1
Style: Top,{fname},{int(size * 0.6)},&H0000D7FF,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,1,0,1,{max(3, size // 18)},2,8,60,60,{int(h * 0.08)},1
Style: Q,{fname},{int(size * 0.82)},&H00FFFFFF,&H00FFFFFF,&H001A1AC0,&H00000000,-1,0,0,0,100,100,1,0,3,{max(8, size // 7)},0,8,{w // 14},{w // 14},{int(h * 0.15)},1
"""
    lines = [f"Dialogue: 0,{ass_time(s)},{ass_time(e)},{st},,0,0,0,,{t}" for s, e, t, st in items if e - s > 0.05]
    path.write_text(head + "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    + "\n".join(lines) + "\n", encoding="utf-8")


def word_groups(sentence, most=4):
    """Splits a line into groups of 2-4 words that never run across a comma or a full stop."""
    words = sentence.split()
    clauses, cur = [], []
    for n, wd in enumerate(words):
        cur.append((wd, n == 0 or bool(re.search(r"[.!?]$", words[n - 1]))))
        if re.search(r"[.,!?;:…]$", wd):
            clauses.append(cur)
            cur = []
    if cur:
        clauses.append(cur)
    merged = []  # a one-word clause joins its neighbour
    for c in clauses:
        if merged and (len(c) == 1 or len(merged[-1]) == 1):
            merged[-1] += c
        else:
            merged.append(c)
    groups = []
    for c in merged:  # even split: 5 words -> 3+2, 9 -> 3+3+3
        k = -(-len(c) // most)
        size, extra = divmod(len(c), k)
        at = 0
        for j in range(k):
            n = size + (j < extra)
            groups.append(c[at:at + n])
            at += n
    return groups


def line_captions(sentence, start, dur, shift=0.0):
    """Timed caption items for one spoken line (time shared by character count)."""
    groups = word_groups(sentence)
    speak = max(0.5, dur - 0.3)
    tot = sum(len(" ".join(w for w, _ in g)) + 2 for g in groups) or 1
    t, items = start, []
    for g in groups:
        d = speak * (len(" ".join(w for w, _ in g)) + 2) / tot
        items.append((t - shift, t + d - shift, caption_text(g), "Cap"))
        t += d
    return items


WORD_TIMES = {}  # scene index -> [(start, end)] for every word of its text, heard in the real narration


def norm_word(w):
    return re.sub(r"[^a-z0-9]", "", w.lower())


def align_words(scenes, voice_wav):
    """Finds when every word is actually spoken (free offline speech recognition, faster-whisper), so the
    captions follow the voice instead of an estimate. Any problem -> captions fall back to the estimate."""
    WORD_TIMES.clear()
    if LANG != "en" or (os.getenv("CAPTION_SYNC") or "on") == "off":
        return
    try:
        import difflib
        from faster_whisper import WhisperModel
        import numpy as np
        model = WhisperModel(os.getenv("WHISPER_MODEL") or "base.en", device="cpu", compute_type="int8")
        # decode with ffmpeg ourselves (16 kHz mono float) - faster-whisper's own PyAV decoder breaks on new PyAV
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(voice_wav), "-f", "f32le", "-ac", "1", "-ar", "16000",
                              "-"], capture_output=True, check=True).stdout
        segs, _ = model.transcribe(np.frombuffer(pcm, np.float32), language="en", word_timestamps=True,
                                   beam_size=1, condition_on_previous_text=False)
        heard = [(norm_word(w.word), w.start, w.end) for s in segs for w in (s.words or []) if norm_word(w.word)]
    except Exception as e:
        log(f"Caption sync off ({str(e)[:120]}) - using estimated timing")
        return
    ours = [(i, norm_word(wd)) for i, sc in enumerate(scenes) for wd in sc["ur"].split()]
    times = [None] * len(ours)
    sm = difflib.SequenceMatcher(None, [w for _, w in ours], [h[0] for h in heard], autojunk=False)
    for a, b, n in sm.get_matching_blocks():
        for j in range(n):
            times[a + j] = (heard[b + j][1], heard[b + j][2])
    hit = sum(t is not None for t in times)
    if hit < 0.5 * len(ours):
        log(f"Caption sync: only {hit}/{len(ours)} words recognised - using estimated timing")
        return
    known = [k for k, t in enumerate(times) if t]
    for k, t in enumerate(times):  # words not recognised (numbers, names): spread between their neighbours
        if t:
            continue
        p = max((j for j in known if j < k), default=None)
        q = min((j for j in known if j > k), default=None)
        first = p + 1 if p is not None else 0
        gap = (q if q is not None else len(times)) - first  # unknown words in this run
        a = times[p][1] if p is not None else max(0.0, times[q][0] - 0.4 * gap)
        b = times[q][0] if q is not None else a + 0.4 * gap
        pos = k - first
        step = max(0.0, b - a) / max(1, gap)
        times[k] = (a + pos * step, a + (pos + 1) * step)
    for (i, _), t in zip(ours, times):
        WORD_TIMES.setdefault(i, []).append(t)
    log(f"Caption sync: {hit}/{len(ours)} words matched to the voice")


def timed_captions(sentence, times, lo, hi):
    """Caption groups that appear exactly when their first word is spoken."""
    groups, out, k = word_groups(sentence), [], 0
    firsts = []
    for g in groups:
        firsts.append(times[k][0])
        k += len(g)
    k = 0
    for gi, g in enumerate(groups):
        s = min(max(lo, times[k][0]), hi)
        e = firsts[gi + 1] if gi + 1 < len(groups) else times[k + len(g) - 1][1] + 0.25
        e = min(hi, max(e, s + 0.3))
        out.append((s, e, caption_text(g), "Cap"))
        k += len(g)
    return out


def chunk_captions(scenes, starts, durs, t0=0.0, t1=1e9):
    items = []
    for n, (sc, st, du) in enumerate(zip(scenes, starts, durs)):
        if st + du <= t0 or st >= t1:
            continue
        timed = WORD_TIMES.get(n)
        lines = (timed_captions(sc["ur"], timed, st, st + du) if timed and len(timed) == len(sc["ur"].split())
                 else line_captions(sc["ur"], st, du))
        for s, e, t, style in lines:
            if s >= t0 and s < t1:
                items.append((s - t0, min(e, t1) - t0, t, style))
    return items


def with_overlays(clip, overlays, dur):
    """The scene clip with its cards burned in (a card problem only loses the card, never the scene)."""
    if not overlays:
        return clip
    out = clip.with_name(clip.stem + "_o.mp4")
    try:
        return docfx.apply_overlays(clip, overlays, dur, out)
    except Exception as e:
        log(f"Cards on {clip.name} skipped: {str(e)[:200]}")
        return clip


def doc_scene(sc, scenes, durs, i, clip):
    """A real page whose key line was found (newspaper clipping / case document): rendered as a moving shot
    where the ring is drawn when the narrator says the key word. False -> the normal still is used."""
    doc = sc.get("doc")
    if not doc or str(sc.get("asset")) != str(doc.get("still")) or (os.getenv("DOC_ANIM") or "on") == "off":
        return False
    try:
        words = ([doc["word"]] if doc.get("word") else
                 [w for w in doc["line"]["text"].split() if len(docfx._norm(w)) >= 5])
        t = docfx.word_time(scenes, durs, i, words, frac=0.3)
        _, cues = docfx.doc_clip(doc, durs[i], t, clip)
        sc.setdefault("sfx_at", []).extend(cues)
        log(f"Document scene {i}: ring on '{doc.get('word') or 'the line'}' at {t:.1f}s"
            f"{', stamp ' + doc['stamp'] if doc.get('stamp') else ''}")
        return True
    except Exception as e:
        log(f"Document animation {i} failed, still picture instead: {str(e)[:200]}")
        return False


MAX_STILL = float(os.getenv("MAX_STILL_SECONDS") or 6.0)  # owner's choice: one picture at most 5-6 s


def still_parts(du, most=MAX_STILL):
    """Frame-exact lengths for one picture scene: one part up to `most` seconds, else 2-3 equal parts."""
    n = max(1, math.ceil(du / most - 1e-6))
    if n == 1:
        return [du]
    each = round(du / n * FPS) / FPS
    return [each] * (n - 1) + [du - each * (n - 1)]


def closeup(src, out, k):
    """The same picture, a new framing: part 0 the whole picture, then close-ups (about 2/3 of it) on the
    left / right / centre in turn - a cut every few seconds without a new AI picture or a wrong one."""
    img = Image.open(src).convert("RGB")
    if k == 0:
        img.save(out, quality=94)
        return out
    cw, ch = int(img.width * 0.66), int(img.height * 0.66)
    cx = (0.36, 0.64, 0.5)[(k - 1) % 3] * img.width
    cy = 0.48 * img.height
    left = int(min(max(0, cx - cw / 2), img.width - cw))
    top = int(min(max(0, cy - ch / 2), img.height - ch))
    img.crop((left, top, left + cw, top + ch)).resize(img.size, Image.LANCZOS).save(out, quality=94)
    return out


def render_long(story, work, offline):
    scenes = story["scenes"]
    log(f"Voice for {len(scenes)} scenes...")
    durs = narrate(scenes, work, offline)
    total = sum(durs)
    log(f"Narration: {total / 60:.1f} min")
    if not offline:
        align_words(scenes, work / "voice.wav")

    log("Visuals...")
    use_ai = LONG_VISUALS == "ai" and ai_ready() and not offline
    if LONG_VISUALS == "ai" and not use_ai and not offline:
        log("AI pictures not available (CF_ACCOUNT_ID / CF_API_TOKEN or daily limit) - using real footage")
    try:  # the case's own real photos first, on the lines that talk about them (no AI picture wasted there)
        evidence = docfx.case_evidence(story, scenes, durs, work, offline)
    except Exception as e:
        evidence = []
        log(f"Real evidence shots skipped: {str(e)[:200]}")
    credits = evidence + gather_visuals(scenes, work, offline, durs, ai=use_ai,
                             people=[p.get("name", "") for p in story.get("people") or []],
                             ai_max=LONG_AI_MAX if SHORTS_COUNT > 0 else None)
    try:  # documentary graphics: globe, real newspaper clipping, real people, fact/chapter/statement cards
        credits += docfx.enhance(story, scenes, durs, work, offline)
    except Exception as e:
        log(f"Documentary graphics skipped: {str(e)[:300]}")

    log("Scene clips...")
    clips = []
    for i, (sc, du) in enumerate(zip(scenes, durs)):
        clip = work / f"c_{i:03d}.mp4"
        ovs = sc.get("overlays") or []
        if sc["kind"] == "video":
            if sc.get("asset2"):  # two shots in one scene: cut halfway (frame-exact so the timing stays)
                half = round(du / 2 * FPS) / FPS
                video_clip(sc["asset"], half, clip, idx=i)
                clips.append(with_overlays(clip, ovs, half))
                clip = work / f"c_{i:03d}b.mp4"
                video_clip(sc["asset2"], du - half, clip, idx=i + 1)
                ovs = []
            else:
                video_clip(sc["asset"], du, clip, idx=i)
        elif doc_scene(sc, scenes, durs, i, clip):
            pass  # a real document: camera pushes in, highlighter + ring on the spoken word (+ true date stamp)
        else:
            fr = work / f"f_{i:03d}.jpg"
            still_frame(sc["asset"], fr, W, H, fill=bool(sc.get("ai_pic")))
            # one framing stays at most ~6 s: a longer scene cuts to a close-up of another part of the picture
            parts = still_parts(du)
            pieces = []
            for k, pdur in enumerate(parts):
                pf, pc = (fr, clip) if len(parts) == 1 else (work / f"f_{i:03d}_{k}.jpg", work / f"c_{i:03d}_{k}.mp4")
                if len(parts) > 1:  # a silhouette card: whole <-> centre (the name plate stays in view)
                    closeup(fr, pf, (0 if k % 2 == 0 else 3) if sc.get("silhouette") else k)
                done = False
                if sc.get("ai_pic"):  # the picture comes alive: camera move, parallax, rain / fog / waves ...
                    try:
                        docfx.animate_ai(pf, pdur, i * 3 + k, pc, sc.get("motion", "none"), work)
                        done = True
                    except Exception as e:
                        log(f"Living picture {i} failed, plain camera move instead: {str(e)[:200]}")
                if not done:
                    animate_still(pf, pdur, i * 3 + k, pc)
                pieces.append(pc)
            if len(pieces) > 1:
                (work / f"parts_{i:03d}.txt").write_text("".join(f"file '{c.name}'\n" for c in pieces))
                run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", work / f"parts_{i:03d}.txt", "-c", "copy", clip])
        clips.append(with_overlays(clip, ovs, du))
        if i % 10 == 0:
            log(f"Clip {i + 1}/{len(scenes)}")
    starts, t = [], 0.0
    for d in durs:
        starts.append(t)
        t += d

    (work / "clips.txt").write_text("".join(f"file '{c.name}'\n" for c in clips))
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", work / "clips.txt", "-c", "copy", work / "visual.mp4"])
    music = pick_music(total, work, story["title"])
    sfx = build_sfx(scenes, durs, work)
    dust = work / "dust.mp4"
    make_dust(dust)
    ass = work / "long.ass"
    caption_file(chunk_captions(scenes, starts, durs), ass, W, H, 118)
    subs = str(ass).replace("\\", "/").replace(":", "\\:")

    log("Final long render...")
    final, clean = work / "long.mp4", work / "long_clean.mp4"  # clean copy (no captions) is cut into Shorts
    fc = (f"[0:v]setpts=PTS-STARTPTS[base];[1:v]setpts=PTS-STARTPTS[d];"
          f"[base][d]blend=c0_expr='min(255,A+0.4*B)':c1_expr='A':c2_expr='A',"
          f"vignette=PI/5,noise=alls=7:allf=t+u,fade=t=in:d=1,fade=t=out:st={max(0, total - 1.2):.2f}:d=1.2,"
          f"split=2[v][vc0];[vc0]subtitles='{subs}'[vc];"
          "[2:a]highpass=f=70,acompressor=threshold=-18dB:ratio=3:attack=5:release=150,"
          "loudnorm=I=-15:TP=-1.5:LRA=9,aresample=44100,asplit=3[vo][sc][sc2];"
          "[3:a]volume=0.8[mu];[mu][sc]sidechaincompress=threshold=0.06:ratio=3:attack=40:release=700[duck];"
          "[4:a]volume=1.0[fx];[fx][sc2]sidechaincompress=threshold=0.08:ratio=2:attack=40:release=500[fxd];"
          "[vo][duck][fxd]amix=inputs=3:duration=longest:normalize=0,alimiter=limit=0.95,asplit=2[a][a2]")
    enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-r", FPS, "-t", f"{total:.2f}", "-movflags", "+faststart"]
    run(["ffmpeg", "-y", "-i", work / "visual.mp4", "-stream_loop", "-1", "-i", dust, "-i", work / "voice.wav",
         "-i", music, "-i", sfx, "-filter_complex", fc,
         "-map", "[vc]", "-map", "[a2]", *enc, final,
         "-map", "[v]", "-map", "[a]", *enc, clean])
    return final, clean, credits, starts, durs, total


def voice_line(line, wav, work):
    """One extra spoken line for a Short (hook / loop) in the same voice as the video."""
    raw = wav.with_suffix(".mp3")
    engine = VOICE_USED.get("engine", "google")
    if engine == "offline":
        run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=f=180:r=24000", "-af", "volume=0.05",
             "-t", f"{max(1.5, len(line) / 14):.2f}", raw])
    elif engine == "gemini":
        gemini_tts(speakable(line), raw)
    elif engine == "edge":
        edge_tts_voice(speakable(line), raw)
    else:
        try:
            google_tts(speakable(line), raw)
        except Exception as e:  # e.g. on a Shorts-only day, when no documentary voice was set up first
            log(f"Google voice failed for a Short line ({str(e)[:100]}) - using the free backup voice")
            VOICE_USED["engine"] = "edge"
            edge_tts_voice(speakable(line), raw)
    # no silence before the first word: in a Short the voice starts on the very first frame
    run(["ffmpeg", "-y", "-i", raw, "-af", "silenceremove=start_periods=1:start_threshold=-45dB,"
         "highpass=f=70,acompressor=threshold=-18dB:ratio=3:attack=5:release=150,"
         "loudnorm=I=-15:TP=-1.5,aresample=44100,apad=pad_dur=0.3", "-ac", "2", wav])
    return duration(wav)


SHORT_CUT = float(os.getenv("SHORT_CUT_SECONDS") or 2.0)  # owner's choice: a new picture every 1.5-2 s
QUESTION_SECONDS = 1.6  # the big question on the first frame stays this long


def screen_question(script):
    """The big question shown on the first frame of a Short: the script's own (max 7 words), else the hook
    when it is a question, else the title. Always ends with '?'."""
    hook = (script.get("scenes") or [{}])[0].get("ur")
    for cand, must_ask in ((script.get("screen_question"), False), (hook, True), (script.get("title"), False)):
        q = re.sub(r"[{}\\]", "", text(cand)).strip()
        if not q or (must_ask and not q.endswith("?")):
            continue
        words = q.rstrip("?.!").split()
        if 2 <= len(words) <= 9:
            return " ".join(words[:7]).upper() + "?"
    return ""


def reframe_video(src, dur, out, step=None):
    """Real footage in a Short: a new framing (left / centre / right of a 15% closer shot) every ~1.5-2 s,
    so the picture keeps changing even inside one long clip."""
    step = step or SHORT_CUT * 0.9
    run(["ffmpeg", "-y", "-i", src, "-vf",
         f"scale=1242:2208,crop=1080:1920:x='(iw-ow)*mod(floor(t/{step:.2f})+1,3)/2':y='(ih-oh)/2',"
         f"setsar=1,format=yuv420p", "-t", f"{dur:.3f}", "-an", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "20", out])
    return out


def short_piece(sc, voice, dur, work, out, idx, hit=False):
    """A 9:16 piece of a Short with its own voice line over a scene's footage, music bed and optional hit.
    The picture changes every 1.5-2 s: a picture is cut into close-ups of its parts, a clip is reframed."""
    v = work / f"{out.stem}_v.mp4"
    d = out.parent
    if sc["kind"] == "video":
        raw = d / f"{out.stem}_r.mp4"
        video_clip(sc["asset"], dur, raw, 1080, 1920, idx=idx + 3)
        try:
            reframe_video(raw, dur, v)
        except Exception as e:
            log(f"Short reframing failed, plain clip: {str(e)[:150]}")
            v = raw
    else:
        fr = d / f"{out.stem}.jpg"
        still_frame(sc["asset"], fr, 1080, 1920, fill=bool(sc.get("ai_pic")))
        parts, pieces = still_parts(dur, SHORT_CUT), []
        for k, pdur in enumerate(parts):
            # a real document / photo: whole <-> centre (its highlighted line and label stay in view)
            kk = (0 if k % 2 == 0 else 3) if sc.get("evidence") else k
            pf, pc = d / f"{out.stem}_{k}.jpg", d / f"{out.stem}_{k}.mp4"
            closeup(fr, pf, kk)
            done = False
            if sc.get("ai_pic"):  # living picture, as in the documentaries
                try:
                    docfx.animate_ai(pf, pdur, idx * 3 + k, pc, sc.get("motion", "none"), work, w=1080, h=1920)
                    done = True
                except Exception as e:
                    log(f"Living picture (Short) failed, plain camera move instead: {str(e)[:200]}")
            if not done:
                animate_still(pf, pdur, idx * 3 + k, pc, 1080, 1920)
            pieces.append(pc)
        if len(pieces) == 1:
            v = pieces[0]
        else:
            lst = d / f"{out.stem}_parts.txt"
            lst.write_text("".join(f"file '{c.name}'\n" for c in pieces))
            run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", v])
    if sc.get("overlays"):  # the 'REAL PICTURE' label on the case's own photo
        try:
            v = docfx.apply_overlays(v, sc["overlays"], dur, d / f"{out.stem}_o.mp4")
        except Exception as e:
            log(f"Label on Short piece skipped: {str(e)[:150]}")
    music = work / "music.wav"
    inputs = ["-i", v, "-i", voice, "-ss", f"{(idx * 13.7) % 60:.1f}", "-stream_loop", "-1", "-i", music]
    fc = (f"[1:a]apad,atrim=0:{dur:.3f}[vo];[2:a]atrim=0:{dur:.3f},volume=0.35,"
          f"afade=t=in:d=0.3[mu];")
    mix = "[vo][mu]"
    if hit:
        inputs += ["-i", work / "hit.wav"]
        fc += "[3:a]volume=0.8[h];"
        mix += "[h]"
    fc += f"{mix}amix=inputs={mix.count('[')}:duration=first:normalize=0,alimiter=limit=0.95[a]"
    run(["ffmpeg", "-y", *inputs, "-filter_complex", fc, "-map", "0:v", "-map", "[a]", "-t", f"{dur:.3f}",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", out])
    return out


# =============================================================== 4b. STANDALONE SHORTS
# Every Short is its own complete true story - NOT cut from the documentary - on a topic different from the
# documentary and from the other Short, in one of 5 rotating styles. Facts come from the topic's Wikipedia
# article and are checked line by line; a topic never comes back within 6 months (documentaries and Shorts
# together); the story's own real Wikipedia/Commons photos (at least one when there is one) + AI pictures
# without fake writing; a new picture every 1.5-2 s; 35-45 s; secret/question title; a big question on screen
# and a sound hit on the very first frame; the last line loops into the first; public 17:00-01:00 UK time;
# a question comment under each one; styles and title shapes steered by the weekly (Sunday) study.

SHORT_STYLES = {
    "on_this_day": "ON THIS DAY: a real dark event that happened on this calendar date ({date}) in some past year",
    "vanished": "VANISHED: real people, a ship, a plane or a whole village that disappeared",
    "strange_accident": "STRANGE ACCIDENT: a real, bizarre, little-known accident or disaster",
    "one_night": "THE NIGHT THE...: the story of one single real night when everything went wrong",
    "hidden_truth": "HIDDEN TRUTH: the dark, little-known truth behind something famous (a place, landmark, "
                    "object, invention, food or tradition)",
}
SHORTS_LOG_FIELDS = ["date", "style", "topic", "wikipedia", "title", "video"]


def norm_topic(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def shorts_log():
    f = DATA / "shorts_log.csv"
    if not f.exists():
        return []
    import csv
    with open(f, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def short_used_topics(extra=()):
    """Topics a SHORT may not take (+ extra, e.g. today's documentary and the promised next one): every
    Short of the last 6 months and every documentary of the last 30 days. -> (normalised set, names)"""
    names = (logged_topics(shorts_log(), REPEAT_DAYS) + logged_topics(topic_log(), CROSS_GAP_DAYS)
             + [t for t in extra if t])
    return {norm_topic(t) for t in names}, names


def pick_short_styles():
    """All 5 styles, the one used longest ago first: the day's 2 Shorts never share a style, and the
    styles take turns day after day."""
    last = {}
    for i, r in enumerate(shorts_log()):
        last[r.get("style")] = i
    order = sorted(SHORT_STYLES, key=lambda s: last.get(s, -1))
    # the weekly study's best style moves up to 3 places forward, the weakest none (rotation still gives
    # every style its turns)
    w = {s: float((load_trends().get("style_weights") or {}).get(s, 0)) for s in order}
    lo, hi = min(w.values()), max(w.values())
    if hi - lo < 0.01:
        return order
    return sorted(order, key=lambda s: order.index(s) - 3.0 * (w[s] - lo) / (hi - lo))


# On This Day: only real dark EVENTS - accidents, disasters, murders, wartime massacres, disappearances -
# and the linked article must be about the event itself, never about an organisation, place or thing
DARK_EVENT = re.compile(DARK.pattern + r"|massacre|shipwreck|derail|earthquake|tsunami|hurricane|avalanche|"
                        r"blizzard|inferno|fire\b|blaze|bombing|fatal|killed|died|deaths|victims|missing", re.I)
THING = re.compile(r"\b(air forces?|warfare branch|army|navy|military branch|organi[sz]ation|company|corporation|"
                   r"agency|airline|manufacturer|political party|government|ministry|university|newspaper|"
                   r"country|city|town|village|capital|province|human settlement|politician|aircraft family|"
                   r"class of|actor|actress|singer|writer|footballer|band|film|album)\b", re.I)


# the article's first sentence says it is about an organisation / place / thing ("X is a city in ...")
LEAD_THING = re.compile(r"^[^.]{0,120}?\b(?:is|was|are|were)\s+(?:an?|the)\s+[^.]{0,50}?\b(air forces?|army|navy|"
                        r"organi[sz]ation|company|corporation|agency|airline|manufacturer|political party|"
                        r"government|ministry|university|newspaper|country|city|town|village|province|"
                        r"politician|military unit|squadron|regiment|aircraft|ship class)\b", re.I)


def otd_sensitive(txt):
    """The usual sensitive-topic rule, except that massacres in past wars may be told on their date."""
    return SENSITIVE.search(re.sub(r"massacre\w*|atrocit\w*", " ", txt or "", flags=re.I))


def otd_events(d=None, limit=20):
    """Today's date in history: dark events of every past year, each with the article about the event."""
    d = d or dt.date.today()
    out = []
    for kind in ("selected", "events"):
        try:
            evs = http(f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/{kind}/{d:%m}/{d:%d}",
                       timeout=30).get(kind, [])
        except Exception as e:
            log(f"On-this-day {kind} {d} failed: {e}")
            continue
        for ev in evs:
            txt = ev.get("text", "")
            if ev.get("year", 3000) > 2000 or not DARK_EVENT.search(txt):
                continue
            # the page about the EVENT (its title/description says what happened), never a thing or place
            pg = next((p for p in ev.get("pages") or []
                       if DARK_EVENT.search(f"{p.get('title', '')} {p.get('description', '')}")
                       and not THING.search(p.get("description", ""))), None)
            if not pg:
                continue
            title = (pg.get("normalizedtitle") or pg.get("title", "")).replace("_", " ")
            if otd_sensitive(f"{txt} {title} {pg.get('description', '')}") or any(o[0] == title for o in out):
                continue
            out.append((title, f"{d:%d %B} {ev['year']}: {txt}"))
    return out[:limit]


def broken_name(name):
    """True for a topic name the AI garbled ('Night the H. H. M. M. M. M. ...'): far too long, or the same
    word three times or more."""
    words = [w for w in norm_topic(name).split() if w not in ("the", "of", "and", "in", "a", "at", "on")]
    return len(name) > 90 or any(words.count(w) >= 3 for w in set(words))


def short_candidates(style, avoid_names):
    if style == "on_this_day":  # every past year's dark event on today's date, one after another
        return [{"name": t, "wikipedia": t, "why": d} for t, d in otd_events()]
    try:
        got = ask_json(f"""You find topics for 40-second YouTube Shorts on a dark-history channel.
Style: {SHORT_STYLES[style]}.
List 10 REAL, well-documented events of this kind, each with its own English Wikipedia article. Mix famous
and little-known ones, all before the year 2000. Never: living wars or conflicts, politics, race, religion,
terrorism, shootings, genocide or massacres.
Famous stories people search for are welcome.{kind_hint()} Never any of these (already used recently):
{'; '.join(avoid_names[-200:]) or 'none'}
Return ONLY JSON: {{"topics": [{{"name": "short name, 2-5 words", "wikipedia": "exact English Wikipedia article title"}}]}}""",
                       keys=("topics",), max_tokens=1500)
    except Exception as e:
        log(f"Short topics ({style}) failed: {e}")
        return []
    out = []
    for t in got.get("topics") or []:
        if isinstance(t, dict) and text(t.get("name")) and text(t.get("wikipedia")):
            out.append({"name": text(t["name"]), "wikipedia": text(t["wikipedia"]), "why": ""})
    return out


def pick_short_topic(style, used, names):
    """The first candidate that is new (6-month rule), not sensitive and has a real Wikipedia article
    (for On This Day: an article about the dark EVENT itself, not about an organisation, place or thing)."""
    otd = style == "on_this_day"
    sensitive = otd_sensitive if otd else SENSITIVE.search
    for c in short_candidates(style, names):
        if {norm_topic(c["name"]), norm_topic(c["wikipedia"])} & used:
            continue
        # also catches near-names ('Titanic Sinks' / 'Sinking of the Titanic')
        if is_used(c["name"], names) or is_used(c["wikipedia"], names):
            continue
        if sensitive(f"{c['name']} {c['wikipedia']} {c.get('why', '')}"):
            continue
        full = wiki_extract(c["wikipedia"], chars=60000)
        wt = LAST_WIKI["title"]
        if len(full) < 1200 or norm_topic(wt) in used or sensitive(wt) or is_used(wt, names):
            continue
        if otd and not (DARK_EVENT.search(full[:600]) and not LEAD_THING.search(full[:300])):
            log(f"On this day: '{wt}' is not an article about a dark event - skipped")
            continue
        if broken_name(c["name"]):  # the article's own title is always a clean name
            log(f"Topic name garbled ({len(c['name'])} characters) - using the article title '{wt}'")
            c = {**c, "name": wt}
        return {**c, "wikipedia": wt, "facts": fact_digest(full, 7000), "full": full}
    return None


SHORT_EXAMPLE_TITLES = ["The Night the Mob Came", "What Killed United Air Lines", "What Vanished Over the Atlantic"]


def title_taken(title, taken):
    """Same or nearly the same as a title already used (or one of the prompt's examples)."""
    import difflib
    n = norm_topic(title)
    return any(n == norm_topic(t) or difflib.SequenceMatcher(None, n, norm_topic(t)).ratio() >= 0.8
               for t in taken if t)


def recent_short_titles(n=90):
    return [r.get("title", "") for r in shorts_log()][-n:]


# ---------------------------------------------------------------- weekly Shorts study (Sundays)
# Owner's request (6 Dec 2026): every Sunday look at the 20 most-viewed Shorts of the last 30 days on channels
# like ours (dark history / true crime / documentary; one per channel) and at our own Shorts' views, then lean
# the coming week's Shorts towards the story kinds, styles and title SHAPES that worked - always with our own
# true Wikipedia stories: nobody's script, title, clip or voice is copied. YouTube API: 3 searches (100 units
# each) + a few 1-unit lookups, once a week.

TRENDS = "shorts_trends.json"
STUDY_QUERIES = [q.strip() for q in (os.getenv("STUDY_QUERIES") or
                                     "dark history|true crime case|unsolved mystery documentary").split("|") if q.strip()]
NICHE = re.compile(r"histor|crime|myster|documentar|dark|unsolved|\bcases?\b|disaster|murder|horror|creepy|scary|"
                   r"\bwar\b|forensic|detective|paranormal|strange|bizarre|unexplained|killer|explained", re.I)
STYLE_WORDS = [("on_this_day", r"on this day"),
               ("vanished", r"vanish|disappear|missing|never (?:found|seen|returned)|lost at|gone without"),
               ("strange_accident", r"accident|disaster|explo|crash|collapse|sank|sinking|fire\b|flood|derail|"
                                    r"mistake|went wrong"),
               ("one_night", r"\bnight\b|\bthe day\b|\bhours\b|\bminutes\b"),
               ("hidden_truth", r"truth|secret|real reason|hidden|dark side|dark history|\bwhy\b|really happened|"
                                r"behind|nobody (?:knows|talks)")]
KIND_WORDS = {"murder / killer": r"murder|killer|killed|slain|strangl|stabb|poison",
              "disappearance": r"vanish|disappear|missing|never found|lost",
              "disaster / accident": r"disaster|accident|crash|explo|sank|sinking|fire\b|flood|collapse",
              "prison / execution / punishment": r"execut|hang(?:ed|ing)|prison|torture|punish|guillotine|death row",
              "mystery / unexplained": r"myster|unsolved|unexplained|strange|weird|creepy|bizarre|haunted",
              "war / soldiers": r"\bwar\b|soldier|battle|nazi|\bww(?:1|2|i|ii)\b",
              "crime case / trial": r"\bcase\b|trial|police|detective|arrest|convict|crime",
              "royals / famous people": r"king|queen|emperor|prince|princess|pharaoh|president|famous"}


def yt_key():
    return os.getenv("YT_API_KEY") or os.getenv("GOOGLE_TTS_KEY")


def iso_seconds(d):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    if not m:
        return 0
    dd, h, mi, s = (int(x or 0) for x in m.groups())
    return dd * 86400 + h * 3600 + mi * 60 + s


def title_style(title):
    for style, pat in STYLE_WORDS:
        if re.search(pat, title, re.I):
            return style
    return "other"


def title_shape(titles):
    """Plain numbers about how the titles are written."""
    ts = [re.sub(r"\s*#\w+", "", t).strip() for t in titles if t]
    if not ts:
        return {}
    words = sorted(len(t.split()) for t in ts)
    chars = sorted(len(t) for t in ts)
    share = lambda f: round(100 * sum(1 for t in ts if f(t)) / len(ts))  # noqa: E731
    return {"median_words": words[len(words) // 2], "median_chars": chars[len(chars) // 2],
            "question_pct": share(lambda t: "?" in t),
            "number_pct": share(lambda t: re.search(r"\d", t)),
            "you_pct": share(lambda t: re.search(r"\byou(?:r)?\b", t, re.I)),
            "starts_the_pct": share(lambda t: t.lower().startswith("the ")),
            "starts_why_how_what_pct": share(lambda t: re.match(r"(why|how|what|who|where|when)\b", t, re.I)),
            "caps_word_pct": share(lambda t: re.search(r"\b[A-Z]{3,}\b", t))}


def story_kinds(titles):
    count = {k: sum(1 for t in titles if re.search(p, t, re.I)) for k, p in KIND_WORDS.items()}
    return sorted(((k, n) for k, n in count.items() if n), key=lambda x: -x[1])


def load_trends(max_age_days=14):
    try:
        t = json.loads((DATA / TRENDS).read_text(encoding="utf-8"))
        if (dt.date.today() - dt.date.fromisoformat(t["date"][:10])).days <= max_age_days:
            return t
    except Exception:
        pass
    return {}


def trend_hint():
    """Extra lines for the Short script prompt from the latest weekly study (empty without one)."""
    t = load_trends()
    pats = [p for p in t.get("title_patterns") or [] if p][:4]
    if not pats:
        return ""
    return ("\n- Title SHAPES working this week on similar channels (copy only the shape, with your own new words "
            f"about THIS story - never anyone's title): {'; '.join(pats)}. Aim for about "
            f"{t.get('shape', {}).get('median_chars', 40)} characters.")


def kind_hint():
    kinds = [k for k, _ in (load_trends().get("story_kinds") or [])][:3]
    return (f"\nStory kinds doing best on similar channels this week (prefer them when they fit the style): "
            f"{', '.join(kinds)}." if kinds else "")


def yt_public(path, params, key):
    return http(f"{YT}/{path}?" + urllib.parse.urlencode({**params, "key": key}), timeout=40)


def own_short_views(key, now):
    """Our own Shorts (public for 2+ days, last 60 days): views per style and per title shape."""
    rows = []
    for r in shorts_log():
        vid = (r.get("video") or "").rsplit("/", 1)[-1]
        try:
            when = dt.datetime.fromisoformat(r.get("date", ""))
        except ValueError:
            continue
        if vid and dt.timedelta(days=2) <= now - when <= dt.timedelta(days=60):
            rows.append({**r, "id": vid})
    views = {}
    for k in range(0, len(rows), 50):
        got = yt_public("videos", {"part": "statistics", "id": ",".join(r["id"] for r in rows[k:k + 50])}, key)
        views.update({v["id"]: int(v.get("statistics", {}).get("viewCount", 0)) for v in got.get("items", [])})
    rows = [dict(r, views=views[r["id"]]) for r in rows if r["id"] in views]
    by = {}
    for r in rows:
        by.setdefault(r.get("style") or "other", []).append(r)
    styles = {s: {"n": len(v), "avg": round(sum(x["views"] for x in v) / len(v)),
                  "best": max(v, key=lambda x: x["views"])["title"]} for s, v in by.items()}
    q = [r["views"] for r in rows if "?" in r.get("title", "")]
    nq = [r["views"] for r in rows if "?" not in r.get("title", "")]
    return rows, styles, {"question_avg": round(sum(q) / len(q)) if q else None,
                          "statement_avg": round(sum(nq) / len(nq)) if nq else None}


def safe_patterns(pats, titles):
    """Keeps title SHAPES only: a pattern with a blank, and no 3 words in a row taken from any real title."""
    out = []
    for p in pats:
        p = text(p).strip()
        if not p or "___" not in p or len(p) > 70:
            continue
        pw = re.findall(r"[a-z']+", p.lower())
        grams = {" ".join(pw[i:i + 3]) for i in range(len(pw) - 2)}
        if any(g in " ".join(re.findall(r"[a-z']+", t.lower())) for g in grams for t in titles):
            continue
        out.append(p)
    return out[:4]


def weekly_shorts_study(now=None, force=False):
    """Sundays (once a week): the study above -> data/shorts_trends.json (used by the coming week's Shorts)
    and data/weekly_report.md. Returns the trends dict, or None when not due / not possible."""
    now = now or dt.datetime.now(dt.timezone.utc)
    day = video_day(now, 13)
    week = day.strftime("%G-W%V")
    study_day = DAY_NAMES.index((os.getenv("STUDY_DAY") or "Sunday").strip().title())
    if not force and day.weekday() != study_day:
        return None
    try:
        if json.loads((DATA / TRENDS).read_text(encoding="utf-8")).get("week") == week and not force:
            return None
    except Exception:
        pass
    key = yt_key()
    if not key:
        log("Weekly Shorts study skipped: no YT_API_KEY")
        return None
    after = (now - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids = []
    for q in STUDY_QUERIES[:3]:  # 100 units each - the only expensive calls
        got = yt_public("search", {"part": "snippet", "q": q, "type": "video", "videoDuration": "short",
                                   "order": "viewCount", "publishedAfter": after, "maxResults": 50,
                                   "relevanceLanguage": "en"}, key)
        ids += [i["id"]["videoId"] for i in got.get("items", []) if i.get("id", {}).get("videoId")]
    ids = list(dict.fromkeys(ids))
    vids = []
    for k in range(0, len(ids), 50):
        vids += yt_public("videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids[k:k + 50])},
                          key).get("items", [])
    vids = [v for v in vids if 0 < iso_seconds(v.get("contentDetails", {}).get("duration")) <= 180]
    chans = list(dict.fromkeys(v["snippet"]["channelId"] for v in vids))
    about = {}
    for k in range(0, len(chans), 50):
        for c in yt_public("channels", {"part": "snippet", "id": ",".join(chans[k:k + 50])}, key).get("items", []):
            sn = c.get("snippet", {})
            about[c["id"]] = f"{sn.get('title', '')} {sn.get('description', '')[:600]}"
    top, seen = [], set()
    for v in sorted(vids, key=lambda v: -int(v.get("statistics", {}).get("viewCount", 0))):
        sn, cid = v["snippet"], v["snippet"]["channelId"]
        if cid in seen or cid == CHANNEL_ID["id"] or not NICHE.search(about.get(cid, "")):
            continue
        if SENSITIVE.search(sn.get("title", "")):
            continue
        seen.add(cid)
        top.append({"title": html.unescape(sn.get("title", "")), "channel": sn.get("channelTitle", ""),
                    "views": int(v["statistics"].get("viewCount", 0)),
                    "seconds": iso_seconds(v["contentDetails"]["duration"]),
                    "style": title_style(sn.get("title", "")), "id": v["id"]})
        if len(top) >= 20:
            break
    if not top:
        log("Weekly Shorts study: no matching Shorts found")
        return None
    titles = [t["title"] for t in top]
    shape, kinds = title_shape(titles), story_kinds(titles)
    try:
        own_rows, own, own_q = own_short_views(key, now)
    except Exception as e:
        log(f"Own Shorts views not read: {str(e)[:150]}")
        own_rows, own, own_q = [], {}, {}
    # style weights: half what worked out there, half what worked for us (1.0 = the best style)
    share = {s: sum(1 for t in top if t["style"] == s) / len(top) for s in SHORT_STYLES}
    mean = (sum(r["views"] for r in own_rows) / len(own_rows)) if own_rows else 0
    rel = {s: (own[s]["avg"] / mean if mean and s in own and own[s]["n"] >= 2 else 1.0) for s in SHORT_STYLES}
    score = {s: 0.5 * share[s] * len(SHORT_STYLES) + 0.5 * rel[s] for s in SHORT_STYLES}
    best = max(score.values()) or 1
    weights = {s: round(score[s] / best, 2) for s in SHORT_STYLES}
    pats = []
    try:
        got = ask_json(f"""These are the titles of the most-viewed YouTube Shorts of the last 30 days on dark-history,
true-crime and documentary channels:
{chr(10).join('- ' + t for t in titles)}
Describe 4 title SHAPES that they share, as templates with ___ for the blanks (e.g. "The ___ Nobody Could
Explain", "Why ___ Was Never ___"). Only the shape: never a full title, a name or 3 words in a row from any of
them. Also say in one sentence each what kind of story worked best.
Return ONLY JSON: {{"patterns": ["..."], "story_notes": ["..."]}}""", keys=("patterns",), max_tokens=800)
        pats = safe_patterns(got.get("patterns") or [], titles)
        notes = [text(n) for n in got.get("story_notes") or [] if text(n)][:3]
    except Exception as e:
        log(f"Title shapes not described: {str(e)[:150]}")
        notes = []
    if not pats:  # the plain numbers still give a shape
        pats = (["Why ___ Was Never ___?", "What Really Happened to ___?"] if shape.get("question_pct", 0) >= 40
                else ["The ___ Nobody Could Explain", "The Night ___"])
    trends = {"week": week, "date": day.isoformat(), "style_weights": weights, "title_patterns": pats,
              "shape": shape, "story_kinds": kinds[:5], "story_notes": notes, "own_styles": own,
              "own_question_vs_statement": own_q, "top": top}
    (DATA / TRENDS).write_text(json.dumps(trends, indent=1, ensure_ascii=False), encoding="utf-8")
    write_weekly_report(trends, len(STUDY_QUERIES[:3]))
    log(f"Weekly Shorts study: {len(top)} top Shorts from {len(top)} channels; style weights {weights}; "
        f"title shapes {pats}")
    return trends


def write_weekly_report(t, searches):
    cell = lambda s: str(s).replace("|", "/").replace("\n", " ")  # noqa: E731
    order = sorted(t["style_weights"], key=lambda s: -t["style_weights"][s])
    sh = t.get("shape") or {}
    out = [f"# Weekly Shorts report - {t['week']} ({t['date']})", "",
           "## What was checked",
           f"- {searches} YouTube searches ({searches * 100} of the 10,000 daily API units) for the most-viewed "
           "Shorts of the last 30 days, plus a few 1-unit lookups (video stats, channel descriptions, our own views).",
           "- Only dark-history / true-crime / documentary channels, one Short per channel.", "",
           "## Top 20 Shorts on similar channels (last 30 days)", "",
           "| # | Views | Channel | Length | Title | Our style |", "|---|---|---|---|---|---|"]
    out += [f"| {i} | {x['views']:,} | {cell(x['channel'])} | {x['seconds']} s | {cell(x['title'])} | {x['style']} |"
            for i, x in enumerate(t["top"], 1)]
    out += ["", "## What worked out there",
            "- Story kinds: " + (", ".join(f"{k} ({n})" for k, n in t.get("story_kinds") or []) or "no clear kind"),
            f"- Titles: about {sh.get('median_words', '?')} words / {sh.get('median_chars', '?')} characters; "
            f"{sh.get('question_pct', 0)}% questions, {sh.get('starts_why_how_what_pct', 0)}% start with "
            f"Why/How/What/Who, {sh.get('starts_the_pct', 0)}% start with 'The', {sh.get('number_pct', 0)}% have a "
            f"number, {sh.get('you_pct', 0)}% speak to 'you', {sh.get('caps_word_pct', 0)}% have a CAPS word."]
    out += [f"- {n}" for n in t.get("story_notes") or []]
    out += ["", "## Our own Shorts (public 2+ days, last 60 days)", ""]
    if t.get("own_styles"):
        out += ["| Style | Shorts | Avg views | Best title |", "|---|---|---|---|"]
        out += [f"| {s} | {v['n']} | {v['avg']:,} | {cell(v['best'])} |"
                for s, v in sorted(t["own_styles"].items(), key=lambda x: -x[1]["avg"])]
        q = t.get("own_question_vs_statement") or {}
        out += ["", f"- Question titles: {q.get('question_avg')} avg views; other titles: {q.get('statement_avg')}."]
    else:
        out += ["- No views to compare yet."]
    out += ["", "## What changes this week",
            "- Style order (most used first): " + ", ".join(f"{s} ({t['style_weights'][s]})" for s in order),
            "- Title shapes given to the script writer: " + "; ".join(t["title_patterns"]),
            "- Story kinds preferred when picking topics: " + (", ".join(k for k, _ in (t.get("story_kinds") or [])[:3])
                                                              or "no change"),
            "- Unchanged: every Short is still our own true story from Wikipedia, fact-checked line by line; no "
            "script, title, clip, picture or voice of any other channel is copied."]
    (DATA / "weekly_report.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def write_short_script(pick, style, other_titles=()):
    """One complete Short: 6-8 spoken lines (85-95 words, 35-45 s), hook first, every line backed by the
    facts, a title never used before."""
    facts, note = pick["facts"], ""
    taken = list(other_titles) + recent_short_titles() + SHORT_EXAMPLE_TITLES
    otd = ""
    if style == "on_this_day":
        otd = ('\n- The hook says it happened on this day, e.g. "On this day in 1912, ..." (the year must be in '
               'the facts).')
    for attempt in range(3):
        o = ask_json(f"""You write a complete 40-second YouTube Short for the dark-history channel {CHANNEL}.
STYLE: {SHORT_STYLES[style].format(date=dt.date.today().strftime('%B %d'))}
STORY: {pick['name']}{(' - ' + pick['why']) if pick.get('why') else ''}
It is ONE complete true story on its own - what happened, the twist, the ending. Someone who has never seen
anything else from us understands all of it. Use ONLY facts from the SOURCE FACTS: no invented names,
numbers, dates, quotes or scenes; a theory or legend must be called a theory or legend.
- 6 to 8 short spoken lines, 85 to 95 words in total - NOT more (the narrator reads slowly: 95 words
  already take about 43 seconds, and the Short must stay between 35 and 45 seconds). Simple gripping English.
- Line 1 = the hook, heard on the very first frame: a jolt or a question, max 14 words, says briefly
  who / where / when. No greeting, no "in this video", no slow start. Its "query" is the most dramatic
  shot of the story.{otd}
- "screen_question": the big question written on screen during the first second - 3 to 7 plain words,
  ends with "?", makes people need the answer, never gives it away (e.g. "Why did nobody hear them?").
- LOOP: the last line is an unfinished sentence whose ending is completed by line 1, so when the Short
  replays it sounds like one sentence (e.g. last line "...and that is exactly why" + line 1 "Three
  lighthouse keepers vanished in 1900."). The last line ends WITHOUT a full stop, never says goodbye,
  "subscribe" or "follow", and line 1 still works on its own.
- Title: a secret or a question in the style of our best Shorts ("The Night the ...", "What Killed ...",
  "What Vanished ...") but NEW words about THIS story - never copy an example. Max 50 characters. It must
  NOT start with the famous name. It must be clearly different from all of these used titles:
  {'; '.join(taken[-60:])}{trend_hint()}
- "comment_question": one short question to viewers about this story for the comments (an opinion or a
  guess, e.g. "Would you have boarded that ship?"), max 15 words, no spoiler, no emoji.
- For every line a real-footage search: "query" (2-4 English words for stock footage that SHOWS what the
  line says, in the right era - never modern things), "query2" (2-3 more general words), "film" (2-4 words
  to find real old film of it on Wikimedia Commons, or ""), "archive" (2-5 words for a real photo of a
  named person, ship, place or object, or "").
{note}
SOURCE FACTS (Wikipedia: {pick['wikipedia']}):
{facts}

Return ONLY JSON: {{"title": "...", "screen_question": "...", "comment_question": "...", "key_quote": "8-25 words copied EXACTLY from the SOURCE FACTS that prove the story's main claim",
"description": "2-3 true sentences for the YouTube description", "hashtag": "one specific hashtag, e.g. #MaryCeleste",
"lines": [{{"text": "...", "query": "...", "query2": "...", "film": "...", "archive": "...", "prompt": "25-40 word picture prompt of exactly this line: subject, action, era, place, clothing, light, mood - no real person's name or face", "motion": "rain|snow|fog|smoke|fire|waves|none"}}]}}""",
                     keys=("lines", "title"), max_tokens=2500)
        lines = [l for l in o.get("lines") or [] if isinstance(l, dict) and text(l.get("text"))]
        words = sum(len(text(l["text"]).split()) for l in lines)
        if not quote_found(text(o.get("key_quote")), pick.get("full") or facts):
            note = "Your last script's main claim was not backed by the SOURCE FACTS. Use only what they say."
            log(f"Short script ({pick['name']}): main claim not found in the facts - writing again")
            continue
        if not (72 <= words <= 102 and len(lines) >= 5):
            note = (f"Your last script had {words} words in {len(lines)} lines - it must be 85-95 words in "
                    f"6-8 lines.")
            log(f"Short script ({pick['name']}): {words} words - writing again")
            continue
        if title_taken(short_title(text(o.get("title")), pick["name"]), taken):
            note = f"Your title '{text(o.get('title'))}' was already used - write a completely new title."
            log(f"Short script ({pick['name']}): title '{text(o.get('title'))}' already used - writing again")
            continue
        if attempt < 2 and not loops_back(lines):
            note = ("Your last line was a finished sentence. The LAST line must be an unfinished sentence that "
                    "line 1 completes, so the Short loops.")
            log(f"Short script ({pick['name']}): no loop ending - writing again")
            continue
        break
    else:
        raise RuntimeError(f"no usable Short script for {pick['name']}")
    scenes = [{"ur": text(l["text"]), "type": "video", "query": text(l.get("query")) or "dark night storm",
               "query2": text(l.get("query2")) or "dark fog", "film": text(l.get("film")),
               "archive": text(l.get("archive")), "prompt": text(l.get("prompt")),
               "motion": text(l.get("motion"), "none").lower(), "chapter": 0, "hit": i == 0}
              for i, l in enumerate(lines)]
    full = pick.get("full") or facts
    fact_check(scenes, relevant_facts(full, " ".join(s["ur"] for s in scenes), 8000))
    fix_fake_quotes(scenes, full)
    if loops_back(lines):  # a fact-check rewrite must not close the loop with a full stop
        scenes[-1]["ur"] = re.sub(r"(?<!\.)\.$", "", scenes[-1]["ur"].strip())
    # the title is checked on its own: rewritten if the facts don't back it, the Short dropped if still not
    title = verify_title(short_title(text(o.get("title")), pick["name"]) or "What Really Happened That Night?",
                         full, pick["name"], short=True)
    if title_taken(title, taken):  # the title check's rewrite landed on a used title
        raise RuntimeError(f"title '{title}' was already used by another Short")
    tag = "#" + re.sub(r"[^A-Za-z0-9]", "", text(o.get("hashtag")) or pick["name"])
    ask = text(o.get("comment_question")).strip()
    if not ask.endswith("?") or len(ask.split()) > 18:
        ask = "What do you think really happened? Tell me below."
    return {"title": title, "scenes": scenes, "description": text(o.get("description")), "hashtag": tag,
            "wikipedia": pick["wikipedia"], "screen_question": text(o.get("screen_question")),
            "comment_question": ask}


LOOP_BAD = re.compile(r"\b(subscribe|follow|like and|comment below|thanks for watching|rest in peace|goodbye)\b", re.I)


def loops_back(lines):
    """The Short's last line is an unfinished sentence that the hook completes (no full stop, no goodbye)."""
    last = text((lines or [{}])[-1].get("text")).strip()
    return bool(last) and not re.search(r"[.!]$", last) and not LOOP_BAD.search(last)


def fit_short_audio(wavs, durs, work):
    """35-45 s: a slightly faster read (max 12%) when too long, a little more air between lines when
    too short; far outside the range -> the script is written again."""
    total = sum(durs)
    if total > SHORT_MAX:
        tempo = total / SHORT_MAX
        if tempo > 1.12:
            raise RuntimeError(f"Short too long ({total:.1f}s)")
        for i, w in enumerate(wavs):
            fast = w.with_name(w.stem + "_f.wav")
            run(["ffmpeg", "-y", "-i", w, "-af", f"atempo={tempo:.4f}", fast])
            wavs[i], durs[i] = fast, duration(fast)
    elif total < SHORT_MIN:
        add = (SHORT_MIN - total) / len(wavs)
        if add > 0.8:
            raise RuntimeError(f"Short too short ({total:.1f}s)")
        for i, w in enumerate(wavs):
            pad = w.with_name(w.stem + "_p.wav")
            run(["ffmpeg", "-y", "-i", w, "-af", f"apad=pad_dur={add + 0.05:.3f}", pad])
            wavs[i], durs[i] = pad, duration(pad)
    return wavs, durs


def concat_short(parts, caps, work, tag):
    """Joins the 9:16 pieces and burns in the big centred captions."""
    ass = work / f"{tag}.ass"
    caption_file(caps, ass, 1080, 1920, 150)
    subs = str(ass).replace("\\", "/").replace(":", "\\:")
    ins, fc = [], ""
    for n, p in enumerate(parts):
        ins += ["-i", p]
        fc += (f"[{n}:v]scale=1080:1920,setsar=1,fps={FPS},format=yuv420p[v{n}];"
               f"[{n}:a]aresample=44100,aformat=channel_layouts=stereo[a{n}];")
    fc += "".join(f"[v{n}][a{n}]" for n in range(len(parts)))
    fc += f"concat=n={len(parts)}:v=1:a=1[cv][a];[cv]subtitles='{subs}',format=yuv420p[v]"
    out = work / f"{tag}.mp4"
    run(["ffmpeg", "-y", *ins, "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
         "-movflags", "+faststart", out])
    return out


def render_story_short(script, work, k, offline):
    """Every line in the documentary's voice over its own real clip; the hook (with a hit) first."""
    tag = f"short{k}"
    sdir = work / tag
    sdir.mkdir(exist_ok=True)
    scenes = script["scenes"]
    wavs = [sdir / f"l{i:02d}.wav" for i in range(len(scenes))]
    durs = [voice_line(sc["ur"], w, work) for sc, w in zip(scenes, wavs)]
    wavs, durs = fit_short_audio(wavs, durs, work)
    saved, old = SYNTHETIC["on"], os.environ.get("AI_PICTURES")
    os.environ["AI_PICTURES"] = "off"  # never the old last-resort AI pictures; SHORT_VISUALS decides
    use_ai = SHORT_VISUALS == "ai" and ai_ready() and not offline
    try:
        # the story's own real photos first (at least one when its Wikipedia article has a free one), then an
        # AI picture from each other line (vertical; any with fake writing in it is made again or dropped)
        ev = []
        try:
            ev = docfx.case_evidence({"wikipedia": script.get("wikipedia", "")}, scenes, durs, sdir, offline,
                                     max_n=2, short=True)
        except Exception as e:
            log(f"Real pictures for the Short skipped: {str(e)[:200]}")
        credits = ev + gather_visuals(scenes, sdir, offline, durs, ai=use_ai, vertical=True, setting="")
        script["ai"] = any(s.get("ai_made") for s in scenes)  # the Short's own AI label
    finally:
        SYNTHETIC["on"] = saved  # the documentary's own label stays as it was
        if old is None:
            os.environ.pop("AI_PICTURES", None)
        else:
            os.environ["AI_PICTURES"] = old
    parts, caps, t = [], [], 0.0
    # the very first frame: a big question on screen + a sound hit (the hook is heard at the same time)
    q = screen_question(script)
    if q:
        caps.append((0.0, min(QUESTION_SECONDS, durs[0] - 0.05), q, "Q"))
    for i, (sc, w, d) in enumerate(zip(scenes, wavs, durs)):
        parts.append(short_piece(sc, w, d, work, sdir / f"{tag}_p{i:02d}.mp4", i, hit=(i == 0)))
        caps += line_captions(sc["ur"], t, d)
        t += d
    out = concat_short(parts, caps, work, tag)
    log(f"Short ready: {out.name} ({t:.1f}s, {len(scenes)} lines, '{script['title']}')")
    return out, credits


def make_daily_shorts(story, work, offline):
    """The day's 2 Shorts: each its own story, style and topic (never the documentary's)."""
    if offline:
        return []
    # never today's documentary, nor the topic promised for the next one (it is reserved for that video)
    nxt = story.get("next") or {}
    used, names = short_used_topics([story.get("topic", ""), story.get("wikipedia", ""),
                                     nxt.get("name") or "", nxt.get("wikipedia") or ""])
    out = []
    # up to 3 rounds over the 5 styles: a style whose topic failed gets another topic in the next round;
    # the day's Shorts always have different styles
    for rnd in range(3):
        for style in pick_short_styles():
            if len(out) >= SHORTS_COUNT:
                return out
            if style in {s["style"] for s in out}:
                continue
            pick = None
            try:
                pick = pick_short_topic(style, used, names)
                if not pick:
                    log(f"Short ({style}): no new topic found")
                    continue
                log(f"Short {len(out) + 1} ({style}, round {rnd + 1}): {pick['name']} "
                    f"(Wikipedia '{pick['wikipedia']}')")
                for attempt in range(2):
                    script = write_short_script(pick, style, [s["title"] for s in out])
                    try:
                        path, credits = render_story_short(script, work, len(out), offline)
                        break
                    except RuntimeError as e:
                        if "Short too" not in str(e) or attempt:
                            raise
                        log(f"{e} - writing it again")
            except Exception as e:
                log(f"Short ({style}) failed: {str(e)[:300]}")
                if pick:  # that topic is not tried again today
                    used |= {norm_topic(pick["name"]), norm_topic(pick["wikipedia"])}
                    names.append(pick["name"])
                continue
            used |= {norm_topic(pick["name"]), norm_topic(pick["wikipedia"])}
            names.append(pick["name"])
            out.append({"path": path, "credits": credits, "style": style, "topic": pick["name"],
                        "wikipedia": pick["wikipedia"], **script})
    if len(out) < SHORTS_COUNT:
        log(f"Only {len(out)} of {SHORTS_COUNT} Shorts could be made today")
    return out


def short_description(sh, credits, doc_vid=""):
    src = f"https://en.wikipedia.org/wiki/{urllib.parse.quote(sh['wikipedia'].replace(' ', '_'))}"
    body = (f"{sh['description']}\n\nThe true story of {sh['topic']}.\nSource: {src}").strip()
    extra = f"Today's full documentary: https://youtu.be/{doc_vid}\n\n" if doc_vid else ""
    return description({"description": body, "hashtags": [sh["hashtag"], "#darkhistory", "#shorts"]},
                       credits, extra, synthetic=bool(sh.get("ai")))


# =============================================================== 5. THUMBNAIL

def thumbnail(story, work, offline):
    Wt, Ht = 1280, 720
    base_path = work / "thumb_base.jpg"
    if offline or not ai_image(story.get("thumbnail_prompt", story["title"]), base_path, 7):
        # one clear real subject first (the case's own main photo, then another real photo of it); an AI
        # picture only if no fake writing shows in it
        sc = story["scenes"]
        cand = ([s["asset"] for s in sc if s.get("evidence_lead")] + [s["asset"] for s in sc if s.get("evidence")]
                + [s["asset"] for s in sc if s.get("kind") == "image" and not s.get("evidence")
                   and not (s.get("ai_pic") and fake_text(s["asset"]))])
        base_path = cand[0] if cand else None
        vids = [s["asset"] for s in story["scenes"] if s.get("kind") == "video"]
        if not base_path and vids:  # mostly-video story: use a frame of an early clip
            try:
                base_path = grab(vids[min(2, len(vids) - 1)], 1.0, work / "thumb_base.jpg")
            except Exception as e:
                log(f"Thumbnail frame failed: {e}")
    if base_path:
        base = ImageOps.fit(Image.open(base_path).convert("RGB"), (Wt, Ht), Image.LANCZOS, centering=(0.6, 0.45))
        # strong contrast: full black-to-white range, punchier colour and detail (old photos are often flat)
        base = ImageOps.autocontrast(base, cutoff=1)
        base = ImageEnhance.Contrast(ImageEnhance.Color(base).enhance(1.15)).enhance(1.35)
        base = ImageEnhance.Sharpness(base).enhance(1.4)
    else:
        base = Image.new("RGB", (Wt, Ht), (15, 12, 10))
    words = text(story.get("thumbnail_text")).upper().split()[:3]  # 0-3 clear words
    grad = Image.new("L", (Wt, Ht))
    gd = ImageDraw.Draw(grad)
    for x in range(Wt):  # dark only behind the words, so the subject keeps its contrast
        gd.line([(x, 0), (x, Ht)], fill=int((235 if words else 90) * max(0, 1 - x / (Wt * 0.62))))
    base = Image.composite(Image.new("RGB", (Wt, Ht), (0, 0, 0)), base, grad)
    d = ImageDraw.Draw(base)
    if not words:
        out = work / "thumb.jpg"
        base.save(out, quality=92)
        return out
    lines, cur = [], ""
    for wd in words:
        if len(cur + " " + wd) > 11 and cur:
            lines.append(cur)
            cur = wd
        else:
            cur = (cur + " " + wd).strip()
    lines.append(cur)
    size = 132 if len(lines) <= 2 else 106
    y = Ht // 2 - len(lines) * (size + 12) // 2
    for i, line in enumerate(lines):
        d.text((54, y), line, font=font(size), fill=(255, 214, 0) if i == len(lines) - 1 else (255, 255, 255),
               stroke_width=9, stroke_fill=(0, 0, 0))
        y += size + 12
    d.rectangle([54, y + 6, 290, y + 22], fill=(205, 18, 30))
    out = work / "thumb.jpg"
    base.save(out, quality=92)
    return out


# =============================================================== 6. YOUTUBE

def yt_token():
    r = http("https://oauth2.googleapis.com/token", urllib.parse.urlencode({
        "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    return r["access_token"]


# Documentaries the owner wants to watch before they go public: their video days (the 13:00 UTC slot) are
# uploaded PRIVATE; Shorts are not affected. 2026-11-30 = the first documentary with AI pictures.
PRIVATE_LONG_DAYS = {d.strip() for d in (os.getenv("PRIVATE_LONG_DAYS") or "2026-11-30").split(",") if d.strip()}


def long_privacy(now=None):
    day = video_day(now or dt.datetime.now(dt.timezone.utc), 13).isoformat()
    return "private" if day in PRIVATE_LONG_DAYS else PRIVACY


def safe_tags(tags):
    """Tags YouTube accepts: no < or >, none over 80 characters, and at most 15 that together stay under its
    500-character limit (a tag with a space counts 2 more, each comma 1). One bad tag = HTTP 400, no video."""
    out, total = [], 0
    for t in tags:
        t = re.sub(r"\s+", " ", re.sub(r"[<>]", "", text(t))).strip()
        size = len(t) + 1 + (2 if " " in t else 0)
        if t and len(t) <= 80 and total + size <= 480 and len(out) < 15:
            out.append(t)
            total += size
    return out


def yt_upload(tok, video, title, desc, tags, publish_at=None, thumb=None, synthetic=None, privacy=None):
    synthetic = SYNTHETIC["on"] if synthetic is None else synthetic
    privacy = privacy or PRIVACY
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True,
              "containsSyntheticMedia": bool(synthetic)}  # true only if a realistic AI scene is in it
    if publish_at and privacy == "public":
        status["privacyStatus"] = "private"
        status["publishAt"] = publish_at
    title, desc = re.sub(r"[<>]", "", title), re.sub(r"[<>]", "", desc)  # YouTube refuses < and >
    meta = {"snippet": {"title": title[:100], "description": desc[:4900], "tags": safe_tags(tags),
                        "categoryId": "27", "defaultLanguage": "en", "defaultAudioLanguage": LANG},  # the voice is English unless NARRATION_LANG=ur
            "status": status}
    size = Path(video).stat().st_size
    _, hdr = http("https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                  meta, headers={"Authorization": f"Bearer {tok}", "X-Upload-Content-Type": "video/mp4",
                                 "X-Upload-Content-Length": str(size)}, raw=True)
    req = urllib.request.Request(hdr["Location"], data=Path(video).read_bytes(), method="PUT",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "video/mp4",
                                          "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=3600) as r:
        res = json.loads(r.read())
    vid = res["id"]
    CHANNEL_ID["id"] = (res.get("snippet") or {}).get("channelId") or CHANNEL_ID["id"]
    log(f"Uploaded https://youtu.be/{vid} ({res['status'].get('privacyStatus')}"
        f"{', publishes ' + publish_at if publish_at else ''})")
    if thumb:
        try:
            http(f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}&uploadType=media",
                 Path(thumb).read_bytes(), headers={"Authorization": f"Bearer {tok}", "Content-Type": "image/jpeg"})
            log("Thumbnail set")
        except Exception as e:
            log(f"Thumbnail not set (verify channel at youtube.com/verify): {e}")
    return vid, res["status"].get("privacyStatus")


def srt_time(t):
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def make_srt(scenes, starts, durs, path):
    """Normal subtitle file (sentence pieces of up to 9 words, ordinary case) from the same timing as the
    burned-in captions, for YouTube's CC track: searchable text and no wrong auto-captions."""
    cues = []
    for n, (sc, st, du) in enumerate(zip(scenes, starts, durs)):
        words = sc["ur"].split()
        times = WORD_TIMES.get(n)
        times = times if times and len(times) == len(words) else None
        chunk, total = [], sum(len(w) + 1 for w in words) or 1
        for k, w in enumerate(words):
            chunk.append(k)
            left = len(words) - k - 1  # never leave 1-2 words alone on the last line
            if (k == len(words) - 1 or (left > 2 and (len(chunk) >= 9 or
                                                     (len(chunk) >= 4 and re.search(r"[.,!?;:…]$", w))))):
                if times:
                    a, b = times[chunk[0]][0], times[chunk[-1]][1]
                else:  # no word timing: share the scene by character count
                    before = sum(len(x) + 1 for x in words[:chunk[0]])
                    upto = before + sum(len(words[j]) + 1 for j in chunk)
                    a, b = st + du * before / total, st + du * upto / total
                cues.append([max(a, st), min(max(b, a + 0.6), st + du), " ".join(words[j] for j in chunk)])
                chunk = []
    for c, nxt in zip(cues, cues[1:]):  # never overlap the next line
        c[1] = min(c[1], nxt[0])
    path.write_text("".join(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n\n" for i, (a, b, t) in
                            enumerate(cues, 1) if b > a), encoding="utf-8")
    return path


def yt_captions(tok, vid, srt):
    """Adds our subtitles as the video's English CC track (needs the youtube.force-ssl scope on the
    refresh token; 400 quota units)."""
    meta = json.dumps({"snippet": {"videoId": vid, "language": "en", "name": "English", "isDraft": False}})
    bnd = "dhcaptions" + str(random.randint(10 ** 8, 10 ** 9))
    body = (f"--{bnd}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
            f"--{bnd}\r\nContent-Type: application/x-subrip\r\n\r\n").encode() + Path(srt).read_bytes() + \
        f"\r\n--{bnd}--\r\n".encode()
    try:
        http("https://www.googleapis.com/upload/youtube/v3/captions?uploadType=multipart&part=snippet", body,
             headers={"Authorization": f"Bearer {tok}", "Content-Type": f"multipart/related; boundary={bnd}"})
        log("Subtitles (CC) uploaded")
    except urllib.error.HTTPError as e:
        msg = e.read()[:200]
        hint = (" - the YouTube refresh token needs the youtube.force-ssl scope for this"
                if e.code in (401, 403) else "")
        log(f"Subtitles not uploaded: HTTP {e.code} {msg!r}{hint}")
    except Exception as e:
        log(f"Subtitles not uploaded: {e}")


CHANNEL_ID = {"id": ""}
SCOPE_HINT = " - the YouTube refresh token needs the youtube.force-ssl scope for this"


def yt_api(tok, path, body, part):
    return http(f"https://www.googleapis.com/youtube/v3/{path}?part={part}", body,
                headers={"Authorization": f"Bearer {tok}"}, timeout=60)


def series_playlist(tok, series):
    """The series' playlist id: from data/series_playlists.csv, or a new public playlist (50 quota units)."""
    f = DATA / "series_playlists.csv"
    known = {}
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "," in line:
                k, v = line.rsplit(",", 1)
                known[k.strip()] = v.strip()
    if known.get(series):
        return known[series]
    info = series_list().get(series, "")
    r = yt_api(tok, "playlists", {"snippet": {"title": f"{series} | {CHANNEL}"[:150],
                                              "description": f"{CHANNEL}: {info}. True stories, checked against real sources.",
                                              "defaultLanguage": "en"},
                                  "status": {"privacyStatus": "public"}}, "snippet,status")
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(f"{series},{r['id']}\n")
    log(f"Created playlist '{series}' ({r['id']})")
    return r["id"]


def add_to_series(tok, vid, series):
    """Puts the documentary into its series playlist (needs youtube.force-ssl; 50 + 50 quota units)."""
    if not series:
        return
    try:
        pid = series_playlist(tok, series)
        body = {"snippet": {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": vid}}}
        # a brand-new playlist / just-uploaded video often answers 409 SERVICE_UNAVAILABLE for a few seconds
        for wait in (10, 30, 60, 0):
            try:
                yt_api(tok, "playlistItems", body, "snippet")
                break
            except urllib.error.HTTPError as e:
                if e.code not in (409, 500, 503) or not wait:
                    raise
                log(f"Playlist busy (HTTP {e.code}) - trying again in {wait}s")
                time.sleep(wait)
        log(f"Added to playlist '{series}'")
    except urllib.error.HTTPError as e:
        log(f"Playlist not updated: HTTP {e.code} {e.read()[:200]!r}{SCOPE_HINT if e.code in (401, 403) else ''}")
    except Exception as e:
        log(f"Playlist not updated: {e}")


def post_question(tok, vid, question):
    """Posts the comment question under the video as the channel (needs youtube.force-ssl; 50 units).
    YouTube's API cannot pin comments - pin it in YouTube Studio with one click."""
    if not (question and CHANNEL_ID["id"]):
        return False
    try:
        yt_api(tok, "commentThreads", {"snippet": {"channelId": CHANNEL_ID["id"], "videoId": vid,
                                                   "topLevelComment": {"snippet": {"textOriginal": question}}}},
               "snippet")
        log(f"Comment posted: {question}")
        return True
    except urllib.error.HTTPError as e:
        log(f"Comment not posted: HTTP {e.code} {e.read()[:200]!r}{SCOPE_HINT if e.code in (401, 403) else ''}")
    except Exception as e:
        log(f"Comment not posted: {e}")
    return False


def chapter_lines(story, starts):
    seen, out = set(), []
    for sc, st in zip(story["scenes"], starts):
        ch = sc["chapter"]
        if ch in seen:
            continue
        seen.add(ch)
        name = (story.get("chapters") or [{}] * (ch + 1))[ch].get("title", f"Part {ch + 1}") if ch < len(story.get("chapters") or []) else f"Part {ch + 1}"
        t = 0 if not out else int(st)
        out.append(f"{t // 60}:{t % 60:02d} {name}")
    return "Chapters:\n" + "\n".join(out) + "\n\n" if len(out) >= 3 else ""


def description(story, credits, extra="", synthetic=None):
    """Music credit comes right after the intro so YouTube's 5000-character limit can only ever cut the
    footage list, never the attribution the music licence requires."""
    synthetic = SYNTHETIC["on"] if synthetic is None else synthetic
    tags = " ".join(story.get("hashtags", [])[:3])
    head = (f"{story['description'].strip()}\n\n{extra}"
            f"Subscribe to {CHANNEL} for the stories history tried to forget.\n\n"
            f"Narration: {'English' if LANG == 'en' else 'Urdu'}."
            + (" Some scenes are AI-generated illustrations of historical events." if synthetic else "")
            + "\n\n"
            + "".join(c + "\n\n" for c in MUSIC_CREDIT))
    tail = "".join(c + "\n" for c in SFX_CREDITS[:15]) + f"\n{tags}"
    cred = ""
    for c in credits[:30]:
        if len(head) + len(cred) + len(tail) + len(c) + 40 > 4900:
            break
        cred += f"- {c}\n"
    return head + (f"Footage & images:\n{cred}" if cred else "") + tail


# =============================================================== MAIN

def video_day(t, start_hour):
    """The daily 'slot' a moment belongs to. GitHub often starts scheduled runs many hours late (even after
    midnight UTC), so a day's slot runs from start_hour UTC to start_hour UTC of the next day."""
    return (t - dt.timedelta(hours=start_hour)).date()


def already_done(lines, marker, start_hour, now=None):
    """True when a line with marker (e.g. ',long,') was logged in the current slot."""
    now = now or dt.datetime.now(dt.timezone.utc)
    for line in lines:
        if marker not in line:
            continue
        try:
            t = dt.datetime.fromisoformat(line.split(",", 1)[0])
        except ValueError:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        if video_day(t, start_hour) == video_day(now, start_hour):
            return True
    return False


def preview(files, out):
    try:
        ims = []
        for f in files:
            im = Image.open(f).convert("RGB")
            ims.append(im.resize((int(im.width * 400 / im.height), 400)))
        sheet = Image.new("RGB", (sum(i.width for i in ims) + 10 * (len(ims) + 1), 420), (20, 20, 20))
        x = 10
        for im in ims:
            sheet.paste(im, (x, 10))
            x += im.width + 10
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=80)
    except Exception as e:
        log(f"Preview skipped: {e}")


def grab(video, t, out):
    run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", out])
    return out


def latest_documentary():
    """Link id of the newest uploaded documentary (Shorts on Shorts-only days point to it)."""
    f = DATA / "upload_log.csv"
    if not f.exists():
        return ""
    for line in reversed(f.read_text(encoding="utf-8").splitlines()):
        if ",long," in line and "youtu.be/" in line:
            return line.rsplit("youtu.be/", 1)[1].strip()
    return ""


def uk_offset(utc):
    """Hours UK time is ahead of UTC: 1 in British Summer Time (last Sunday of March 01:00 UTC to the last
    Sunday of October 01:00 UTC), else 0."""
    def last_sunday(month):
        d = dt.datetime(utc.year, month, 31, 1, 0, tzinfo=dt.timezone.utc)
        return d - dt.timedelta(days=(d.weekday() + 1) % 7)
    return 1 if last_sunday(3) <= utc < last_sunday(10) else 0


def uk_to_utc(local):
    """A naive UK wall-clock time -> aware UTC."""
    guess = local.replace(tzinfo=dt.timezone.utc) - dt.timedelta(hours=1)
    return local.replace(tzinfo=dt.timezone.utc) - dt.timedelta(hours=uk_offset(guess))


PENDING = "pending_comments.json"  # Shorts waiting to go public before their comment can be posted


def pending_comments():
    try:
        got = json.loads((DATA / PENDING).read_text(encoding="utf-8"))
        return [p for p in got if isinstance(p, dict) and p.get("video")]
    except Exception:
        return []


def save_pending(items):
    (DATA / PENDING).write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")


def when_iso(t):
    return t.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def from_iso(s):
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def short_publish_times(n, now=None, taken=()):
    """Owner's choice: Shorts go public between 17:00 and 01:00 UK time (BST or GMT). n times on a quarter-hour
    grid from 17:30 to 00:30, spread over the evening (3 Shorts: 17:30, 21:00, 00:30), never closer than
    45 min to each other or to a Short already scheduled (`taken`, UTC); a run that starts too late for this
    evening uses the rest of it and then the next evening."""
    now = now or dt.datetime.now(dt.timezone.utc)
    uk_now = now + dt.timedelta(hours=uk_offset(now))
    base = (uk_now - dt.timedelta(hours=1)).date()  # an evening runs until 01:00 the next morning
    taken, out = [t for t in taken if t > now - dt.timedelta(hours=1)], []
    gap_min = dt.timedelta(minutes=45)
    for w in range(5):
        need = n - len(out)
        if need <= 0:
            break
        start = dt.datetime.combine(base + dt.timedelta(days=w), dt.time(17, 30))
        free = [g for g in (uk_to_utc(start + dt.timedelta(minutes=15 * j)) for j in range(29))
                if g >= now + dt.timedelta(minutes=20) and all(abs(g - t) >= gap_min for t in taken + out)]
        if not free:
            continue
        gap = max(gap_min, (free[-1] - free[0]) / max(1, need - 1))
        picked = []
        for g in free:
            if len(picked) >= need:
                break
            if not picked or g - picked[-1] >= gap - dt.timedelta(seconds=1):
                picked.append(g)
        out += picked
    return out


def upload_shorts(tok, shorts, doc_vid, now=None):
    """Uploads the day's Shorts, each going public in the UK evening (17:00-01:00 UK time), and queues each
    Short's question comment for when it is public (a private video can't take comments)."""
    results, rows = [], []
    queue = pending_comments()
    times = short_publish_times(len(shorts), now, [from_iso(p["publish_at"]) for p in queue if p.get("publish_at")])
    for k, sh in enumerate(shorts):
        when = when_iso(times[k])
        t = f"{sh['title']} #shorts"
        # the famous name lives in the description, hashtag and tags (not at the start of the title)
        try:
            svid, sst = yt_upload(tok, sh["path"], t, short_description(sh, sh["credits"], doc_vid),
                                  [sh["topic"], "dark history", "history shorts", "true story",
                                   sh["style"].replace("_", " ")], publish_at=when, synthetic=bool(sh.get("ai")))
            results.append(("short", t, sst, svid))
            rows.append({"date": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                         "style": sh["style"], "topic": sh["topic"], "wikipedia": sh["wikipedia"],
                         "title": sh["title"], "video": f"https://youtu.be/{svid}"})
            queue.append({"video": svid, "question": sh.get("comment_question") or
                          "What do you think really happened? Tell me below.", "publish_at": when, "tries": 0})
            log(f"Short '{sh['title']}' goes public {when} "
                f"({(times[k] + dt.timedelta(hours=uk_offset(times[k]))).strftime('%H:%M')} UK time)")
        except Exception as e:
            why = ""
            if isinstance(e, urllib.error.HTTPError):  # YouTube's own reason
                try:
                    why = f" {e.read()[:300]!r}"
                except Exception:
                    pass
            log(f"Short upload failed: {e}{why}")
    save_pending(queue)
    return results, rows


def post_due_comments(tok=None, now=None):
    """Posts the channel's question under every Short that has gone public since the last run (each run,
    backups too, so a comment comes within a few hours of the Short going public). Returns the number posted."""
    now = now or dt.datetime.now(dt.timezone.utc)
    items = pending_comments()
    due = [p for p in items if from_iso(p.get("publish_at") or "2000-01-01T00:00:00Z") <= now - dt.timedelta(minutes=2)]
    if not due:
        return 0
    tok = tok or yt_token()
    if not CHANNEL_ID["id"]:
        CHANNEL_ID["id"] = http(f"{YT}/channels?part=id&mine=true",
                                headers={"Authorization": f"Bearer {tok}"})["items"][0]["id"]
    keep, done = [], 0
    for p in items:
        if p not in due:
            keep.append(p)
        elif post_question(tok, p["video"], p.get("question")):
            done += 1
        elif int(p.get("tries") or 0) < 3:  # e.g. not public yet: tried again by the next runs
            keep.append(dict(p, tries=int(p.get("tries") or 0) + 1))
    save_pending(keep)
    log(f"Question comments posted under {done} Short(s); {len(keep)} waiting")
    return done


YT = "https://www.googleapis.com/youtube/v3"


def fix_old_languages(tok, limit=None):
    """Old uploads told YouTube their audio was Urdu although the voice is English: sets the language of up to
    `limit` of them per run to the narration language (each change costs 50 of the 10,000 daily YouTube API
    units; an upload costs 1,600, so 20 a day fit beside the day's videos). Only title / description / tags /
    category / language are sent back - unchanged except the language. Returns the number changed."""
    limit = int(os.getenv("LANG_FIX_PER_RUN") or 20) if limit is None else limit
    if limit <= 0:
        return 0
    h = {"Authorization": f"Bearer {tok}"}
    up = http(f"{YT}/channels?part=contentDetails&mine=true", headers=h)["items"][0]["contentDetails"][
        "relatedPlaylists"]["uploads"]
    ids, page = [], ""
    while len(ids) < 1000:
        r = http(f"{YT}/playlistItems?part=contentDetails&maxResults=50&playlistId={up}"
                 + (f"&pageToken={page}" if page else ""), headers=h)
        ids += [i["contentDetails"]["videoId"] for i in r.get("items", [])]
        page = r.get("nextPageToken")
        if not page:
            break
    fixed, left = 0, 0
    for k in range(0, len(ids), 50):
        for v in http(f"{YT}/videos?part=snippet&id={','.join(ids[k:k + 50])}", headers=h).get("items", []):
            sn = v.get("snippet", {})
            if (sn.get("defaultAudioLanguage") or "").split("-")[0] == LANG:
                continue
            if fixed >= limit:
                left += 1
                continue
            body = {"id": v["id"], "snippet": {"title": sn["title"], "description": sn.get("description", ""),
                                               "tags": sn.get("tags", []), "categoryId": sn.get("categoryId", "27"),
                                               "defaultLanguage": "en", "defaultAudioLanguage": LANG}}
            try:
                http(f"{YT}/videos?part=snippet", body, headers=h, method="PUT")
                fixed += 1
            except urllib.error.HTTPError as e:
                log(f"Language fix stopped at '{sn['title'][:50]}': HTTP {e.code} {e.read()[:160]!r}")
                return fixed
    log(f"Old videos' audio language set to '{LANG}': {fixed} changed, {left} left for the next runs")
    return fixed


def save_logs(results, short_rows):
    import csv
    if results:
        with open(DATA / "upload_log.csv", "a", encoding="utf-8") as f:
            for kind, t, st, vid in results:
                f.write(f"{dt.datetime.now(dt.timezone.utc).isoformat()},{kind},\"{t}\",{st},https://youtu.be/{vid}\n")
    if short_rows:  # Shorts topics: never again within 6 months
        sf = DATA / "shorts_log.csv"
        new = not sf.exists()
        with open(sf, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=SHORTS_LOG_FIELDS)
            if new:
                w.writeheader()
            w.writerows(short_rows)


def clean_work(work, keep):
    import shutil
    for p in work.iterdir():
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.name not in keep:
            p.unlink(missing_ok=True)


def shorts_only_day(a):
    """Days without a documentary (not in LONG_DAYS): the day's 3 Shorts only."""
    log(f"Shorts-only day - documentaries are made on {', '.join(DAY_NAMES[i] for i in sorted(long_days()))}")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M")
    work = OUT / f"{stamp}-shorts"
    work.mkdir(parents=True, exist_ok=True)
    pick_music(240, work, stamp)  # music bed + hit for the Shorts (made by the documentary on other days)
    make_hit(work / "hit.wav")
    if not a.offline:  # Sundays: what worked on similar channels + on ours -> this week's Shorts
        try:
            weekly_shorts_study()
        except Exception as e:
            log(f"Weekly Shorts study skipped: {str(e)[:300]}")
    try:  # the topic promised for the next documentary stays reserved for it
        nxt = json.loads((DATA / "next_topic.json").read_text(encoding="utf-8"))
    except Exception:
        nxt = {}
    shorts = make_daily_shorts({"topic": "", "wikipedia": "", "next": nxt}, work, a.offline)
    if not shorts and not a.offline:
        raise RuntimeError("no Short could be made today")
    if shorts:
        preview([grab(s["path"], 4, work / f"pvs{n}.jpg") for n, s in enumerate(shorts)],
                DATA / "previews" / "latest.jpg")
    log(f"Shorts ready: {len(shorts)}")
    results, short_rows = [], []
    if shorts and not (a.offline or a.no_upload):
        tok = yt_token()
        results, short_rows = upload_shorts(tok, shorts, latest_documentary())
        try:
            fix_old_languages(tok)
        except Exception as e:
            log(f"Language fix of old videos skipped: {str(e)[:200]}")
    save_logs(results, short_rows)
    clean_work(work, {s["path"].name for s in shorts})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--script")
    a = ap.parse_args()
    DATA.mkdir(exist_ok=True)
    if not (a.offline or a.no_upload or a.script):  # Shorts that went public since the last run get their question
        try:
            post_due_comments()
        except Exception as e:
            log(f"Question comments skipped: {str(e)[:200]}")
    make = (os.getenv("MAKE") or "auto").strip().lower()  # manual runs: "long" / "shorts" / "auto" (schedule)
    long_day = bool(a.script) or make == "long" or (make != "shorts" and long_video_day())
    log_f = DATA / "upload_log.csv"
    marker = ",long," if long_day else ",short,"
    if (os.getenv("RUN_EVENT") == "schedule" and not (a.no_upload or a.offline or a.script) and log_f.exists()
            and already_done(log_f.read_text(encoding="utf-8").splitlines(), marker, 13)):
        log(f"Today's {'documentary' if long_day else 'Shorts'} already uploaded - this backup run has nothing to do")
        return
    if not long_day:
        return shorts_only_day(a)

    story = json.loads(Path(a.script).read_text(encoding="utf-8")) if a.script else None
    if not story:
        for attempt in range(3):
            try:
                story = write_story(LONG_MINUTES)
                break
            except Exception as e:
                log(f"Story attempt {attempt + 1} failed: {e}")
        if not story:
            raise RuntimeError("Could not write a story")
    story = normalize_outline(story)
    story["scenes"] = [dict(s, chapter=int(s.get("chapter") or 0)) for s in scene_list(story)]

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M")
    work = OUT / f"{stamp}-{slugify(story['topic'])}"
    work.mkdir(parents=True, exist_ok=True)
    (work / "story.json").write_text(json.dumps(story, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

    global SETTING
    SETTING = (story.get("setting") or "").strip()[:300]
    long_v, clean_v, credits, starts, durs, total = render_long(story, work, a.offline)
    srt = make_srt(story["scenes"], starts, durs, work / "captions.srt")
    thumb = thumbnail(story, work, a.offline)
    if not a.offline:  # only when a documentary day is the study day (normally Sunday is a Shorts-only day)
        try:
            weekly_shorts_study()
        except Exception as e:
            log(f"Weekly Shorts study skipped: {str(e)[:300]}")
    shorts = make_daily_shorts(story, work, a.offline)  # own stories, not cut from the documentary

    frames = [grab(long_v, total * f, work / f"pv{n}.jpg") for n, f in enumerate((0.05, 0.3, 0.55, 0.8))]
    frames += [grab(s["path"], 4, work / f"pvs{n}.jpg") for n, s in enumerate(shorts)] + [thumb]
    preview(frames, DATA / "previews" / "latest.jpg")
    log(f"Long video ready: {total / 60:.1f} min, {len(shorts)} shorts")

    results, short_rows = [], []
    if not (a.offline or a.no_upload):
        tok = yt_token()
        priv = long_privacy()
        if priv != PRIVACY:
            log(f"Documentary uploaded as {priv.upper()} today (owner checks it first); Shorts stay {PRIVACY}")
        vid, st = yt_upload(tok, long_v, story["title"], description(story, credits, chapter_lines(story, starts)),
                            story.get("tags", []), thumb=thumb, privacy=priv)
        results.append(("long", story["title"], st, vid))
        if (os.getenv("UPLOAD_CAPTIONS") or "on") != "off":
            yt_captions(tok, vid, srt)
        add_to_series(tok, vid, story.get("series"))
        post_question(tok, vid, story.get("comment_question"))
        more, short_rows = upload_shorts(tok, shorts, vid)
        results += more
        try:
            fix_old_languages(tok)
        except Exception as e:
            log(f"Language fix of old videos skipped: {str(e)[:200]}")

    if results:  # a --no-upload test run does not use up the topic
        import csv
        fields = ["date", "topic", "wikipedia", "kind", "title", "angle", "video", "series", "thumb_text"]
        rows = topic_log()
        rows.append({"date": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                     "topic": story["topic"].strip(), "wikipedia": story.get("wikipedia", ""),
                     "kind": story.get("kind", "trending"), "title": story["title"],
                     "angle": text(story.get("angle"))[:200], "video": f"https://youtu.be/{results[0][3]}",
                     "series": story.get("series", ""), "thumb_text": story.get("thumbnail_text", "")})
        with open(DATA / "topics_log.csv", "w", encoding="utf-8", newline="") as f:  # rewritten: header may grow
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        # the promise made at the end of this video decides the next topic; no promise -> none kept
        if story.get("next"):
            (DATA / "next_topic.json").write_text(json.dumps(story["next"], ensure_ascii=False, default=str),
                                                  encoding="utf-8")
        else:
            (DATA / "next_topic.json").unlink(missing_ok=True)
    save_logs(results, short_rows)
    clean_work(work, {"long.mp4", "thumb.jpg", "story.json", "captions.srt"} | {s["path"].name for s in shorts})


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FAILED: {e}")
        sys.exit(1)
