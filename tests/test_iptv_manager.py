from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gzip
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from iptv_manager import (
    NUMBERING_STATE_KEY, Channel, Validation, build_playlist, categorize,
    category_overrides, deduplicate, match_epg, parse_m3u, refresh,
    update_history, validate_stream, xmltv_index,
)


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


    def test_metadata_name_and_override_categories(self):
        channel, = parse_m3u(
            '#EXTINF:-1 tvg-id="metro" genre="Sports|Culture",MÉTRO_News\n'
            'https://example.test/live\n'
        )
        self.assertEqual(categorize(channel), ["Sports", "Culture"])
        by_name = category_overrides({"category_overrides": {"Métro News": ["Local", "News"]}})
        self.assertEqual(categorize(channel, by_name), ["Local", "News"])
        by_name["id:metro"] = ["Override"]
        self.assertEqual(categorize(channel, by_name), ["Override"])
        with self.assertRaises(ValueError):
            category_overrides({"category_overrides": {"Metro": ["News;Sports"]}})

    def test_endpoint_normalization_preserves_region_and_alternatives(self):
        channels = parse_m3u(
            '#EXTINF:-1 tvg-region="West",Metro West\nhttps://example.test:443/live#one\n'
            '#EXTINF:-1 tvg-region="West",METRO WEST\nhttps://EXAMPLE.test/live#two\n'
            '#EXTINF:-1 tvg-region="East",Metro East\nhttps://example.test/live\n'
            '#EXTINF:-1 tvg-region="West",Metro West\nhttps://example.test/live?alt=1\n'
        )
        unique = deduplicate(channels)
        self.assertEqual([item.name for item in unique], ["Metro West", "Metro East", "Metro West"])

    def test_epg_alias_ambiguity_and_region_preservation(self):
        guide = xmltv_index(b"""
          <tv>
            <channel id="west"><display-name>Metro West</display-name></channel>
            <channel id="east"><display-name>Metro East</display-name></channel>
            <channel id="alpha"><display-name>Shared</display-name></channel>
            <channel id="beta"><display-name>Shared</display-name></channel>
          </tv>
        """)
        channels = parse_m3u(
            '#EXTINF:-1,METRO-WEST HD\nhttps://example.test/a\n'
            '#EXTINF:-1,Shared\nhttps://example.test/b\n'
            '#EXTINF:-1,Metro East +1\nhttps://example.test/c\n'
            '#EXTINF:-1 tvg-id="provided",Metro East\nhttps://example.test/d\n'
        )
        counts = match_epg(channels, guide)
        self.assertEqual(counts, {"existing": 1, "matched": 1, "ambiguous": 1, "unmatched": 1})
        self.assertEqual([channel.attrs.get("tvg-id") for channel in channels],
                         ["west", None, None, "provided"])



class HistoryUpgradeTests(unittest.TestCase):
    def test_legacy_temporary_counters_migrate_once(self):
        entry = Channel("Station", "https://example.invalid/live")
        results = {entry.url: Validation("temporary", "timeout")}
        history = {"feed": dict(consecutive_failures=3, seen_available=True,
                                last_status="temporary")}
        report = {}
        self.assertEqual(update_history([entry], ["feed"], results, history, report), [entry])
        self.assertEqual(history["feed"], dict(consecutive_failures=0, seen_available=True,
                                              last_status="temporary", failure_policy=2))
        self.assertEqual((report["carried_forward"], report["quarantined"]), (1, 0))

        results[entry.url] = Validation("broken", "http_404")
        self.assertEqual(update_history([entry], ["feed"], results, history, report), [])
        results[entry.url] = Validation("temporary", "timeout")
        for _ in range(2):
            self.assertEqual(update_history([entry], ["feed"], results, history, report), [])
            self.assertEqual(history["feed"]["consecutive_failures"], 1)

    def test_migration_keeps_confirmed_or_versioned_streaks(self):
        entry = Channel("Station", "https://example.invalid/live")
        for state in (
            dict(last_status="broken"),
            dict(last_status="rejected"),
            dict(last_status="temporary", failure_policy=2),
            dict(last_status="temporary", failure_policy=3),
        ):
            with self.subTest(state=state):
                history = {"feed": dict(consecutive_failures=3, seen_available=True, **state)}
                report = {}
                results = {entry.url: Validation("temporary", "timeout")}
                self.assertEqual(update_history([entry], ["feed"], results, history, report), [])
                expected = dict(last_status="temporary", consecutive_failures=3, seen_available=True,
                                failure_policy=state.get("failure_policy", 2))
                self.assertEqual(history["feed"], expected)
                self.assertEqual(report["quarantined"], 1)

    def test_migration_does_not_carry_unverified_feed_forward(self):
        entry = Channel("Station", "https://example.invalid/live")
        history = {"feed": dict(consecutive_failures=3, seen_available=False, last_status="temporary")}
        report = {}
        results = {entry.url: Validation("temporary", "timeout")}
        self.assertEqual(update_history([entry], ["feed"], results, history, report), [])
        self.assertFalse(history["feed"]["seen_available"])
        self.assertEqual(report["carried_forward"], 0)


