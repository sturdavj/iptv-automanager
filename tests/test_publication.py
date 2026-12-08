import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


PUBLISH = Path(__file__).resolve().parents[1] / "scripts" / "publish-playlist.sh"


class PublicationTests(unittest.TestCase):
    def test_publication_is_atomic_and_preserves_previous_commit(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote.git"
            repo = root / "repo"

            def run(*args, cwd=root, check=True):
                return subprocess.run(args, cwd=cwd, check=check, capture_output=True, text=True)

            run("git", "init", "--bare", str(remote))
            run("git", "init", str(repo))
            run("git", "remote", "add", "origin", str(remote), cwd=repo)
            playlist = repo / "playlist.m3u"
            report = repo / "report.json"
            ref = "refs/heads/playlist-output"

            def publish(outcome, *, check=True):
                report.write_text(json.dumps({"outcome": outcome}))
                return run("bash", str(PUBLISH), playlist.name, report.name, cwd=repo, check=check)

            def read_ref():
                return run("git", "--git-dir", str(remote), "rev-parse", ref).stdout.strip()

            publish("unconfigured")
            self.assertEqual(run("git", "ls-remote", str(remote), ref).stdout, "")
            playlist.write_text("#EXTM3U\n#EXTINF:-1,Example\nhttps://example.test/live\n")
            publish("updated")
            first = read_ref()
            publish("updated")
            self.assertEqual(read_ref(), first)
            playlist.write_text("#EXTM3U\n#EXTINF:-1,Other\nhttps://example.test/other\n")
            self.assertNotEqual(publish("failed", check=False).returncode, 0)
            self.assertEqual(read_ref(), first)
            publish("updated")
            self.assertNotEqual(read_ref(), first)
            files = run("git", "--git-dir", str(remote), "ls-tree", "--name-only", ref).stdout
            self.assertEqual(files.splitlines(), ["playlist.m3u", "report.json"])
            published = run("git", "--git-dir", str(remote), "show", ref + ":playlist.m3u").stdout
            self.assertEqual(published, playlist.read_text())
