# Local XMLTV staging
The playlist organizer can match guide IDs and aliases without inventing
schedules. To test guide refresh separately, `guide_export.py` uses those
matched IDs in the generated playlist and an operator-authorized XMLTV
source. Export permission must be set explicitly in the local JSON config:
`"xmltv_export_authorized": true`. Keep that config and private guide on a
private host; this change does not publish or schedule any guide.

```sh
python -m guide_export --playlist playlist.m3u --config sources.json --output guide.xml
```

The output includes genuinely current and upcoming programmes with explicit
times (through the next seven days), only for exact playlist IDs. It omits
unrelated listings and XMLTV link and icon fields. The local report counts missing
programme coverage; invalid or empty updates leave the last good guide
unchanged. A compatible XMLTV source authorized for personal export must be
verified before use. No official EbS XMLTV source has been verified for the
pilot, and no Fire Stick guide playback has been tested by this change.
