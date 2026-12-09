# EBS television pilot
This project does not relay video: the M3U points Kodi directly at the European Commission's live feeds. The two channels are the European Broadcasting Service (EBS and EBS+), with EU institutional coverage and news programming.
## Source and attribution
- [European Commission EBS technical information](https://audiovisual.ec.europa.eu/en/about-ebs) describes both channels and online live delivery.
- [Commission audiovisual conditions of use](https://audiovisual.ec.europa.eu/en/conditions-of-use): EU-owned audiovisual content is generally CC BY 4.0 unless noted. Unchanged direct player links only; no copies, logos, edits, private URLs, or guide data. The CC license does not cover third-party rights; do not mirror or reuse individual programs marked with separate rights. Source attribution: European Union. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- The existing daily refresh checks only the two master manifests, not continuous video. The pilot adds no media proxy, access workarounds or paid service.
## Verification, December 9, 2026
Both master manifests responded successfully; both 480p media sequences advanced, and FFmpeg decoded three seconds of video from each. This verifies live-delivery transport, not continuous programming or playback on the target Kodi installation.
The existing refresh produced a two-entry M3U and the existing publisher wrote it to `playlist-output` in a temporary local Git remote. All 17 unit tests passed. No production branch was touched.
## After approval
Merge this config-only change, then run **Actions → IPTV playlist → Run workflow** on `main` once, or wait for the existing 08:17 UTC schedule. Verify the [production playlist](https://raw.githubusercontent.com/sturdavj/iptv-automanager/playlist-output/playlist.m3u) returns a populated M3U and lists the two channels, then verify the same URL in Kodi with a separate configuration. The PR alone cannot activate the URL.
