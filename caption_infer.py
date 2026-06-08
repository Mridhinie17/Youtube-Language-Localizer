"""
Audio-to-caption pipeline using Groq Whisper API.
Called only when YouTube captions and yt-dlp VTT both fail.
No llvmlite, no torch, no local model needed.
"""

import os
import sys
import subprocess
import tempfile

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")


def _compress_audio(input_path: str, output_path: str):
    """
    Compress audio to 64kbps mono 16kHz mp3.
    Groq has a 25MB limit — compression ensures even long videos fit.
    """
    cmd = [
        "ffmpeg", "-i", input_path,
        "-b:a",  "64k",
        "-ar",   "16000",
        "-ac",   "1",
        "-y",    output_path,
        "-loglevel", "quiet",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg compression failed: {result.stderr}")


def _download_audio(video_id: str, out_path: str):
    """Download only audio track via yt-dlp."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = [
        "yt-dlp",
        "-x",
        "--audio-format", "mp3",
        "--audio-quality", "0",
        "--output",        out_path,
        "--no-playlist",
        "--quiet",
        url,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(f"yt-dlp audio download failed: {result.stderr}")


def _split_audio_chunks(audio_path: str, tmpdir: str, chunk_minutes: int = 10) -> list[str]:
    """
    Split audio into chunks using ffmpeg.
    Groq processes faster on smaller files; 10min chunks work well.
    Returns list of chunk file paths.
    """
    chunk_sec = chunk_minutes * 60
    chunks = []
    i = 0

    while True:
        chunk_path = os.path.join(tmpdir, f"chunk_{i:03d}.mp3")
        cmd = [
            "ffmpeg",
            "-i",    audio_path,
            "-ss",   str(i * chunk_sec),
            "-t",    str(chunk_sec),
            "-c",    "copy",
            "-y",    chunk_path,
            "-loglevel", "quiet",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)

        # If output file is empty or missing, we've passed the end
        if result.returncode != 0 or not os.path.exists(chunk_path):
            break
        if os.path.getsize(chunk_path) < 1000:   # < 1KB = empty chunk
            os.remove(chunk_path)
            break

        chunks.append((chunk_path, i * chunk_sec))   # (path, start_offset_seconds)
        i += 1

    return chunks


def _transcribe_chunk_groq(audio_path: str, time_offset: float) -> list[dict]:
    """
    Send one audio chunk to Groq Whisper API.
    Returns list of {text, start, duration} with timestamps offset correctly.
    """
    try:
        import groq as groq_sdk
    except ImportError:
        raise RuntimeError("groq package not installed. Run: pip install groq")

    if not GROQ_API_KEY:
        raise RuntimeError(
            "GROQ_API_KEY not set in .env. "
            "Get a free key at https://console.groq.com"
        )

    client = groq_sdk.Groq(api_key=GROQ_API_KEY)

    with open(audio_path, "rb") as f:
        response = client.audio.transcriptions.create(
            file=f,
            model="whisper-large-v3",
            response_format="verbose_json",
            timestamp_granularities=["segment"],
        )

    segments = getattr(response, "segments", None) or []
    captions = []

    for seg in segments:
        # seg can be dict or object depending on groq SDK version
        if isinstance(seg, dict):
            text  = seg.get("text",  "").strip()
            start = seg.get("start", 0.0)
            end   = seg.get("end",   start + 3.0)
        else:
            text  = getattr(seg, "text",  "").strip()
            start = getattr(seg, "start", 0.0)
            end   = getattr(seg, "end",   start + 3.0)

        if not text:
            continue

        captions.append({
            "text":     text,
            "start":    round(time_offset + start, 2),
            "duration": round(end - start, 2),
        })

    return captions


def transcribe_video(video_id: str, target_lang: str = "en") -> list[dict]:
    """
    Full pipeline:
      1. Download audio via yt-dlp
      2. Compress with ffmpeg
      3. Split into 10-min chunks
      4. Transcribe each chunk via Groq Whisper
      5. Merge all segments
      6. Translate to Hindi if needed
    Returns list of {text, start, duration} dicts.
    """
    print(f"[ASR] Starting audio transcription for {video_id}", file=sys.stderr)

    with tempfile.TemporaryDirectory() as tmpdir:

        # Step 1 — Download
        raw_audio = os.path.join(tmpdir, "audio_raw.mp3")
        print(f"[ASR] Downloading audio...", file=sys.stderr)
        _download_audio(video_id, raw_audio)

        # Step 2 — Compress
        compressed = os.path.join(tmpdir, "audio.mp3")
        print(f"[ASR] Compressing audio...", file=sys.stderr)
        _compress_audio(raw_audio, compressed)

        # Step 3 — Split into chunks
        print(f"[ASR] Splitting into chunks...", file=sys.stderr)
        chunks = _split_audio_chunks(compressed, tmpdir, chunk_minutes=10)

        if not chunks:
            # File short enough to send directly
            chunks = [(compressed, 0.0)]

        print(f"[ASR] {len(chunks)} chunk(s) to transcribe", file=sys.stderr)

        # Step 4 — Transcribe each chunk
        all_captions = []
        for chunk_path, time_offset in chunks:
            print(f"[ASR] Transcribing chunk at {time_offset}s...", file=sys.stderr)
            try:
                chunk_captions = _transcribe_chunk_groq(chunk_path, time_offset)
                all_captions.extend(chunk_captions)
                print(f"[ASR] Got {len(chunk_captions)} segments", file=sys.stderr)
            except Exception as e:
                print(f"[ASR] Chunk failed: {e}", file=sys.stderr)
                continue

    if not all_captions:
        raise RuntimeError("Whisper found no speech in the audio")

    # Step 5 — Translate if Hindi requested
    if target_lang == "hi":
        from yt_router import _translate_captions
        print(f"[ASR] Translating {len(all_captions)} segments to Hindi...", file=sys.stderr)
        all_captions = _translate_captions(all_captions, "hi")

    print(f"[ASR] Done. Total segments: {len(all_captions)}", file=sys.stderr)
    return all_captions