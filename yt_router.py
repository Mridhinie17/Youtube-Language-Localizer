import os
import re
import sys
import wave
import json
import httpx
import glob
import tempfile
import subprocess
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from youtube_transcript_api import YouTubeTranscriptApi
from youtube_transcript_api._errors import (
    TranscriptsDisabled, NoTranscriptFound, VideoUnavailable
)
import requests
from dotenv import load_dotenv
load_dotenv()

router = APIRouter()

YOUTUBE_API_KEY    = os.getenv("YOUTUBE_API_KEY", "")
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"

# ── Search constants ───────────────────────────────────────────────────────

NON_EDU_CATEGORIES = {
    "1", "2", "10", "17", "19", "20", "22", "23", "24", "29"
}

NON_EDU_KEYWORDS = [
    "vlog", "prank", "challenge", "reaction", "unboxing",
    "storytime", "mukbang", "shorts", "tiktok", "funny",
    "try not to", "i tried", "i spent", "buying every",
    "most expensive", "cheapest", "beef", "drama",
]

EDU_KEYWORDS = [
    "tutorial", "explained", "explanation", "how to", "learn",
    "course", "lecture", "lesson", "guide", "science", "history",
    "mathematics", "physics", "chemistry", "biology", "education",
    "study", "class", "training", "introduction to", "basics of",
    "understanding", "deep dive", "101", "fundamentals", "theory",
    "analysis", "research", "documentary", "ted", "mit", "nptel",
    "crash course", "khan", "kurzgesagt", "veritasium", "3blue1brown",
    "minutephysics", "vsauce", "numberphile",
]

EDU_CHANNELS = [
    "ted", "mit", "nptel", "khan academy", "crash course",
    "kurzgesagt", "veritasium", "3blue1brown", "minutephysics",
    "vsauce", "numberphile", "computerphile", "sentdex",
]

# ── Vosk models — loaded once, reused ─────────────────────────────────────
# Cached so second request is instant
_vosk_models: dict = {}

def _get_vosk_model(lang_code: str):
    """
    Load and cache Vosk model per language.
    English: vosk-model-small-en-us-0.15  (~40MB, fast)
    Hindi:   vosk-model-small-hi-0.22     (~40MB, fast)
    Vosk auto-downloads models on first use.
    """
    if lang_code not in _vosk_models:
        # pyrefly: ignore [missing-import]
        from vosk import Model
        if lang_code == "hi":
            print(f"[ASR] Loading Vosk Hindi model...", file=sys.stderr)
            _vosk_models["hi"] = Model(model_name="vosk-model-small-hi-0.22")
        else:
            print(f"[ASR] Loading Vosk English model...", file=sys.stderr)
            _vosk_models["en"] = Model(model_name="vosk-model-small-en-us-0.15")
    return _vosk_models[lang_code]


# ── Search helpers ─────────────────────────────────────────────────────────

