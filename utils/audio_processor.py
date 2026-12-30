
import atexit
import hashlib
from html import unescape as _html_unescape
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
from urllib.parse import urlparse as _urlparse
import xml.etree.ElementTree as _ET

_WINDOWS_FFMPEG_DIR = r"C:\ffmpeg\bin"
_FFMPEG_DIR = (
    _WINDOWS_FFMPEG_DIR
    if os.name == "nt" and os.path.isdir(_WINDOWS_FFMPEG_DIR)
    else None
)

if _FFMPEG_DIR and _FFMPEG_DIR not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = _FFMPEG_DIR + os.pathsep + os.environ.get("PATH", "")

_IS_LINUX = sys.platform.startswith("linux")
if _IS_LINUX:
    os.environ["YTDLP_NO_PLUGINS"] = "1"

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
    r"(?i)(?:\b(authorization|proxy-authorization|cookies?|set-cookie|x-api-key|api[_-]?key|bearer|po[_-]?token)\b\s*[:=]\s*[^\r\n]+|\b(bearer)\s+[A-Za-z0-9._~+/=-]+)"
)
_URL_CREDENTIALS_RE = re.compile(r"(https?://)[^/\s@]+@")
_POT_PARAM_RE = re.compile(
    r"([?&](?:pot|sig|lsig|signature|token|key|authuser|s|sparams|ip|expire)=)[^&\s'\"]+",
    re.IGNORECASE,
)
_SIGNED_MEDIA_URL_RE = re.compile(
    r"(https?://[^/\s'\"]*(?:googlevideo\.com/[^\s'\"?]*|youtube\.com/api/timedtext))\?[^\s'\"]*",
    re.IGNORECASE,
)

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
_YOUTUBE_HOSTS = {
    "youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
}
_SUBTITLE_FORMAT_PREFERENCE = "vtt/srt/json3/ttml/srv3/srv2/srv1/best"

_pot_lock = threading.Lock()
_pot_server_proc: subprocess.Popen | None = None


class YouTubeMediaForbiddenError(RuntimeError):
    """Raised when YouTube refuses media delivery with HTTP 403 Forbidden."""


