from html import escape
import os
import sqlite3
import sys
import tempfile

if sqlite3.sqlite_version_info < (3, 35, 0):
    try:
        __import__("pysqlite3")
        sys.modules["sqlite3"] = sys.modules.pop("pysqlite3")
    except ImportError:
        pass

import streamlit as st
from dotenv import load_dotenv

# ─── Page Config ────────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="AI Video Assistant",
    page_icon="🎬",
    layout="wide",
    initial_sidebar_state="expanded",
)

load_dotenv()


def _load_secret_env(name: str) -> None:
    if os.getenv(name):
        return
    try:
        value = st.secrets.get(name)
    except Exception:
        value = None
    if value:
        os.environ[name] = str(value)


for _secret_key in ("GROQ_API_KEY", "SARVAM_API_KEY", "SUPADATA_API_KEY", "WHISPER_MODEL", "SARVAM_STT_MODEL"):
    _load_secret_env(_secret_key)

from utils.audio_processor import (
    YouTubeMediaForbiddenError,
    download_youtube_subtitles,
    is_youtube_url,
    process_input,
)
from utils.supadata_client import get_youtube_transcript_supadata
from core.transcriber import transcribe_all
from core.summarizer import summarize, generate_title
from core.extractor import extract_action_items, extract_key_decisions, extract_questions
from core.rag_engine import build_rag_chain, ask_question

# ─── Custom CSS ─────────────────────────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Syne:wght@400;600;700;800&family=JetBrains+Mono:wght@300;400;500&display=swap');

/* ── Root Variables ── */
:root {
    --bg: #0a0a0f;
    --surface: #111118;
    --surface-2: #1a1a25;
    --border: #2a2a3a;
    --accent: #7c3aed;
    --accent-glow: #9f67ff;
    --accent-2: #06b6d4;
    --text: #e8e8f0;
    --text-muted: #7070a0;
    --success: #10b981;
    --warning: #f59e0b;
    --danger: #ef4444;
}

/* ── Global Reset ── */
html, body, [class*="css"] {
    font-family: 'JetBrains Mono', monospace;
    background-color: var(--bg) !important;
    color: var(--text) !important;
}

.stApp {
    background: var(--bg) !important;
}

/* Animated grid background */
.stApp::before {
    content: '';
    position: fixed;
    top: 0; left: 0;
    width: 100%; height: 100%;
    background-image:
        linear-gradient(rgba(124, 58, 237, 0.03) 1px, transparent 1px),
        linear-gradient(90deg, rgba(124, 58, 237, 0.03) 1px, transparent 1px);
    background-size: 40px 40px;
    pointer-events: none;
    z-index: 0;
}

/* ── Sidebar ── */
[data-testid="stSidebar"] {
    background: var(--surface) !important;
    border-right: 1px solid var(--border) !important;
}

[data-testid="stSidebar"] * {
    color: var(--text) !important;
}

/* ── Headings ── */
h1, h2, h3, h4, h5, h6 {
    font-family: 'Syne', sans-serif !important;
    color: var(--text) !important;
}

/* ── Hero Title ── */
.hero-title {
    font-family: 'Syne', sans-serif;
    font-size: clamp(2rem, 5vw, 3.5rem);
    font-weight: 800;
    line-height: 1.1;
    margin: 0;
    background: linear-gradient(135deg, #ffffff 0%, var(--accent-glow) 50%, var(--accent-2) 100%);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    background-clip: text;
}

.hero-sub {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.8rem;
    color: var(--text-muted);
    letter-spacing: 0.2em;
    text-transform: uppercase;
    margin-top: 0.5rem;
}

/* ── Cards ── */
.card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 1.5rem;
    margin-bottom: 1rem;
    position: relative;
    overflow: hidden;
    transition: border-color 0.2s;
}

.card:hover {
    border-color: var(--accent);
}

.card::before {
    content: '';
    position: absolute;
    top: 0; left: 0;
    width: 3px; height: 100%;
    background: linear-gradient(180deg, var(--accent), var(--accent-2));
}

