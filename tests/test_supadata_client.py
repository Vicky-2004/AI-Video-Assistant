import logging
import os
import sys
import types
import unittest
from unittest.mock import patch

import requests
from streamlit.testing.v1 import AppTest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP_PATH = os.path.join(REPO_ROOT, "app.py")
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import main as app_main
import utils.supadata_client as sc


class _FakeResponse:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class SupadataClientTests(unittest.TestCase):
    def test_sync_200_plain_text_and_hinglish_lang(self):
        calls = []

        def fake_get(url, params=None, headers=None, timeout=None):
            calls.append((url, params, headers, timeout))
            return _FakeResponse(
                200,
                {"content": "  Line one.\n\n  Line two.  ", "lang": params["lang"]},
            )

        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", side_effect=fake_get),
        ):
            en_text = sc.get_youtube_transcript_supadata(
                "https://www.youtube.com/watch?v=abc123", language="english"
            )
            hi_text = sc.get_youtube_transcript_supadata(
                "https://www.youtube.com/watch?v=abc123", language="hinglish"
            )

        self.assertEqual(en_text, "Line one.\nLine two.")
        self.assertEqual(hi_text, "Line one.\nLine two.")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "https://api.supadata.ai/v1/transcript")
        self.assertEqual(
            calls[0][1],
            {
                "url": "https://www.youtube.com/watch?v=abc123",
                "text": "true",
                "mode": "auto",
                "lang": "en",
            },
        )
        self.assertEqual(calls[1][1]["lang"], "hi")
        self.assertEqual(calls[0][2], {"x-api-key": "sup_test_key_123"})
        self.assertEqual(calls[0][3], sc.DEFAULT_REQUEST_TIMEOUT)

    def test_sync_200_timestamped_chunks(self):
        payload = {
            "content": [
                {"lang": "en", "text": "Hello everyone.", "offset": 0, "duration": 1500},
                {"lang": "en", "text": "", "offset": 2000, "duration": 500},
                {"lang": "en", "text": "Release stays on Friday.", "offset": 65000, "duration": 2000},
                {"lang": "en", "text": "No offset chunk.", "offset": True},
            ]
        }

        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", return_value=_FakeResponse(200, payload)),
        ):
            transcript = sc.get_youtube_transcript_supadata("https://youtu.be/xyz987")

        self.assertEqual(
            transcript,
            "[00:00] Hello everyone.\n[01:05] Release stays on Friday.\nNo offset chunk.",
        )

    def test_async_202_job_polling_completed_failed_and_timeout(self):
        poll_urls = []
        responses = [
            _FakeResponse(202, {"jobId": "job_abc_123"}),
            _FakeResponse(200, {"status": "queued"}),
            _FakeResponse(200, {"status": "active"}),
            _FakeResponse(200, {"status": "completed", "content": "Async transcript ready."}),
        ]

        def fake_get(url, params=None, headers=None, timeout=None):
            poll_urls.append((url, headers))
            return responses.pop(0)

        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", side_effect=fake_get),
            patch.object(sc.time, "sleep") as sleep_mock,
        ):
            result = sc.get_youtube_transcript_supadata(
                "https://www.youtube.com/watch?v=longvideo",
                poll_interval=0.01,
                max_wait_seconds=10.0,
            )

        self.assertEqual(result, "Async transcript ready.")
        self.assertEqual(len(poll_urls), 4)
        self.assertEqual(poll_urls[1][0], "https://api.supadata.ai/v1/transcript/job_abc_123")
        self.assertEqual(poll_urls[1][1], {"x-api-key": "sup_test_key_123"})
        self.assertEqual(sleep_mock.call_count, 2)

        failed_responses = [
            _FakeResponse(202, {"jobId": "job_fail"}),
            _FakeResponse(200, {"status": "failed", "error": "transcription failed"}),
        ]
        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", side_effect=failed_responses),
        ):
            self.assertIsNone(
                sc.get_youtube_transcript_supadata("https://www.youtube.com/watch?v=fail")
            )

        timeout_responses = [
            _FakeResponse(202, {"jobId": "job_timeout"}),
            _FakeResponse(200, {"status": "queued"}),
        ]
        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", side_effect=timeout_responses),
            patch.object(sc.time, "monotonic", side_effect=[0.0, 5.0]),
        ):
            self.assertIsNone(
                sc.get_youtube_transcript_supadata(
                    "https://www.youtube.com/watch?v=slow",
                    max_wait_seconds=1.0,
                )
            )

    def test_missing_api_key_and_streamlit_secrets_support(self):
        env_no_key = {k: v for k, v in os.environ.items() if k != "SUPADATA_API_KEY"}
        fake_st_empty = types.SimpleNamespace(secrets={})
        with (
            patch.dict(os.environ, env_no_key, clear=True),
            patch.dict(sys.modules, {"streamlit": fake_st_empty}),
            patch.object(sc.requests, "get") as get_mock,
        ):
            self.assertIsNone(
                sc.get_youtube_transcript_supadata("https://www.youtube.com/watch?v=nokey")
            )
        get_mock.assert_not_called()

        fake_st_with_key = types.SimpleNamespace(secrets={"SUPADATA_API_KEY": "secret_from_st_999"})
        with (
            patch.dict(os.environ, env_no_key, clear=True),
            patch.dict(sys.modules, {"streamlit": fake_st_with_key}),
            patch.object(
                sc.requests, "get", return_value=_FakeResponse(200, {"content": "From secrets"})
            ) as get_mock_st,
        ):
            text = sc.get_youtube_transcript_supadata("https://www.youtube.com/watch?v=stkey")
        self.assertEqual(text, "From secrets")
        self.assertEqual(
            get_mock_st.call_args.kwargs["headers"],
            {"x-api-key": "secret_from_st_999"},
        )

    def test_http_errors_never_retry_and_redact_key_from_logs(self):
        secret = "sup_live_secret_SHOULD_NOT_APPEAR"
        for status_code in (401, 402, 404, 429, 500, 503):
            with (
                patch.dict(os.environ, {"SUPADATA_API_KEY": secret}, clear=False),
                patch.object(
                    sc.requests, "get", return_value=_FakeResponse(status_code)
                ) as get_mock,
                self.assertLogs(sc._logger, level=logging.WARNING) as logs,
            ):
                result = sc.get_youtube_transcript_supadata("https://www.youtube.com/watch?v=err")

            self.assertIsNone(result)
            # mode=auto must never retry on error because retries risk double billing.
            self.assertEqual(get_mock.call_count, 1)
            self.assertNotIn(secret, "\n".join(logs.output))

        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": secret}, clear=False),
            patch.object(
                sc.requests,
                "get",
                side_effect=requests.RequestException(f"Connection error with x-api-key={secret}"),
            ),
            self.assertLogs(sc._logger, level=logging.WARNING) as exc_logs,
        ):
            self.assertIsNone(
                sc.get_youtube_transcript_supadata("https://www.youtube.com/watch?v=neterr")
            )
        log_text = "\n".join(exc_logs.output)
        self.assertNotIn(secret, log_text)
        self.assertIn("[REDACTED]", log_text)

    def test_supadata_success_skips_ytdlp_in_main_and_streamlit(self):
        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(
                sc.requests,
                "get",
                return_value=_FakeResponse(200, {"content": "Supadata primary transcript"}),
            ),
            patch("main.download_youtube_subtitles") as subs_mock,
            patch("main.process_input") as process_mock,
            patch("main.transcribe_all") as transcribe_mock,
            patch("main.generate_title", return_value="Supadata Title"),
            patch("main.summarize", return_value="Supadata summary"),
            patch("main.extract_action_items", return_value="1. Action"),
            patch("main.extract_key_decisions", return_value="1. Decision"),
            patch("main.extract_questions", return_value="No open questions found."),
            patch("main.build_rag_chain", return_value="SUPADATA_RAG") as rag_mock,
        ):
            res = app_main.run_pipeline("https://www.youtube.com/watch?v=supa123", "english")

        subs_mock.assert_not_called()
        process_mock.assert_not_called()
        transcribe_mock.assert_not_called()
        rag_mock.assert_called_once_with("Supadata primary transcript")
        self.assertEqual(res["transcript"], "Supadata primary transcript")

        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(
                sc.requests,
                "get",
                return_value=_FakeResponse(200, {"content": "Supadata Streamlit transcript"}),
            ),
            patch("utils.audio_processor.download_youtube_subtitles") as st_subs_mock,
            patch("utils.audio_processor.download_youtube_audio") as st_dl_mock,
            patch("core.transcriber.transcribe_all") as st_transcribe_mock,
            patch("core.summarizer.generate_title", return_value="ST Supadata Title"),
            patch("core.summarizer.summarize", return_value="ST Supadata Summary"),
            patch("core.extractor.extract_action_items", return_value="None"),
            patch("core.extractor.extract_key_decisions", return_value="None"),
            patch("core.extractor.extract_questions", return_value="None"),
            patch("core.rag_engine.build_rag_chain", return_value="ST_SUPA_RAG"),
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="source_input").set_value("https://www.youtube.com/watch?v=supa456")
            at.sidebar.button(key="analyse_btn").click().run()

        st_subs_mock.assert_not_called()
        st_dl_mock.assert_not_called()
        st_transcribe_mock.assert_not_called()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["result"]["transcript"], "Supadata Streamlit transcript")
        self.assertEqual(at.session_state["result"]["rag_chain"], "ST_SUPA_RAG")

    def test_supadata_failure_falls_back_to_subtitles_then_403_upload(self):
        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", return_value=_FakeResponse(429)),
            patch("main.download_youtube_subtitles", return_value="Subtitle fallback text") as subs_mock,
            patch("main.process_input") as process_mock,
            patch("main.transcribe_all") as transcribe_mock,
            patch("main.generate_title", return_value="Fallback Sub Title"),
            patch("main.summarize", return_value="Summary"),
            patch("main.extract_action_items", return_value="None"),
            patch("main.extract_key_decisions", return_value="None"),
            patch("main.extract_questions", return_value="None"),
            patch("main.build_rag_chain", return_value="SUB_FALLBACK_RAG"),
        ):
            res = app_main.run_pipeline("https://www.youtube.com/watch?v=fallback1", "english")

        subs_mock.assert_called_once()
        process_mock.assert_not_called()
        transcribe_mock.assert_not_called()
        self.assertEqual(res["transcript"], "Subtitle fallback text")

        from utils.audio_processor import YouTubeMediaForbiddenError

        with (
            patch.dict(os.environ, {"SUPADATA_API_KEY": "sup_test_key_123"}, clear=False),
            patch.object(sc.requests, "get", return_value=_FakeResponse(502)),
            patch("utils.audio_processor.download_youtube_subtitles", return_value=None) as st_subs_mock,
            patch(
                "utils.audio_processor.download_youtube_audio",
                side_effect=YouTubeMediaForbiddenError("HTTP Error 403: Forbidden"),
            ) as st_audio_mock,
        ):
            at = AppTest.from_file(APP_PATH, default_timeout=15).run()
            at.sidebar.text_input(key="source_input").set_value("https://www.youtube.com/watch?v=blocked403")
            at.sidebar.button(key="analyse_btn").click().run()

        st_subs_mock.assert_called_once()
        st_audio_mock.assert_called_once()
        self.assertFalse(at.exception)
        self.assertTrue(at.session_state["youtube_403_blocked"])
        self.assertTrue(any("HTTP 403" in err.value for err in at.error))


if __name__ == "__main__":
    unittest.main(verbosity=2)
