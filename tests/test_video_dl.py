import sys
import types
import unittest


def _install_video_dl_dependency_stubs():
    yt_dlp_module = types.ModuleType("yt_dlp")

    class YoutubeDL:
        def __init__(self, *_args, **_kwargs):
            pass

    yt_dlp_module.YoutubeDL = YoutubeDL
    sys.modules.setdefault("yt_dlp", yt_dlp_module)

    pyrogram_module = types.ModuleType("pyrogram")
    pyrogram_module.filters = types.SimpleNamespace(
        command=lambda *_args, **_kwargs: object(),
        text=object(),
        create=lambda *_args, **_kwargs: object(),
    )
    pyrogram_module.Client = type("Client", (), {})
    pyrogram_module.enums = types.SimpleNamespace(
        ParseMode=types.SimpleNamespace(HTML="HTML"),
        ChatType=types.SimpleNamespace(PRIVATE="private"),
    )
    sys.modules.setdefault("pyrogram", pyrogram_module)

    handlers_module = types.ModuleType("pyrogram.handlers")
    handlers_module.MessageHandler = type("MessageHandler", (), {})
    sys.modules.setdefault("pyrogram.handlers", handlers_module)

    types_module = types.ModuleType("pyrogram.types")
    types_module.Message = type("Message", (), {})
    sys.modules.setdefault("pyrogram.types", types_module)


_install_video_dl_dependency_stubs()
from modules.video_dl import is_allowed_video_url


class VideoDlTests(unittest.TestCase):
    def test_allowlisted_hosts_are_supported(self):
        self.assertTrue(is_allowed_video_url("https://www.youtube.com/watch?v=abc"))
        self.assertTrue(is_allowed_video_url("https://youtu.be/abc"))
        self.assertTrue(is_allowed_video_url("https://www.tiktok.com/@user/video/123"))

    def test_non_allowlisted_hosts_are_rejected(self):
        self.assertFalse(is_allowed_video_url("https://example.com/page"))
        self.assertFalse(is_allowed_video_url("not-a-url"))