class ChannelNumberTests(unittest.TestCase):
    def test_stable_numbers_survive_reorder_failure_disappearance_and_restore(self):
        with TemporaryDirectory() as directory:
            config_dir = Path(directory)
            source = config_dir / "lineup.m3u"
            config = {"approved_hosts": ["example.invalid"], "sources": [source.name],
                      "stable_channel_numbers": True}
            history = {}

            def run(entries, failed=False):
                source.write_text("#EXTM3U\n" + "".join(
                    f'#EXTINF:-1 tvg-id="{entry}",{entry}\nhttps://example.invalid/{entry}\n'
                    for entry in entries
                ))
                report = {"outcome": "failed"}
                probe = Validation("broken", "http_404") if failed else Validation("available", "test")
                with patch("iptv_manager.validate_stream", return_value=probe):
                    result = refresh(config, config_dir, report, history)
                return (None if result is None else
                        {entry.name: entry.attrs.get("tvg-chno") for entry in parse_m3u(result)})

            self.assertEqual(run(["A", "B"]), {"A": "1", "B": "2"})
            ledger = history[NUMBERING_STATE_KEY].copy()
            self.assertEqual(run(["B", "A"]), {"B": "2", "A": "1"})
            self.assertIsNone(run(["A", "B", "C"], failed=True))
            self.assertEqual(history[NUMBERING_STATE_KEY], ledger)
            self.assertEqual(run(["B", "C"]), {"B": "2", "C": "3"})
            self.assertEqual(run(["C", "A", "B"]), {"C": "3", "A": "1", "B": "2"})
            config["stable_channel_numbers"] = False
            self.assertEqual(run(["C", "A"]), {"C": None, "A": None})
            config["stable_channel_numbers"] = True
            self.assertEqual(run(["B", "D"]), {"B": "2", "D": "4"})

    def test_numbered_lineup_deduplicates_and_categorizes_distinct_alternates(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lineup = root / "lineup.m3u"
            config = {"approved_hosts": ["example.invalid"], "sources": [lineup.name],
                      "stable_channel_numbers": True}
            primary = "https://example.invalid/city?feed=main"
            backup = "https://example.invalid/city?feed=backup"

            def run(urls, history):
                lineup.write_text("#EXTM3U\n" + "".join(
                    f'#EXTINF:-1 tvg-id="city",City News Sports\n{url}\n' for url in urls
                ))
                report = {"outcome": "failed"}
                with patch("iptv_manager.validate_stream",
                           return_value=Validation("available", "fixture")) as probe:
                    output = refresh(config, root, report, history)
                self.assertEqual(probe.call_count, 2)
                self.assertEqual(report["duplicates_removed"], 1)
                self.assertEqual(report["category_counts"], {"News": 2, "Sports": 2})
                entries = parse_m3u(output)
                self.assertEqual(len(entries), 2)
                self.assertTrue(all(c.attrs["tvg-id"] == "city" for c in entries))
                self.assertTrue(all(c.attrs["group-title"] == "News;Sports" for c in entries))
                return {c.url: c.attrs["tvg-chno"] for c in entries}

            history = {}
            self.assertEqual(run([primary, primary, backup], history), {primary: "1", backup: "2"})
            restored = json.loads(json.dumps(history))
            self.assertEqual(run([backup, primary, backup], restored), {primary: "1", backup: "2"})

    def test_trusted_stable_ids_adopt_numbers_then_survive_rotation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lineup = root / "lineup.m3u"
            config = {"approved_hosts": ["example.invalid"], "sources": [lineup.name],
                      "stable_channel_numbers": True}
            history = {}

            def run(rows, *, failed_url=None):
                lineup.write_text("#EXTM3U\n" + "".join(
                    '#EXTINF:-1 tvg-id="same"' + (f' x-stable-feed-id="{stable}"' if stable else "")
                    + f',Station\nhttps://example.invalid/{url}\n' for stable, url in rows
                ))
                report = {"outcome": "failed"}

                def probe(url, _hosts):
                    status = "temporary" if failed_url and url.endswith(failed_url) else "available"
                    return Validation(status, "fixture")

                with patch("iptv_manager.validate_stream", side_effect=probe):
                    output = refresh(config, root, report, history)
                return {c.url.rsplit("/", 1)[1]: c.attrs["tvg-chno"] for c in parse_m3u(output)}

            original = [("main", "main?t=old"), ("backup", "backup?t=old")]
            self.assertEqual(run(original), {"main?t=old": "1", "backup?t=old": "2"})
            legacy_keys = set(history[NUMBERING_STATE_KEY])
            self.assertEqual(run([("", "main?t=old"), ("", "backup?t=old")]),
                             {"main?t=old": "1", "backup?t=old": "2"})
            config["stable_feed_id_sources"] = [lineup.name]
            self.assertEqual(run(original), {"main?t=old": "1", "backup?t=old": "2"})
            self.assertFalse(legacy_keys & set(history[NUMBERING_STATE_KEY]))
            self.assertEqual(len(history[NUMBERING_STATE_KEY]), 2)
            rotated = [("backup", "backup?t=new"), ("main", "main?t=new")]
            self.assertEqual(run(rotated, failed_url="main?t=new"), {"backup?t=new": "2"})
            self.assertEqual(run(rotated), {"backup?t=new": "2", "main?t=new": "1"})
            self.assertFalse(legacy_keys & {key for key in history if key != NUMBERING_STATE_KEY})
            self.assertNotIn("t=new", json.dumps(history))

    def test_stable_feed_identity_ambiguity_fails_before_probes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lineup = root / "lineup.m3u"
            config = {"approved_hosts": ["example.invalid"], "sources": [lineup.name],
                      "stable_channel_numbers": True, "stable_feed_id_sources": [lineup.name]}
            for second_id, second_url in (("stable", "backup"), ("other", "main"),
                                          ("invalid token", "backup")):
                with self.subTest(second_id=second_id, second_url=second_url):
                    lineup.write_text('#EXTM3U\n#EXTINF:-1 x-stable-feed-id="stable",Station\n'
                                      'https://example.invalid/main\n'
                                      f'#EXTINF:-1 x-stable-feed-id="{second_id}",Station\n'
                                      f'https://example.invalid/{second_url}\n')
                    with patch("iptv_manager.validate_stream") as probe, self.assertRaises(ValueError):
                        refresh(config, root, {}, {})
                    probe.assert_not_called()

    def test_only_explicit_local_sources_can_claim_stable_ids(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            remote = "https://example.invalid/external.m3u"
            config = {"approved_hosts": ["example.invalid"], "sources": ["operator.m3u", remote],
                      "stable_channel_numbers": True, "stable_feed_id_sources": ["operator.m3u"]}

            def source(name, *_args):
                feed = "main" if name == "operator.m3u" else "untrusted"
                return (f'#EXTM3U\n#EXTINF:-1 x-stable-feed-id="main",Station\n'
                        f'https://example.invalid/{feed}\n'.encode(), "")

            with patch("iptv_manager.read_source", side_effect=source) as read, \
                 patch("iptv_manager.validate_stream", return_value=Validation("available", "fixture")):
                output = refresh(config, root, {"outcome": "failed"}, {})
                self.assertEqual([c.attrs["tvg-chno"] for c in parse_m3u(output)], ["1", "2"])
                self.assertNotIn("x-stable-feed-id", output)
                self.assertEqual(read.call_count, 2)
                config["stable_feed_id_sources"].append(remote)
                with self.assertRaises(ValueError):
                    refresh(config, root, {}, {})
                self.assertEqual(read.call_count, 2)

    def test_invalid_or_ambiguous_number_ledgers_are_rejected(self):
        from iptv_manager import number_channels

        with self.assertRaises(ValueError):
            number_channels([], {}, {"a" * 64: 1, "b" * 64: 1})
        channel = Channel("Station", "https://example.invalid/main")
        ledger = {"a" * 64: 1, "b" * 64: 2}
        with self.assertRaises(ValueError):
            number_channels([channel], {id(channel): "a" * 64}, ledger,
                            legacy_keys={id(channel): "b" * 64})
        self.assertEqual(ledger, {"a" * 64: 1, "b" * 64: 2})


class StreamHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in self.server.removed:
            self.send_error(410)
            return
        if self.path in self.server.unavailable:
            self.send_error(503)
            return
        if self.path in {"/gone", "/busy", "/limited"}:
            self.send_error({"/gone": 410, "/busy": 503, "/limited": 429}[self.path])
            return
        if self.path == "/range" and self.headers.get("Range"):
            self.send_error(416)
            return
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
            "/hls": ("application/vnd.apple.mpegurl",
                     b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg.ts\n"),
            "/seg.ts": ("video/mp2t", (b"\x47" + bytes(187)) * 3),
            "/master": ("application/vnd.apple.mpegurl",
                        b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",'
                        b'DEFAULT=YES,URI="a/media.m3u8"\n'
                        b'#EXT-X-STREAM-INF:BANDWIDTH=240000,RESOLUTION=640x480,AUDIO="aud"\n'
                        b'v/media.m3u8\n'),
            "/v/media.m3u8": ("application/vnd.apple.mpegurl",
                             b'#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MAP:URI="init.mp4"\n'
                             b'#EXTINF:4,\nvideo.m4s\n'),
            "/a/media.m3u8": ("application/vnd.apple.mpegurl",
                             b'#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MAP:URI="init.mp4"\n'
                             b'#EXTINF:4,\naudio.m4s\n'),
            "/v/init.mp4": ("video/mp4", b"\0\0\0\x08ftyp"),
            "/a/init.mp4": ("audio/mp4", b"\0\0\0\x08ftyp"),
            "/v/video.m4s": ("video/mp4", b"\0\0\0\x08moof"),
            "/a/audio.m4s": ("audio/mp4", b"\0\0\0\x08moof"),
            "/invalid-segment": ("application/vnd.apple.mpegurl",
                                 b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nhtml\n"),
            "/outside-segment": ("application/vnd.apple.mpegurl",
                                 (f"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n"
                                  f"http://localhost:{self.server.server_port}/unexpected\n").encode()),
            "/range": ("video/mp2t", b"test"),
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
        cls.server.unavailable = set()
        cls.server.removed = set()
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
        for path in ("/hls", "/media", "/redirect", "/range"):
            with self.subTest(path=path):
                self.assertEqual(validate_stream(self.url + path, self.hosts).status, "available")

    def test_master_sample_requires_video_init_and_external_audio(self):
        probe = lambda: validate_stream(self.url + "/master", self.hosts)
        valid = probe()
        self.assertEqual(valid.status, "available")
        self.assertTrue(valid.manifest_reachable)
        self.assertTrue(valid.sample_usable)
        self.addCleanup(self.server.removed.clear)
        for resource in ("/v/init.mp4", "/v/video.m4s", "/a/audio.m4s"):
            with self.subTest(resource=resource):
                self.server.removed.clear()
                self.server.removed.add(resource)
                result = probe()
                self.assertEqual((result.status, result.reason), ("temporary", "hls_resource_http_410"))
                self.assertTrue(result.manifest_reachable)
                self.assertFalse(result.sample_usable)
        spoof = validate_stream(self.url + "/invalid-segment", self.hosts)
        self.assertEqual(spoof.reason, "unrecognized_hls_sample")
        self.assertTrue(spoof.manifest_reachable)
        self.assertFalse(spoof.sample_usable)
        outside = validate_stream(self.url + "/outside-segment", self.hosts)
        self.assertEqual((outside.status, outside.reason), ("temporary", "unapproved_hls_resource"))
        self.assertTrue(outside.manifest_reachable)
        self.assertFalse(self.server.outside_requested)

    def test_classifies_broken_temporary_and_disallowed_urls(self):
        expected = {
            "/missing": ("broken", "http_404"),
            "/gone": ("broken", "http_410"),
            "/busy": ("temporary", "http_503"),
            "/limited": ("temporary", "http_429"),
            "/html": ("temporary", "unexpected_content"),
            "/generic": ("temporary", "unexpected_content"),
            "/outside": ("rejected", "invalid_or_unapproved_url"),
        }
        for path, outcome in expected.items():
            with self.subTest(path=path):
                result = validate_stream(self.url + path, self.hosts)
                self.assertEqual((result.status, result.reason), outcome)
        self.assertFalse(self.server.outside_requested)
        self.assertEqual(validate_stream(self.url + "/hls", set()).status, "rejected")
        self.assertEqual(
            validate_stream("http://user@" + self.url[7:] + "/hls", self.hosts).status,
            "rejected",
        )

    def test_cli_imports_remote_and_local_sources(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "local.m3u").write_text(
                f'#EXTM3U\n#EXTINF:-1 tvg-id="world",World News\n{self.url}/hls\n'
                f'#EXTINF:-1 group-title="Sports",Movie Channel\n{self.url}/media\n'
                f'#EXTINF:-1 radio="true",Aurora\n{self.url}/range\n',
                encoding="utf-8",
            )
            config = root / "sources.json"
            output = root / "kodi.m3u"
            (root / "guide.xml.gz").write_bytes(gzip.compress(
                b'<tv><channel id="cinema"><display-name>Movie Channel</display-name></channel></tv>'
            ))
            (root / "publisher-categories.json").write_text(
                json.dumps({"id:cinema": ["Movies", "Entertainment"]})
            )
            config.write_text(json.dumps({
                "approved_hosts": list(self.hosts),
                "sources": [self.url + "/playlist", "local.m3u"],
                "xmltv": "guide.xml.gz",
                "channel_metadata": "publisher-categories.json",
            }), encoding="utf-8")
            subprocess.run(
                [sys.executable, "-m", "iptv_manager", "--config", str(config),
                 "--output", str(output), "--report", str(root / "report.json"),
                 "--state", str(root / "state.json")],
                check=True, capture_output=True,
            )
            playlist = output.read_text(encoding="utf-8")
            self.assertEqual(playlist.count("#EXTINF"), 3)
            self.assertIn('tvg-id="world" group-title="News"', playlist)
            self.assertIn('tvg-id="cinema" group-title="Movies;Entertainment"', playlist)
            self.assertNotIn('group-title="Sports"', playlist)
            self.assertIn('radio="true" group-title="Other",Aurora', playlist)
            self.assertEqual(playlist.count('radio='), 1)
            report = json.loads((root / "report.json").read_text())
            self.assertEqual(report["imported_channels"], 4)
            self.assertEqual(report["unique_channels"], 3)
            self.assertEqual(report["duplicates_removed"], 1)
            self.assertEqual(report["validation"]["available"], 3)
            self.assertEqual(report["epg"]["matched"], 1)
            self.assertEqual(report["category_counts"], {"News": 1, "Movies": 1, "Entertainment": 1, "Other": 1})

    def test_failed_refresh_keeps_previous_output(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "sources.json"
            output = root / "playlist.m3u"
            report_file = root / "report.json"
            command = [sys.executable, "-m", "iptv_manager", "--config", str(config),
                       "--output", str(output), "--report", str(report_file),
                       "--state", str(root / "state.json")]
            config.write_text(json.dumps({
                "approved_hosts": list(self.hosts), "sources": ["local.m3u"],
            }))
            source = root / "local.m3u"
            available = f"#EXTM3U\n#EXTINF:-1,News\n{self.url}/hls\n"
            source.write_text(available + f"#EXTINF:-1,Gone\n{self.url}/gone\n")
            subprocess.run(command, check=True, capture_output=True)
            previous = output.read_bytes()
            self.assertEqual(json.loads(report_file.read_text())["validation"]["broken"], 1)
            self.assertNotIn(b"Gone", previous)
            source.write_text(available + f"#EXTINF:-1,Busy\n{self.url}/busy\n"
                              f"#EXTINF:-1,Limited\n{self.url}/limited\n")
            failed = subprocess.run(command, capture_output=True)
            self.assertEqual(failed.returncode, 1)
            self.assertEqual(output.read_bytes(), previous)
            report = json.loads(report_file.read_text())
            self.assertEqual(report["failure"], "widespread_stream_failures")
            self.assertEqual(report["validation_reasons"], {"http_429": 1, "http_503": 1, "hls_sample_usable": 1})
            source.unlink()
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 1)
            self.assertEqual(output.read_bytes(), previous)
            config.write_text('{"approved_hosts": [], "sources": []}')
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(output.read_bytes(), previous)
            self.assertEqual(json.loads(report_file.read_text())["outcome"], "unconfigured")


    def test_isolated_failure_quarantines_and_restores_only_the_affected_feed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "sources.json"
            output = root / "playlist.m3u"
            report_file = root / "report.json"
            state = root / "state.json"
            source = root / "local.m3u"
            command = [sys.executable, "-m", "iptv_manager", "--config", str(config),
                       "--output", str(output), "--report", str(report_file), "--state", str(state)]
            config.write_text(json.dumps({
                "approved_hosts": list(self.hosts), "sources": [source.name],
            }))
            playlist = (f'#EXTM3U\n#EXTINF:-1 tvg-id="same",Metro East\n{self.url}/hls\n'
                        f'#EXTINF:-1 tvg-id="same",Metro West\n{self.url}/media\n')
            source.write_text(playlist)
            subprocess.run(command, check=True, capture_output=True)
            self.addCleanup(self.server.unavailable.clear)
            self.addCleanup(self.server.removed.clear)
            self.server.unavailable.add("/hls")
            for _ in range(4):
                subprocess.run(command, check=True, capture_output=True)
                self.assertIn("Metro East", output.read_text())
                evidence = json.loads(report_file.read_text())
                self.assertEqual(evidence["hls_evidence"]["playback_startup"], "not_verified")
                self.assertEqual(evidence["carried_forward"], 1)
                self.assertTrue(all(not v["consecutive_failures"] for v in json.loads(state.read_text()).values()))
            self.server.unavailable.clear()
            self.server.removed.add("/hls")
            for streak in range(1, 4):
                source.write_text(playlist.replace("Metro West", f"Metro West {streak}"))
                subprocess.run(command, check=True, capture_output=True)
                report = json.loads(report_file.read_text())
                entries = output.read_text()
                self.assertIn(f"Metro West {streak}", entries)
                self.assertNotIn("Metro East", entries)
                self.assertEqual(report["carried_forward"], 0)
                self.assertEqual(report["quarantined"], int(streak == 3))
                per_feed = json.loads(state.read_text())
                self.assertEqual(sorted(entry["consecutive_failures"] for entry in per_feed.values()),
                                 [0, streak])
                self.assertNotIn(self.url, state.read_text())
            self.server.removed.clear()
            subprocess.run(command, check=True, capture_output=True)
            self.assertIn("Metro East", output.read_text())
            self.assertEqual(json.loads(report_file.read_text())["restored"], 1)


if __name__ == "__main__":
    unittest.main()
