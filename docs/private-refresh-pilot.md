# Private refresh staging and migration

Scope: the two previously approved EbS television feeds only. No personal playlists,
subscription URLs, or secrets belong in this branch, in artifacts, or in logs.
The existing Worker, Kodi settings, and the public GitHub publishing workflow are
not modified by this proposal.

GitHub and Cloudflare never host or retransmit television media. The
organizer may read bounded upstream samples for validation; it does not
publish those bytes. The Worker serves an authenticated M3U containing direct
provider URLs. Kodi connects to those providers for playback. This stage
rejects media paths and does not yet serve a guide file.

## Stage before cutover

1. Use a separate **private test repository** with this code as its default branch,
   and a separate Cloudflare Worker running `cloudflare/private-pilot.mjs`. Do
   not use the live Worker or its Kodi password. Bind a free-tier KV namespace
   as `PLAYLIST_STATE`, and disable request/invocation logging and preview URLs
   on the test Worker. Never enable automatic Git integration on the live Worker.
2. Set production Worker secrets using a password manager: `KODI_PASSWORD`
   (at least 24 random alphanumeric characters, at most 200) and
   `PLAYLIST_WRITE_TOKEN` (32 random bytes encoded as 64 lowercase hex
   characters). Set only the writer token in GitHub Actions Secrets as
   `PRIVATE_REFRESH_WRITE_TOKEN`. Set the Worker origin, without a path, in
   Actions Variables as `PRIVATE_REFRESH_ORIGIN`. No credentials in URLs used by
   automation, logs, source files, preview bindings or artifacts.
3. Manually dispatch **Private IPTV pilot refresh** first. This workflow declines
   to run on a public repository or a non-default branch. Verify the private
   Worker accepts the update, and that an authenticated read shows a new
   `X-Playlist-Updated-At` value and contains exactly the two expected channel IDs.
   Allow for KV propagation. Check anonymous and wrong-password reads return
   empty 401s; read credentials cannot write, and writer credentials cannot
   fetch the playlist. Test invalid or incomplete input and an unsuccessful
   refresh against staging only; the previous playlist and timestamp must stay
   unchanged. Inspect only sanitized logs. No refresh report or state is
   attached as a GitHub artifact by the private workflow.
4. Verify a GitHub run with event `schedule` (08:47 UTC nominal) and a newer
   authenticated Worker timestamp. A manual pass is not evidence of a daily-run
   pass. KV stores a single record with the playlist, timestamp and validation
   history. An unsuccessful organizer run or a single eligible feed can advance
   history without replacing the playlist. The pilot uses both approved feeds or retains its last list,
   and does not add unapproved feeds. Storage outages fall back to the same
   known-good two-feed seed, behind the same read authentication.

## Approval gates

- Do not merge changes, change GitHub visibility, import personal sources, or
  touch the working Worker before explicit approval. After staged success, do
  a separate approved cutover to the existing Worker origin and
  `/playlist.m3u` path, preserving its existing Kodi credential and names.
- Disable the public-output workflow before any personal input is considered,
  and remove obsolete anonymous publishing as part of the approved migration.
  Making the repository private does not recall already distributed data or
  privatize detached public forks. Do not import additional playlists until
  private delivery and daily refresh are proven.
- Keep the previous Worker deployment available for rollback. Recheck playback
  and access control after the approved cutover. This pilot does not yet
  implement large playlists, EPG, or later channel-numbering work.

Local checks: `node --test tests/test_private_pilot.mjs` and
`python -m unittest discover -s tests -v`. They do not prove hosted scheduling.
