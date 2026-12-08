"""Build a Kodi IPTV playlist from operator-approved public URLs."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import gzip
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import unicodedata
from xml.etree import ElementTree
import zlib
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ATTR = re.compile(r'([\w-]+)\s*=\s*"([^"]*)"')
EXTINF = re.compile(r'^#EXTINF:[^,"]*(?:"[^"]*"[^,"]*)*,(.*)$')
CATEGORIES = {
    "News": r"news|weather|c span",
    "Sports": r"sports?|football|soccer|racing",
    "Kids": r"kids|junior|cartoons?|children",
    "Music": r"music|radio|concerts?",
    "Movies": r"movies?|cinema|films?",
    "Documentary": r"documentar\w*|history|wildlife",
    "Education": r"education(?:al)?|learning|science",
}
MAX_PLAYLIST_BYTES = 8 * 1024 * 1024
MAX_XMLTV_BYTES = 64 * 1024 * 1024
GROUP_SEPARATOR = re.compile(r"[;|]")
FEED_METADATA = ("tvg-id", "tvg-country", "tvg-region", "tvg-language", "tvg-shift")
VALIDATION_STATUSES = ("available", "temporary", "broken", "rejected")


@dataclass(frozen=True)
class Validation:
    status: str
    reason: str


class UnapprovedURL(ValueError):
    pass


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
            try:
                url = urljoin(base_url, line)
            except ValueError:
                url = line
            channels.append(Channel(name, url, attrs))
            pending = None
    return channels


def normalize_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    # A time-shift marker can distinguish a feed from its parent channel.
    text = re.sub(r"\+\s*(\d+)", r" plus \1", text)
    return " ".join(re.findall(r"[^\W_]+", text))


def epg_name(value: str) -> str:
    return re.sub(r"(?: (?:hd|sd|uhd|fhd|4k))+$", "", normalize_name(value))


def categorize(channel: Channel, overrides: dict[str, list[str]] | None = None) -> list[str]:
    overrides = overrides or {}
    channel_id = channel.attrs.get("tvg-id")
    for key in (f"id:{channel_id}" if channel_id else "", normalize_name(channel.name),
                normalize_name(channel.attrs.get("tvg-name", ""))):
        if key in overrides:
            return overrides[key]
    labels = {}
    for field in ("group-title", "tvg-category", "category", "genre", "tvg-genre"):
        for value in GROUP_SEPARATOR.split(channel.attrs.get(field, "")):
            value = value.strip()
            if not value:
                continue
            matches = infer_categories(value)
            for label in matches or [value]:
                labels.setdefault(normalize_name(label), label)
    for value in (channel.name, channel.attrs.get("tvg-name", "")):
        for label in infer_categories(value):
            labels.setdefault(normalize_name(label), label)
    return list(labels.values()) or ["Other"]


def infer_categories(value: str) -> list[str]:
    normalized = normalize_name(value)
    return [label for label, keywords in CATEGORIES.items()
            if re.search(rf"\b(?:{keywords})\b", normalized)]


def endpoint_key(url: str) -> tuple:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return (url,)
    if (parsed.scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    # Keep userinfo in the key so a rejected URL cannot mask an approved one.
    # Preserve the path and query because either can select a different feed.
    return (parsed.scheme, parsed.hostname, port, parsed.username, parsed.password,
            parsed.path or "/", parsed.query)


def deduplicate(channels: list[Channel]) -> list[Channel]:
    by_endpoint = defaultdict(list)
    unique = []
    for channel in channels:
        candidates = by_endpoint[endpoint_key(channel.url)]
        compatible = [
            entry for entry in candidates
            if all(not (entry.attrs.get(key) and channel.attrs.get(key))
                   or entry.attrs[key] == channel.attrs[key] for key in FEED_METADATA)
        ]
        if len(compatible) > 1:
            name = normalize_name(channel.name)
            compatible = [entry for entry in compatible if normalize_name(entry.name) == name]
        if len(compatible) != 1:
            entry = Channel(channel.name, channel.url, channel.attrs.copy())
            candidates.append(entry)
            unique.append(entry)
            continue
        attrs = compatible[0].attrs
        for name, value in channel.attrs.items():
            if value and not attrs.get(name):
                attrs[name] = value
            elif value and name == "group-title" and attrs[name] != value:
                groups = GROUP_SEPARATOR.split(attrs[name]) + GROUP_SEPARATOR.split(value)
                attrs[name] = ";".join(dict.fromkeys(groups))
    return unique


def xmltv_index(data: bytes) -> tuple[dict, dict]:
    aliases = defaultdict(set)
    fallback = defaultdict(set)
    root = ElementTree.fromstring(data)
    if root.tag != "tv":
        raise ValueError("Expected an XMLTV document")
    for channel in root.findall("channel"):
        channel_id = channel.get("id")
        if channel_id:
            for display_name in channel.findall("display-name"):
                label = display_name.text or ""
                aliases[normalize_name(label)].add(channel_id)
                fallback[epg_name(label)].add(channel_id)
    return aliases, fallback


def match_epg(channels: list[Channel], index: tuple[dict, dict]) -> dict[str, int]:
    counts = dict(existing=0, matched=0, ambiguous=0, unmatched=0)
    for channel in channels:
        if channel.attrs.get("tvg-id"):
            counts["existing"] += 1
            continue
        names = (channel.attrs.get("tvg-name", ""), channel.name)
        matches = {item for name in names if normalize_name(name)
                   for item in index[0].get(normalize_name(name), ())}
        if not matches:
            matches = {item for name in names if epg_name(name)
                       for item in index[1].get(epg_name(name), ())}
        if len(matches) == 1:
            channel.attrs["tvg-id"] = matches.pop()
            counts["matched"] += 1
        else:
            counts["ambiguous" if matches else "unmatched"] += 1
    return counts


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
        raise UnapprovedURL("URL must use HTTP(S) on an approved host without userinfo")


def open_approved(url: str, approved_hosts: set[str], *, stream: bool = False):
    check_url(url, approved_hosts)
    headers = {"User-Agent": "iptv-automanager/1.0"}
    if stream:
        headers["Range"] = "bytes=0-4095"
    opener = build_opener(ApprovedRedirects(approved_hosts))
    return opener.open(Request(url, headers=headers), timeout=8)


def validate_stream(url: str, approved_hosts: set[str]) -> Validation:
    """Probe a stream and distinguish confirmed HTTP failures from uncertain ones."""
    try:
        try:
            response = open_approved(url, approved_hosts, stream=True)
        except HTTPError as error:
            if error.code != 416:
                raise
            error.close()
            response = open_approved(url, approved_hosts)
        with response:
            mime = response.headers.get_content_type()
            if mime.startswith(("audio/", "video/")) and "mpegurl" not in mime:
                playable = bool(response.read(1))
            else:
                header = response.readline(4096).decode("utf-8-sig", "replace").strip()
                playable = header == "#EXTM3U" and b"#EXT-X-" in response.read(4096)
            if playable:
                return Validation("available", "media_response")
            return Validation("temporary", "unexpected_content")
    except HTTPError as error:
        error.close()
        status = "broken" if error.code in {404, 410} else "temporary"
        return Validation(status, f"http_{error.code}")
    except ValueError:
        return Validation("rejected", "invalid_or_unapproved_url")
    except (OSError, HTTPException):
        return Validation("temporary", "network_error")


def build_playlist(channels: list[Channel], overrides: dict | None = None) -> str:
    lines = ["#EXTM3U"]
    for channel in channels:
        attrs = {key: channel.attrs[key] for key in ("tvg-id", "tvg-name", "tvg-logo")
                 if channel.attrs.get(key)}
        attrs["group-title"] = ";".join(categorize(channel, overrides))
        metadata = " ".join(f'{key}="{value.replace(chr(34), chr(39))}"'
                            for key, value in attrs.items())
        lines.extend((f"#EXTINF:-1 {metadata},{channel.name}", channel.url))
    return "\n".join(lines) + "\n"


def read_source(source: str, config_dir: Path, hosts: set[str], limit: int):
    if "://" in source:
        handle = open_approved(source, hosts)
        base_url = handle.geturl()
    else:
        handle = (config_dir / source).open("rb")
        base_url = ""
    with handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Source exceeds the size limit")
    return data, base_url


def load_sources(config: dict, config_dir: Path, hosts: set[str]) -> list[Channel]:
    channels = []
    for source in config["sources"]:
        data, base_url = read_source(source, config_dir, hosts, MAX_PLAYLIST_BYTES)
        playlist_text = data.decode("utf-8-sig")
        if not playlist_text.lstrip().startswith("#EXTM3U"):
            raise ValueError("Source does not begin with #EXTM3U")
        channels.extend(parse_m3u(playlist_text, base_url))
    return channels


def load_xmltv(source: str, config_dir: Path, hosts: set[str]) -> tuple[dict, dict]:
    data, _ = read_source(source, config_dir, hosts, MAX_XMLTV_BYTES)
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
            data = handle.read(MAX_XMLTV_BYTES + 1)
        if len(data) > MAX_XMLTV_BYTES:
            raise ValueError("Decompressed XMLTV exceeds the size limit")
    return xmltv_index(data)


def category_overrides(config: dict) -> dict[str, list[str]]:
    overrides = {}
    for key, labels in config.get("category_overrides", {}).items():
        if (not isinstance(labels, list) or not labels
                or any(not isinstance(label, str) or not label.strip()
                       or GROUP_SEPARATOR.search(label) or len(label.splitlines()) != 1
                       for label in labels)):
            raise ValueError("Category overrides require nonempty lists of category names")
        normalized = key if key.startswith("id:") else normalize_name(key)
        overrides[normalized] = list(dict.fromkeys(label.strip() for label in labels))
    return overrides


def atomic_write(path: Path, content: str) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def refresh(config: dict, config_dir: Path, report: dict) -> str | None:
    hosts = {host.lower() for host in config["approved_hosts"]}
    overrides = category_overrides(config)
    imported = load_sources(config, config_dir, hosts)
    channels = deduplicate(imported)
    report.update(imported_channels=len(imported), unique_channels=len(channels),
                  duplicates_removed=len(imported) - len(channels))
    guide = config.get("xmltv")
    epg_index = load_xmltv(guide, config_dir, hosts) if guide else ({}, {})
    report["epg"] = match_epg(channels, epg_index)
    urls = dict.fromkeys(channel.url for channel in channels)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = dict(zip(urls, pool.map(lambda url: validate_stream(url, hosts), urls)))
    statuses = Counter(results[channel.url].status for channel in channels)
    reasons = Counter(results[channel.url].reason for channel in channels)
    report["validation"] = {status: statuses[status] for status in VALIDATION_STATUSES}
    report["validation_reasons"] = dict(sorted(reasons.items()))
    playable = [channel for channel in channels if results[channel.url].status == "available"]
    counts = Counter(label for channel in playable for label in categorize(channel, overrides))
    report["eligible_channels"] = len(playable)
    report["category_counts"] = dict(sorted(counts.items()))
    if not config["sources"]:
        report["outcome"] = "unconfigured"
    elif statuses["temporary"]:
        report.update(outcome="failed", failure="temporary_stream_failures")
    elif not playable:
        report.update(outcome="failed", failure="no_available_channels")
    else:
        playlist = build_playlist(playable, overrides)
        report["outcome"] = "updated"
        return playlist
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("sources.json"))
    parser.add_argument("--output", type=Path, default=Path("playlist.m3u"))
    parser.add_argument("--report", type=Path, default=Path("report.json"))
    args = parser.parse_args()
    if args.report.resolve() in {args.output.resolve(), args.config.resolve()}:
        parser.error("--report must differ from --output and --config")
    if args.output.resolve() == args.config.resolve():
        parser.error("--output must differ from --config")
    report = {"outcome": "failed"}
    playlist = None
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        playlist = refresh(config, args.config.parent, report)
    except (OSError, HTTPException, AttributeError, KeyError, TypeError, ValueError,
            EOFError, ElementTree.ParseError, zlib.error) as error:
        # Source URLs and error details can contain query parameters.
        report["failure"] = type(error).__name__
    try:
        atomic_write(args.report, json.dumps(report, indent=2) + "\n")
    except OSError:
        print("Could not write the refresh report.", file=sys.stderr)
        return 1
    if playlist is not None:
        try:
            atomic_write(args.output, playlist)
        except OSError:
            report.update(outcome="failed", failure="output_write_error")
            try:
                atomic_write(args.report, json.dumps(report, indent=2) + "\n")
            except OSError:
                print("Could not update the refresh report.", file=sys.stderr)
            return 1
    print(f"Refresh: {report['outcome']} ({report.get('eligible_channels', 0)} eligible channels).")
    return int(report["outcome"] == "failed")


if __name__ == "__main__":
    sys.exit(main())
