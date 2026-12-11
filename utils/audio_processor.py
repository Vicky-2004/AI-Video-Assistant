
import atexit
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import threading
import time
import urllib.request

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
_IS_LINUX = sys.platform.startswith("linux")
_MAX_DIAGNOSTICS = 8
_SENSITIVE_HEADER_RE = re.compile(
    r"(?i)(?:\b(authorization|proxy-authorization|cookies?|set-cookie|x-api-key|api[_-]?key|bearer|po[_-]?token)\b\s*[:=]\s*[^\r\n]+|\b(bearer)\s+[A-Za-z0-9._~+/=-]+)"
)
_URL_CREDENTIALS_RE = re.compile(r"(https?://)[^/\s@]+@")
_POT_PARAM_RE = re.compile(r"([?&]pot=)[^&\s]+")

_POT_PROVIDER_VERSION = "2.0.2"
_POT_ARCHIVE_URL = (
    f"https://github.com/Brainicism/bgutil-ytdlp-pot-provider/archive/refs/tags/{_POT_PROVIDER_VERSION}.tar.gz"
)
_POT_ARCHIVE_SHA256 = "1f2ae9ec39405b8e80397dfc2551f58deed09d8dff4b2b8fbc314df8e091c0a1"
_POT_HOST = "127.0.0.1"
_POT_PORT = 4416
_POT_BASE_URL = f"http://{_POT_HOST}:{_POT_PORT}"
_POT_INSTALL_TIMEOUT = 120
_POT_STARTUP_TIMEOUT = 20.0
_POT_HEALTH_TIMEOUT = 2.0
_POT_MAX_ARCHIVE_BYTES = 5 * 1024 * 1024

_pot_lock = threading.Lock()
_pot_server_proc: subprocess.Popen | None = None


def _sanitize_diagnostic(message: str) -> str:
    """Redact credentials, tokens, or sensitive header values from diagnostic messages."""
    text = str(message).strip()
    text = _URL_CREDENTIALS_RE.sub(r"\1***@", text)
    text = _POT_PARAM_RE.sub(r"\1[REDACTED]", text)
    return _SENSITIVE_HEADER_RE.sub(
        lambda m: f"{m.group(1) or m.group(2)}: [REDACTED]",
        text,
    )


class _YtdlpDiagnosticLogger:
    """Capture non-sensitive yt-dlp warnings, errors, and PO Token diagnostics."""

    def __init__(self) -> None:
        self.notes: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self.pot_events: list[str] = []
        self.provider_discovered: bool = False
        self.gvs_pot_attempted: bool = False
        self.gvs_pot_retrieved: bool = False
        self.gvs_pot_failed: bool = False

    @staticmethod
    def _append_unique(bucket: list[str], message: str) -> None:
        if message and message not in bucket:
            if len(bucket) >= _MAX_DIAGNOSTICS:
                bucket.pop(0)
            bucket.append(message)

    @staticmethod
    def _is_provider_available(safe_msg: str) -> bool:
        detail = safe_msg.split("PO Token Providers:", 1)[1].strip()
        if not detail or detail.lower() == "none":
            return False
        return any(
            part.strip().startswith("bgutil:http") and "unavailable" not in part.lower()
            for part in detail.split(",")
        )

    @staticmethod
    def _is_pot_provider_error(safe_msg: str) -> bool:
        if "[pot:bgutil:http]" in safe_msg:
            return True
        return "bgutil:http" in safe_msg and (
            "Error" in safe_msg or "failed" in safe_msg or "mismatched" in safe_msg
        )

    def debug(self, msg: str) -> None:
        text = str(msg).strip()
        if not text or text.startswith("[debug] params:") or (text.startswith("[download]") and "%" in text):
            return

        if text.startswith("[debug] [youtube]") and "PO Token Providers:" in text:
            safe = _sanitize_diagnostic(text)
            self.provider_discovered = self._is_provider_available(safe)
            self._append_unique(self.pot_events, safe)
            _logger.info("yt-dlp: %s", safe)
            return

        if text.startswith("[debug] [youtube]") and "Retrieved a gvs PO Token" in text:
            safe = _sanitize_diagnostic(text)
            self.gvs_pot_retrieved = True
            self._append_unique(self.pot_events, safe)
            _logger.info("yt-dlp: %s", safe)
            return

        if "[pot:bgutil:http]" in text and "Generating a gvs PO Token" in text:
            safe = _sanitize_diagnostic(text)
            self.gvs_pot_attempted = True
            self._append_unique(self.pot_events, safe)
            _logger.info("yt-dlp: %s", safe)
            return

        if text.startswith(("[youtube]", "[jsc", "[pot", "[info]")):
            safe = _sanitize_diagnostic(text)
            self._append_unique(self.notes, safe)
            _logger.info("yt-dlp: %s", safe)

    def warning(self, msg: str) -> None:
        safe = _sanitize_diagnostic(msg)
        self._append_unique(self.warnings, safe)
        if self._is_pot_provider_error(safe):
            self.gvs_pot_failed = True
            self._append_unique(self.pot_events, safe)
        _logger.warning("yt-dlp warning: %s", safe)

    def error(self, msg: str) -> None:
        safe = _sanitize_diagnostic(msg)
        self._append_unique(self.errors, safe)
        if self._is_pot_provider_error(safe):
            self.gvs_pot_failed = True
            self._append_unique(self.pot_events, safe)
        _logger.error("yt-dlp error: %s", safe)

    def pot_status_summary(self) -> str:
        """Summarize PO Token provider discovery and GVS token status concisely."""
        if not (
            self.provider_discovered
            or self.gvs_pot_attempted
            or self.gvs_pot_retrieved
            or self.gvs_pot_failed
            or self.pot_events
        ):
            return ""

        parts = [
            "provider discovered" if self.provider_discovered else "provider not discovered"
        ]
        if self.gvs_pot_attempted:
            parts.append("GVS token generation attempted")
        if self.gvs_pot_retrieved:
            parts.append("GVS token retrieved")
        elif self.gvs_pot_attempted and not self.gvs_pot_failed:
            parts.append("GVS token retrieval not confirmed")
        if self.gvs_pot_failed:
            parts.append("GVS token generation failed")
        return "POT status: " + ", ".join(parts)

    def summary(self, exclude_text: str = "") -> str:
        items: list[str] = []
        pot_status = self.pot_status_summary()
        if pot_status:
            items.append(pot_status)
        for msg in (*self.warnings, *self.errors, *self.pot_events, *self.notes[-4:]):
            if msg and msg not in exclude_text and msg not in items:
                items.append(msg)
        return "; ".join(items)


