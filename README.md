# iptv-automanager
Automatic IPTV categorization, duplicate removal and playlist management.

Requires Python 3.10 or newer. The manager uses only the Python standard library
and requires no subscriptions, API keys, or paid APIs.

## Configure sources

Edit `sources.json` to list public M3U playlist URLs you have verified are
authorized by the channel publisher. You can also list local M3U paths relative
to the config file. Add the exact hostnames of the remote playlists, stream
endpoints, and any HTTP redirects to `approved_hosts`. An approval applies to
the entire hostname, so only list hosts you trust to serve the configured
public material. Confirm authorization with the publisher before adding a
source. An HTTP response alone cannot establish authorization.

For example, using reserved placeholder domains:

```json
{
  "approved_hosts": ["publisher.example", "cdn.publisher.example"],
  "sources": ["https://publisher.example/channels.m3u", "local-channels.m3u"]
}
```

The shipped configuration is empty and produces a header-only playlist.
Use public URLs that require no credentials and keep private playlists and
credential-bearing URLs out of the repository.

## Generate a playlist

```sh
python -m iptv_manager --config sources.json --output playlist.m3u
```

The manager reads extended M3U channel entries, resolves relative stream URLs
in remote playlists, and categorizes channels using the source group, channel
name, and EPG name. Unrecognized source groups are preserved.

Entries with the same stream URL are merged in source order, filling missing
metadata from duplicate entries. Distinct stream URLs remain available even if
the display names or EPG identifiers match. The output preserves `tvg-id`,
`tvg-name`, and `tvg-logo` when supplied.

Validation performs a short HTTP GET against each configured stream and keeps
responses that contain an HLS manifest or an audio/video payload. It checks
manifest availability without fetching HLS segments or evaluating playback.
If every stream fails with sources configured, the command exits unsuccessfully
before replacing the output.

In Kodi, enable **PVR IPTV Simple Client** and set the generated file as its
local M3U playlist. Configure your XMLTV guide separately if available. Kodi
uses the preserved `tvg-id` to match guide entries.

## Daily updates

After this workflow is on the default branch, GitHub Actions runs it daily at
08:17 UTC. You can also trigger it from **Actions → IPTV playlist → Run
workflow**. Download `kodi-playlist` from the completed run and extract
`playlist.m3u`. Each successful refresh uploads a new artifact.

## Tests

```sh
python -m unittest discover -s tests -v
```

The tests use fixtures and a local HTTP server and need no external sources.
