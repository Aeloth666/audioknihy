# plex-pomocnik

A small web helper for tidying an audiobook library in Plex. It finds the split albums of one book, merges them, and fills in author, title, description and cover from databazeknih.cz.

## What it does

- Scans the Plex music library holding your audiobooks and groups files into books.
- Looks up each book on databazeknih.cz.
- Writes confident matches to Plex; uncertain ones wait for manual review (use, skip, search again, revert).
- It never touches or deletes the audio files. Only Plex metadata is changed.

## Install on Unraid

1. Copy `unraid-template.xml` to `/boot/config/plugins/dockerMan/templates-user/` on the Unraid box.
2. Docker -> Add Container -> pick the `plex-pomocnik` template.
3. Check the port (8765) and the `/config` path (default `/mnt/user/appdata/plex-pomocnik`), then Apply.
4. Open the web UI from the Docker menu (WebUI) or at `http://<unraid-ip>:8765/`.

Image: `ghcr.io/aeloth666/plex-pomocnik:latest`. For the first rollout you can build it directly on Unraid:
`docker build tools/plex-pomocnik -t ghcr.io/aeloth666/plex-pomocnik:latest`.

Variables: `TZ` (Europe/Prague), `PUID`/`PGID` (99/100, Unraid nobody:users).

## First run

1. On the sign-in page click "Přihlásit se k Plexu", sign in with your Plex account in the new tab, and pick the server.
2. Pick the audiobook library.
3. The first run is a survey only: nothing is written, results are just listed.
4. Verify a merge on one split book (e.g. HP7) with `probe.py` (see below):
   ```
   docker exec -u 99:100 -it plex-pomocnik python scripts/probe.py --db /config/pomocnik.db --book "Rowlingová/Harry Potter 7" --merge
   ```
   The script merges the book and compares before and after. Only when every ratingKey and every position
   (viewOffset) is kept and the track order is correct does it save the flag `merge_verified=1`. Also check the
   position in Plex and in the Audioknihy app. If you checked a merge yourself, set the flag by hand:
   `probe.py --db /config/pomocnik.db --verify-ok`.
5. Review the lists, then click "Zapsat jisté shody" (write confident matches).

Without `merge_verified`, a confirmed run writes metadata only for books that sit in one album. Split books and
artist fixes (artist merges) wait with the message "čeká na povolení slučování", and the overview shows the note
"Slučování alb čeká na ověření na jedné knize".

## Security

Meant for a home LAN only, with no login of its own. Do not expose port 8765 to the internet. The Plex server access token is stored in /config/pomocnik.db (never logged or shown), so protect /config. The plex.tv account token stays in memory only.

## probe.py

`scripts/probe.py` tries a single book against a live Plex server. It is read-only by default; writing (`--merge`) asks for confirmation.

```
cd tools/plex-pomocnik
pip install ".[dev]"
python scripts/probe.py --url http://<plex-ip>:32400 --token <token> --section <id> --book "Author/Book"
```

Options: `--db` (use `pomocnik.db` instead of url/token/section), `--merge` (write; with `--db` a clean result saves `merge_verified=1`), `--yes` (skip the prompt), `--verify-ok` (`--db` only: set `merge_verified=1` by hand, without contacting Plex).

## Development

```
pip install ".[dev]"
python -m pytest -q
CONFIG_DIR=./cfg python -m pomocnik
```