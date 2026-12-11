import logging
import os
import re
import time
from urllib.parse import quote as _url_quote

import requests

SUPADATA_BASE_URL = "https://api.supadata.ai/v1"
DEFAULT_REQUEST_TIMEOUT = 30.0
DEFAULT_POLL_INTERVAL = 3.0
DEFAULT_MAX_POLL_SECONDS = 120.0

_logger = logging.getLogger(__name__)
_HEADER_SECRET_RE = re.compile(
    r"(?i)\b(x-api-key|authorization|bearer|api[_-]?key)\b\s*[:=]\s*[^\r\n]+"
)


def _redact_secret(text: str, api_key: str | None = None) -> str:
    cleaned = str(text or "").strip()
    if api_key:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    return _HEADER_SECRET_RE.sub(lambda m: f"{m.group(1)}: [REDACTED]", cleaned)


def _get_supadata_api_key() -> str | None:
    """Read SUPADATA_API_KEY from environment variables or Streamlit secrets."""
    env_val = (os.environ.get("SUPADATA_API_KEY") or "").strip()
    if env_val:
        return env_val

    try:
        import streamlit as st

        secret_val = st.secrets["SUPADATA_API_KEY"]
        if secret_val:
            return str(secret_val).strip()
    except Exception:
        return None
    return None


def _supadata_lang(language: str) -> str:
    """Map UI language selection to Supadata ISO 639-1 preferred language code."""
    return "hi" if (language or "").strip().lower() == "hinglish" else "en"


def _format_offset_ms(offset_ms: float) -> str:
    total = max(0, int(offset_ms / 1000.0))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"[{hours:02d}:{minutes:02d}:{secs:02d}]"
    return f"[{minutes:02d}:{secs:02d}]"


def _normalize_supadata_content(content: object) -> str | None:
    """Normalize plain-text or timestamped chunk lists into a clean transcript string."""
    if isinstance(content, str):
        lines = [" ".join(ln.split()) for ln in content.splitlines()]
        cleaned = "\n".join(ln for ln in lines if ln).strip()
        return cleaned if any(ch.isalnum() for ch in cleaned) else None

    if isinstance(content, list):
        emitted: list[str] = []
        raw_texts: list[str] = []
        for item in content:
            if isinstance(item, str):
                text = " ".join(item.split())
                ts = None
            elif isinstance(item, dict):
                text = " ".join(str(item.get("text") or "").split())
                offset = item.get("offset")
                ts = None
                if isinstance(offset, (int, float)) and not isinstance(offset, bool) and offset >= 0:
                    ts = _format_offset_ms(float(offset))
            else:
                continue

            if not text:
                continue
            raw_texts.append(text)
            emitted.append(f"{ts} {text}" if ts else text)

        if not emitted or not any(ch.isalnum() for ch in "\n".join(raw_texts)):
            return None
        return "\n".join(emitted)

    return None


def _handle_http_failure(status_code: int, context: str, api_key: str) -> None:
    reasons = {
        401: "authentication failed (HTTP 401)",
        402: "credits or quota exceeded (HTTP 402)",
        404: "transcript not found (HTTP 404)",
        429: "rate limit exceeded (HTTP 429)",
    }
    if status_code >= 500:
        detail = f"server error (HTTP {status_code})"
    else:
        detail = reasons.get(status_code, f"unexpected status HTTP {status_code}")
    _logger.warning("Supadata %s failed: %s", _redact_secret(context, api_key), detail)


def _poll_supadata_job(
    job_id: str,
    api_key: str,
    timeout: float,
    poll_interval: float,
    max_wait_seconds: float,
) -> str | None:
    job_url = f"{SUPADATA_BASE_URL}/transcript/{_url_quote(job_id, safe='')}"
    headers = {"x-api-key": api_key}
    deadline = time.monotonic() + max_wait_seconds

    while True:
        try:
            resp = requests.get(job_url, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            _logger.warning(
                "Supadata job polling request failed: %s",
                _redact_secret(str(exc), api_key),
            )
            return None

        if resp.status_code not in (200, 202):
            _handle_http_failure(resp.status_code, "job poll", api_key)
            return None

        try:
            payload = resp.json()
        except ValueError as exc:
            _logger.warning("Supadata job poll returned invalid JSON: %s", exc)
            return None

        if not isinstance(payload, dict):
            return None

        status = str(payload.get("status") or "").strip().lower()
        if status == "completed":
            return _normalize_supadata_content(payload.get("content"))
        if status == "failed":
            err_msg = _redact_secret(str(payload.get("error") or "unknown job error"), api_key)
            _logger.warning("Supadata async transcript job failed: %s", err_msg)
            return None
        if status not in ("queued", "active", "pending", ""):
            _logger.warning("Supadata async job returned unexpected status: %s", status)
            return None

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _logger.warning("Supadata async job timed out after %.1fs.", max_wait_seconds)
            return None
        time.sleep(min(poll_interval, remaining))


def get_youtube_transcript_supadata(
    url: str,
    language: str = "english",
    *,
    timeout: float = DEFAULT_REQUEST_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    max_wait_seconds: float = DEFAULT_MAX_POLL_SECONDS,
) -> str | None:
    """Fetch a YouTube transcript via Supadata once (sync or async); return None on fallback."""
    target_url = (url or "").strip()
    if not target_url:
        return None

    api_key = _get_supadata_api_key()
    if not api_key:
        _logger.info("SUPADATA_API_KEY is missing; skipping Supadata transcript lookup.")
        return None

    endpoint = f"{SUPADATA_BASE_URL}/transcript"
    params = {
        "url": target_url,
        "text": "true",
        "mode": "auto",
        "lang": _supadata_lang(language),
    }
    headers = {"x-api-key": api_key}

    try:
        resp = requests.get(endpoint, params=params, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        _logger.warning(
            "Supadata transcript request failed: %s",
            _redact_secret(str(exc), api_key),
        )
        return None

    if resp.status_code == 200:
        try:
            payload = resp.json()
        except ValueError as exc:
            _logger.warning("Supadata returned invalid JSON payload: %s", exc)
            return None
        if not isinstance(payload, dict):
            return None
        return _normalize_supadata_content(payload.get("content"))

    if resp.status_code == 202:
        try:
            payload = resp.json()
        except ValueError as exc:
            _logger.warning("Supadata async response returned invalid JSON: %s", exc)
            return None
        job_id = str(payload.get("jobId") or "").strip() if isinstance(payload, dict) else ""
        if not job_id:
            _logger.warning("Supadata async response missing jobId.")
            return None
        return _poll_supadata_job(
            job_id=job_id,
            api_key=api_key,
            timeout=timeout,
            poll_interval=poll_interval,
            max_wait_seconds=max_wait_seconds,
        )

    _handle_http_failure(resp.status_code, "transcript request", api_key)
    return None
