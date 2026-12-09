"""Publish the isolated two-feed pilot without emitting URLs, credentials or payloads."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def run():
    endpoint = os.environ["PRIVATE_REFRESH_ORIGIN"].rstrip("/")
    token = os.environ["PRIVATE_REFRESH_WRITE_TOKEN"]
    issuer = urlsplit(endpoint)
    if (issuer.scheme != "https" or not issuer.hostname or issuer.path or issuer.query or
            issuer.fragment or issuer.username or issuer.password or
            not re.fullmatch(r"[0-9a-f]{64}", token)):
        raise ValueError("invalid publisher configuration")
    url = endpoint + "/internal/refresh"
    opener = build_opener(NoRedirect())

    def request(method, body=None):
        headers = {"Authorization": "Bearer " + token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        with opener.open(Request(url, data=body, headers=headers, method=method), timeout=25) as response:
            if response.status != (200 if method == "GET" else 204):
                raise RuntimeError("unexpected publisher response")
            return response.read(65537)

    restored = request("GET")
    if len(restored) > 65536 or not isinstance(json.loads(restored), dict):
        raise ValueError("invalid remote history")
    with TemporaryDirectory(prefix="iptv-private-") as directory:
        scratch = Path(directory)
        state, playlist, report = (scratch / n for n in ("state.json","playlist.m3u","report.json"))
        state.write_bytes(restored)
        # Neither the publisher credential nor its endpoint belongs in the organizer's environment.
        child_env = dict(os.environ)
        child_env.pop("PRIVATE_REFRESH_WRITE_TOKEN", None)
        child_env.pop("PRIVATE_REFRESH_ORIGIN", None)
        completed = subprocess.run(
            [sys.executable, "-m", "iptv_manager", "--config", "sources.json",
             "--output", str(playlist), "--report", str(report), "--state", str(state)],
            env=child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
        )
        evidence = json.loads(report.read_text())
        outcome = evidence.get("outcome")
        candidate = {"outcome": outcome, "history": json.loads(state.read_text())}
        if outcome == "updated" and completed.returncode == 0:
            if evidence.get("eligible_channels") == 1:
                # The pilot publishes both feeds or neither. A legitimate partial
                # result still advances history without replacing the snapshot.
                outcome = candidate["outcome"] = "failed"
            else:
                candidate["playlist"] = playlist.read_text()
        elif outcome != "failed" or completed.returncode != 1:
            raise RuntimeError("organizer result inconsistent")
        request("PUT", json.dumps(candidate).encode())
        if outcome == "failed":
            print("Refresh inconclusive or failed; retained the last good playlist.")
            return 1
        print("Validated pilot refresh accepted by private storage.")
        return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception:
        print("Private refresh failed; no successful replacement was confirmed.", file=sys.stderr)
        sys.exit(1)
