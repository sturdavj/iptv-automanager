# iptv-automanager

Build a Kodi-compatible M3U playlist from authorized public streams. The manager
uses Python 3.10 or newer and the standard library. Scheduled publishing runs on
GitHub Actions without a home server, subscription, paid API, or API key.

For a local trial with two live radio stations, see the [opt-in radio pilot](examples/radio-pilot/README.md).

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
  "channel_metadata": "publisher-categories.json",
  "category_overrides": {
    "Metro News HD": ["Local", "News"],
    "id:metro.sports": ["Local", "Sports"]
  }
}
```

Set `channel_metadata` to a local JSON catalog or an approved public URL.
Build the catalog from verified publisher channel descriptions or classifications.
Its keys are exact `id:` identifiers or normalized channel names, and values are
lists of categories. For example:

```json
{
  "id:metro.sports": ["Sports"],
  "Metro Civic": ["Local", "Public Affairs"]
}
```

Category overrides take precedence, followed by the verified catalog, structured
M3U genre and category tags, and the source group. Name-based inference is used
only when metadata supplies no category. Channels with no match are assigned
to `Other`. Within each mapping, an exact `id:` key takes precedence over a
normalized name.

When `xmltv` is set, the manager reads an XMLTV or gzip-compressed XMLTV file
from that URL or local path. Existing EPG identifiers are preserved. Channels
without an identifier are matched by normalized XMLTV display names, with a
fallback that ignores common resolution suffixes. Region names and time-shift
markers remain part of the match. Ambiguous matches are left unassigned.

## Generate and inspect a playlist

```sh
python -m iptv_manager --config sources.json --output playlist.m3u --report report.json --state validation-state.json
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
| Available | One HLS media sample passed the checks below, or a direct audio/video response contained bytes. |
| Temporary | A network error, rate limit, server error, or unexpected response left availability uncertain. |
| Broken | The top-level endpoint returned HTTP 404 or 410. |
| Rejected | The URL or redirect failed the approved-host policy. |

For HLS, the validator first recognizes the manifest, then samples one recent
complete segment and its initialization data when needed. For a master
playlist it follows one video rendition and its identified default audio
playlist, if separate. All requests must obey the same approved-host and
redirect policy. Encrypted and unsupported layouts, child fetch failures,
and timeouts are inconclusive. The report separates `manifests_reachable`,
`media_samples_usable` (bounded container checks, not a decode), and
`playback_startup` (not verified by this job). It does not promise full-master
startup or Kodi compatibility. Direct audio/video responses use their original
shallow check and are not counted as HLS media samples.

A previously validated feed with no confirmed failure stays eligible through
inconclusive results. Temporary results neither add a strike nor reset previous
confirmed strikes. Broken and rejected top-level feeds are excluded immediately;
three confirmed failures quarantine the feed. Successful probes restore the feed.
Widespread-failure protection still preserves the last published playlist.

An input error, an empty configured source, no eligible channels, or a
widespread outage preserves the last successful playlist. An outage is
widespread when at least two distinct endpoints return temporary or broken
results and those results account for at least half of the probed endpoints.
Completed probes still update validation streaks. The state file stores
hashed feed identifiers, failure streaks, and the most recent status.

The JSON report shows the refresh outcome, imported and unique channel counts,
duplicates removed, eligible channel and category counts, validation statuses
and reasons, EPG matching totals, and counts of carried-forward, quarantined,
and restored feeds. A channel in multiple groups contributes
to each category count. If a refresh fails after validation, the counts
describe that attempt.

## Daily publishing

After merge, GitHub Actions runs daily at 08:17 UTC. You can also choose
**Actions → IPTV playlist → Run workflow** from the default branch. The first
successful refresh with authorized sources creates the `playlist-output`
branch and activates these URLs:

