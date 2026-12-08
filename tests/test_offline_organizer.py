from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import offline_organizer as offline


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "fixture.m3u"
        self.out = self.root / "result.m3u"

    def run_cli(self):
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["offline_organizer", str(self.src), "--output", str(self.out)]), \
                patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")), \
                patch("socket.socket", side_effect=AssertionError("unexpected socket")), redirect_stdout(stdout):
            offline.main()
        return json.loads(stdout.getvalue())

    def test_group_and_merge_preserve_kodi_playback(self):
        option = "#EXTVLCOPT:http-user-agent=Fixture Player"
        prop = "#KODIPROP:inputstream=inputstream.adaptive"
        url = "https://station.invalid/main?feed=east|Referer=fixture"
        def item(name="City", attrs='', endpoint=url, directives=(prop, option)):
            return "\n".join([f'#EXTINF:-1 {attrs},{name}', *directives, endpoint]) + "\n"
        common = 'radio="false" tvg-region="East"'
        tv = item("City (720p)", common + ' group-title="General;News"')
        radio = item("Station", 'radio="true" group-title="Music"')
        self.src.write_text(
            "#EXTM3U\n" + tv + item(attrs=common + ' group-title="General"') + radio
            + item(attrs=common.replace("East", "West")) + item(attrs=common, endpoint=url + "2")
            + item(attrs=common, directives=(option,)) + item(attrs=common.replace("false", "true"))
            + item(name="City (1080p)", attrs=common)
            + item(attrs=common + ' media="true"')
        )
        report = self.run_cli()
        self.assertEqual((report["imported"], report["retained"], report["duplicates_removed"]), (9, 8, 1))
        result = self.out.read_text()
        self.assertIn('group-title="News & weather",City (720p)\n' + prop + "\n" + option + "\n" + url, result)
        self.assertIn('radio="true" group-title="Music",Station', result)
        self.assertNotIn("station.invalid", json.dumps(report))
        self.src.write_text(result)
        self.assertEqual(self.run_cli()["groups"], report["groups"])
        self.assertEqual(self.out.read_text(), result)

    def test_unknown_directive_fails_before_writing(self):
        self.src.write_text("#EXTM3U\n#EXTINF:-1,Station\n#KODIPROP:unsupported=secret\nhttps://a.invalid/s\n")
        self.out.write_text("previous")
        with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.run_cli()
        self.assertNotIn("secret", stderr.getvalue())
        self.assertEqual(self.out.read_text(), "previous")
