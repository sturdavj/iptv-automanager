# Live radio pilot

This opt-in, non-commercial example contains two stations and three feeds. Run it from the repository root. The generated playlist, validation state and report go into a new temporary directory.

```sh
pilot_dir=$(mktemp -d)
python -m iptv_manager --config examples/radio-pilot/config.json --output "$pilot_dir/kodi.m3u" --report "$pilot_dir/report.json" --state "$pilot_dir/state.json"
python -m unittest discover -s tests -v
```

## Publisher terms reviewed on 2026-12-08

- **London Tower Block Radio** publishes its regular and presenter-free Icecast feeds. Section 3 addresses directory links, and section 6 permits worldwide use of either feed, including unattended operation. Those terms support listing the feeds and briefly connecting to check availability. Keep the broadcaster's identity and embedded metadata intact. The station prohibits extracting or re-uploading individual recordings. Its listener email terms apply to correspondence with presenters. [LTBR FM rights, version 1.5](https://www.ltbr.fm/rights) · [Listener email terms](https://www.ltbr.fm/terms)
- **Music: MUGEN Radio (AI-generated) — mugenradio.com**. Its developer guide supplies the direct HLS URL for third-party players, permits use in open-source apps and non-commercial tools, and states there are no rate limits. This example uses that integration permission for a direct playlist entry and bounded manifest check. The guide also uses CC BY shorthand, but its detailed music terms specify CC BY-NC 4.0. Keep this pilot non-commercial and preserve the credit in the channel name so it survives playlist generation. [Developer guide](https://mugenradio.com/developers.html) · [Licensing details](https://mugenradio.com/licensing.html) · [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)
- **Other candidates** stayed outside the pilot. SomaFM asks directories and others to avoid linking. Deutsche Welle's distribution portal requires clearance and grants the rights ordered. We found no public authorization there for adding and probing a live TV feed. [SomaFM linking policy](https://somafm.com/linktous/) · [DW distribution terms](https://b2b.dw.com/page/dw-terms-conditions)

For a picture test in Kodi, open **TV → Channels → All channels** and select **Test - Flower video**, also listed under the **Test** group. This is a short on-demand video from [MDN’s CC0 video examples](https://github.com/mdn/interactive-examples/tree/13024db581b08fae11a0ca229497198b9b0534e7/live-examples/media/cc0-videos), distributed under [CC0](https://github.com/mdn/interactive-examples/blob/13024db581b08fae11a0ca229497198b9b0534e7/LICENSE).

The host list covers the two station hosts and the MDN example host. The example uses plain channel names and a Music group. Logos and XMLTV guide data require separate evidence of permission.

## Verification

In the initial radio-only run on 2026-12-08 the CLI imported three entries, kept all three and classified each as available. The output contained three Music entries with `radio="true"`, including the presenter-free alternate. The CLI sampled audio responses and the HLS manifest. A separate smoke run with one deliberate duplicate kept three of four entries, and FFmpeg decoded three seconds from each feed. All 12 repository tests passed. Kodi's IPTV Simple client uses the radio attribute to classify entries. [Kodi M3U format](https://github.com/kodi-pvr/pvr.iptvsimple/blob/Omega/README.md#supported-m3u-attributes)

An earlier private run reported five entries imported, one duplicate removed and four endpoints available, with an alternate retained and 12 tests passing. That run verified HLS manifest or audio responses only. These are reported historical counts from a separate input set. The original artifacts were unavailable in this checkout.

Before enabling a scheduled source, open the generated local M3U with Kodi PVR IPTV Simple Client, verify both stations and the distinct alternate in Radio, and listen to each. Kodi playback, live TV, guide matching against an approved XMLTV source and recurring availability remain unverified by this pilot.