def _parse_duration(iso: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    return int(m.group(1) or 0)*3600 + int(m.group(2) or 0)*60 + int(m.group(3) or 0)


def _is_educational(item) -> bool:
    snippet     = item.get("snippet", {})
    category_id = snippet.get("categoryId", "")
    title       = snippet.get("title", "").lower()
    if category_id in NON_EDU_CATEGORIES:
        return False
    if any(kw in title for kw in NON_EDU_KEYWORDS):
        return False
    return True


def _is_en_or_hi(item) -> bool:
    lang = item.get("snippet", {}).get("defaultAudioLanguage", "")
    return lang.startswith("en") or lang.startswith("hi") or lang == ""


def _edu_score(item) -> float:
    s           = item.get("statistics", {})
    snippet     = item.get("snippet", {})
    title       = snippet.get("title", "").lower()
    description = snippet.get("description", "").lower()
    channel     = snippet.get("channelTitle", "").lower()
    category_id = snippet.get("categoryId", "")
    combined    = title + " " + description + " " + channel

    views    = int(s.get("viewCount",    0))
    likes    = int(s.get("likeCount",    0))
    comments = int(s.get("commentCount", 0))

    if views == 0:
        return 0

    engagement     = (likes * 2 + comments * 3) / views
    duration       = _parse_duration(
        item.get("contentDetails", {}).get("duration", "PT0S")
    )
    duration_bonus = min(duration / 600, 3.0)
    edu_bonus      = sum(1 for kw in EDU_KEYWORDS if kw in combined) * 0.5
    category_bonus = 5.0 if category_id == "27" else 0.0
    channel_bonus  = 3.0 if any(ch in channel for ch in EDU_CHANNELS) else 0.0
    viral_penalty  = -2.0 if views > 50_000_000 else 0.0

    return (
        views * 0.0000001
        + engagement * 500_000
        + duration_bonus
        + edu_bonus
        + category_bonus
        + channel_bonus
        + viral_penalty
    )


# ── Search endpoint ────────────────────────────────────────────────────────

@router.get("/search")
async def search_videos(topic: str = Query(..., min_length=1)):
    educational_query = f"{topic} tutorial explained lecture course"

    async with httpx.AsyncClient(timeout=30) as client:
        all_items = []

        for lang_code in ["en", "hi"]:
            r1 = await client.get(YOUTUBE_SEARCH_URL, params={
                "part":              "snippet",
                "q":                 educational_query,
                "type":              "video",
                "maxResults":        15,
                "relevanceLanguage": lang_code,
                "videoCategoryId":   "27",
                "key":               YOUTUBE_API_KEY,
            })
            if r1.status_code == 200:
                all_items += r1.json().get("items", [])

            r2 = await client.get(YOUTUBE_SEARCH_URL, params={
                "part":              "snippet",
                "q":                 educational_query,
                "type":              "video",
                "maxResults":        10,
                "relevanceLanguage": lang_code,
                "key":               YOUTUBE_API_KEY,
            })
            if r2.status_code == 200:
                all_items += r2.json().get("items", [])

        if not all_items:
            raise HTTPException(status_code=404, detail="No videos found")

        seen, unique = set(), []
        for item in all_items:
            vid = item["id"]["videoId"]
            if vid not in seen:
                seen.add(vid)
                unique.append(item)

        video_ids = [i["id"]["videoId"] for i in unique]

        stats_resp = await client.get(YOUTUBE_VIDEOS_URL, params={
            "part": "statistics,snippet,contentDetails",
            "id":   ",".join(video_ids),
            "key":  YOUTUBE_API_KEY,
        })
        stats_resp.raise_for_status()
        stats_items = stats_resp.json().get("items", [])

    filtered = [
        i for i in stats_items
        if _is_educational(i)
        and _is_en_or_hi(i)
        and _parse_duration(
            i.get("contentDetails", {}).get("duration", "PT0S")
        ) >= 180
    ]

    if not filtered:
        filtered = [i for i in stats_items if _is_en_or_hi(i)]

    if not filtered:
        raise HTTPException(status_code=404, detail="No suitable videos found")

    best    = sorted(filtered, key=_edu_score, reverse=True)[0]
    stats   = best.get("statistics", {})
    snippet = best.get("snippet", {})

    return JSONResponse({
        "videoId":      best["id"],
        "title":        snippet.get("title", ""),
        "channelTitle": snippet.get("channelTitle", ""),
        "thumbnail":    snippet.get("thumbnails", {}).get("high", {}).get("url", ""),
        "viewCount":    int(stats.get("viewCount",   0)),
        "likeCount":    int(stats.get("likeCount",   0)),
        "commentCount": int(stats.get("commentCount",0)),
        "videoLang":    snippet.get("defaultAudioLanguage", "en"),
    })


# ── Caption helpers ────────────────────────────────────────────────────────

def _fmt(captions) -> list[dict]:
    result = []
    for c in captions:
        if isinstance(c, dict):
            result.append({
                "text":     c["text"],
                "start":    c["start"],
                "duration": c["duration"],
            })
        else:
            result.append({
                "text":     c.text,
                "start":    c.start,
                "duration": c.duration,
            })
    return result


def _make_ytt_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    return session


def _translate_batch_google(texts: list[str], target_lang: str) -> list[str]:
    if not texts:
        return texts

    translated = list(texts)
    batch_size = 100

    for start_idx in range(0, len(texts), batch_size):
        batch  = texts[start_idx: start_idx + batch_size]
        joined = "\n||||\n".join(batch)
        try:
            url = (
                "https://translate.googleapis.com/translate_a/single"
                f"?client=gtx&sl=auto&tl={target_lang}&dt=t"
                f"&q={requests.utils.quote(joined)}"
            )
            resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            raw    = resp.json()
            merged = "".join(part[0] for part in raw[0] if part[0])
            parts  = merged.split("\n||||\n")
            for i, part in enumerate(parts):
                if i < len(batch):
                    translated[start_idx + i] = part.strip() or batch[i]
        except Exception:
            pass

    return translated


def _translate_captions(captions: list[dict], target_lang: str) -> list[dict]:
    texts      = [c["text"] for c in captions]
    translated = _translate_batch_google(texts, target_lang)
    return [
        {"text": t, "start": c["start"], "duration": c["duration"]}
        for c, t in zip(captions, translated)
    ]


# ── yt-dlp VTT ────────────────────────────────────────────────────────────

def _ytdlp_get_subtitles(video_id: str, lang: str) -> list[dict] | None:
    url          = f"https://www.youtube.com/watch?v={video_id}"
    langs_to_try = [lang, "en"] if lang == "hi" else ["en"]

    with tempfile.TemporaryDirectory() as tmpdir:
        for try_lang in langs_to_try:
            cmd = [
                "yt-dlp",
                "--skip-download",
                "--write-auto-sub",
                "--write-sub",
                "--sub-lang",   try_lang,
                "--sub-format", "vtt",
                "--output",     os.path.join(tmpdir, "sub"),
                "--no-playlist",
                "--quiet",
                url,
            ]
            subprocess.run(cmd, capture_output=True, text=True, timeout=60)

            matches = glob.glob(os.path.join(tmpdir, "sub*.vtt"))
            if not matches:
                continue

            captions = _parse_vtt(matches[0])
            if not captions:
                continue

            if lang == "hi" and try_lang == "en":
                captions = _translate_captions(captions, "hi")

            return captions

    return None


def _parse_vtt(path: str) -> list[dict]:
    captions = []
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()

        blocks = re.split(r"\n\n+", content.strip())
        for block in blocks:
            lines = block.strip().splitlines()
            for i, line in enumerate(lines):
                m = re.match(
                    r"(\d{1,2}:\d{2}:\d{2}[\.,]\d{3})\s*-->\s*"
                    r"(\d{1,2}:\d{2}:\d{2}[\.,]\d{3})",
                    line,
                )
                if m:
                    start = _vtt_time_to_sec(m.group(1))
                    end   = _vtt_time_to_sec(m.group(2))
                    text  = " ".join(
                        re.sub(r"<[^>]+>", "", l).strip()
                        for l in lines[i + 1:] if l.strip()
                    )
                    if text and (not captions or captions[-1]["text"] != text):
                        captions.append({
                            "text":     text,
                            "start":    start,
                            "duration": max(end - start, 1.0),
                        })
                    break
    except Exception:
        pass
    return captions


def _vtt_time_to_sec(ts: str) -> float:
    ts    = ts.replace(",", ".")
    parts = ts.split(":")
    return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])


