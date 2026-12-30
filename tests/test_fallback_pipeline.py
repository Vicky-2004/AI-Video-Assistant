import http.server
import json
import logging
import os
import pathlib
import socketserver
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
import yt_dlp
from yt_dlp.extractor.common import InfoExtractor

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP_PATH = os.path.join(REPO_ROOT, "app.py")
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import main as app_main
import utils.audio_processor as ap


SAMPLE_AUTO_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:03.030 align:start position:0%
 
All<00:00:00.400><c> right,</c><00:00:00.800><c> team.</c>

00:00:03.030 --> 00:00:03.040 align:start position:0%
All right, team.
 

00:00:03.040 --> 00:00:05.030 align:start position:0%
All right, team.
We<00:00:03.500><c> approved</c><00:00:04.100><c> the</c><00:00:04.500><c> release.</c>
"""

SAMPLE_MANUAL_SRT = """1
00:00:01,200 --> 00:00:04,500
Welcome &amp; thanks for joining.

2
00:01:05,000 --> 00:01:08,000
<b>Decision:</b> Ship on Friday.

3
00:01:10,000 --> 00:01:12,000
NOTE THAT THIS IS SPOKEN TEXT.
"""

SAMPLE_JSON3 = json.dumps({
    "events": [
        {"tStartMs": 2000, "segs": [{"utf8": "First"}, {"utf8": " point"}]},
        {"tStartMs": 65000, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 66000, "segs": [{"utf8": "Follow up tomorrow."}]},
    ]
})

SAMPLE_XML_SRV1 = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<transcript><text start="1.5" dur="2.0">Hello &amp; welcome</text>'
    '<text start="62.0" dur="3.0">Action item owned by Sam</text></transcript>'
)


class _ForbiddenMediaHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(403)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Forbidden")

    def log_message(self, format, *args):
        pass


class _LoopbackServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class _Loopback403IE(InfoExtractor):
    IE_NAME = "loopback403subtest"
    _VALID_URL = r"https?://loopback403\.invalid/(?P<id>[A-Za-z0-9_-]+)"

    def __init__(self, ydl, media_url: str):
        super().__init__(ydl)
        self._media_url = media_url

    def _real_extract(self, url):
        return {
            "id": self._match_id(url),
            "title": "forbidden_test",
            "formats": [
                {
                    "format_id": "251",
                    "url": self._media_url,
                    "ext": "webm",
                    "vcodec": "none",
                    "acodec": "opus",
                    "abr": 128,
                }
            ],
        }


class FallbackPipelineTests(unittest.TestCase):
    def test_subtitle_parsers_clean_and_preserve_timestamps(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            vtt_path = os.path.join(tmpdir, "auto.en.vtt")
            srt_path = os.path.join(tmpdir, "manual.en.srt")
            json3_path = os.path.join(tmpdir, "subs.en.json3")
            srv1_path = os.path.join(tmpdir, "subs.en.srv1")

            pathlib.Path(vtt_path).write_text(SAMPLE_AUTO_VTT, encoding="utf-8")
            pathlib.Path(srt_path).write_text(SAMPLE_MANUAL_SRT, encoding="utf-8")
            pathlib.Path(json3_path).write_text(SAMPLE_JSON3, encoding="utf-8")
            pathlib.Path(srv1_path).write_text(SAMPLE_XML_SRV1, encoding="utf-8")

            vtt_text = ap._parse_subtitle_file(vtt_path)
            self.assertEqual(
                vtt_text,
                "[00:00] All right, team.\n[00:03] We approved the release.",
            )

            srt_text = ap._parse_subtitle_file(srt_path)
            self.assertEqual(
                srt_text,
                "[00:01] Welcome & thanks for joining.\n"
                "[01:05] Decision: Ship on Friday.\n"
                "[01:10] NOTE THAT THIS IS SPOKEN TEXT.",
            )

            json3_text = ap._parse_subtitle_file(json3_path)
            self.assertEqual(
                json3_text,
                "[00:02] First point\n[01:06] Follow up tomorrow.",
            )

            srv1_text = ap._parse_subtitle_file(srv1_path)
            self.assertEqual(
                srv1_text,
                "[00:01] Hello & welcome\n[01:02] Action item owned by Sam",
            )

    def test_subtitle_success_skips_audio_and_runs_downstream(self):
        captured_opts = {}

        class FakeSubtitleYDL:
            def __init__(self, opts):
                captured_opts["opts"] = opts

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                out_dir = os.path.dirname(captured_opts["opts"]["outtmpl"])
                sub_path = os.path.join(out_dir, "demo.en.srt")
                pathlib.Path(sub_path).write_text(SAMPLE_MANUAL_SRT, encoding="utf-8")
                return {
                    "id": "demo",
                    "requested_subtitles": {
                        "en": {"ext": "srt", "filepath": sub_path}
                    },
                }

        with (
            patch.object(ap.yt_dlp, "YoutubeDL", FakeSubtitleYDL),
            patch("main.get_youtube_transcript_supadata", return_value=None),
            patch("main.process_input") as process_mock,
            patch("main.transcribe_all") as transcribe_mock,
            patch("main.generate_title", return_value="Friday Launch"),
            patch("main.summarize", return_value="Summary bullet"),
            patch("main.extract_action_items", return_value="1. Ship Friday"),
            patch("main.extract_key_decisions", return_value="1. Ship Friday"),
            patch("main.extract_questions", return_value="No open questions found."),
            patch("main.build_rag_chain", return_value="MOCK_RAG_CHAIN") as rag_mock,
        ):
            result = app_main.run_pipeline("https://www.youtube.com/watch?v=demo1234567", "english")

        process_mock.assert_not_called()
        transcribe_mock.assert_not_called()
        self.assertTrue(captured_opts["opts"]["skip_download"])
        self.assertTrue(captured_opts["opts"]["writesubtitles"])
        self.assertTrue(captured_opts["opts"]["writeautomaticsub"])
        self.assertTrue(captured_opts["opts"]["ignore_no_formats_error"])
        self.assertIn("[01:05] Decision: Ship on Friday.", result["transcript"])
        rag_mock.assert_called_once_with(result["transcript"])
        self.assertEqual(result["rag_chain"], "MOCK_RAG_CHAIN")

    def test_auto_generated_subtitle_success_in_streamlit(self):
        class FakeAutoSubYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                out_dir = os.path.dirname(self.opts["outtmpl"])
                sub_path = os.path.join(out_dir, "demo.en.vtt")
                pathlib.Path(sub_path).write_text(SAMPLE_AUTO_VTT, encoding="utf-8")
                return {
                    "id": "demo",
                    "requested_subtitles": {
                        "en": {"ext": "vtt", "filepath": sub_path}
                    },
                }

        with (
            patch("utils.supadata_client.get_youtube_transcript_supadata", return_value=None),
            patch("utils.audio_processor.yt_dlp.YoutubeDL", FakeAutoSubYDL),
            patch("utils.audio_processor.download_youtube_audio") as audio_dl_mock,
            patch("core.transcriber.transcribe_all") as transcribe_mock,
            patch("core.summarizer.generate_title", return_value="Release Approval"),
            patch("core.summarizer.summarize", return_value="Approved release."),
            patch("core.extractor.extract_action_items", return_value="None"),
            patch("core.extractor.extract_key_decisions", return_value="Release approved"),
            patch("core.extractor.extract_questions", return_value="None"),
            patch("core.rag_engine.build_rag_chain", return_value="ST_RAG"),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="source_input").set_value("https://youtu.be/demo1234567")
            at.sidebar.button(key="analyse_btn").click().run()

        audio_dl_mock.assert_not_called()
        transcribe_mock.assert_not_called()
        self.assertFalse(at.exception)
        res = at.session_state["result"]
        self.assertIsNotNone(res)
        self.assertEqual(
            res["transcript"],
            "[00:00] All right, team.\n[00:03] We approved the release.",
        )
        self.assertEqual(res["rag_chain"], "ST_RAG")

    def test_no_subtitles_available_falls_back_to_audio(self):
        class FakeNoSubYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                return {"id": "nosub", "requested_subtitles": None}

        with (
            patch.object(ap.yt_dlp, "YoutubeDL", FakeNoSubYDL),
            patch("main.get_youtube_transcript_supadata", return_value=None),
            patch("main.process_input", return_value=["chunk_0.wav"]) as process_mock,
            patch("main.transcribe_all", return_value="Audio fallback transcript") as transcribe_mock,
            patch("main.generate_title", return_value="Fallback Title"),
            patch("main.summarize", return_value="Fallback summary"),
            patch("main.extract_action_items", return_value="No action items found."),
            patch("main.extract_key_decisions", return_value="No key decisions found."),
            patch("main.extract_questions", return_value="No open questions found."),
            patch("main.build_rag_chain", return_value="FALLBACK_RAG"),
        ):
            result = app_main.run_pipeline("https://www.youtube.com/watch?v=nosub123456", "hinglish")

        process_mock.assert_called_once_with("https://www.youtube.com/watch?v=nosub123456")
        transcribe_mock.assert_called_once_with(["chunk_0.wav"], "hinglish")
        self.assertEqual(result["transcript"], "Audio fallback transcript")

    def test_subtitle_download_failure_sanitizes_logs_and_falls_back(self):
        class FakeSubFailYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                raise yt_dlp.utils.DownloadError(
                    "Unable to download video subtitles: HTTP Error 429 "
                    "https://www.youtube.com/api/timedtext?v=abc&pot=SECRET_POT_999&signature=SECRET_SIG_888"
                )

        with (
            patch.object(ap.yt_dlp, "YoutubeDL", FakeSubFailYDL),
            self.assertLogs(ap._logger, level=logging.WARNING) as captured_logs,
        ):
            sub_result = ap.download_youtube_subtitles("https://www.youtube.com/watch?v=subfail1234")

        self.assertIsNone(sub_result)
        log_blob = "\n".join(captured_logs.output)
        self.assertNotIn("SECRET_POT_999", log_blob)
        self.assertNotIn("SECRET_SIG_888", log_blob)
        self.assertIn("https://www.youtube.com/api/timedtext?[REDACTED]", log_blob)

    def test_audio_download_http_403_raises_typed_error_and_prompts_upload(self):
        server = _LoopbackServer(("127.0.0.1", 0), _ForbiddenMediaHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                media_url = (
                    f"https://r1---sn.googlevideo.com/videoplayback?pot=SECRET_POT_1&sig=SECRET_SIG_2"
                )
                local_media_url = (
                    f"http://127.0.0.1:{port}/videoplayback?pot=SECRET_POT_1&sig=SECRET_SIG_2"
                )
                self.assertIn(
                    "https://r1---sn.googlevideo.com/videoplayback?[REDACTED]",
                    ap._sanitize_diagnostic(media_url),
                )

                class LoopbackYDL(yt_dlp.YoutubeDL):
                    def __init__(self, params=None, auto_init=True):
                        super().__init__(params=params, auto_init=False)
                        self.add_info_extractor(_Loopback403IE(self, local_media_url))

                with (
                    patch.dict(os.environ, {}, clear=False),
                    patch.object(ap, "_IS_LINUX", True),
                    patch.object(ap, "DOWNLOAD_DIR", tmpdir),
                    patch.object(ap, "_ensure_pot_server") as ensure_mock,
                    patch.object(ap.yt_dlp, "YoutubeDL", LoopbackYDL),
                ):
                    with self.assertRaises(ap.YouTubeMediaForbiddenError) as ctx:
                        ap.download_youtube_audio("https://loopback403.invalid/_Q-e_nczWqM")

                ensure_mock.assert_not_called()
                err_text = str(ctx.exception)
                self.assertIn("HTTP Error 403: Forbidden", err_text)
                self.assertNotIn("SECRET_POT_1", err_text)
                self.assertNotIn("SECRET_SIG_2", err_text)
        finally:
            server.shutdown()
            server.server_close()

        with (
            patch("utils.supadata_client.get_youtube_transcript_supadata", return_value=None),
            patch("utils.audio_processor.download_youtube_subtitles", return_value=None),
            patch(
                "utils.audio_processor.download_youtube_audio",
                side_effect=ap.YouTubeMediaForbiddenError("HTTP Error 403: Forbidden"),
            ),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="source_input").set_value("https://www.youtube.com/watch?v=blocked123")
            at.sidebar.button(key="analyse_btn").click().run()

        self.assertFalse(at.exception)
        self.assertTrue(at.session_state["youtube_403_blocked"])
        self.assertIsNone(at.session_state["result"])
        self.assertTrue(any("HTTP 403" in err.value for err in at.error))
        self.assertTrue(any("Or upload audio/video file" in err.value for err in at.error))

    def test_uploaded_audio_fallback_routes_through_existing_pipeline(self):
        seen_paths = []

        def fake_convert(path):
            seen_paths.append(path)
            self.assertTrue(os.path.isfile(path))
            out = os.path.splitext(path)[0] + "_converted.wav"
            pathlib.Path(out).write_bytes(b"WAV")
            return out

        def fake_chunk(wav_path):
            chunk = f"{wav_path}_chunk_0.wav"
            pathlib.Path(chunk).write_bytes(b"CHUNK")
            return [chunk]

        with (
            patch("utils.supadata_client.get_youtube_transcript_supadata") as supadata_mock,
            patch("utils.audio_processor.download_youtube_subtitles") as subs_mock,
            patch("utils.audio_processor.download_youtube_audio") as yt_dl_mock,
            patch("utils.audio_processor.convert_to_wav", side_effect=fake_convert),
            patch("utils.audio_processor.chunk_audio", side_effect=fake_chunk),
            patch("core.transcriber.transcribe_all", return_value="Uploaded transcript text") as transcribe_mock,
            patch("core.summarizer.generate_title", return_value="Uploaded Meeting"),
            patch("core.summarizer.summarize", return_value="Uploaded summary"),
            patch("core.extractor.extract_action_items", return_value="1. Review upload"),
            patch("core.extractor.extract_key_decisions", return_value="No key decisions found."),
            patch("core.extractor.extract_questions", return_value="No open questions found."),
            patch("core.rag_engine.build_rag_chain", return_value="UPLOAD_RAG"),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            # Keep blocked URL in text_input to prove uploaded file takes fallback precedence.
            at.sidebar.text_input(key="source_input").set_value("https://www.youtube.com/watch?v=blocked123")
            at.sidebar.file_uploader(key="media_uploader").upload("meeting.mp3", b"FAKE_MP3_BYTES").run()
            at.sidebar.button(key="analyse_btn").click().run()

        supadata_mock.assert_not_called()
        subs_mock.assert_not_called()
        yt_dl_mock.assert_not_called()
        self.assertFalse(at.exception)
        self.assertEqual(len(seen_paths), 1)
        self.assertTrue(seen_paths[0].endswith("meeting.mp3"))
        # Temp directory is cleaned up after processing.
        self.assertFalse(os.path.exists(seen_paths[0]))
        transcribe_mock.assert_called_once()
        res = at.session_state["result"]
        self.assertIsNotNone(res)
        self.assertEqual(res["transcript"], "Uploaded transcript text")
        self.assertEqual(res["rag_chain"], "UPLOAD_RAG")
        self.assertFalse(at.session_state["youtube_403_blocked"])

    def test_subtitle_language_selected_before_download_for_hinglish_and_english(self):
        requested_paths = []

        class MultiTrackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requested_paths.append(self.path)
                if self.path.startswith("/media/"):
                    self.send_response(500)
                    self.end_headers()
                    return
                lang_label = os.path.splitext(self.path.rsplit("/", 1)[-1])[0]
                body = f"WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nSelected track {lang_label}\n".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/vtt; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = _LoopbackServer(("127.0.0.1", 0), MultiTrackHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            url_for = lambda code: f"http://127.0.0.1:{port}/subs/{code}.vtt"
            scenarios = [
                (
                    "hinglish",
                    {},
                    {code: [{"ext": "vtt", "url": url_for(code)}] for code in ("es", "hi", "en", "en-IN", "hi-Latn", "fr")},
                    "Selected track hi-Latn",
                ),
                (
                    "hinglish",
                    {},
                    {code: [{"ext": "vtt", "url": url_for(code)}] for code in ("es", "hi", "en", "en-IN")},
                    "Selected track en-IN",
                ),
                (
                    "hinglish",
                    {},
                    {code: [{"ext": "vtt", "url": url_for(code)}] for code in ("es", "hi", "en")},
                    "Selected track en",
                ),
                (
                    "hinglish",
                    {},
                    {code: [{"ext": "vtt", "url": url_for(code)}] for code in ("es", "hi")},
                    "Selected track hi",
                ),
                (
                    "english",
                    {},
                    {code: [{"ext": "vtt", "url": url_for(code)}] for code in ("hi", "en-orig", "en", "en-US", "es")},
                    "Selected track en",
                ),
                (
                    "english",
                    {},
                    {code: [{"ext": "vtt", "url": url_for(code)}] for code in ("hi", "en-US", "en-orig", "es")},
                    "Selected track en-orig",
                ),
            ]

            for app_lang, manual_caps, auto_caps, expected_line in scenarios:
                requested_paths.clear()

                class TrackIE(InfoExtractor):
                    IE_NAME = "youtube"
                    _VALID_URL = r"https?://(?:www\.)?youtube\.com/watch\?v=(?P<id>[A-Za-z0-9_-]+)"

                    def _real_extract(self, url):
                        return {
                            "id": self._match_id(url),
                            "title": "subtitle_priority_test",
                            "formats": [
                                {
                                    "format_id": "251",
                                    "url": f"http://127.0.0.1:{port}/media/audio.webm",
                                    "ext": "webm",
                                    "vcodec": "none",
                                    "acodec": "opus",
                                }
                            ],
                            "subtitles": manual_caps,
                            "automatic_captions": auto_caps,
                        }

                class LoopbackSubtitleYDL(yt_dlp.YoutubeDL):
                    def __init__(self, params=None, auto_init=True):
                        super().__init__(params=params, auto_init=False)
                        self.add_info_extractor(TrackIE(self))

                with (
                    patch.object(ap, "_IS_LINUX", False),
                    patch.object(ap.yt_dlp, "YoutubeDL", LoopbackSubtitleYDL),
                ):
                    text = ap.download_youtube_subtitles(
                        "https://www.youtube.com/watch?v=multi123",
                        language=app_lang,
                    )

                self.assertEqual(len(requested_paths), 1, msg=f"Downloaded extra tracks: {requested_paths}")
                self.assertEqual(text, f"[00:01] {expected_line}")
        finally:
            server.shutdown()
            server.server_close()

        with self.assertRaises(FileNotFoundError):
            ap.process_input("does_not_exist_local_file.mp4")

    def test_empty_or_punctuation_only_subtitles_rejected(self):
        class FakeBlankSubYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                out_dir = os.path.dirname(self.opts["outtmpl"])
                blank_path = os.path.join(out_dir, "demo.en.vtt")
                pathlib.Path(blank_path).write_text(
                    "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n...\n",
                    encoding="utf-8",
                )
                return {
                    "id": "demo",
                    "requested_subtitles": {"en": {"ext": "vtt", "filepath": blank_path}},
                }

        with patch.object(ap.yt_dlp, "YoutubeDL", FakeBlankSubYDL):
            self.assertIsNone(ap.download_youtube_subtitles("https://www.youtube.com/watch?v=blank123"))

    def test_windows_behavior_unchanged(self):
        captured = {}

        class FakeWindowsYDL:
            def __init__(self, opts):
                captured["opts"] = opts

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                return {"requested_downloads": [{"filepath": "downloades/win_audio.wav"}]}

        env_clean = {k: v for k, v in os.environ.items() if k != "YTDLP_NO_PLUGINS"}
        with (
            patch.dict(os.environ, env_clean, clear=True),
            patch.object(ap, "_IS_LINUX", False),
            patch.object(ap, "_ensure_pot_server") as ensure_mock,
            patch.object(ap.yt_dlp, "YoutubeDL", FakeWindowsYDL),
        ):
            result = ap.download_youtube_audio("https://www.youtube.com/watch?v=win123")
            no_plugins_after = os.environ.get("YTDLP_NO_PLUGINS")

        ensure_mock.assert_not_called()
        self.assertIsNone(no_plugins_after)
        self.assertEqual(result, "downloades/win_audio.wav")
        opts = captured["opts"]
        self.assertNotIn("extractor_args", opts)
        self.assertNotIn("verbose", opts)
        self.assertNotIn("check_formats", opts)
        if ap._FFMPEG_DIR:
            self.assertEqual(opts.get("ffmpeg_location"), ap._FFMPEG_DIR)
        else:
            self.assertNotIn("ffmpeg_location", opts)

    def test_js_runtime_detection_and_subtitle_429_no_retries(self):
        captured_sub_opts = {}
        captured_audio_opts = {}

        fake_runtimes = {"deno": {"path": "C:/fake/deno.exe"}, "node": {"path": "C:/fake/node.exe"}}

        class Fake429SubYDL:
            def __init__(self, opts):
                captured_sub_opts.update(opts)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                raise yt_dlp.utils.DownloadError(
                    "Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests"
                )

        class FakeAudioYDL:
            def __init__(self, opts):
                captured_audio_opts.update(opts)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=True):
                return {"requested_downloads": [{"filepath": "downloades/test.wav"}]}

        with (
            patch.object(ap, "_detect_js_runtimes", return_value=fake_runtimes),
            patch.object(ap.yt_dlp, "YoutubeDL", Fake429SubYDL),
            self.assertLogs(ap._logger, level=logging.WARNING) as logs,
        ):
            result = ap.download_youtube_subtitles("https://www.youtube.com/watch?v=rate429")

        self.assertIsNone(result)
        self.assertEqual(captured_sub_opts.get("js_runtimes"), fake_runtimes)
        self.assertEqual(captured_sub_opts.get("retries"), 0)
        self.assertEqual(captured_sub_opts.get("fragment_retries"), 0)
        self.assertEqual(captured_sub_opts.get("extractor_retries"), 0)
        self.assertTrue(any("HTTP 429" in msg and "skipping subtitle retries" in msg for msg in logs.output))

        with (
            patch.object(ap, "_detect_js_runtimes", return_value=fake_runtimes),
            patch.object(ap.yt_dlp, "YoutubeDL", FakeAudioYDL),
        ):
            path = ap.download_youtube_audio("https://www.youtube.com/watch?v=audiojs")

        self.assertEqual(path, "downloades/test.wav")
        self.assertEqual(captured_audio_opts.get("js_runtimes"), fake_runtimes)

        detected = ap._detect_js_runtimes()
        self.assertIsInstance(detected, dict)
        for runtime_name, cfg in detected.items():
            self.assertIn(runtime_name, {"deno", "node", "bun", "quickjs"})
            self.assertTrue(os.path.isfile(cfg["path"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