def is_youtube_url(source: str) -> bool:
    """Return True when source is an HTTP/HTTPS URL pointing to YouTube."""
    parsed = _urlparse((source or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return (
        host in _YOUTUBE_HOSTS
        or host.endswith(".youtube.com")
        or host.endswith(".youtube-nocookie.com")
    )


def _sanitize_diagnostic(message: str) -> str:
    """Redact credentials, tokens, or sensitive header values from diagnostic messages."""
    text = str(message).strip()
    text = _URL_CREDENTIALS_RE.sub(r"\1***@", text)
    text = _SIGNED_MEDIA_URL_RE.sub(r"\1?[REDACTED]", text)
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


def _find_js_executable(*names: str) -> str | None:
    """Locate a JavaScript runtime executable on PATH or in Python's scripts directory."""
    scripts_dir = sysconfig.get_path("scripts") or ""
    for name in names:
        on_path = shutil.which(name)
        if on_path:
            return on_path
        exe_name = f"{name}.exe" if os.name == "nt" else name
        if scripts_dir:
            candidate = os.path.join(scripts_dir, exe_name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _detect_js_runtimes() -> dict[str, dict[str, str]]:
    """Detect available yt-dlp-supported JavaScript runtimes without hardcoded paths."""
    runtime_candidates = (
        ("deno", ("deno",)),
        ("node", ("node",)),
        ("bun", ("bun",)),
        ("quickjs", ("qjs", "quickjs")),
    )
    detected: dict[str, dict[str, str]] = {}
    for runtime_key, exe_names in runtime_candidates:
        exe_path = _find_deno_exe() if runtime_key == "deno" else _find_js_executable(*exe_names)
        if exe_path:
            detected[runtime_key] = {"path": exe_path}
    return detected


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

    js_runtimes = _detect_js_runtimes()
    if js_runtimes:
        ydl_opts["js_runtimes"] = js_runtimes

    if _IS_LINUX:
        os.environ["YTDLP_NO_PLUGINS"] = "1"
        ydl_opts["verbose"] = True
        ydl_opts["extractor_args"] = {
            "youtube": {
                "fetch_pot": ["never"],
            },
        }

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
        combined = f"{safe_exc} | yt-dlp diagnostics: {diagnostics}" if diagnostics else safe_exc
        if (
            "HTTP Error 403" in safe_exc
            or "403: Forbidden" in safe_exc
            or "HTTP Error 403" in diagnostics
            or "403: Forbidden" in diagnostics
        ):
            raise YouTubeMediaForbiddenError(combined) from exc
        if diagnostics:
            raise RuntimeError(combined) from exc
        raise

    return filename


def _format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"[{hours:02d}:{minutes:02d}:{secs:02d}]"
    return f"[{minutes:02d}:{secs:02d}]"


def _parse_timecode(raw: str) -> str | None:
    token = (raw or "").strip().lower()
    if not token:
        return None
    if token.endswith("ms"):
        try:
            return _format_timestamp(float(token[:-2]) / 1000.0)
        except ValueError:
            return None
    if token.endswith("s"):
        try:
            return _format_timestamp(float(token[:-1]))
        except ValueError:
            return None
    match = re.match(r"^(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,]\d+)?$", token)
    if match:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        secs = int(match.group(3))
        return _format_timestamp(hours * 3600 + minutes * 60 + secs)
    try:
        return _format_timestamp(float(token))
    except ValueError:
        return None


def _clean_caption_text(raw: str) -> str:
    text = re.sub(r"<[^>]+>", "", raw or "")
    text = re.sub(r"\{\\[^}]+\}", "", text)
    text = _html_unescape(text)
    return " ".join(text.split())


def _append_caption_lines(
    emitted: list[str],
    recent_lines: list[str],
    timestamp: str | None,
    raw_lines: list[str],
) -> None:
    for line in raw_lines:
        cleaned = _clean_caption_text(line)
        if not cleaned or cleaned in recent_lines:
            continue
        recent_lines.append(cleaned)
        if len(recent_lines) > 4:
            recent_lines.pop(0)
        emitted.append(f"{timestamp} {cleaned}" if timestamp else cleaned)


def _parse_vtt_or_srt(raw: str) -> str:
    emitted: list[str] = []
    recent_lines: list[str] = []
    current_ts: str | None = None
    in_ignored_block = False
    saw_cue = False
    lines = raw.splitlines()

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped:
            in_ignored_block = False
            if raw_line == "":
                current_ts = None
            continue

        if in_ignored_block:
            continue

        if not saw_cue and stripped.startswith(("WEBVTT", "Kind:", "Language:")):
            continue

        if current_ts is None and (
            stripped in ("NOTE", "STYLE", "REGION")
            or stripped.startswith(("NOTE ", "NOTE\t", "STYLE ", "STYLE\t", "REGION ", "REGION\t"))
        ):
            in_ignored_block = True
            current_ts = None
            continue

        if "-->" in stripped:
            ts_start = stripped.split("-->", 1)[0].strip().split()[0]
            current_ts = _parse_timecode(ts_start)
            saw_cue = True
            continue

        if stripped.isdigit() and idx + 1 < len(lines) and "-->" in lines[idx + 1]:
            current_ts = None
            continue

        if saw_cue and current_ts is not None:
            _append_caption_lines(emitted, recent_lines, current_ts, [stripped])

    return "\n".join(emitted)


def _parse_json3(raw: str) -> str:
    data = json.loads(raw)
    if not isinstance(data, dict):
        return ""
    emitted: list[str] = []
    recent_lines: list[str] = []
    for event in data.get("events", []):
        if not isinstance(event, dict):
            continue
        segs = event.get("segs") or []
        text = "".join(seg.get("utf8", "") for seg in segs if isinstance(seg, dict))
        if not text:
            continue
        t_start_ms = event.get("tStartMs")
        ts = _format_timestamp(float(t_start_ms) / 1000.0) if t_start_ms is not None else None
        _append_caption_lines(emitted, recent_lines, ts, text.splitlines())
    return "\n".join(emitted)


def _parse_xml_captions(raw: str) -> str:
    safe_xml = re.sub(r"<!DOCTYPE[^>]*>", "", raw, flags=re.IGNORECASE)
    root = _ET.fromstring(safe_xml)
    emitted: list[str] = []
    recent_lines: list[str] = []
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag not in ("text", "p"):
            continue
        text = "".join(elem.itertext())
        if not text.strip():
            continue
        ts: str | None = None
        if "t" in elem.attrib:
            try:
                ts = _format_timestamp(float(elem.attrib["t"]) / 1000.0)
            except ValueError:
                ts = None
        elif "start" in elem.attrib:
            ts = _parse_timecode(elem.attrib["start"])
        elif "begin" in elem.attrib:
            ts = _parse_timecode(elem.attrib["begin"])
        _append_caption_lines(emitted, recent_lines, ts, text.splitlines())
    return "\n".join(emitted)


def _parse_subtitle_file(subtitle_path: str) -> str:
    """Convert a downloaded subtitle file into clean timestamped transcript text."""
    with open(subtitle_path, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read().lstrip("\ufeff").strip()
    if not raw:
        return ""

    ext = os.path.splitext(subtitle_path)[1].lower().lstrip(".")
    transcript = ""
    if ext == "json3" or raw.startswith("{"):
        try:
            transcript = _parse_json3(raw)
        except Exception:
            transcript = ""
    elif ext in ("ttml", "srv1", "srv2", "srv3", "xml") or raw.startswith("<"):
        try:
            transcript = _parse_xml_captions(raw)
        except Exception:
            transcript = ""
    elif ext in ("vtt", "srt") or "-->" in raw:
        transcript = _parse_vtt_or_srt(raw)
    else:
        emitted: list[str] = []
        recent_lines: list[str] = []
        _append_caption_lines(emitted, recent_lines, None, raw.splitlines())
        transcript = "\n".join(emitted)

    transcript = transcript.strip()
    spoken_text = "\n".join(
        re.sub(r"^\[\d{2}:\d{2}(?::\d{2})?\]\s*", "", ln)
        for ln in transcript.splitlines()
    )
    if not any(ch.isalnum() for ch in spoken_text):
        return ""
    return transcript


def _lang_priority_key(lang_code: str, language: str) -> tuple[int, int]:
    """Return (is_unpreferred, rank) for a subtitle language code."""
    code = (lang_code or "").strip().lower()
    if (language or "").strip().lower() == "hinglish":
        rules = (
            code == "hi-latn",
            code.startswith("hi-latn-"),
            code == "en-in",
            code.startswith("en-in-"),
            code == "en",
            code == "en-orig",
            code.startswith("en-"),
            code == "hi",
            code == "hi-orig",
            code.startswith("hi-"),
        )
    else:
        rules = (
            code == "en",
            code == "en-orig",
            code.startswith("en-"),
        )

    for rank, matched in enumerate(rules):
        if matched:
            return (0, rank)
    return (1, len(rules))


def _select_preferred_subtitle_lang(
    normal_subtitles: dict | None,
    automatic_captions: dict | None,
    language: str = "english",
) -> str | None:
    """Choose the single best subtitle language before yt-dlp downloads files."""
    candidates: list[tuple[tuple[int, int, int, int], str]] = []
    for source_tier, bucket in enumerate((normal_subtitles or {}, automatic_captions or {})):
        for idx, (lang_code, tracks) in enumerate(bucket.items()):
            if not tracks:
                continue
            unpreferred, rank = _lang_priority_key(lang_code, language)
            candidates.append(((unpreferred, source_tier, rank, idx), lang_code))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def download_youtube_subtitles(url: str, language: str = "english") -> str | None:
    """Attempt subtitle-only retrieval for YouTube URLs without downloading media."""
    if not is_youtube_url(url):
        return None

    ydl_logger = _YtdlpDiagnosticLogger()
    with tempfile.TemporaryDirectory(prefix="yt_subs_") as sub_dir:
        sub_opts = {
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitlesformat": _SUBTITLE_FORMAT_PREFERENCE,
            "ignore_no_formats_error": True,
            "outtmpl": os.path.join(sub_dir, "%(id)s.%(ext)s"),
            "noprogress": True,
            "logger": ydl_logger,
            "retries": 0,
            "fragment_retries": 0,
            "extractor_retries": 0,
        }
        if _FFMPEG_DIR:
            sub_opts["ffmpeg_location"] = _FFMPEG_DIR

        js_runtimes = _detect_js_runtimes()
        if js_runtimes:
            sub_opts["js_runtimes"] = js_runtimes

        if _IS_LINUX:
            os.environ["YTDLP_NO_PLUGINS"] = "1"
            sub_opts["verbose"] = True
            sub_opts["extractor_args"] = {
                "youtube": {
                    "fetch_pot": ["never"],
                },
            }

        base_ydl_cls = yt_dlp.YoutubeDL
        if isinstance(base_ydl_cls, type) and issubclass(base_ydl_cls, yt_dlp.YoutubeDL):
            class _PreferredSubtitleYDL(base_ydl_cls):
                def process_subtitles(self, video_id, normal_subtitles, automatic_captions):
                    selected_lang = _select_preferred_subtitle_lang(
                        normal_subtitles,
                        automatic_captions,
                        language=language,
                    )
                    prev_langs = self.params.get("subtitleslangs")
                    if selected_lang and not prev_langs:
                        self.params["subtitleslangs"] = [f"^{re.escape(selected_lang)}$"]
                    try:
                        return super().process_subtitles(
                            video_id, normal_subtitles, automatic_captions
                        )
                    finally:
                        self.params["subtitleslangs"] = prev_langs

            ydl_cls = _PreferredSubtitleYDL
        else:
            ydl_cls = base_ydl_cls

        try:
            with ydl_cls(sub_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if info and "entries" in info:
                    info = next((entry for entry in info["entries"] if entry), None)
        except Exception as exc:
            safe_exc = _sanitize_diagnostic(str(exc))
            diagnostics = ydl_logger.summary(exclude_text=safe_exc)
            combined = f"{safe_exc} | {diagnostics}" if diagnostics else safe_exc
            if (
                "HTTP Error 429" in combined
                or "429: Too Many Requests" in combined
                or "Too Many Requests" in combined
            ):
                _logger.warning(
                    "YouTube subtitle download rate-limited (HTTP 429); "
                    "skipping subtitle retries and falling back to audio: %s%s",
                    safe_exc,
                    f" | {diagnostics}" if diagnostics else "",
                )
            else:
                _logger.warning(
                    "YouTube subtitle retrieval failed, falling back to audio: %s%s",
                    safe_exc,
                    f" | {diagnostics}" if diagnostics else "",
                )
            return None

        requested_subs = (info or {}).get("requested_subtitles") or {}
        candidate_paths: list[str] = []
        for _, sub_meta in sorted(
            requested_subs.items(),
            key=lambda item: _lang_priority_key(item[0], language),
        ):
            if isinstance(sub_meta, dict) and sub_meta.get("filepath"):
                candidate_paths.append(sub_meta["filepath"])
        for entry in sorted(os.listdir(sub_dir)):
            full_path = os.path.join(sub_dir, entry)
            if full_path not in candidate_paths and os.path.isfile(full_path):
                candidate_paths.append(full_path)

        for path in candidate_paths:
            if not os.path.isfile(path):
                continue
            transcript = _parse_subtitle_file(path)
            if transcript:
                return transcript

    return None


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
    if os.path.isfile(source):
        data = source
    elif not is_youtube_url(source) and not (source or "").strip().startswith(("http://", "https://")):
        raise FileNotFoundError(f"Audio/video file not found: {source}")
    else:
        data = download_youtube_audio(source)
    data_final = convert_to_wav(data)
    return chunk_audio(data_final)
