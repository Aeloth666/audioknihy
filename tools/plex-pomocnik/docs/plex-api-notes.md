# Plex API notes (live behaviour)

Template: fill in during rollout by running `scripts/probe.py` on one book
(Harry Potter 7, CD1-CD3). Never paste the token into chat; use your own terminal.

## How to run

Run from `tools/plex-pomocnik`.

Read-only (prints albums, artists, tracks with ratingKey, disc folder, file, index, viewOffset):

    python scripts/probe.py --db /config/pomocnik.db --book "Autor/Harry Potter 7"
    python scripts/probe.py --url http://SERVER:32400 --token YOUR_TOKEN --section 3 --book "Autor/Harry Potter 7"

`--book` is the folder relative to the library root, without the CD/Disk subfolder.

Merge (WRITE, merges all albums of the book into the album with the lowest-CD tracks,
asks for a typed "yes"; add `--yes` to skip the prompt):

    python scripts/probe.py --db /config/pomocnik.db --book "Autor/Harry Potter 7" --merge

The merge run prints the data again plus a diff (ratingKeys kept/changed, viewOffsets
kept/lost) and the track order as Plex returns it (index, parentIndex).

## Questions

### 1. Do track ratingKeys stay the same after the merge?
Answer: (to be filled during rollout)

### 2. Are viewOffsets kept?
Answer: (to be filled during rollout)

### 3. What is the play order after the merge (disc numbers or index)?
Answer: (to be filled during rollout)

### 4. How do you move an album to another artist?
Does an artist merge work, and does editing the album's `parentTitle` work?
Answer: (to be filled during rollout)

### 5. Do locked fields survive a library refresh?
Answer: (to be filled during rollout)

### 6. Does the Audioknihy app still play HP7 and keep its position?
If track keys changed, add `set_position` migration to Task 7 and the app fix to Task 11
(record as a ledger ruling).
Answer: (to be filled during rollout)
