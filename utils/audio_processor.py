
import logging
import os
import re
import shutil

_WINDOWS_FFMPEG_DIR = r"C:\ffmpeg\bin"
_FFMPEG_DIR = (
    _WINDOWS_FFMPEG_DIR
    if os.name == "nt" and os.path.isdir(_WINDOWS_FFMPEG_DIR)
    else None
)

if _FFMPEG_DIR and _FFMPEG_DIR not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _FFMPEG_DIR + os.pathsep + os.environ.get("PATH", "")

import yt_dlp
from pydub import AudioSegment

_ffmpeg_exe = shutil.which("ffmpeg")
if _ffmpeg_exe:
    AudioSegment.converter = _ffmpeg_exe

DOWNLOAD_DIR = 'downloades'
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

_logger = logging.getLogger(__name__)
_MAX_DIAGNOSTICS = 8
_SENSITIVE_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[_-]?key|bearer)\b\s*[:=]\s*[^\r\n]+"
)
_URL_CREDENTIALS_RE = re.compile(r"(https?://)[^/\s@]+@")


def _sanitize_diagnostic(message: str) -> str:
    """Redact credentials or sensitive header values from diagnostic messages."""
    text = str(message).strip()
    text = _URL_CREDENTIALS_RE.sub(r"\1***@", text)
    return _SENSITIVE_HEADER_RE.sub(r"\1: [REDACTED]", text)


class _YtdlpDiagnosticLogger:
    """Capture non-sensitive yt-dlp warnings, errors, and client/JS diagnostics."""

    def __init__(self) -> None:
        self.notes: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []

    @staticmethod
    def _append_unique(bucket: list[str], message: str) -> None:
        if message and message not in bucket:
            if len(bucket) >= _MAX_DIAGNOSTICS:
                bucket.pop(0)
            bucket.append(message)

    def debug(self, msg: str) -> None:
        text = str(msg).strip()
        if not text or text.startswith("[debug] params:") or (text.startswith("[download]") and "%" in text):
            return
        if text.startswith(("[youtube]", "[jsc")):
            safe = _sanitize_diagnostic(text)
            self._append_unique(self.notes, safe)
            _logger.info("yt-dlp: %s", safe)

    def warning(self, msg: str) -> None:
        safe = _sanitize_diagnostic(msg)
        self._append_unique(self.warnings, safe)
        _logger.warning("yt-dlp warning: %s", safe)

    def error(self, msg: str) -> None:
        safe = _sanitize_diagnostic(msg)
        self._append_unique(self.errors, safe)
        _logger.error("yt-dlp error: %s", safe)

    def summary(self, exclude_text: str = "") -> str:
        items = [
            msg
            for msg in (*self.warnings, *self.errors, *self.notes[-3:])
            if msg and msg not in exclude_text
        ]
        return "; ".join(items)


def download_youtube_audio(url: str) -> str:
    output_path = os.path.join(DOWNLOAD_DIR, "%(title)s.%(ext)s")
    ydl_logger = _YtdlpDiagnosticLogger()

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": output_path,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "wav",
                "preferredquality": "192",
            }
        ],
        "noprogress": True,
        "logger": ydl_logger,
    }
    if _FFMPEG_DIR:
        ydl_opts["ffmpeg_location"] = _FFMPEG_DIR

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if "entries" in info:
                info = next(entry for entry in info["entries"] if entry)
            filename = info["requested_downloads"][0]["filepath"]
    except Exception as exc:
        safe_exc = _sanitize_diagnostic(str(exc))
        diagnostics = ydl_logger.summary(exclude_text=safe_exc)
        _logger.error(
            "YouTube download failed: %s%s",
            safe_exc,
            f" | {diagnostics}" if diagnostics else "",
        )
        if diagnostics:
            raise RuntimeError(f"{safe_exc} | yt-dlp diagnostics: {diagnostics}") from exc
        raise

    return filename


def convert_to_wav(input_path: str) -> str:
    """Convert any audio/video file to WAV format using pydub."""

    output_path = os.path.splitext(input_path)[0] + "_converted.wav"

    audio = AudioSegment.from_file(input_path)
    audio = audio.set_channels(1).set_frame_rate(16000)
    audio.export(output_path, format="wav")

    return output_path


def chunk_audio(wav_path: str, chunk_minutes: int = 10) -> list:
    audio = AudioSegment.from_wav(wav_path)
    chunk_ms = chunk_minutes * 60 * 1000

    chunks = []

    for i, start in enumerate(range(0, len(audio), chunk_ms)):
        chunk = audio[start: start + chunk_ms]
        chunk_path = f"{wav_path}_chunk_{i}.wav"
        chunk.export(chunk_path, format="wav")

        chunks.append(chunk_path)

    return chunks


def process_input(source: str) -> list:
    data = download_youtube_audio(source)
    data_final = convert_to_wav(data)
    return chunk_audio(data_final)
