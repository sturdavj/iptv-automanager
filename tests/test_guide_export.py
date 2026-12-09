from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from guide_export import build_guide
from iptv_manager import Validation, parse_m3u, refresh

PLAYLIST = """#EXTM3U
#EXTINF:-1 tvg-id="included",Local
https://example.invalid/live.m3u8
#EXTINF:-1 tvg-id="missing",Other
https://example.invalid/other.m3u8
"""
DATE = datetime(2026, 12, 9, 1, 50, tzinfo=timezone.utc)
SOURCE = b"""<tv>
  <channel id="included"><display-name>Local</display-name></channel>
  <channel id="unwanted"><display-name>Outside the playlist</display-name></channel>
  <programme channel="included" start="20261209010000 +0000" stop="20261209020000 +0000">
    <title lang="en">Actual listing</title><desc>A programme description</desc>
    <url>https://example.invalid/skip-this-url</url>
  </programme>
  <programme channel="included" start="20261209023000 +0000" stop="20261209030000 +0000">
    <title>Next listing</title>
  </programme>
  <programme channel="unwanted" start="20261209010000 +0000" stop="20261209020000 +0000">
    <title>Not part of the playlist</title>
  </programme>
  <programme channel="included" start="20261208010000 +0000" stop="20261208020000 +0000">
    <title>Old programme</title>
  </programme>
  <programme channel="included" start="20261209010000" stop="20261209030000 +0000">
    <title>Ambiguous time zone</title>
  </programme>
</tv>"""


class GuideTests(unittest.TestCase):
    def test_guide_keeps_real_current_and_upcoming_listings_only(self):
        guide, counts = build_guide(PLAYLIST, SOURCE, DATE)
        self.assertEqual(counts, dict(playlist_channels=2, channels_with_programmes=1,
                                     channels_without_programmes=1, programme_count=2))
        self.assertEqual([x.findtext("title") for x in ET.fromstring(guide).findall("programme")],
                         ["Actual listing", "Next listing"])
        self.assertNotIn("https:", guide)
        for name in ("unwanted", "missing", "Old programme", "Ambiguous time zone"):
            self.assertNotIn(name, guide)

    def test_organizer_alias_dedup_and_categories_flow_to_guide(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            main, duplicate = root / "main.m3u", root / "another.m3u"
            main.write_text(
                '#EXTM3U\n#EXTINF:-1 genre="News|Entertainment",Local HD\n'
                'https://example.invalid/live.m3u8\n'
                '#EXTINF:-1,Other\nhttps://example.invalid/other.m3u8\n'
            )
            duplicate.write_text(
                '#EXTM3U\n#EXTINF:-1,Local HD\nhttps://example.invalid/live.m3u8\n'
            )
            (root / "source.xml.gz").write_bytes(gzip.compress(SOURCE))
            config = {"approved_hosts": ["example.invalid"],
                      "sources": [main.name, duplicate.name], "xmltv": "source.xml.gz"}
            report = {"outcome": "failed"}
            with patch("iptv_manager.validate_stream", return_value=Validation("available", "fixture")):
                playlist = refresh(config, root, report, {})
            self.assertEqual(report["outcome"], "updated")
            self.assertEqual(report["duplicates_removed"], 1)
            local, other = parse_m3u(playlist)
            self.assertEqual(local.attrs["tvg-id"], "included")
            self.assertEqual(local.attrs["group-title"], "News;Entertainment")
            self.assertEqual(other.name, "Other")
            guide, counts = build_guide(playlist, SOURCE, DATE)
            self.assertEqual(counts["channels_with_programmes"], 1)
            self.assertEqual(counts["channels_without_programmes"], 1)
            self.assertEqual({row.get("channel") for row in ET.fromstring(guide).findall("programme")},
                             {"included"})

    def test_failed_refresh_leaves_old_guide(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output, playlist, config = (root / x for x in ("out.xml", "in.m3u", "config.json"))
            output.write_text("last good")
            playlist.write_text(PLAYLIST)
            (root / "source.xml").write_text("<tv></tv>")
            command = [sys.executable, "-m", "guide_export", "--playlist", str(playlist),
                       "--config", str(config), "--output", str(output)]
            for authorized in (True, False):
                config.write_text(json.dumps({"xmltv_export_authorized": authorized,
                                              "xmltv": "source.xml", "approved_hosts": []}))
                run = subprocess.run(command, capture_output=True)
                self.assertEqual(run.returncode, 1)
                self.assertEqual(output.read_text(), "last good")

    def test_authorized_gzip_source_replaces_local_guide(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output, playlist, config = (root / x for x in ("out.xml", "in.m3u", "config.json"))
            playlist.write_text(PLAYLIST)
            config.write_text(json.dumps({"xmltv_export_authorized": True, "xmltv": "source.gz", "approved_hosts": []}))
            now = datetime.now(timezone.utc)
            start = (now - timedelta(hours=1)).strftime("%Y%m%d%H%M%S %z")
            stop = (now + timedelta(hours=1)).strftime("%Y%m%d%H%M%S %z")
            source = f'<tv><channel id="included"/><programme channel="included" start="{start}" stop="{stop}"><title>Real listing</title></programme></tv>'
            (root / "source.gz").write_bytes(gzip.compress(source.encode()))
            completed = subprocess.run([sys.executable, "-m", "guide_export", "--playlist", str(playlist),
                                        "--config", str(config), "--output", str(output)], capture_output=True)
            self.assertEqual(completed.returncode, 0)
            self.assertEqual(json.loads(completed.stdout)["programme_count"], 1)
            self.assertIn("Real listing", output.read_text())

    def test_entity_definitions_are_rejected(self):
        with self.assertRaises(ValueError):
            build_guide(PLAYLIST, b'<!DOCTYPE tv [<!ENTITY x "x">]><tv/>', DATE)