- [Kodi playlist](https://raw.githubusercontent.com/sturdavj/iptv-automanager/playlist-output/playlist.m3u)
- [Latest published report](https://raw.githubusercontent.com/sturdavj/iptv-automanager/playlist-output/report.json)

Each successful refresh publishes the playlist, report, and validation state in
one branch commit. A failed refresh can update validation state on the branch
while preserving the published playlist and report. The workflow also uploads
a report artifact for each refresh that produced a report, including failed
attempts. GitHub must allow Actions to write the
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

## Organize local playlists offline

Use this separate command on authorized local UTF-8 extended M3U files. With
just the input paths it prints a JSON summary of group and duplicate counts.
Add an output path to write a private playlist. Both forms read local files
only. Neither contacts feed, guide or logo servers.

```sh
python -m offline_organizer first.m3u second.m3u
python -m offline_organizer first.m3u second.m3u --output organized.m3u
```

The output puts television entries first and keeps radio entries separately
marked. Add `--tv-only` to omit entries explicitly marked as radio. It does not
infer TV or radio from a group label.

For stronger identification, supply an operator-curated local publisher catalog:

```sh
python -m offline_organizer first.m3u second.m3u --metadata publishers.json --tv-only --output organized.m3u
```

`publishers.json` contains a JSON array of records. This example uses fictional
identities and reserved domains:

```json
[
  {
    "tvg_id": "MetroSports.example",
    "names": ["Metro Sports 6", "Metro Sports Six"],
    "categories": ["Sports", "Documentary"],
    "source": "https://broadcaster.example/metro-sports"
  }
]
```

Each record needs a nonempty exact `tvg_id` and/or one or more normalized
`names`, at least one recognized category, and an HTTP(S) publisher evidence
URL. Use only identities, aliases and categories supported by the broadcaster.
The organizer does not fetch or authenticate the evidence or supply a
prepopulated catalog. It looks for an exact ID first and then normalized
display-name or `tvg-name` aliases that do not conflict with the available ID.
Case, punctuation, accents and a recognized trailing resolution/availability
annotation are ignored for name matching, but a time-shift marker is retained.
Ambiguous catalog matches are counted without using them to classify a channel.
When there is no unique publisher match, explicit terms in the channel names,
such as News, Golf or Kids, provide independent classification.

Recognized source memberships are preserved alongside publisher categories or
name-based guesses. Both semicolon and pipe delimiters in source group labels
are supported. Memberships are written as a semicolon-delimited Kodi
`group-title`; counts across groups may exceed the number of retained entries.
The supported category labels are News & weather (including business), Sports,
Kids & family, Faith, Government, Music, Movies & series, Learning &
documentaries, Entertainment, Lifestyle & culture and General. An entry without
any recognized category goes to Needs review. Name rules are conservative
heuristics, not evidence of broadcaster identity or streaming authorization.
No source list or daily workflow is changed by this offline mode.

Merging requires identical URL text (including request options), duration,
playback settings and ordered directives. Names must match exactly after
allowing a trailing resolution or availability annotation to fill a missing
annotation. Conflicting annotations keep both entries. Nonempty descriptive
attributes such as ID, language, region and logo must agree. All inputs are examined before merging: when a field has competing
nonempty values in otherwise matching records, entries missing that field form
their own group of duplicates. The same rule applies to competing name
annotations. Compatible records can fill blank fields and pool group labels.
Alternate URLs and conflicting settings stay separate.

The offline reader accepts absolute HTTP(S) feed URLs, quoted channel attributes,
VLC user-agent/referrer directives and selected Kodi inputstream properties.
It preserves supported per-channel playback settings. Unsupported attributes,
directives (including EXTGRP and DRM properties), relative URLs and malformed
entries stop the run before the output is replaced. Playlist-wide guide links
and the Nexonic source label are omitted and counted in the report. Configure
any authorized guide separately in Kodi. An organized file can contain private
addresses and request headers. Keep it local.

The optional [small publisher metadata example](examples/publisher-metadata.json)
classifies a few TV brands. Its links document their identities and genres,
not permission to add any stream to a public playlist. It is a starting catalog,
not exhaustive coverage. See [Android use](docs/android-use.md) for a free
phone-only route and how it differs from scheduled public publishing.

### Optional stable channel numbers

Set `"stable_channel_numbers": true` in the refresh configuration to emit
Kodi's `tvg-chno` tag. The default is off, so existing playlists don't change.
On the first successful refresh with this enabled, eligible feeds get numbers
in source order, starting at 1. Unchanged feed identities retain their
numbers if source order changes, or if they disappear and later return. New
feeds get the next never-used number. This uses the same hashed URL and source
identity as validation history; a changed stream URL or source identity may
get a new number. It does not attempt to preserve device-local numbering or
existing provider channel numbers.

Keep the same `--state` file between runs. The ledger stores only feed
hashes and allocated numbers, not names or stream addresses. Numbers are
deliberately not recycled; resetting the state resets numbering. Turning
the feature off preserves any existing ledger but stops emitting the tag.
A guarded failed refresh does not allocate numbers or overwrite the last
good playlist.

Kodi must be configured to use backend channel numbers and not to number
only by channel order. See the [IPTV Simple settings](https://github.com/kodi-pvr/pvr.iptvsimple#configuring-the-addon).
The organizer's output can be tested without changing an existing device
configuration.

For an operator-controlled source that rotates its authorized stream URLs, list its exact local path, e.g. `"stable_feed_id_sources": ["private-lineup.m3u"]`,
and keep a distinct `x-stable-feed-id="local-main"` on the source M3U
`#EXTINF` row. That path must also be in `sources`. The field is ignored unless
managed numbering is on and the entry comes from the explicit local allowlist;
remote and other unlisted playlists cannot claim these IDs. Only list local
files you control, not mirrored copies of untrusted third-party content.
IDs are lowercase ASCII slugs (letters, digits, period, underscore, hyphen;
maximum 64 characters). Give each alternate feed its own ID even when they
share a guide `tvg-id`. The same trusted ID retains its channel number across
authorized URL rotations; adding it before rotation adopts the current
endpoint's old number when unambiguous. Changing/removing the ID may change
the number. Conflicting IDs or old reservations fail instead of silently
choosing. Only hashed keys are persisted and the tag is not exported. This
does not alter URL validation or quarantine: each rotated URL establishes
its own evidence and may remain hidden until validated.
