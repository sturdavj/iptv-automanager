# EBS television pilot
This project does not relay video: the M3U points Kodi directly at the European Commission's live feeds. The two channels are the European Broadcasting Service (EBS and EBS+), with EU institutional coverage and news programming.
## Source and attribution
- [European Commission EBS technical information](https://audiovisual.ec.europa.eu/en/about-ebs) describes both channels and online live delivery.
- [Commission audiovisual conditions of use](https://audiovisual.ec.europa.eu/en/conditions-of-use): EU-owned audiovisual content is generally CC BY 4.0 unless noted. Unchanged direct player links only; no copies, logos, edits, private URLs, or guide data. The CC license does not cover third-party rights; do not mirror or reuse individual programs marked with separate rights. Source attribution: European Union. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- The daily workflow checks availability, not continuous video or Fire Stick playback. The pilot adds no media proxy, access workarounds or paid service.
## Working Kodi configuration

Verified December 9, 2026 on a Fire TV Stick running Kodi 21.3 (Omega). Both **EBS** and **EBS+** played with Proton VPN disconnected after enabling InputStream Adaptive for HLS in the two-channel pilot configuration. The InputStream Adaptive add-on was already installed and enabled.

1. In **IPTV Simple Client → Configure**, open only the EBS pilot configuration. In **General**, keep **Location** set to **Remote path** and keep the [permanent M3U URL](https://raw.githubusercontent.com/sturdavj/iptv-automanager/playlist-output/playlist.m3u).
2. Set the settings level to **Expert** if needed. In **Advanced**, turn on **Use inputstream.adaptive for m3u8 (HLS) streams** and save.
3. Open **Live TV → Channels**. Leave any other IPTV configurations unchanged.

The setting is per playlist configuration, not global. No per-channel player directive is necessary for this confirmed setup. See the [Kodi IPTV Simple documentation](https://github.com/kodi-pvr/pvr.iptvsimple/blob/Omega/README.md#advanced).

## Refresh and verification

[GitHub Actions run #12](https://github.com/sturdavj/iptv-automanager/actions/runs/48233677035) was manually triggered and published both channels. The unchanged workflow is configured to refresh daily at **08:17 UTC** from the default branch (GitHub can delay scheduled jobs). It preserves the last good playlist during widespread failures.

A separate FFmpeg test confirmed that reduced 480p/English-audio masters start, even when the full master is slow to open in FFmpeg. Kodi playback with InputStream Adaptive is the device verification. Do not use a cloud FFmpeg timeout alone to reject the channel.