.card-title {
    font-family: 'Syne', sans-serif;
    font-size: 0.7rem;
    font-weight: 700;
    letter-spacing: 0.15em;
    text-transform: uppercase;
    color: var(--text-muted);
    margin-bottom: 0.75rem;
    display: flex;
    align-items: center;
    gap: 0.5rem;
}

.card-content {
    font-size: 0.875rem;
    line-height: 1.7;
    color: var(--text);
    white-space: pre-wrap;
    word-break: break-word;
}

/* ── Accent Badge ── */
.badge {
    display: inline-block;
    padding: 0.2rem 0.6rem;
    border-radius: 4px;
    font-size: 0.65rem;
    font-weight: 600;
    letter-spacing: 0.1em;
    text-transform: uppercase;
}

.badge-purple { background: rgba(124,58,237,0.2); color: var(--accent-glow); border: 1px solid rgba(124,58,237,0.3); }
.badge-cyan   { background: rgba(6,182,212,0.15); color: var(--accent-2);    border: 1px solid rgba(6,182,212,0.3); }
.badge-green  { background: rgba(16,185,129,0.15); color: var(--success);    border: 1px solid rgba(16,185,129,0.3); }

/* ── Input & Buttons ── */
.stTextInput > div > div > input,
.stSelectbox > div > div {
    background: var(--surface-2) !important;
    border: 1px solid var(--border) !important;
    border-radius: 8px !important;
    color: var(--text) !important;
    font-family: 'JetBrains Mono', monospace !important;
}

.stTextInput > div > div > input:focus {
    border-color: var(--accent) !important;
    box-shadow: 0 0 0 2px rgba(124,58,237,0.2) !important;
}

