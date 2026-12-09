"""Export a local, minimal Kodi XMLTV guide from an explicitly authorized source."""
import argparse
from datetime import datetime, timedelta, timezone
import gzip
import io
import json
from pathlib import Path
import re
import sys
from xml.etree import ElementTree as ET
import zlib

from iptv_manager import MAX_PLAYLIST_BYTES, MAX_XMLTV_BYTES, atomic_write, parse_m3u, read_source


def xmltv_time(value):
    if not value or not re.fullmatch(r"\d{14} [+-]\d{4}", value):
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S %z")
    except ValueError:
        return None


def text_only(node, dest, tag, *, required=False):
    candidates = [child for child in node.findall(tag) if (child.text or "").strip()]
    if required and not candidates:
        return False
    for item in candidates:
        target = ET.SubElement(dest, tag)
        target.text = item.text
        language = item.get("lang", "")
        if re.fullmatch(r"[A-Za-z0-9-]{1,16}", language):
            target.set("lang", language)
    return True


def build_guide(playlist, source, now):
    if not playlist.lstrip("\ufeff \r\n\t").startswith("#EXTM3U"):
        raise ValueError("Not an M3U playlist")
    channels = parse_m3u(playlist)
    wanted = {entry.attrs["tvg-id"] for entry in channels if entry.attrs.get("tvg-id")}
    # Don't resolve external source DTDs, and don't accept user-defined entities.
    if b"<!ENTITY" in source or b"\0" in source:
        raise ValueError("Unsupported XMLTV encoding or entity")
    root = ET.fromstring(source)
    if root.tag != "tv":
        raise ValueError("Not XMLTV")
    source_channels = {row.get("id"): row for row in root.findall("channel")
                       if row.get("id") in wanted}
    programmes = {}
    for row in root.findall("programme"):
        channel_id = row.get("channel")
        if channel_id not in source_channels:
            continue
        start, stop = xmltv_time(row.get("start")), xmltv_time(row.get("stop"))
        if not start or not stop or stop <= start or stop <= now or start >= now + timedelta(days=7):
            continue
        candidate = ET.Element("programme", {"channel": channel_id,
                                             "start": row.get("start"), "stop": row.get("stop")})
        if not text_only(row, candidate, "title", required=True):
            continue
        for tag in ("sub-title", "desc", "category"):
            text_only(row, candidate, tag)
        programmes.setdefault((channel_id, start, stop), candidate)
    covered = {key[0] for key in programmes}
    guide = ET.Element("tv")
    for channel_id in sorted(covered):
        node = ET.SubElement(guide, "channel", {"id": channel_id})
        text_only(source_channels[channel_id], node, "display-name")
        if not len(node):
            ET.SubElement(node, "display-name").text = channel_id
    for key in sorted(programmes, key=lambda k: (k[1], k[0], k[2])):
        guide.append(programmes[key])
    return ET.tostring(guide, encoding="unicode", xml_declaration=True) + "\n", {
        "playlist_channels": len(channels),
        "channels_with_programmes": sum(c.attrs.get("tvg-id") in covered for c in channels),
        "channels_without_programmes": sum(c.attrs.get("tvg-id") not in covered for c in channels),
        "programme_count": len(programmes),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--playlist", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if len({p.resolve() for p in (args.playlist, args.config, args.output)}) != 3:
        parser.error("playlist, config and guide output must be distinct")
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        if config.get("xmltv_export_authorized") is not True:
            raise ValueError("Missing affirmative guide export authorization")
        source = config["xmltv"]
        if not source:
            raise ValueError("No guide configured")
        if "://" not in source and (args.config.parent / source).resolve() == args.output.resolve():
            raise ValueError("Source and output must be distinct")
        hosts = {host.lower() for host in config["approved_hosts"]}
        data, _ = read_source(source, args.config.parent, hosts, MAX_XMLTV_BYTES)
        if data.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
                data = handle.read(MAX_XMLTV_BYTES + 1)
        if len(data) > MAX_XMLTV_BYTES:
            raise ValueError("XMLTV exceeds the size limit")
        with args.playlist.open("rb") as playlist:
            raw = playlist.read(MAX_PLAYLIST_BYTES + 1)
        if len(raw) > MAX_PLAYLIST_BYTES:
            raise ValueError("Playlist exceeds the size limit")
        result, counts = build_guide(raw.decode("utf-8-sig"), data, datetime.now(timezone.utc))
        if not counts["programme_count"]:
            raise ValueError("No genuine programme data matched the playlist")
        atomic_write(args.output, result)
    except (OSError, EOFError, ET.ParseError, KeyError, TypeError, ValueError, zlib.error):
        print("No guide updated; the existing guide was retained.", file=sys.stderr)
        return 1
    print(json.dumps(counts, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
