# iptv-automanager

Build a Kodi-compatible M3U playlist from authorized public streams. The manager
uses Python 3.10 or newer and the standard library. Scheduled publishing runs on
GitHub Actions without a home server, subscription, paid API, or API key.

## Configure sources

Edit `sources.json`. List public M3U playlists authorized by the channel
publishers or local playlist paths relative to the config file. List the exact
hostnames of remote playlists, streams, optional guides, and their redirects
under `approved_hosts`. Use only authorized public URLs without credentials.
The hostname allowlist controls requests, and authorization comes from the
channel publisher.

The shipped configuration contains no sources. An unconfigured run generates a
report and leaves the playlist and output branch untouched. Here is an example
using reserved placeholder domains:

```json
{
  "approved_hosts": ["publisher.example", "cdn.publisher.example"],
  "sources": ["https://publisher.example/channels.m3u", "local-channels.m3u"],
  "xmltv": "https://publisher.example/guide.xml.gz",
  "category_overrides": {
    "Metro News HD": ["Local", "News"],
    "id:metro.sports": ["Local", "Sports"]
  }
}
```

Category inference uses source groups, genre and category tags, and normalized
channel names. A channel can belong to several groups. Unrecognized source
groups are preserved. Overrides replace inferred categories for that channel.
An exact `id:` key takes precedence over a normalized name key.

When `xmltv` is set, the manager reads an XMLTV or gzip-compressed XMLTV file
from that URL or local path. Existing EPG identifiers are preserved. Channels
without an identifier are matched by normalized XMLTV display names, with a
fallback that ignores common resolution suffixes. Region names and time-shift
markers remain part of the match. Ambiguous matches are left unassigned.

## Generate and inspect a playlist

```sh
python -m iptv_manager --config sources.json --output playlist.m3u --report report.json
```

The manager resolves relative stream URLs in remote playlists. It merges
equivalent endpoints while preserving query strings, distinct URLs, and
entries with conflicting EPG or regional metadata. Duplicate entries can fill
missing metadata on the retained entry. The output preserves `tvg-id`,
`tvg-name`, and `tvg-logo` and writes multiple groups as a semicolon-separated
`group-title` for Kodi PVR IPTV Simple Client.

Validation makes a bounded HTTP probe. The report counts these results:

| Result | Meaning |
| --- | --- |
| Available | The endpoint returned a detectable HLS manifest or audio/video response. |
| Temporary | A network error, rate limit, server error, or unexpected response left availability uncertain. |
| Broken | The endpoint returned HTTP 404 or 410 during the probe. |
| Rejected | The URL or redirect failed the approved-host policy. |

The probe checks manifest availability without fetching HLS segments. Confirmed
broken and rejected entries are excluded. An input error, a temporary stream
failure, or a run without any available channels leaves the last successful
playlist in place. A temporary result defers the entire refresh so a brief
outage cannot remove a channel from the published playlist.

The JSON report shows the refresh outcome, imported and unique channel counts,
duplicates removed, eligible channel and category counts, validation statuses
and reasons, and EPG matching totals. A channel in multiple groups contributes
to each category count. If a refresh fails after validation, the counts
describe that attempt.

## Daily publishing

After merge, GitHub Actions runs daily at 08:17 UTC. You can also choose
**Actions → IPTV playlist → Run workflow** from the default branch. The first
successful refresh with authorized sources creates the `playlist-output`
branch and activates these URLs:

- [Kodi playlist](https://raw.githubusercontent.com/sturdavj/iptv-automanager/playlist-output/playlist.m3u)
- [Latest published report](https://raw.githubusercontent.com/sturdavj/iptv-automanager/playlist-output/report.json)

Each successful refresh publishes the two files in one branch commit. The
workflow also uploads a report artifact for each refresh that produced a
report, including failed attempts. GitHub must allow Actions to write the
`playlist-output` branch.

In Kodi, enable **PVR IPTV Simple Client**, set its M3U playlist location to the
remote URL above or to a locally generated file, and configure the XMLTV guide
used for matching in its EPG settings.

## Tests

```sh
python -m unittest discover -s tests -v
```

The suite uses a local HTTP server and a temporary Git repository. The
publication test requires Git and Bash.