def _find_deno_exe() -> str | None:
    """Locate the Deno executable on PATH or in the active Python scripts directory."""
    deno_name = "deno.exe" if os.name == "nt" else "deno"
    on_path = shutil.which("deno")
    if on_path:
        return on_path
    scripts_dir = sysconfig.get_path("scripts") or ""
    candidate = os.path.join(scripts_dir, deno_name)
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    return None


def _get_pot_cache_dir() -> str:
    """Return a writable cache directory for the pinned PO Token provider server."""
    base = os.getenv("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    try:
        target = os.path.join(base, f"bgutil-ytdlp-pot-provider-{_POT_PROVIDER_VERSION}")
        os.makedirs(target, exist_ok=True)
        probe = os.path.join(target, ".write_test")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(probe)
        return target
    except OSError:
        fallback = os.path.join(
            tempfile.gettempdir(), f"bgutil-ytdlp-pot-provider-{_POT_PROVIDER_VERSION}"
        )
        os.makedirs(fallback, exist_ok=True)
        return fallback


def _deno_env(cache_dir: str) -> dict[str, str]:
    """Build a non-interactive environment for the Deno PO Token server."""
    env = os.environ.copy()
    env["DENO_DIR"] = os.path.join(cache_dir, "deno-cache")
    env["DENO_NO_PROMPT"] = "1"
    env["DENO_NO_UPDATE_CHECK"] = "1"
    env["FORCE_COLOR"] = "0"
    return env


def _check_pot_server_health(timeout: float = _POT_HEALTH_TIMEOUT) -> bool:
    """Check whether the local 127.0.0.1 PO Token server responds cleanly to /ping."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"{_POT_BASE_URL}/ping")
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            payload = json.loads(resp.read(4096).decode("utf-8", "replace"))
            version = str(payload.get("version", ""))
            return version.split(".", 1)[0] == _POT_PROVIDER_VERSION.split(".", 1)[0]
    except Exception:
        return False


def _stop_pot_server() -> None:
    """Terminate the managed loopback PO Token server subprocess if running."""
    global _pot_server_proc
    proc = _pot_server_proc
    if proc is None:
        return
    _pot_server_proc = None
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    except OSError:
        pass


atexit.register(_stop_pot_server)


def _extract_server_archive(archive_bytes: bytes, server_dir: str) -> None:
    """Safely extract only the pinned server/ directory from the verified release tarball."""
    prefix = f"bgutil-ytdlp-pot-provider-{_POT_PROVIDER_VERSION}/server/"
    parent_dir = os.path.dirname(server_dir)
    staging_dir = tempfile.mkdtemp(prefix="bgutil-stage-", dir=parent_dir)
    try:
        real_stage = os.path.realpath(staging_dir)
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.name.startswith(prefix) or not (member.isfile() or member.isdir()):
                    continue
                rel_path = member.name[len(prefix):]
                if not rel_path:
                    continue
                dest_path = os.path.realpath(os.path.join(real_stage, rel_path))
                if os.path.commonpath([real_stage, dest_path]) != real_stage:
                    raise RuntimeError("Unsafe path detected in PO Token provider archive.")
                if member.isdir():
                    os.makedirs(dest_path, exist_ok=True)
                else:
                    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    with extracted, open(dest_path, "wb") as out_fh:
                        shutil.copyfileobj(extracted, out_fh)
        if not os.path.isfile(os.path.join(staging_dir, "src", "main.ts")):
            raise RuntimeError("PO Token provider entrypoint missing from extracted archive.")
        if os.path.isdir(server_dir):
            shutil.rmtree(server_dir, ignore_errors=True)
        shutil.move(staging_dir, server_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def _install_pot_server(cache_dir: str, deno_exe: str) -> str:
    """Download, checksum-verify, extract, and install the pinned POT server if not cached."""
    server_dir = os.path.join(cache_dir, "server")
    ready_marker = os.path.join(server_dir, ".bgutil_ready")
    main_ts = os.path.join(server_dir, "src", "main.ts")
    node_modules = os.path.join(server_dir, "node_modules")
    if os.path.isfile(ready_marker) and os.path.isfile(main_ts) and os.path.isdir(node_modules):
        return server_dir

    req = urllib.request.Request(_POT_ARCHIVE_URL, headers={"User-Agent": "ai-video-assistant"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=30) as resp:
        archive_bytes = resp.read(_POT_MAX_ARCHIVE_BYTES + 1)
    if len(archive_bytes) > _POT_MAX_ARCHIVE_BYTES:
        raise RuntimeError("PO Token provider archive exceeded maximum expected size.")
    if hashlib.sha256(archive_bytes).hexdigest() != _POT_ARCHIVE_SHA256:
        raise RuntimeError("PO Token provider archive checksum verification failed.")

    _extract_server_archive(archive_bytes, server_dir)

    result = subprocess.run(
        [deno_exe, "install", "--allow-scripts=npm:canvas", "--frozen"],
        cwd=server_dir,
        env=_deno_env(cache_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=_POT_INSTALL_TIMEOUT,
        check=False,
    )
    if result.returncode != 0:
        detail = _sanitize_diagnostic((result.stdout or "")[-300:])
        raise RuntimeError(f"deno install failed (exit {result.returncode}): {detail}")

    with open(ready_marker, "w", encoding="utf-8") as fh:
        fh.write(_POT_PROVIDER_VERSION)
    return server_dir


def _read_sanitized_log_tail(log_path: str, limit: int = 300) -> str:
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            data = fh.read()
        return _sanitize_diagnostic(data[-limit:]) if data else ""
    except OSError:
        return ""


def _ensure_pot_server(ydl_logger: _YtdlpDiagnosticLogger) -> bool:
    """Start and health-check the Linux loopback PO Token server when needed."""
    global _pot_server_proc
    if not _IS_LINUX:
        return False

    with _pot_lock:
        if _check_pot_server_health():
            return True

        _stop_pot_server()
        deno_exe = _find_deno_exe()
        if not deno_exe:
            ydl_logger.warning("PO Token server unavailable: Deno executable not found.")
            return False

        cache_dir = _get_pot_cache_dir()
        log_path = os.path.join(cache_dir, "pot_server.log")
        try:
            server_dir = _install_pot_server(cache_dir, deno_exe)
            node_modules_dir = os.path.join(server_dir, "node_modules")
            main_ts = os.path.join(server_dir, "src", "main.ts")
            cmd = [
                deno_exe,
                "run",
                "--allow-env",
                "--allow-net",
                f"--allow-ffi={node_modules_dir}",
                f"--allow-read={server_dir}",
                main_ts,
                "--host",
                _POT_HOST,
                "--port",
                str(_POT_PORT),
            ]
            with open(log_path, "w", encoding="utf-8") as log_fh:
                proc = subprocess.Popen(
                    cmd,
                    cwd=server_dir,
                    env=_deno_env(cache_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            _pot_server_proc = proc

            deadline = time.monotonic() + _POT_STARTUP_TIMEOUT
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    detail = _read_sanitized_log_tail(log_path)
                    _stop_pot_server()
                    ydl_logger.warning(
                        f"PO Token server exited early (code {proc.returncode})"
                        + (f": {detail}" if detail else "")
                    )
                    return False
                if _check_pot_server_health():
                    return True
                time.sleep(0.25)

            detail = _read_sanitized_log_tail(log_path)
            _stop_pot_server()
            ydl_logger.warning(
                "PO Token server startup timed out waiting for /ping"
                + (f": {detail}" if detail else "")
            )
            return False
        except Exception as exc:
            _stop_pot_server()
            ydl_logger.warning(f"PO Token server setup failed: {_sanitize_diagnostic(str(exc))}")
            return False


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

    if _IS_LINUX:
        if _ensure_pot_server(ydl_logger):
            ydl_opts["verbose"] = True
            ydl_opts["extractor_args"] = {
                "youtube": {
                    "player_client": ["mweb", "tv_samsung", "visionos"],
                    "fetch_pot": ["always"],
                },
                "youtubepot-bgutilhttp": {
                    "base_url": [_POT_BASE_URL],
                },
            }
            ydl_opts["check_formats"] = "selected"
        else:
            _logger.warning("Proceeding on Linux without local PO Token server.")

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
