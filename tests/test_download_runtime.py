import asyncio
import unittest

from modules import download_runtime


class DownloadRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_with_backoff_recovers_transient_error(self):
        attempts = {"count": 0}

        async def flaky_operation():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise TimeoutError("timed out")
            return "ok"

        result = await download_runtime.retry_with_backoff("unit_test_operation", flaky_operation, download_runtime.LOGGER)
        self.assertEqual(result, "ok")
        self.assertEqual(attempts["count"], 2)

    async def test_retry_with_backoff_does_not_retry_non_transient(self):
        attempts = {"count": 0}

        async def failing_operation():
            attempts["count"] += 1
            raise ValueError("unsupported url")

        with self.assertRaises(ValueError):
            await download_runtime.retry_with_backoff("unit_test_operation", failing_operation, download_runtime.LOGGER)
        self.assertEqual(attempts["count"], 1)

    def test_classify_error_categories(self):
        self.assertEqual(download_runtime.classify_error(asyncio.TimeoutError("timed out")), "timeout")
        self.assertEqual(download_runtime.classify_error(Exception("Too many requests 429")), "transient_network")
        self.assertEqual(download_runtime.classify_error(Exception("Unsupported URL")), "unsupported_url")
        self.assertEqual(download_runtime.classify_error(Exception("Private video, sign in required")), "access_restricted")
        self.assertEqual(
            download_runtime.classify_error(Exception("Instagram sent an empty media response; use cookies-from-browser")),
            "access_restricted",
        )

    def test_strip_ansi(self):
        raw = "\u001b[0;31mERROR:\u001b[0m Something failed"
        self.assertEqual(download_runtime.strip_ansi(raw), "ERROR: Something failed")
