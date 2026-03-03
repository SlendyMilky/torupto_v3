import os
import unittest
from unittest.mock import patch

from modules.fallback_providers import DdInstagramProvider, GenericApiProvider, SssInstagramProvider


class DummyResponse:
    def __init__(self, status_code=200, headers=None, payload=None, text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload or {}
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http error")

    def json(self):
        return self._payload


class FallbackProvidersTests(unittest.TestCase):
    def test_ddinstagram_provider_transforms_url(self):
        provider = DdInstagramProvider()
        resolution = provider.resolve("https://www.instagram.com/reel/abc123/")
        self.assertIsNotNone(resolution)
        self.assertEqual(resolution.kind, "source_url")
        self.assertIn("ddinstagram.com", resolution.url)

    @patch("modules.fallback_providers.requests.get")
    def test_generic_api_provider_parses_json_url(self, mock_get):
        mock_get.return_value = DummyResponse(
            headers={"content-type": "application/json"},
            payload={"data": {"url": "https://cdn.example.com/video.mp4"}},
        )
        provider = GenericApiProvider(name="test_api", endpoint_template="https://api.example.com?url={url}")
        resolution = provider.resolve("https://www.instagram.com/reel/abc123/")
        self.assertIsNotNone(resolution)
        self.assertEqual(resolution.kind, "media_url")
        self.assertEqual(resolution.url, "https://cdn.example.com/video.mp4")

    @patch("modules.fallback_providers.requests.get")
    def test_generic_api_provider_handles_plain_text_url(self, mock_get):
        mock_get.return_value = DummyResponse(
            headers={"content-type": "text/plain"},
            text="https://cdn.example.com/video.mp4",
        )
        provider = GenericApiProvider(name="test_api", endpoint_template="https://api.example.com?url={url}")
        resolution = provider.resolve("https://www.instagram.com/reel/abc123/")
        self.assertIsNotNone(resolution)
        self.assertEqual(resolution.url, "https://cdn.example.com/video.mp4")

    def test_generic_api_provider_list_build_from_env(self):
        old_value = os.getenv("FALLBACK_PROVIDER_ENDPOINTS")
        try:
            os.environ["FALLBACK_PROVIDER_ENDPOINTS"] = "https://a.example?url={url}, https://b.example?q={url}"
            from modules.fallback_providers import _build_api_providers

            providers = _build_api_providers()
            self.assertEqual(len(providers), 2)
        finally:
            if old_value is None:
                os.environ.pop("FALLBACK_PROVIDER_ENDPOINTS", None)
            else:
                os.environ["FALLBACK_PROVIDER_ENDPOINTS"] = old_value

    @patch("modules.fallback_providers.requests.Session")
    def test_sssinstagram_provider_extracts_media_url(self, mock_session_cls):
        class FakeResponse:
            status_code = 200
            text = '<a href="https://cdn.example.com/path/video.mp4">Download</a>'

        fake_session = mock_session_cls.return_value
        fake_session.get.return_value = FakeResponse()
        fake_session.post.return_value = FakeResponse()

        provider = SssInstagramProvider()
        resolution = provider.resolve("https://www.instagram.com/reel/abc123/")
        self.assertIsNotNone(resolution)
        self.assertEqual(resolution.kind, "media_url")
        self.assertIn("video.mp4", resolution.url)

    @patch("modules.fallback_providers.requests.Session")
    def test_sssinstagram_provider_ignores_provider_homepage(self, mock_session_cls):
        class FakeResponse:
            status_code = 200
            text = '<a href="https://sssinstagram.com/fr">Accueil</a>'

        fake_session = mock_session_cls.return_value
        fake_session.get.return_value = FakeResponse()
        fake_session.post.return_value = FakeResponse()

        provider = SssInstagramProvider()
        resolution = provider.resolve("https://www.instagram.com/reel/abc123/")
        self.assertIsNone(resolution)

    @patch("modules.fallback_providers.requests.Session")
    def test_sssinstagram_provider_unwraps_nested_url(self, mock_session_cls):
        class FakeResponse:
            status_code = 200
            text = '<a href="https://service.example/download?url=https%3A%2F%2Fcdn.example.com%2Fclip.mp4">DL</a>'

        fake_session = mock_session_cls.return_value
        fake_session.get.return_value = FakeResponse()
        fake_session.post.return_value = FakeResponse()

        provider = SssInstagramProvider()
        resolution = provider.resolve("https://www.instagram.com/reel/abc123/")
        self.assertIsNotNone(resolution)
        self.assertEqual(resolution.url, "https://cdn.example.com/clip.mp4")
