from contextlib import redirect_stdout
from itertools import permutations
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

    def run_cli(self, *args):
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["offline_organizer", str(self.src), "--output", str(self.out), *map(str, args)]), \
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
            "#EXTM3U\n" + tv + item(name="City (720p)", attrs=common + ' group-title="General"') + radio
            + item(attrs=common.replace("East", "West")) + item(attrs=common, endpoint=url + "2")
            + item(attrs=common, directives=(option,)) + item(attrs=common.replace("false", "true"))
            + item(name="City (1080p)", attrs=common)
            + item(attrs=common + ' media="true"')
        )
        report = self.run_cli()
        self.assertEqual((report["imported"], report["retained"], report["duplicates_removed"]), (9, 8, 1))
        result = self.out.read_text()
        self.assertIn('group-title="News & weather;General",City (720p)\n' + prop + "\n" + option + "\n" + url, result)
        self.assertIn('radio="true" group-title="Music",Station', result)
        self.assertNotIn("station.invalid", json.dumps(report))
        self.src.write_text(result)
        self.assertEqual(self.run_cli()["groups"], report["groups"])
        self.assertEqual(self.out.read_text(), result)

    def test_ambiguous_details_do_not_absorb_labels_in_any_source_order(self):
        for field, variants in (
            ("region", [("City", ""), ("City", ' tvg-region="East"'), ("City", ' tvg-region="West"')]),
            ("suffix", [("City", ""), ("City (720p)", ""), ("City (1080p)", "")]),
        ):
            sources = []
            for index, ((name, attrs), group) in enumerate(zip(variants, ["Sports", "News", "Music"])):
                path = self.root / f"{index}.m3u"
                path.write_text(f'#EXTM3U\n#EXTINF:-1{attrs} group-title="{group}",{name}\n'
                                'https://station.invalid/city\n')
                sources.append(path)
            expected = {("City", "", ("Sports",)),
                        (variants[1][0], "East" if field == "region" else "", ("News & weather",)),
                        (variants[2][0], "West" if field == "region" else "", ("Music",))}
            for order in permutations(sources):
                with self.subTest(field=field, order=order):
                    entries, report = offline.organize(order)
                    self.assertEqual(report["retained"], 3)
                    self.assertEqual({(e.name, e.attrs.get("tvg-region", ""), e.groups)
                                      for e in entries}, expected)

    def test_publisher_id_alias_name_multiple_groups_and_tv_priority(self):
        rows = [
            ('radio="true" group-title="Music"', 'Calm Radio', 'one'),
            ('tvg-id="best" group-title="General|Lifestyle"', 'News Now', 'two'),
            ('group-title="Other"', 'Réseau Six (720p)', 'three'),
            ('group-title="General|Lifestyle"', 'City Golf News', 'four'),
            ('', 'Shared', 'five'),
        ]
        self.src.write_text("#EXTM3U\n" + "".join(
            f'#EXTINF:-1 {attrs},{name}\nhttps://station.invalid/{url}\n' for attrs, name, url in rows
        ))
        metadata = self.root / "metadata.json"
        metadata.write_text(json.dumps([
            {"source": "https://publisher.invalid/two", "tvg_id": "best",
             "categories": ["Sports", "Documentary"]},
            {"source": "https://publisher.invalid/three", "names": ["Reseau Six", "News Now"],
             "categories": ["Kids", "Music"]},
            {"source": "https://publisher.invalid/a", "names": ["Shared"], "categories": ["Faith"]},
            {"source": "https://publisher.invalid/b", "names": ["Shared"], "categories": ["Movies"]},
        ]))
        report = self.run_cli("--metadata", metadata)
        self.assertEqual(report["classification"], {"name": 1, "publisher": 2, "source": 1, "unclassified": 1})
        self.assertEqual(report["ambiguous_publisher_matches"], 1)
        self.assertEqual(report["groups"]["Sports"], 2)
        self.assertGreater(sum(report["groups"].values()), report["retained"])
        self.assertNotIn("publisher.invalid", json.dumps(report))
        result = self.out.read_text()
        self.assertIn('group-title="Sports;Learning & documentaries;Lifestyle & culture;General",News Now', result)
        self.assertNotIn('group-title="News & weather;Sports;Learning', result)
        self.assertIn('group-title="Kids & family;Music",Réseau Six (720p)', result)
        self.assertIn('group-title="News & weather;Sports;Lifestyle & culture;General",City Golf News', result)
        self.assertIn('group-title="Needs review",Shared', result)
        self.assertGreater(result.index('Calm Radio'), result.index(',Shared'))
        report = self.run_cli("--metadata", metadata, "--tv-only")
        self.assertEqual((report["retained"], report["duplicates_removed"], report["radio_excluded"]), (4, 0, 1))
        self.assertNotIn('Calm Radio', self.out.read_text())

    def test_catalog_requires_provenance_and_never_replaces_output_on_failure(self):
        self.src.write_text("#EXTM3U\n#EXTINF:-1,Fixture\nhttps://station.invalid/feed\n")
        metadata = self.root / "metadata.json"
        metadata.write_text('[{"tvg_id":"test","categories":["News"],"source":"file:///secret"}]')
        self.out.write_text("previous")
        with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.run_cli("--metadata", metadata)
        self.assertIn("provenance", stderr.getvalue())
        self.assertNotIn("secret", stderr.getvalue())
        self.assertEqual(self.out.read_text(), "previous")

    def test_unknown_directive_fails_before_writing(self):
        self.src.write_text("#EXTM3U\n#EXTINF:-1,Station\n#KODIPROP:unsupported=secret\nhttps://a.invalid/s\n")
        self.out.write_text("previous")
        with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.run_cli()
        self.assertNotIn("secret", stderr.getvalue())
        self.assertEqual(self.out.read_text(), "previous")
