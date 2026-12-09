"""Build a Kodi IPTV playlist from operator-approved public URLs."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import gzip
from hashlib import sha256
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from time import monotonic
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
QUARANTINE_AFTER = 3
CONFIRMED_FAILURE_POLICY = 2
NUMBERING_STATE_KEY = "__channel_numbers_v1__"
STABLE_FEED_ATTR = "x-stable-feed-id"
MAX_CHANNEL_NUMBER = 2 ** 31 - 1
VALIDATION_STATUSES = ("available", "temporary", "broken", "rejected")


@dataclass(frozen=True)
class Validation:
    status: str
    reason: str
    manifest_reachable: bool = False
    sample_usable: bool = False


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


def categorize(channel: Channel, overrides: dict | None = None,
               metadata: dict | None = None) -> list[str]:
    channel_id = channel.attrs.get("tvg-id")
    keys = [f"id:{channel_id}"] if channel_id else []
    keys.extend(filter(None, (normalize_name(channel.attrs.get("tvg-name", "")),
                              normalize_name(channel.name))))
    for mapping in (overrides or {}, metadata or {}):
        for key in keys:
            if key in mapping:
                return mapping[key]
    for fields in (("tvg-category", "category", "genre", "tvg-genre"), ("group-title",)):
        labels = {}
        for field in fields:
            for value in GROUP_SEPARATOR.split(channel.attrs.get(field, "")):
                label = value.strip()
                if label:
                    for category in infer_categories(label) or [label]:
                        labels.setdefault(normalize_name(category), category)
        if labels:
            return list(labels.values())
    labels = dict.fromkeys(
        category for value in (channel.attrs.get("tvg-name", ""), channel.name)
        for category in infer_categories(value)
    )
    return list(labels) or ["Other"]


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
    def __init__(self, approved_hosts: set[str], deadline: float | None = None):
        self.approved_hosts = approved_hosts
        self.deadline = deadline
        if deadline is not None:
            self.max_redirections = 2
            self.max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        probe_time(self.deadline)
        check_url(newurl, self.approved_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url(url: str, approved_hosts: set[str]) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in approved_hosts
            or parsed.username is not None or parsed.password is not None):
        raise UnapprovedURL("URL must use HTTP(S) on an approved host without userinfo")


def open_approved(url: str, approved_hosts: set[str], *, stream: bool = False,
                  deadline: float | None = None):
    check_url(url, approved_hosts)
    headers = {"User-Agent": "iptv-automanager/1.0"}
    if stream:
        headers["Range"] = f"bytes=0-{HLS_SAMPLE_BYTES - 1}"
    opener = build_opener(ApprovedRedirects(approved_hosts, deadline))
    return opener.open(Request(url, headers=headers), timeout=probe_time(deadline))


class InconclusiveHLS(ValueError):
    pass


HLS_MANIFEST_BYTES = 192 * 1024
HLS_SAMPLE_BYTES = 8192
HLS_BUDGET = 20.0
HLS_ATTR = re.compile(r'(?:^|,)\s*([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def hls_attrs(line: str) -> dict:
    return {key: value.strip('"') for key, value in HLS_ATTR.findall(line.partition(":")[2])}


def probe_time(deadline: float | None) -> float:
    if deadline is None:
        return 8.0
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("probe deadline")
    return min(4.0, remaining)


def probe_prefix(response, limit: int, deadline: float) -> bytes:
    chunks = []
    while limit:
        probe_time(deadline)
        chunk = response.read1(min(limit, 8192))
        if not chunk:
            break
        chunks.append(chunk)
        limit -= len(chunk)
    return b"".join(chunks)


def hls_lines(prefix: bytes, response, deadline: float) -> list[str]:
    body = prefix + probe_prefix(response, HLS_MANIFEST_BYTES + 1 - len(prefix), deadline)
    if len(body) > HLS_MANIFEST_BYTES:
        raise InconclusiveHLS("hls_manifest_too_large")
    return [line.strip() for line in body.decode("utf-8-sig", "replace").splitlines()]


def hls_child(base: str, uri: str | None) -> str:
    if not uri or "{$" in uri:
        raise InconclusiveHLS("unsupported_hls_uri")
    return urljoin(base, uri)


def check_hls_sample(url: str, hosts: set[str], deadline: float, *, initialization=False):
    with open_approved(url, hosts, deadline=deadline, stream=True) as response:
        if response.status == 206:
            match = re.fullmatch(r"bytes 0-(\d+)/(?:\d+|\*)",
                                 response.headers.get("Content-Range", ""))
            if not match or int(match[1]) >= HLS_SAMPLE_BYTES:
                raise InconclusiveHLS("unexpected_hls_content_range")
            limit = int(match[1]) + 1
        elif response.status == 200:
            limit = HLS_SAMPLE_BYTES
        else:
            raise InconclusiveHLS("unexpected_hls_response")
        data = probe_prefix(response, limit, deadline)
        if response.status == 206 and len(data) != limit:
            raise InconclusiveHLS("truncated_hls_range")
    # A plausible container prefix is evidence of media bytes, not a successful decode.
    kinds = {b"ftyp", b"moov"} if initialization else {b"styp", b"moof", b"sidx", b"emsg"}
    bmff = len(data) >= 8 and data[4:8] in kinds
    ts = len(data) >= 377 and data[0] == data[188] == data[376] == 0x47
    audio = len(data) >= 8 and (data.startswith(b"ID3") or
                                data[0] == 0xff and data[1] & 0xe0 == 0xe0)
    if not (bmff or (not initialization and (ts or audio))):
        raise InconclusiveHLS("unrecognized_hls_sample")


def check_hls_media(lines: list[str], base: str, hosts: set[str], deadline: float):
    if not lines or lines[0] != "#EXTM3U" or any(
        line.startswith("#EXT-X-STREAM-INF:") for line in lines
    ):
        raise InconclusiveHLS("unsupported_hls_playlist_depth")
    init = recent = None
    pending = gap = byterange = encrypted = False
    for line in lines[1:]:
        if line.startswith("#EXT-X-KEY:"):
            encrypted = hls_attrs(line).get("METHOD") != "NONE"
        elif line.startswith("#EXT-X-MAP:"):
            attrs = hls_attrs(line)
            init = attrs, encrypted
        elif line.startswith("#EXTINF:"):
            pending = True
        elif line.startswith("#EXT-X-BYTERANGE:"):
            byterange = True
        elif line == "#EXT-X-GAP":
            gap = True
        elif line and not line.startswith("#"):
            if pending and not gap:
                recent = line, init, byterange, encrypted
            pending = gap = byterange = False
    if recent is None:
        raise InconclusiveHLS("hls_no_complete_segment")
    uri, init, byterange, encrypted = recent
    if encrypted or (init and init[1]):
        raise InconclusiveHLS("unsupported_hls_encryption")
    if byterange or (init and init[0].get("BYTERANGE")):
        raise InconclusiveHLS("unsupported_hls_byte_range")
    if init:
        check_hls_sample(hls_child(base, init[0].get("URI")), hosts, deadline, initialization=True)
    check_hls_sample(hls_child(base, uri), hosts, deadline)


def check_hls(lines: list[str], base: str, hosts: set[str], deadline: float):
    variants, groups = [], defaultdict(list)
    pending = None
    for line in lines[1:]:
        if line.startswith("#EXT-X-SESSION-KEY:"):
            raise InconclusiveHLS("unsupported_hls_encryption")
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = hls_attrs(line)
            if attrs.get("TYPE") == "AUDIO":
                groups[attrs.get("GROUP-ID")].append(attrs)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            pending = hls_attrs(line)
        elif pending is not None and line and not line.startswith("#"):
            variants.append((line, pending))
            pending = None
    if not variants:
        return check_hls_media(lines, base, hosts, deadline)

    def media(uri: str):
        with open_approved(hls_child(base, uri), hosts, deadline=deadline) as response:
            child_lines, child_base = hls_lines(b"", response, deadline), response.geturl()
        check_hls_media(child_lines, child_base, hosts, deadline)

    # Prefer the first explicitly video-bearing variant when resolution is advertised.
    uri, variant = next(((u, v) for u, v in variants if v.get("RESOLUTION")), variants[0])
    media(uri)
    if group := variant.get("AUDIO"):
        renditions = groups[group]
        defaults = [item for item in renditions if item.get("DEFAULT") == "YES"]
        if len(defaults) == 1:
            audio = defaults[0].get("URI")
        elif not defaults and len(renditions) == 1:
            audio = renditions[0].get("URI")
        else:
            raise InconclusiveHLS("unresolved_hls_default_audio")
        if audio:
            media(audio)


def validate_stream(url: str, approved_hosts: set[str]) -> Validation:
    """Distinguish manifest recognition and sample evidence from player startup."""
    deadline = monotonic() + HLS_BUDGET
    manifest = False
    try:
        with open_approved(url, approved_hosts, deadline=deadline) as response:
            mime = response.headers.get_content_type()
            prefix = probe_prefix(response, 64, deadline)
            if prefix.startswith((b"#EXTM3U", b"\xef\xbb\xbf#EXTM3U")):
                lines, base = hls_lines(prefix, response, deadline), response.geturl()
                if lines[0] != "#EXTM3U" or not any(line.startswith("#EXT-X-") for line in lines):
                    return Validation("temporary", "unexpected_content")
                manifest = True
            elif prefix and mime.startswith(("audio/", "video/")) and "mpegurl" not in mime:
                return Validation("available", "media_response")
            else:
                return Validation("temporary", "unexpected_content")
        check_hls(lines, base, approved_hosts, deadline)
        return Validation("available", "hls_sample_usable", True, True)
    except InconclusiveHLS as error:
        return Validation("temporary", str(error), manifest)
    except HTTPError as error:
        error.close()
        if manifest:
            return Validation("temporary", f"hls_resource_http_{error.code}", True)
        status = "broken" if error.code in {404, 410} else "temporary"
        return Validation(status, f"http_{error.code}")
    except UnapprovedURL:
        if manifest:
            return Validation("temporary", "unapproved_hls_resource", True)
        return Validation("rejected", "invalid_or_unapproved_url")
    except ValueError:
        return Validation("temporary" if manifest else "rejected", "invalid_url", manifest)
    except (OSError, HTTPException):
        return Validation("temporary", "network_error", manifest)


def build_playlist(channels: list[Channel], overrides: dict | None = None,
                   metadata: dict | None = None, *,
                   channel_numbers: dict[int, int] | None = None) -> str:
    lines = ["#EXTM3U"]
    for channel in channels:
        attrs = {key: channel.attrs[key] for key in ("tvg-id", "tvg-name", "tvg-logo", "radio")
                 if channel.attrs.get(key)}
        if channel_numbers is not None:
            attrs["tvg-chno"] = str(channel_numbers[id(channel)])
        attrs["group-title"] = ";".join(categorize(channel, overrides, metadata))
        attributes = " ".join(f'{key}="{value.replace(chr(34), chr(39))}"'
                            for key, value in attrs.items())
        lines.extend((f"#EXTINF:-1 {attributes},{channel.name}", channel.url))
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


def load_sources(config: dict, config_dir: Path, hosts: set[str], *,
                 stable_id_sources: set[str] | None = None) -> list[Channel]:
    channels = []
    for source in config["sources"]:
        data, base_url = read_source(source, config_dir, hosts, MAX_PLAYLIST_BYTES)
        playlist_text = data.decode("utf-8-sig")
        if not playlist_text.lstrip().startswith("#EXTM3U"):
            raise ValueError("Source does not begin with #EXTM3U")
        entries = parse_m3u(playlist_text, base_url)
        if not entries:
            raise ValueError("Source contains no channel entries")
        if source not in (stable_id_sources or ()):
            for entry in entries:
                entry.attrs.pop(STABLE_FEED_ATTR, None)
        channels.extend(entries)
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
    return category_mapping(config.get("category_overrides", {}))


def category_mapping(mapping: dict) -> dict[str, list[str]]:
    overrides = {}
    for key, labels in mapping.items():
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


def feed_key(channel: Channel) -> str:
    # Distinct endpoints and explicit regional variants get independent streaks.
    identity = (endpoint_key(channel.url), [channel.attrs.get(key) for key in FEED_METADATA])
    return sha256(json.dumps(identity).encode()).hexdigest()


def update_history(channels: list[Channel], keys: list[str], results: dict,
                   history: dict, report: dict) -> list[Channel]:
    playable = []
    counts = dict(carried_forward=0, quarantined=0, restored=0)
    updated = {}
    for channel, key in zip(channels, keys):
        previous = history.get(key, {})
        status = results[channel.url].status
        failures = previous.get("consecutive_failures", 0)
        seen_available = previous.get("seen_available", False)
        # Legacy counters counted temporary results as strikes. A legacy
        # streak ending in a temporary result cannot supply a confirmed count.
        if "failure_policy" not in previous and previous.get("last_status") == "temporary":
            failures = 0
        if status == "available":
            counts["restored"] += failures >= QUARANTINE_AFTER
            failures = 0
            seen_available = True
            playable.append(channel)
        else:
            if status in {"broken", "rejected"}:
                failures += 1
            if failures >= QUARANTINE_AFTER:
                counts["quarantined"] += 1
            elif status == "temporary" and seen_available and failures == 0:
                counts["carried_forward"] += 1
                playable.append(channel)
        updated[key] = dict(consecutive_failures=failures, seen_available=seen_available,
                            last_status=status,
                            failure_policy=previous.get("failure_policy", CONFIRMED_FAILURE_POLICY))
    history.clear()
    history.update(updated)
    report.update(counts)
    return playable


def numbering_keys(imported: list[Channel], channels: list[Channel],
                   keys: list[str]) -> dict[int, str]:
    """Use an explicit trusted identity only for number reservations."""
    by_endpoint = {}
    for channel in imported:
        stable_id = channel.attrs.get(STABLE_FEED_ATTR)
        if not stable_id:
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", stable_id):
            raise ValueError("Invalid stable feed ID")
        endpoint = endpoint_key(channel.url)
        if by_endpoint.setdefault(endpoint, stable_id) != stable_id:
            raise ValueError("Ambiguous stable feed IDs at the same endpoint")

    result = {}
    seen = set()
    for channel, legacy_key in zip(channels, keys, strict=True):
        stable_id = channel.attrs.get(STABLE_FEED_ATTR)
        # Namespace stable IDs separately from the legacy endpoint hash input.
        key = sha256(("stable-channel-number:v1:" + stable_id).encode()).hexdigest() if stable_id else legacy_key
        if key in seen:
            raise ValueError("A stable feed ID must identify only one retained channel")
        seen.add(key)
        result[id(channel)] = key
    return result


def number_channels(channels: list[Channel], keys: dict[int, str],
                    numbers: dict[str, int], *, legacy_keys: dict[int, str] | None = None) -> dict[int, int]:
    """Reserve numbers across refreshes, even while a feed is absent."""
    if (not isinstance(numbers, dict)
            or any(not re.fullmatch(r"[0-9a-f]{64}", key)
                   or type(value) is not int or not 1 <= value <= MAX_CHANNEL_NUMBER
                   for key, value in numbers.items())
            or len(set(numbers.values())) != len(numbers)):
        raise ValueError("Invalid channel number ledger")
    pending = numbers.copy()
    next_number = max(pending.values(), default=0) + 1
    if legacy_keys:
        # Validate and migrate all eligible identities before allocating new ones.
        for channel in channels:
            entry = id(channel)
            key, legacy = keys[entry], legacy_keys[entry]
            if key != legacy and legacy in pending:
                if key in pending:
                    raise ValueError("Stable and previous endpoint numbers conflict")
                pending[key] = pending.pop(legacy)
    by_entry = {}
    for channel in channels:
        key = keys[id(channel)]
        if key not in pending:
            if next_number > MAX_CHANNEL_NUMBER:
                raise ValueError("Channel number ledger exhausted")
            pending[key] = next_number
            next_number += 1
        by_entry[id(channel)] = pending[key]
    numbers.clear()
    numbers.update(pending)
    return by_entry


def refresh(config: dict, config_dir: Path, report: dict, history: dict) -> str | None:
    hosts = {host.lower() for host in config["approved_hosts"]}
    if not config["sources"]:
        report["outcome"] = "unconfigured"
        return None
    overrides = category_overrides(config)
    metadata = {}
    if source := config.get("channel_metadata"):
        data, _ = read_source(source, config_dir, hosts, MAX_PLAYLIST_BYTES)
        metadata = category_mapping(json.loads(data))
    numbering_enabled = config.get("stable_channel_numbers", False)
    if type(numbering_enabled) is not bool:
        raise ValueError("stable_channel_numbers must be boolean")
    trusted_sources = config.get("stable_feed_id_sources", []) if numbering_enabled else []
    if (not isinstance(trusted_sources, list)
            or any(not isinstance(source, str) or "://" in source or source not in config["sources"]
                   for source in trusted_sources)):
        raise ValueError("Stable feed IDs require explicitly listed local playlist sources")
    imported = load_sources(config, config_dir, hosts, stable_id_sources=set(trusted_sources))
    channels = deduplicate(imported)
    keys = [feed_key(channel) for channel in channels]
    validation_keys = {id(channel): key for channel, key in zip(channels, keys)}
    number_keys = numbering_keys(imported, channels, keys) if trusted_sources else validation_keys
    report.update(imported_channels=len(imported), unique_channels=len(channels),
                  duplicates_removed=len(imported) - len(channels))
    guide = config.get("xmltv")
    epg_index = load_xmltv(guide, config_dir, hosts) if guide else ({}, {})
    report["epg"] = match_epg(channels, epg_index)
    urls = {endpoint_key(channel.url): channel.url for channel in channels}
    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = dict(zip(urls, pool.map(lambda url: validate_stream(url, hosts), urls.values())))
    results = {channel.url: probes[endpoint_key(channel.url)] for channel in channels}
    statuses = Counter(results[channel.url].status for channel in channels)
    reasons = Counter(results[channel.url].reason for channel in channels)
    report["validation"] = {status: statuses[status] for status in VALIDATION_STATUSES}
    report["validation_reasons"] = dict(sorted(reasons.items()))
    report["hls_evidence"] = {
        "manifests_reachable": sum(result.manifest_reachable for result in probes.values()),
        "media_samples_usable": sum(result.sample_usable for result in probes.values()),
        "playback_startup": "not_verified",
    }
    has_numbering_ledger = NUMBERING_STATE_KEY in history
    numbers = history.get(NUMBERING_STATE_KEY, {})
    playable = update_history(channels, keys, results, history, report)
    if has_numbering_ledger:
        history[NUMBERING_STATE_KEY] = numbers
    counts = Counter(label for channel in playable for label in categorize(channel, overrides, metadata))
    report["eligible_channels"] = len(playable)
    report["category_counts"] = dict(sorted(counts.items()))
    failed_endpoints = sum(result.status in {"temporary", "broken"} for result in probes.values())
    if failed_endpoints >= 2 and failed_endpoints * 2 >= len(probes):
        report["failure"] = "widespread_stream_failures"
    elif not playable:
        report["failure"] = "no_available_channels"
    else:
        channel_numbers = None
        if numbering_enabled:
            channel_numbers = number_channels(playable, number_keys, numbers, legacy_keys=validation_keys)
            history[NUMBERING_STATE_KEY] = numbers
        playlist = build_playlist(playable, overrides, metadata, channel_numbers=channel_numbers)
        report["outcome"] = "updated"
        return playlist
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("sources.json"))
    parser.add_argument("--output", type=Path, default=Path("playlist.m3u"))
    parser.add_argument("--report", type=Path, default=Path("report.json"))
    parser.add_argument("--state", type=Path, default=Path("validation-state.json"))
    args = parser.parse_args()
    if len({path.resolve() for path in (args.report, args.output, args.config, args.state)}) != 4:
        parser.error("--report, --output, --config and --state must use distinct paths")
    report = {"outcome": "failed"}
    playlist = None
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        try:
            history = json.loads(args.state.read_text(encoding="utf-8"))
        except FileNotFoundError:
            history = {}
        before = json.dumps(history, sort_keys=True)
        playlist = refresh(config, args.config.parent, report, history)
        state = json.dumps(history, sort_keys=True)
        if state != before:
            atomic_write(args.state, state + "\n")
    except (OSError, HTTPException, AttributeError, KeyError, TypeError, ValueError,
            EOFError, ElementTree.ParseError, zlib.error) as error:
        # Source URLs and error details can contain query parameters.
        report.update(outcome="failed", failure=type(error).__name__)
        playlist = None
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
