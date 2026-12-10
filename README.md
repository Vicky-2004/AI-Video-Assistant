# AI Video Assistant

AI Video Assistant is a Python application that turns YouTube videos into structured meeting notes and an interactive Q&A assistant. It downloads audio, transcribes speech (supporting both English and Hinglish), generates a title, summary, action items, key decisions, and open questions using Groq, and indexes the transcript into a local Chroma vector store for Retrieval-Augmented Generation (RAG) chat.

---

## Features

- **YouTube Audio Download & Chunking**: Downloads best-available audio with `yt-dlp`, converts it to 16 kHz mono WAV via `pydub`/FFmpeg, and splits long recordings into 10-minute WAV chunks.
- **Dual-Engine Transcription**:
  - **English**: Local speech-to-text transcription using OpenAI Whisper (`base` model by default).
  - **Hinglish**: Splits chunks into 25-second slices and transcribes/translates to English via the Sarvam AI REST API (`saaras:v2.5`).
- **Title & Map-Reduce Summarization**: Generates a short session title (max 8 words) and combines 3,000-character chunk summaries into a bullet-point meeting summary via Groq (`openai/gpt-oss-120b`).
- **Structured Meeting Extraction**: Extracts **Action Items**, **Key Decisions**, and **Open Questions** across transcript chunks, filters out empty chunk responses, deduplicates results, and retries HTTP `429` rate limits with backoff.
- **RAG Q&A Chat**: Indexes 500-character transcript chunks into ChromaDB using `all-MiniLM-L6-v2` embeddings and answers follow-up questions strictly from retrieved transcript context.
- **Two Interfaces**:
  - **Streamlit Dashboard** (`app.py`): Dark-theme UI with live 6-step progress tracking, expandable full transcript, escaped output cards, native `st.chat_message()` / `st.chat_input()`, RAG error handling, and `Clear Chat`.
  - **Interactive CLI** (`main.py`): Terminal pipeline runner followed by an interactive Q&A loop.

---

## Technologies Used

| Layer | Technology |
|---|---|
| Language | Python 3.13 |
| Web UI | Streamlit |
| Audio & Media | `yt-dlp`, FFmpeg, `pydub`, `audioop-lts` |
| Speech-to-Text | OpenAI Whisper (`openai-whisper` + PyTorch), Sarvam AI (`requests`) |
| LLM & Orchestration | Groq API (`openai/gpt-oss-120b`), `langchain-groq`, LangChain (`langchain-core`, `langchain-text-splitters`, `langchain-community`) |
| Embeddings & Vector DB | `sentence-transformers` (`all-MiniLM-L6-v2`), ChromaDB (`langchain-chroma`, `chromadb`) |
| Configuration | `python-dotenv` |

---

## Project Folder Structure

```text
video agent/
├── app.py                     # Streamlit web UI and live pipeline runner
├── main.py                    # CLI pipeline and interactive Q&A loop
├── test.py                    # Manual end-to-end test script
├── requirements.txt           # Project dependency list
├── .gitignore                 # Excludes .env, .venv, __pycache__, vector_db, downloaded audio
├── core/
│   ├── transcriber.py         # English (Whisper) and Hinglish (Sarvam AI) transcription
│   ├── summarizer.py          # Title generation and map-reduce summarization (Groq)
│   ├── extractor.py           # Chunked extraction of action items, decisions, questions (Groq)
│   ├── vector_store.py        # Text splitting, HuggingFace embeddings, and Chroma persistence
│   └── rag_engine.py          # LCEL RAG chain and question answering
└── utils/
    └── audio_processor.py     # YouTube audio download, WAV conversion, and 10-min chunking
```

---

## Prerequisites & Installation

### 1. System Prerequisites
- **Python 3.13** (or Python 3.10–3.13; `audioop-lts` is required on Python 3.13 for `pydub`)
- **FFmpeg** installed on Windows at `C:\ffmpeg\bin` (`ffmpeg.exe` and `ffprobe.exe`), which `utils/audio_processor.py` expects by default.
- *(Optional)* **Deno** (`winget install DenoLand.Deno`) if `yt-dlp` requires a JavaScript runtime for restricted YouTube videos.

### 2. Clone and Create a Virtual Environment
```powershell
git clone <your-repo-url>
cd "video agent"
python -m venv .venv
.venv\Scripts\activate
```

### 3. Install Dependencies
```powershell
pip install -r requirements.txt
pip install langchain-groq langchain-community langchain-text-splitters openai-whisper pydub audioop-lts requests
```
> **Note:** `requirements.txt` currently omits a few packages imported by the code (`langchain-groq`, `langchain-community`, `langchain-text-splitters`, `openai-whisper`, `pydub`, `audioop-lts`, `requests`), so installing both commands ensures all modules resolve cleanly.

---

## Environment Configuration (`.env`)

Create a `.env` file in the project root directory (never commit `.env` to GitHub):

```env
# Required for summarization, extraction, and RAG Q&A
GROQ_API_KEY=your_groq_api_key_here

# Required only when using language="hinglish"
SARVAM_API_KEY=your_sarvam_api_key_here

# Optional overrides
WHISPER_MODEL=base
SARVAM_STT_MODEL=saaras:v2.5
```

---

## Running the Application

### Streamlit Web UI
```powershell
streamlit run app.py
```
1. Paste a YouTube URL in the sidebar and choose **english** or **hinglish**.
2. Click **Analyse** and follow the live progress bar and sidebar status indicators.
3. Review the title, summary, full transcript, action items, key decisions, and open questions, then ask follow-up questions in the chat box.

### Interactive CLI
```powershell
python main.py
```
Enter a YouTube URL and language when prompted, view the generated outputs, and type questions in the terminal chat loop (`exit`, `quit`, or `q` to stop).

### Manual Test Script
```powershell
python test.py
```
Runs the audio, transcription, title, summary, and extraction flow against the sample YouTube URL in `test.py`.
