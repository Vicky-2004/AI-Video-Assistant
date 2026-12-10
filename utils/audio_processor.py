
import os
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


def download_youtube_audio(url: str) -> str:
    output_path = os.path.join(DOWNLOAD_DIR, "%(title)s.%(ext)s")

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
        "quiet": True,
    }
    if _FFMPEG_DIR:
        ydl_opts["ffmpeg_location"] = _FFMPEG_DIR

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if "entries" in info:
            info = next(entry for entry in info["entries"] if entry)
        filename = info["requested_downloads"][0]["filepath"]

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