# ── Audio download ─────────────────────────────────────────────────────────

def _download_audio(video_id: str, out_path: str):
    cmd = [
        "yt-dlp", "-x",
        "--audio-format", "mp3",
        "--audio-quality", "5",        # SPEED FIX: quality 5 not 0 — smaller file, faster
        "--output",        out_path,
        "--no-playlist",
        "--quiet",
        f"https://www.youtube.com/watch?v={video_id}",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(f"Audio download failed: {result.stderr}")


# ── Vosk transcription ─────────────────────────────────────────────────────

def _detect_audio_language(video_id: str) -> str:
    """
    Quick language detection: download first 30 seconds only,
    try Hindi Vosk model, if it gets words assume Hindi, else English.
    Falls back to English if detection fails.
    """
    try:
        from vosk import KaldiRecognizer
        with tempfile.TemporaryDirectory() as tmpdir:
            clip_mp3 = os.path.join(tmpdir, "clip.mp3")
            clip_wav = os.path.join(tmpdir, "clip.wav")

            # Download only first 30 seconds for detection
            cmd = [
                "yt-dlp", "-x",
                "--audio-format", "mp3",
                "--audio-quality", "9",       # lowest quality, fastest download
                "--postprocessor-args", "-t 30",  # first 30 seconds only
                "--output", clip_mp3,
                "--no-playlist", "--quiet",
                f"https://www.youtube.com/watch?v={video_id}",
            ]
            subprocess.run(cmd, capture_output=True, timeout=30)

            if not os.path.exists(clip_mp3):
                return "en"

            subprocess.run([
                "ffmpeg", "-i", clip_mp3,
                "-ar", "16000", "-ac", "1", "-f", "wav",
                "-y", clip_wav, "-loglevel", "quiet"
            ], timeout=15)

            hi_model = _get_vosk_model("hi")
            rec = KaldiRecognizer(hi_model, 16000)

            word_count = 0
            with wave.open(clip_wav, "rb") as wf:
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    if rec.AcceptWaveform(data):
                        r = json.loads(rec.Result())
                        word_count += len(r.get("result", []))

            return "hi" if word_count > 3 else "en"
    except Exception:
        return "en"


def _vosk_transcribe(video_id: str, target_lang: str) -> list[dict]:
    """
    Full Vosk pipeline with these speed improvements:
    1. Model cached after first load
    2. Auto-detects audio language to pick correct model
    3. Transcribes in native language → translates if needed
    4. Lower audio quality for faster download
    5. Larger frame chunks (8000 vs 4000) for faster processing
    """
    from vosk import KaldiRecognizer

    print(f"[ASR] Starting Vosk transcription for {video_id}", file=sys.stderr)

    with tempfile.TemporaryDirectory() as tmpdir:
        mp3_path = os.path.join(tmpdir, "audio.mp3")
        wav_path = os.path.join(tmpdir, "audio.wav")

        # ── Download ──────────────────────────────────────────────────
        print("[ASR] Downloading audio...", file=sys.stderr)
        _download_audio(video_id, mp3_path)

        # ── Convert to 16kHz mono WAV ─────────────────────────────────
        print("[ASR] Converting to WAV...", file=sys.stderr)
        subprocess.run([
            "ffmpeg", "-i", mp3_path,
            "-ar", "16000",
            "-ac", "1",
            "-f",  "wav",
            "-y",  wav_path,
            "-loglevel", "quiet"
        ], check=True, timeout=120)

        # ── Detect spoken language ─────────────────────────────────────
        # Use video_lang hint if available, detect from audio as fallback
        # We do this so Hindi videos use Hindi model → much better accuracy
        print("[ASR] Detecting audio language...", file=sys.stderr)
        spoken_lang = _detect_audio_language(video_id)
        print(f"[ASR] Detected language: {spoken_lang}", file=sys.stderr)

        # ── Load correct model ─────────────────────────────────────────
        model = _get_vosk_model(spoken_lang)
        rec   = KaldiRecognizer(model, 16000)
        rec.SetWords(True)

        # ── Transcribe ─────────────────────────────────────────────────
        print("[ASR] Transcribing...", file=sys.stderr)
        all_words = []

        with wave.open(wav_path, "rb") as wf:
            while True:
                # SPEED FIX: 8000 frames per chunk instead of 4000
                data = wf.readframes(8000)
                if not data:
                    break
                if rec.AcceptWaveform(data):
                    r     = json.loads(rec.Result())
                    words = r.get("result", [])
                    all_words.extend(words)

            # Flush remaining
            final = json.loads(rec.FinalResult())
            all_words.extend(final.get("result", []))

        print(f"[ASR] Vosk got {len(all_words)} words", file=sys.stderr)

        if not all_words:
            raise RuntimeError("Vosk found no speech in the audio")

        # ── Group words into caption segments (~10 words each) ─────────
        chunk_size = 10
        captions   = []
        for i in range(0, len(all_words), chunk_size):
            chunk = all_words[i: i + chunk_size]
            text  = " ".join(w["word"] for w in chunk)
            start = chunk[0]["start"]
            end   = chunk[-1]["end"]
            captions.append({
                "text":     text,
                "start":    round(start, 2),
                "duration": round(max(end - start, 1.0), 2),
            })

        print(f"[ASR] {len(captions)} caption segments (spoken: {spoken_lang}, target: {target_lang})", file=sys.stderr)

        # ── Translate if spoken language differs from target ───────────
        # Cases:
        #   spoken=en, target=en → no translation needed
        #   spoken=en, target=hi → translate en→hi
        #   spoken=hi, target=hi → no translation needed
        #   spoken=hi, target=en → translate hi→en
        if spoken_lang != target_lang:
            print(f"[ASR] Translating {spoken_lang}→{target_lang}...", file=sys.stderr)
            captions = _translate_captions(captions, target_lang)
        else:
            print(f"[ASR] No translation needed ({spoken_lang}={target_lang})", file=sys.stderr)

        return captions


# ── Transcript endpoint ────────────────────────────────────────────────────

@router.get("/transcript")
async def get_transcript(
    video_id:   str = Query(...),
    lang:       str = Query("en", pattern="^(en|hi)$"),
    video_lang: str = Query("en"),
):
    print(f"\n=== TRANSCRIPT REQUEST ===", file=sys.stderr)
    print(f"video_id={video_id} lang={lang} video_lang={video_lang}", file=sys.stderr)

    # ── STEP 1: YouTube transcript API ────────────────────────────────
    try:
        ytt             = YouTubeTranscriptApi(http_client=_make_ytt_session())
        transcript_list = ytt.list(video_id)
        print("STEP1: transcript_list OK", file=sys.stderr)

        # Try English captions
        try:
            caps = transcript_list.find_transcript(["en"]).fetch()
            if lang == "en":
                print(f"STEP1: native EN ok ({len(caps)} segs)", file=sys.stderr)
                return JSONResponse({"captions": _fmt(caps), "source": "yt_native_en"})
            else:
                captions = _translate_captions(_fmt(caps), "hi")
                print(f"STEP1: EN→HI ok ({len(captions)} segs)", file=sys.stderr)
                return JSONResponse({"captions": captions, "source": "translated_en_to_hi"})
        except Exception as e:
            print(f"STEP1: EN captions failed: {e}", file=sys.stderr)

        # Try Hindi captions
        try:
            caps = transcript_list.find_transcript(["hi"]).fetch()
            if lang == "hi":
                print(f"STEP1: native HI ok ({len(caps)} segs)", file=sys.stderr)
                return JSONResponse({"captions": _fmt(caps), "source": "yt_native_hi"})
            else:
                captions = _translate_captions(_fmt(caps), "en")
                print(f"STEP1: HI→EN ok ({len(captions)} segs)", file=sys.stderr)
                return JSONResponse({"captions": captions, "source": "translated_hi_to_en"})
        except Exception as e:
            print(f"STEP1: HI captions failed: {e}", file=sys.stderr)

        # Try any available transcript → translate
        try:
            for t in transcript_list:
                try:
                    caps     = t.fetch()
                    captions = _translate_captions(_fmt(caps), lang)
                    print(f"STEP1: fallback any ok ({len(captions)} segs)", file=sys.stderr)
                    return JSONResponse({"captions": captions, "source": "translated_any"})
                except Exception:
                    continue
        except Exception as e:
            print(f"STEP1: fallback loop failed: {e}", file=sys.stderr)

    except (TranscriptsDisabled, NoTranscriptFound, VideoUnavailable) as e:
        print(f"STEP1: known YT error: {e}", file=sys.stderr)
    except Exception as e:
        print(f"STEP1: outer exception: {e}", file=sys.stderr)

    # ── STEP 2: yt-dlp VTT ────────────────────────────────────────────
    print("STEP2: trying yt-dlp VTT...", file=sys.stderr)
    try:
        captions = _ytdlp_get_subtitles(video_id, lang)
        if captions:
            print(f"STEP2: yt-dlp ok ({len(captions)} segs)", file=sys.stderr)
            return JSONResponse({"captions": captions, "source": "ytdlp_vtt"})
        print("STEP2: yt-dlp returned empty", file=sys.stderr)
    except Exception as e:
        print(f"STEP2: yt-dlp failed: {e}", file=sys.stderr)

    # ── STEP 3: Vosk local audio transcription ─────────────────────────
    print("STEP3: falling back to Vosk transcription", file=sys.stderr)
    try:
        captions = _vosk_transcribe(video_id, target_lang=lang)
        return JSONResponse({"captions": captions, "source": "vosk_local"})
    except Exception as e:
        print(f"STEP3: Vosk failed: {e}", file=sys.stderr)
        raise HTTPException(
            status_code=500,
            detail=f"All caption methods failed. Error: {str(e)}"
        )


# ── Test endpoint ──────────────────────────────────────────────────────────

@router.get("/test-vosk")
async def test_vosk(
    video_id: str = Query(...),
    lang:     str = Query("en"),
):
    """Force Vosk on any video — bypasses all YouTube caption steps."""
    try:
        captions = _vosk_transcribe(video_id, target_lang=lang)
        return JSONResponse({
            "status":   "success",
            "segments": len(captions),
            "preview":  captions[:5],
            "source":   "vosk_local",
        })
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))