from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from iptv_manager import build_playlist, deduplicate, parse_m3u, validate_stream


class PlaylistTests(unittest.TestCase):
    def test_preserves_epg_logo_and_quoted_commas(self):
        entries = parse_m3u(
            '\ufeff#EXTM3U\n#EXTINF:-1 tvg-id="world.example" '
            'tvg-logo="https://example.test/logo,a.png",World, News\n'
            'stream.m3u8\n',
            "https://example.test/playlists/input.m3u",
        )
        self.assertEqual(build_playlist(entries), (
            '#EXTM3U\n#EXTINF:-1 tvg-id="world.example" '
            'tvg-logo="https://example.test/logo,a.png" group-title="News",World, News\n'
            'https://example.test/playlists/stream.m3u8\n'
        ))

    def test_merges_duplicate_metadata_and_keeps_alternate_feeds(self):
        entries = parse_m3u(
            '#EXTINF:-1,World News\nhttps://example.test/live?region=west\n'
            '#EXTINF:-1 tvg-id="world",World News HD\nhttps://EXAMPLE.test/live?region=west\n'
            '#EXTINF:-1 tvg-id="world",World News East\nhttps://example.test/live?region=east\n'
        )
        channels = deduplicate(entries)
        self.assertEqual(len(channels), 2)
        self.assertEqual(channels[0].name, "World News")
        self.assertEqual(channels[0].attrs["tvg-id"], "world")
        self.assertTrue(channels[1].url.endswith("region=east"))

    def test_group_priority_and_fallback(self):
        entries = parse_m3u(
            '#EXTINF:-1,Sports Talk\n#EXTGRP:Local Radio\nhttps://example.test/radio\n'
            '#EXTINF:-1 group-title="Local",Metro\nhttps://example.test/local\n'
            '#EXTINF:-1,Unlisted\nhttps://example.test/other\n'
        )
        playlist = build_playlist(entries)
        for category in ("Music", "Local", "Other"):
            self.assertIn(f'group-title="{category}"', playlist)


class StreamHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/hls")
            self.end_headers()
            return
        if self.path == "/outside":
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{self.server.server_port}/unexpected")
            self.end_headers()
            return
        if self.path == "/unexpected":
            self.server.outside_requested = True
        responses = {
            "/hls": ("application/vnd.apple.mpegurl", b"#EXTM3U\n#EXT-X-VERSION:3\n"),
            "/media": ("video/mp2t", b"test"),
            "/html": ("text/html", b"<html>Error</html>"),
            "/generic": ("text/plain", b"#EXTM3U\n#EXTINF:-1,Channel\n"),
            "/playlist": ("text/plain", b"#EXTM3U\n#EXTINF:-1,World News\nhls\n"),
        }
        if self.path not in responses:
            self.send_error(404)
            return
        mime, content = responses[self.path]
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format, *args):
        pass


class ValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StreamHandler)
        cls.server.outside_requested = False
        cls.worker = Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.hosts = {"127.0.0.1"}

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def test_accepts_hls_media_and_approved_redirects(self):
        for path in ("/hls", "/media", "/redirect"):
            with self.subTest(path=path):
                self.assertTrue(validate_stream(self.url + path, self.hosts))

    def test_rejects_errors_html_non_hls_and_unapproved_redirects(self):
        for path in ("/missing", "/html", "/generic", "/outside"):
            with self.subTest(path=path):
                self.assertFalse(validate_stream(self.url + path, self.hosts))
        self.assertFalse(self.server.outside_requested)
        self.assertFalse(validate_stream(self.url + "/hls", set()))
        self.assertFalse(validate_stream("http://user@" + self.url[7:] + "/hls", self.hosts))

    def test_cli_imports_remote_and_local_sources(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.m3u").write_text(
                f'#EXTM3U\n#EXTINF:-1 tvg-id="world",World News\n{self.url}/hls\n'
                f'#EXTINF:-1,Movie Channel\n{self.url}/media\n',
                encoding="utf-8",
            )
            config = root / "sources.json"
            output = root / "kodi.m3u"
            config.write_text(json.dumps({
                "approved_hosts": list(self.hosts),
                "sources": [self.url + "/playlist", "local.m3u"],
            }), encoding="utf-8")
            subprocess.run(
                [sys.executable, "-m", "iptv_manager", "--config", str(config),
                 "--output", str(output)], check=True, capture_output=True,
            )
            playlist = output.read_text(encoding="utf-8")
            self.assertEqual(playlist.count("#EXTINF"), 2)
            self.assertIn('tvg-id="world" group-title="News"', playlist)
            self.assertIn('group-title="Movies"', playlist)


if __name__ == "__main__":
    unittest.main()
