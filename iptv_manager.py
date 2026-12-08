"""Build a Kodi IPTV playlist from operator-approved public URLs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ATTR = re.compile(r'([\w-]+)\s*=\s*"([^"]*)"')
EXTINF = re.compile(r'^#EXTINF:[^,"]*(?:"[^"]*"[^,"]*)*,(.*)$')
CATEGORIES = {
    "News": r"news|weather|c-span",
    "Sports": r"sports?|football|soccer|racing",
    "Kids": r"kids|junior|cartoons?|children",
    "Music": r"music|radio|concerts?",
    "Movies": r"movies?|cinema|films?",
    "Documentary": r"documentar\w*|history|wildlife",
    "Education": r"education(?:al)?|learning|science",
}
MAX_PLAYLIST_BYTES = 8 * 1024 * 1024


@dataclass
class Channel:
    name: str
    url: str
    attrs: dict[str, str] = field(default_factory=dict)


def parse_m3u(playlist: str, base_url: str = "") -> list[Channel]:
    channels = []
    pending = None
    group = ""
    for raw_line in playlist.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if line.startswith("#EXTINF:"):
            match = EXTINF.fullmatch(line)
            pending = None
            group = ""
            if match:
                attrs = dict(ATTR.findall(line[:match.start(1)]))
                name = match[1].strip() or attrs.get("tvg-name", "").strip()
                if name:
                    pending = (name, attrs)
        elif pending and line.startswith("#EXTGRP:"):
            group = line.partition(":")[2].strip()
        elif pending and line and not line.startswith("#"):
            name, attrs = pending
            if group and not attrs.get("group-title"):
                attrs["group-title"] = group
            channels.append(Channel(name, urljoin(base_url, line), attrs))
            pending = None
    return channels


def categorize(channel: Channel) -> str:
    for value in (channel.attrs.get("group-title", ""), channel.name,
                  channel.attrs.get("tvg-name", "")):
        for label, keywords in CATEGORIES.items():
            if re.search(rf"\b(?:{keywords})\b", value, re.IGNORECASE):
                return label
    return channel.attrs.get("group-title") or "Other"


def deduplicate(channels: list[Channel]) -> list[Channel]:
    unique = {}
    for channel in channels:
        # Preserve URL paths and query strings because they can select different feeds.
        try:
            parsed = urlsplit(channel.url)
        except ValueError:
            continue
        key = (parsed.scheme, parsed.netloc.lower(), parsed.path or "/", parsed.query)
        if key not in unique:
            unique[key] = Channel(channel.name, channel.url, channel.attrs.copy())
            continue
        attrs = unique[key].attrs
        for name, value in channel.attrs.items():
            if value and not attrs.get(name):
                attrs[name] = value
    return list(unique.values())


class ApprovedRedirects(HTTPRedirectHandler):
    def __init__(self, approved_hosts: set[str]):
        self.approved_hosts = approved_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, self.approved_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url(url: str, approved_hosts: set[str]) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in approved_hosts
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("URL must use HTTP(S) on an approved host without userinfo")


def open_approved(url: str, approved_hosts: set[str], *, stream: bool = False):
    check_url(url, approved_hosts)
    headers = {"User-Agent": "iptv-automanager/1.0"}
    if stream:
        headers["Range"] = "bytes=0-4095"
    opener = build_opener(ApprovedRedirects(approved_hosts))
    return opener.open(Request(url, headers=headers), timeout=8)


def validate_stream(url: str, approved_hosts: set[str]) -> bool:
    """Check for an HTTP media response or the beginning of an HLS manifest."""
    try:
        with open_approved(url, approved_hosts, stream=True) as response:
            mime = response.headers.get_content_type()
            if mime.startswith(("audio/", "video/")) and "mpegurl" not in mime:
                return bool(response.read(1))
            header = response.readline(4096).decode("utf-8-sig", "replace").strip()
            if header != "#EXTM3U":
                return False
            return b"#EXT-X-" in response.read(4096)
    except (OSError, URLError, ValueError):
        return False


def build_playlist(channels: list[Channel]) -> str:
    lines = ["#EXTM3U"]
    for channel in channels:
        attrs = {key: channel.attrs[key] for key in ("tvg-id", "tvg-name", "tvg-logo")
                 if channel.attrs.get(key)}
        attrs["group-title"] = categorize(channel)
        metadata = " ".join(f'{key}="{value.replace(chr(34), chr(39))}"'
                            for key, value in attrs.items())
        lines.extend((f"#EXTINF:-1 {metadata},{channel.name}", channel.url))
    return "\n".join(lines) + "\n"


def load_sources(config: dict, config_dir: Path, hosts: set[str]) -> list[Channel]:
    channels = []
    for source in config["sources"]:
        if "://" in source:
            with open_approved(source, hosts) as response:
                data = response.read(MAX_PLAYLIST_BYTES + 1)
                base_url = response.geturl()
        else:
            with (config_dir / source).open("rb") as playlist:
                data = playlist.read(MAX_PLAYLIST_BYTES + 1)
            base_url = ""
        if len(data) > MAX_PLAYLIST_BYTES:
            raise ValueError("Source playlist exceeds the size limit")
        playlist_text = data.decode("utf-8-sig")
        if not playlist_text.lstrip().startswith("#EXTM3U"):
            raise ValueError("Source does not begin with #EXTM3U")
        channels.extend(parse_m3u(playlist_text, base_url))
    return channels


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("sources.json"))
    parser.add_argument("--output", type=Path, default=Path("playlist.m3u"))
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        hosts = {host.lower() for host in config["approved_hosts"]}
        channels = deduplicate(load_sources(config, args.config.parent, hosts))
        with ThreadPoolExecutor(max_workers=8) as pool:
            valid = list(pool.map(lambda channel: validate_stream(channel.url, hosts), channels))
        playable = [channel for channel, ok in zip(channels, valid) if ok]
        if config["sources"] and not playable:
            print("No streams passed validation.", file=sys.stderr)
            return 1
        args.output.write_text(build_playlist(playable), encoding="utf-8")
    except (OSError, KeyError, TypeError, ValueError) as error:
        # Avoid echoing source URLs, including potential query parameters, in logs.
        print(f"Playlist generation failed ({type(error).__name__}).", file=sys.stderr)
        return 1
    print(f"Wrote {len(playable)} channels from {len(channels)} unique entries.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