.stButton > button {
    background: linear-gradient(135deg, var(--accent), #5b21b6) !important;
    color: white !important;
    border: none !important;
    border-radius: 8px !important;
    font-family: 'Syne', sans-serif !important;
    font-weight: 700 !important;
    font-size: 0.875rem !important;
    letter-spacing: 0.05em !important;
    padding: 0.6rem 1.5rem !important;
    transition: all 0.2s !important;
    text-transform: uppercase !important;
}

.stButton > button:hover {
    transform: translateY(-1px) !important;
    box-shadow: 0 8px 25px rgba(124,58,237,0.4) !important;
}

/* Secondary button */
.stButton > button[kind="secondary"] {
    background: var(--surface-2) !important;
    border: 1px solid var(--border) !important;
}

/* ── Progress / Status ── */
.status-bar {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    padding: 0.75rem 1rem;
    background: var(--surface-2);
    border-radius: 8px;
    margin: 0.4rem 0;
    border: 1px solid var(--border);
    font-size: 0.8rem;
}

.status-dot {
    width: 8px; height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
}

.dot-active   { background: var(--accent-glow); box-shadow: 0 0 8px var(--accent-glow); animation: pulse 1.5s infinite; }
.dot-done     { background: var(--success); }
.dot-pending  { background: var(--border); }

@keyframes pulse {
    0%, 100% { opacity: 1; }
    50%       { opacity: 0.4; }
}

/* ── Chat ── */
.chat-container {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 1.25rem;
    max-height: 420px;
    overflow-y: auto;
    margin-bottom: 1rem;
}

.chat-msg {
    margin-bottom: 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
}

.chat-label {
    font-size: 0.65rem;
    font-weight: 700;
    letter-spacing: 0.15em;
    text-transform: uppercase;
}

.chat-bubble {
    display: inline-block;
    padding: 0.6rem 1rem;
    border-radius: 10px;
    font-size: 0.85rem;
    line-height: 1.6;
    max-width: 90%;
}

.user-label  { color: var(--accent-glow); }
.bot-label   { color: var(--accent-2); }

.user-bubble { background: rgba(124,58,237,0.15); border: 1px solid rgba(124,58,237,0.25); align-self: flex-end; }
.bot-bubble  { background: rgba(6,182,212,0.1);  border: 1px solid rgba(6,182,212,0.2);   align-self: flex-start; }

/* ── Divider ── */
hr {
    border: none !important;
    border-top: 1px solid var(--border) !important;
    margin: 1.5rem 0 !important;
}

/* ── Transcript box ── */
.transcript-box {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 1.25rem;
    font-size: 0.82rem;
    line-height: 1.8;
    max-height: 300px;
    overflow-y: auto;
    color: var(--text-muted);
    white-space: pre-wrap;
    word-break: break-word;
}

/* ── Stale Streamlit elements ── */
.stProgress > div > div > div { background: var(--accent) !important; }
.stSpinner > div { border-top-color: var(--accent) !important; }
[data-testid="stMarkdownContainer"] p { color: var(--text) !important; }
label { color: var(--text-muted) !important; font-size: 0.8rem !important; }

/* scrollbar */
::-webkit-scrollbar { width: 5px; height: 5px; }
::-webkit-scrollbar-track { background: var(--bg); }
::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: var(--accent); }
</style>
""", unsafe_allow_html=True)

# ─── Session State Init ──────────────────────────────────────────────────────────
for key, default in {
    "result": None,
    "chat_history": [],
    "processing": False,
    "pipeline_done": False,
    "pipeline_steps": {},
    "prefer_upload": False,
    "youtube_403_blocked": False,
    "pipeline_error": None,
}.items():
    if key not in st.session_state:
        st.session_state[key] = default


def _on_source_change():
    st.session_state.prefer_upload = False
    st.session_state.youtube_403_blocked = False
    st.session_state.pipeline_error = None


def _on_upload_change():
    st.session_state.prefer_upload = st.session_state.get("media_uploader") is not None
    st.session_state.pipeline_error = None

PIPELINE_STEPS = [
    ("audio",      "🔊", "Audio Processing"),
    ("transcript", "📝", "Transcription"),
    ("title",      "🏷️", "Title Generation"),
    ("summary",    "📋", "Summarisation"),
    ("extract",    "🔍", "Extraction"),
    ("rag",        "🧠", "RAG Engine"),
]

# ─── Helpers ────────────────────────────────────────────────────────────────────
def step_status(steps: dict, key: str) -> str:
    s = steps.get(key, "pending")
    if s == "active":  return "dot-active"
    if s == "done":    return "dot-done"
    return "dot-pending"

def render_step_bar(label: str, key: str, icon: str):
    css = step_status(st.session_state.pipeline_steps, key)
    st.markdown(f"""
    <div class="status-bar">
        <div class="status-dot {css}"></div>
        <span>{escape(icon)} {escape(label)}</span>
    </div>""", unsafe_allow_html=True)

def render_pipeline_status(placeholder):
    if st.session_state.processing or st.session_state.pipeline_done or st.session_state.pipeline_steps:
        with placeholder.container():
            st.markdown("---")
            badge_class = "badge-green" if st.session_state.pipeline_done else "badge-purple"
            st.markdown(f'<span class="badge {badge_class}">Pipeline Status</span>', unsafe_allow_html=True)
            for step, icon, label in PIPELINE_STEPS:
                render_step_bar(label, step, icon)

# ─── Sidebar ────────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown('<div class="hero-title" style="font-size:1.6rem">🎬 AI<br>Video</div>', unsafe_allow_html=True)
    st.markdown('<div class="hero-sub">Meeting Intelligence</div>', unsafe_allow_html=True)
    st.markdown("---")

    st.markdown('<span class="badge badge-purple">Input</span>', unsafe_allow_html=True)
    source = st.text_input(
        "YouTube URL or File Path",
        placeholder="https://youtube.com/watch?v=... or /path/to/file.mp4",
        key="source_input",
        on_change=_on_source_change,
    )
    uploaded_file = st.file_uploader(
        "Or upload audio/video file",
        type=["mp3", "wav", "m4a", "mp4", "webm", "ogg", "flac", "mkv", "mov"],
        key="media_uploader",
        on_change=_on_upload_change,
        help="Upload a local audio or video file directly (use this if YouTube blocks hosted downloads).",
    )

    language = st.selectbox("Language", ["english", "hinglish"], index=0, key="language_select")

    run_btn = st.button(
        "⚡  Analyse",
        key="analyse_btn",
        width="stretch",
        disabled=st.session_state.processing,
    )

    sidebar_status_placeholder = st.empty()
    render_pipeline_status(sidebar_status_placeholder)

# ─── Main Area ──────────────────────────────────────────────────────────────────
st.markdown('<div class="hero-title">AI Video Assistant</div>', unsafe_allow_html=True)
st.markdown('<div class="hero-sub">Transcribe · Summarise · Chat with your meetings</div>', unsafe_allow_html=True)
st.markdown("---")

# ── Run Pipeline ────────────────────────────────────────────────────────────────
source_text = source.strip()
use_uploaded = uploaded_file is not None and (st.session_state.prefer_upload or not source_text)

if run_btn and not st.session_state.processing:
    if not use_uploaded and not source_text:
        st.session_state.youtube_403_blocked = False
        st.session_state.pipeline_error = "Please enter a YouTube URL, file path, or upload an audio/video file."
    else:
        st.session_state.processing = True
        st.session_state.pipeline_done = False
        st.session_state.result = None
        st.session_state.chat_history = []
        st.session_state.youtube_403_blocked = False
        st.session_state.pipeline_error = None
        st.session_state.pipeline_steps = {step: "pending" for step, _, _ in PIPELINE_STEPS}

        progress_placeholder = st.empty()

        def update_step(key: str, state: str, progress: float, message: str):
            st.session_state.pipeline_steps[key] = state
            render_pipeline_status(sidebar_status_placeholder)
            with progress_placeholder.container():
                st.progress(progress, text=message)
                st.info(message)

        def _run_audio_pipeline(media_source: str, step_message: str) -> str:
            update_step("audio", "active", 0.08, step_message)
            chunks = process_input(media_source)
            update_step("audio", "done", 0.18, "🔊 Audio processing complete")

            update_step("transcript", "active", 0.20, "📝 Step 2/6: Transcribing audio…")
            text = transcribe_all(chunks, language)
            update_step("transcript", "done", 0.45, "📝 Transcription complete")
            return text

        try:
            if use_uploaded:
                safe_name = os.path.basename((uploaded_file.name or "uploaded_media.bin").replace("\\", "/"))
                if safe_name in ("", ".", ".."):
                    safe_name = "uploaded_media.bin"
                with tempfile.TemporaryDirectory(prefix="ai_video_upload_") as upload_dir:
                    upload_path = os.path.join(upload_dir, safe_name)
                    with open(upload_path, "wb") as out_fh:
                        out_fh.write(uploaded_file.getbuffer())
                    transcript = _run_audio_pipeline(upload_path, "🔊 Step 1/6: Processing uploaded audio/video…")
            elif is_youtube_url(source_text):
                update_step("audio", "active", 0.05, "🔊 Step 1/6: Fetching YouTube transcript via Supadata…")
                transcript = get_youtube_transcript_supadata(source_text, language=language)
                if transcript:
                    update_step("audio", "done", 0.18, "📝 Transcript retrieved via Supadata")
                    update_step("transcript", "done", 0.45, "📝 Transcript ready (skipped media download)")
                else:
                    update_step("audio", "active", 0.08, "🔊 Step 1/6: Checking YouTube subtitles…")
                    transcript = download_youtube_subtitles(source_text, language=language)
                    if transcript:
                        update_step("audio", "done", 0.18, "📝 Subtitles retrieved (skipped media download)")
                        update_step("transcript", "done", 0.45, "📝 Transcript prepared from YouTube subtitles")
                    else:
                        transcript = _run_audio_pipeline(
                            source_text,
                            "🔊 Step 1/6: Subtitles unavailable — downloading and processing audio…",
                        )
            else:
                transcript = _run_audio_pipeline(source_text, "🔊 Step 1/6: Processing local audio/video file…")

            if not transcript or not transcript.strip():
                raise ValueError("Transcript generation returned empty text.")

            update_step("title", "active", 0.48, "🏷️ Step 3/6: Generating title…")
            title = generate_title(transcript)
            update_step("title", "done", 0.58, "🏷️ Title generated")

            update_step("summary", "active", 0.60, "📋 Step 4/6: Summarising transcript…")
            summary = summarize(transcript)
            update_step("summary", "done", 0.74, "📋 Summarisation complete")

            update_step("extract", "active", 0.76, "🔍 Step 5/6: Extracting action items, decisions, and questions…")
            action_items = extract_action_items(transcript)
            decisions    = extract_key_decisions(transcript)
            questions    = extract_questions(transcript)
            update_step("extract", "done", 0.90, "🔍 Extraction complete")

            update_step("rag", "active", 0.92, "🧠 Step 6/6: Building RAG engine…")
            rag_chain = build_rag_chain(transcript)
            update_step("rag", "done", 1.0, "✅ Analysis complete!")

            st.session_state.result = {
                "title": title,
                "transcript": transcript,
                "summary": summary,
                "action_items": action_items,
                "key_decisions": decisions,
                "open_questions": questions,
                "rag_chain": rag_chain,
            }
            st.session_state.pipeline_done = True
            st.session_state.processing = False
            progress_placeholder.empty()
            st.rerun()

        except YouTubeMediaForbiddenError:
            for k, _, _ in PIPELINE_STEPS:
                if st.session_state.pipeline_steps.get(k) == "active":
                    st.session_state.pipeline_steps[k] = "pending"
            render_pipeline_status(sidebar_status_placeholder)
            st.session_state.youtube_403_blocked = True
            st.session_state.pipeline_error = None
            progress_placeholder.empty()
        except Exception as e:
            for k, _, _ in PIPELINE_STEPS:
                if st.session_state.pipeline_steps.get(k) == "active":
                    st.session_state.pipeline_steps[k] = "pending"
            render_pipeline_status(sidebar_status_placeholder)
            st.session_state.youtube_403_blocked = False
            st.session_state.pipeline_error = f"Error: {e}"
            progress_placeholder.empty()
        finally:
            st.session_state.processing = False

if not st.session_state.processing:
    if st.session_state.youtube_403_blocked:
        st.error(
            "YouTube returned HTTP 403 Forbidden and is refusing media delivery from the hosted server, "
            "and no usable subtitles were available for this video. Download the audio/video file on your device, "
            "upload it using **Or upload audio/video file** in the sidebar, then click **Analyse** to transcribe and summarise it.",
            title="YouTube refused media download (HTTP 403)",
            icon=":material/cloud_off:",
        )
        if uploaded_file is not None:
            st.info(
                f"Selected file **{uploaded_file.name}** — click **Analyse** in the sidebar to process it.",
                icon=":material/upload_file:",
            )
    elif st.session_state.pipeline_error:
        st.error(st.session_state.pipeline_error, icon=":material/error:")

# ── Results ──────────────────────────────────────────────────────────────────────
if st.session_state.result:
    r = st.session_state.result

    # Title banner
    st.markdown(f"""
    <div class="card">
        <div class="card-title">📌 Session Title</div>
        <div style="font-family:'Syne',sans-serif;font-size:1.4rem;font-weight:700;color:var(--text)">
            {escape(str(r['title']))}
        </div>
    </div>""", unsafe_allow_html=True)

    # Top row: summary + transcript
    col1, col2 = st.columns([3, 2], gap="medium")

    with col1:
        st.markdown(f"""
        <div class="card">
            <div class="card-title">📋 Summary</div>
            <div class="card-content">{escape(str(r['summary']))}</div>
        </div>""", unsafe_allow_html=True)

    with col2:
        with st.expander("📝 Full Transcript", expanded=False):
            st.markdown(f'<div class="transcript-box">{escape(str(r["transcript"]))}</div>', unsafe_allow_html=True)

    # Second row: action items | decisions | questions
    c1, c2, c3 = st.columns(3, gap="medium")

    with c1:
        st.markdown(f"""
        <div class="card">
            <div class="card-title">✅ Action Items</div>
            <div class="card-content">{escape(str(r['action_items']))}</div>
        </div>""", unsafe_allow_html=True)

    with c2:
        st.markdown(f"""
        <div class="card">
            <div class="card-title">🔑 Key Decisions</div>
            <div class="card-content">{escape(str(r['key_decisions']))}</div>
        </div>""", unsafe_allow_html=True)

    with c3:
        st.markdown(f"""
        <div class="card">
            <div class="card-title">❓ Open Questions</div>
            <div class="card-content">{escape(str(r['open_questions']))}</div>
        </div>""", unsafe_allow_html=True)

    st.markdown("---")

    # ── RAG Chat ──────────────────────────────────────────────────────────────
    st.markdown('<div style="font-family:\'Syne\',sans-serif;font-size:1.2rem;font-weight:700;margin-bottom:1rem">💬 Chat with your Meeting</div>', unsafe_allow_html=True)

    chat_empty_slot = st.empty()
    chat_history_container = st.container()
    clear_chat_slot = st.empty()

    prompt = st.chat_input("What were the main decisions made?", key="rag_chat_input")
    question = prompt.strip() if prompt else ""

    if not st.session_state.chat_history and not question:
        with chat_empty_slot.container():
            st.markdown("""
            <div class="card" style="text-align:center;padding:2rem">
                <div style="font-size:2rem;margin-bottom:0.5rem">💬</div>
                <div style="color:var(--text-muted);font-size:0.85rem">Ask anything about your meeting transcript</div>
            </div>""", unsafe_allow_html=True)

    with chat_history_container:
        for msg in st.session_state.chat_history:
            with st.chat_message(msg["role"]):
                st.markdown(str(msg["content"]))

        if question:
            st.session_state.chat_history.append({"role": "user", "content": question})
            with st.chat_message("user"):
                st.markdown(question)

            with st.chat_message("assistant"):
                if not r.get("rag_chain"):
                    st.error("❌ RAG engine is not available. Please re-run analysis.")
                else:
                    with st.spinner("Thinking…"):
                        try:
                            answer = ask_question(r["rag_chain"], question)
                            answer_text = str(answer) if answer else "I could not generate a response."
                            st.markdown(answer_text)
                            st.session_state.chat_history.append({"role": "assistant", "content": answer_text})
                        except Exception as e:
                            st.error(f"❌ Failed to get answer: {e}")

    if st.session_state.chat_history:
        if clear_chat_slot.button("🗑️ Clear Chat", key="clear_chat_btn", type="secondary"):
            st.session_state.chat_history = []
            st.rerun()

else:
    # Empty state
    st.markdown("""
    <div style="display:flex;flex-direction:column;align-items:center;justify-content:center;padding:5rem 2rem;text-align:center">
        <div style="font-size:4rem;margin-bottom:1rem">🎬</div>
        <div style="font-family:'Syne',sans-serif;font-size:1.5rem;font-weight:700;color:var(--text);margin-bottom:0.5rem">
            Ready to Analyse
        </div>
        <div style="color:var(--text-muted);font-size:0.85rem;max-width:380px;line-height:1.7">
            Paste a YouTube URL or local file path in the sidebar, choose your language, and hit <strong>Analyse</strong> to get started.
        </div>
        <div style="margin-top:2rem;display:flex;gap:1rem;flex-wrap:wrap;justify-content:center">
            <span class="badge badge-purple">Transcription</span>
            <span class="badge badge-cyan">Summarisation</span>
            <span class="badge badge-green">RAG Chat</span>
        </div>
    </div>""", unsafe_allow_html=True)