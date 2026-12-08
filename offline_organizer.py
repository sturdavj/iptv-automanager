"""Group authorized local M3U files without fetching playlists, guides or media."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from iptv_manager import GROUP_SEPARATOR, MAX_PLAYLIST_BYTES, atomic_write

# Priority is explicit for channels with several source groups.
GROUPS = {
    "News & weather": "news weather business",
    "Sports": "sports",
    "Kids & family": "kids family",
    "Faith": "religious",
    "Government": "legislative",
    "Music": "music",
    "Movies & series": "movies series classic",
    "Learning & documentaries": "education documentary science",
    "Entertainment": "entertainment comedy animation",
    "Lifestyle & culture": "lifestyle culture cooking outdoor travel auto relax shop",
    "General": "general",
}
PRIMARY = {word: group for group, words in GROUPS.items() for word in words.split()}
PRIMARY.update({group.lower(): group for group in GROUPS})
INFO = re.compile(r'#EXTINF:([+-]?\d+(?:\.\d+)?)((?:\s+[\w-]+="[^"]*")*)\s*,(.+)')
ATTRIBUTE = re.compile(r'([\w-]+)="([^"]*)"')
HEADER = re.compile(r'#EXTM3U((?:\s+[\w-]+="[^"]*")*)')
# These may fill a blank on a matching record. All other attributes must match exactly.
DESCRIPTIVE = {"tvg-id", "tvg-name", "tvg-logo", "tvg-country", "tvg-region", "tvg-language",
               "x-quality", "x-tier", "x-status"}
OPTIONS = {"#EXTVLCOPT:http-user-agent", "#EXTVLCOPT:http-referrer",
           "#KODIPROP:inputstream", "#KODIPROP:inputstream.adaptive.manifest_type",
           "#KODIPROP:inputstream.adaptive.stream_headers",
           "#KODIPROP:inputstream.adaptive.manifest_headers"}


SUFFIX = re.compile(r"(?:\s+\((?:\d+p|4K)\)|\s+\[(?:Geo-blocked|Not 24/7)\])+$", re.I)
PLAYER_ATTRS = {"radio", "media", "media-dir", "media-size", "realtime", "tvg-shift",
                "tvg-chno", "catchup", "catchup-days", "catchup-source", "catchup-correction",
                "provider", "http-user-agent", "http-referrer"}


class InvalidPlaylist(ValueError):
    """Safe diagnostic without input values or file paths."""


def parse_attrs(raw):
    items = ATTRIBUTE.findall(raw)
    attrs = dict(items)
    if len(attrs) != len(items) or any(key != key.lower() for key in attrs):
        raise InvalidPlaylist("duplicate or mixed-case attribute")
    return attrs


def group_for(labels):
    words = {item.strip().lower() for label in labels for item in GROUP_SEPARATOR.split(label)}
    return next((group for group in GROUPS if any(PRIMARY.get(word) == group for word in words)),
                "Needs review")


@dataclass
class Entry:
    duration: str
    name: str
    attrs: dict
    options: tuple
    url: str
    labels: list

    def key(self):
        # Exact URL comparison also preserves query strings, fragments and Kodi URL options.
        settings = tuple(sorted((k, v) for k, v in self.attrs.items() if k not in DESCRIPTIVE))
        return self.url, SUFFIX.sub("", self.name), self.duration, self.options, settings

    def render(self):
        attrs = dict(self.attrs, **{"group-title": group_for(self.labels)})
        fields = " ".join(f'{k}="{v}"' for k, v in attrs.items())
        return [f"#EXTINF:{self.duration} {fields},{self.name}", *self.options, self.url]


def read_entries(path, headers):
    if not path.is_file():
        raise InvalidPlaylist("expected a local regular input file")
    with path.open("rb") as source:
        data = source.read(MAX_PLAYLIST_BYTES + 1)
    if len(data) > MAX_PLAYLIST_BYTES:
        raise InvalidPlaylist("input exceeds playlist size limit")
    lines = data.decode("utf-8-sig").splitlines()
    header = HEADER.fullmatch(lines[0]) if lines else None
    if not header:
        raise InvalidPlaylist("expected an extended M3U header")
    attrs = parse_attrs(header[1])
    if attrs.keys() - {"x-tvg-url", "url-tvg", "x-nexonic-playlist"}:
        raise InvalidPlaylist("unsupported playlist header setting")
    headers.update(attrs.keys())
    info = None
    options = []
    for number, raw in enumerate(lines[1:], 2):
        line = raw.strip()
        if not line:
            continue
        if info is None:
            info = INFO.fullmatch(line)
            if not info:
                raise InvalidPlaylist(f"unsupported directive or malformed entry at line {number}")
            options = []
        elif line.startswith("#"):
            option, eq, value = line.partition("=")
            if not eq or not value or option not in OPTIONS:
                raise InvalidPlaylist(f"unsupported playback directive at line {number}")
            options.append(line)
        else:
            address, separator, request_options = line.partition("|")
            if separator and not all(
                opt.partition("=")[0].lower() in {"user-agent", "referer", "origin", "cookie", "authorization"}
                and "=" in opt for opt in request_options.split("&")
            ):
                raise InvalidPlaylist(f"unsupported URL option at line {number}")
            url = urlsplit(address)
            if url.scheme not in {"http", "https"} or not url.hostname:
                raise InvalidPlaylist(f"expected an absolute HTTP(S) feed at line {number}")
            attrs = parse_attrs(info[2])
            label = attrs.pop("group-title", "")
            if attrs.keys() - DESCRIPTIVE - PLAYER_ATTRS:
                raise InvalidPlaylist(f"unsupported channel attribute at line {number}")
            yield Entry(info[1], info[3], attrs, tuple(options), line, [label])
            info = None
    if info is not None:
        raise InvalidPlaylist("incomplete final entry")


def organize(paths):
    buckets = defaultdict(list)
    records = []
    headers = Counter()
    for path in paths:
        before = len(records)
        for entry in read_entries(path, headers):
            records.append(entry)
            buckets[entry.key()].append(entry)
        if len(records) == before:
            raise InvalidPlaylist("empty input playlist")

    # Learn all conflicting fields before filling blanks or pooling labels.
    # Only conflict fields take part in the second-pass partition.
    retained = set()
    for bucket in buckets.values():
        observed = defaultdict(set)
        details = []
        for entry in bucket:
            values = {k: v for k, v in entry.attrs.items() if k in DESCRIPTIVE and v}
            suffix = SUFFIX.search(entry.name)
            if suffix:
                values["suffix"] = suffix[0]
            for field, value in values.items():
                observed[field].add(value)
            details.append(values)
        conflicts = sorted(k for k, values in observed.items() if len(values) > 1)
        partitions = {}
        for entry, values in zip(bucket, details):
            signature = tuple(values.get(k) for k in conflicts)
            if signature not in partitions:
                partitions[signature] = entry
                retained.add(id(entry))
                continue
            old = partitions[signature]
            old.labels.extend(entry.labels)
            if "suffix" in values:
                old.name = entry.name
            for k, v in entry.attrs.items():
                if v and not old.attrs.get(k):
                    old.attrs[k] = v
    entries = [entry for entry in records if id(entry) in retained]
    imported = len(records)
    counts = Counter(group_for(entry.labels) for entry in entries)
    return entries, {"imported": imported, "retained": len(entries),
                     "duplicates_removed": imported - len(entries), "groups": counts,
                     "omitted_header_fields": headers}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, help="private playlist path (omit for counts only)")
    args = parser.parse_args()
    try:
        inputs = [p.resolve(strict=True) for p in args.inputs]
        if args.output and args.output.resolve() in inputs:
            raise InvalidPlaylist("output would overwrite an input")
        entries, report = organize(inputs)
        if args.output:
            lines = ["#EXTM3U"]
            for entry in entries:
                lines.extend(entry.render())
            atomic_write(args.output, "\n".join(lines) + "\n")
    except InvalidPlaylist as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, ValueError):
        parser.exit(1, "Could not read local playlist, parse URL, or write output.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
