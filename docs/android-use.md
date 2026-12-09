# Android without a computer or a home server

The private organizer and automatic publication are separate. Organizing a local playlist does not grant permission to redistribute it.

## Phone-only option for the Python CLI

The CLI uses Python 3.10+ and its standard library. Android users can install [Termux from its official installation instructions](https://github.com/termux/termux-app#installation), then use `pkg install python git`. The approach is compatible with a local-file workflow; it has not been device-tested for this project.

1. From Termux, run `termux-setup-storage` and grant access if Android prompts you. Save authorized input files in Downloads. Use local copies only; do not put private playlists or credentials in the public repository.
2. Use Git to clone this repository, then enter the checkout. Use the organizer only after the applicable reviewed version has been made available.
3. With two authorized local files named `first.m3u` and `second.m3u`, preview the totals first:

   ```sh
   python -m offline_organizer ~/storage/downloads/first.m3u ~/storage/downloads/second.m3u
   ```

4. To generate a private file, repeat with `--output ~/storage/downloads/organized.m3u`. If using a broadcaster-verified local metadata catalog, follow the organizer README for its format and options.
5. For a one-off Fire Stick import, transfer the resulting file to the Stick using a local-network file transfer option available on both devices. In a **separate** Kodi IPTV Simple configuration, set **Location** to **Local path** and select the transferred file. Do not replace an existing configuration or share a file containing confidential URLs. See the [official IPTV Simple settings](https://github.com/kodi-pvr/pvr.iptvsimple#configuring-the-addon). This local copy does not refresh automatically.

## Easier Android interface to build next

Use a static browser page with **Choose playlists**, an optional publisher metadata file, **Organize**, a preview, and **Download M3U**. It can process files in the browser with no upload or backend. Keep input and output on-device, and test category and deduplication parity with the CLI before release. [GitHub Pages supports a free static site for a public repository](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site). Only the application code would be public; the page must never upload user files. A website deployment requires separate owner approval. No website has been deployed by this change.

## Automatic updates

The existing daily GitHub Actions workflow is a separate option for sources that explicitly allow public playlist listing and bounded recurring validation, with no credentials. This produces the stable HTTPS URL Kodi can refresh without a home server. A playlist found on a public aggregator does not, by itself, clear that playlist's individual feeds for public publication. Keep private playlists out of public repository code, workflow files, logs, artifacts, and output branches. Daily deployment is not enabled by this document.
