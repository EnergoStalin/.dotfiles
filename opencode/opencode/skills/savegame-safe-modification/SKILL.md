---
name: savegame-safe-modification
description: safely inspect and modify save games for any game engine without losing progress. use when a user asks to edit, unlock, cheat, fix, migrate, back up, compare, or inspect a save file, or when changing values, flags, galleries, money, items, or progress in savedata for engines such as Bakin, RPG Maker, Unity, Unreal, Ren'Py, Godot, GameMaker, Wolf RPG, or custom formats. covers format discovery, timestamped backups, minimal binary patches, checksums, atomic writes, verification, and restore.
---

# Safe Save-Game Modification

Any engine, any format. The user's progress is the only copy: treat every save as
irreplaceable until a verified backup exists.

## Non-negotiable rules

1. **Back up before reading for edit.** Timestamped copy next to the save, then
   verify its SHA-256 against the original.
2. **Patch a copy, not the live file.** Build the modified file elsewhere,
   verify it, then install with an atomic replace.
3. **Close the game.** It may hold the file open or rewrite it from memory on
   exit. Also pause cloud sync (Steam/Epic/GOG/OneDrive) while testing.
4. **Know the format before writing.** Magic bytes, version, compression,
   encryption, checksums. Never guess a layout from a few hex bytes.
5. **Make the smallest possible diff.** Change fixed-width fields in place.
   Avoid re-serialising an entire file; when a length must change, update every
   length prefix, offset and checksum that depends on it.
6. **Verify byte-for-byte.** Re-parse the result; confirm only the intended
   ranges changed and all other sections are identical to the backup.
7. **Make restore one command.** Print it, keep the backup until the user
   confirms the game loads and the change sticks.

## Workflow

### 1. Locate the save

Check the game folder, `savedata`/`save`/`saves` subfolders, the engine's user
data folder, and the registry (Windows) or `~/.config`/`~/.local/share` (Linux).
`references/engine-signatures.md` lists common locations, markers and magic
bytes. For Bakin, use the `bakin-save-editor` skill and its `bakin_probe.py`.

### 2. Snapshot and hash

```sh
S=~/.dotfiles/opencode/opencode/skills/savegame-safe-modification/scripts/safe_save_file.py
python3 "$S" backup data/savedata/Save_01.sav
python3 "$S" hash data/savedata/Save_01.sav
```

The script copies with the original timestamp, verifies SHA-256, and refuses to
overwrite an existing backup. Record the printed path.

### 3. Identify the container

```sh
file Save_01.sav
xxd -l 128 Save_01.sav
strings -n 6 Save_01.sav | head -40
```

Match the first bytes against the magic table in the reference. Then check:

- **Compression**: `1f 8b` gzip, `78 01/9c/da` zlib, `50 4b 03 04` zip,
  `28 b5 2f fd` zstd, `04 22 4d 18` lz4.
- **Text/JSON/XML/INI**: starts with `{`, `[`, `<`, or printable text.
- **Serialisation**: Ruby Marshal `04 08` (RPG Maker XP/VX/VX Ace), .NET
  BinaryFormatter `00 01 00 00 00 ff ff ff ff`, Unreal `GVAS`, SQLite header.
- **Engine wrapper**: header + compressed/encrypted payload + checksum.

Look for the engine's own code: Unity `Assembly-CSharp.dll` (or Il2Cpp
`global-metadata.dat`), .NET assemblies (`monodis`, `ilspycmd`), Unreal
`Binaries/*.dll` / `.pak`, RPG Maker JS plugins, Ren'Py `.rpy`, Godot `.pck`.

### 4. Find keys and values

Search for known strings (`money`, `gold`, player name, item ids, switch names)
with `grep -abo` or Python. Map their offsets and neighbouring types
(int32/int64/float/double/length-prefixed strings). For key-value saves, parse
the document instead of scanning bytes.

Cross-check meaning by changing one value on a **copy**, loading the game, and
observing — then discard that test copy.

### 5. Edit minimally

- Fixed-width value: overwrite exactly those bytes, keep the length.
- String: if the new string is shorter and the format has a length prefix,
  update the prefix; if longer, expect to move everything after it. Prefer
  equal-or-shorter, or use a format-aware parser.
- Recompute checksums/hashes the engine validates, and update stored sizes.
- Preserve endianness; saves are usually little-endian.
- Do not normalise line endings or re-indent JSON/XML unless the game wrote it
  that way.

### 6. Verify the copy

```sh
python3 "$S" diff Save_01.sav.bak.<stamp> patched.sav
```

Every reported range must be intended. Then re-open the patched file with the
same parser used to read it and confirm the target values and container lengths.

### 7. Install and test

```sh
python3 "$S" install patched.sav --to data/savedata/Save_01.sav
```

`install` backs up the current target again, writes through a temporary file in
the same directory, verifies the written hash, and renames atomically. Start the
game, load the save, confirm the change and that the save still round-trips
(save again, reload). If anything is wrong:

```sh
python3 "$S" restore data/savedata/Save_01.sav.bak.<stamp> \
    --to data/savedata/Save_01.sav
```

### 8. Report

Tell the user exactly what changed, the backup path, and the restore command.
Never claim success unless the game was actually loaded; say "patched and
verified on disk" otherwise.

## Checksums and integrity

Engines commonly store CRC32, Adler-32, MD5 or SHA-1 over the payload, or a
simple sum in a trailing field. Signs: a 4/16/20/32-byte field that changes when
anything else changes, or a mismatch the game reports as "corrupt save".

- Find the check in the engine code before recomputing; the range and algorithm
  matter.
- If you cannot recompute it, prefer a field the checksum does not cover, or
  patch the engine's validation on a copy (document it).
- Test by flipping one byte in a disposable copy: if the game rejects it, a
  checksum exists.

## Compression and encryption

- Decompress, edit, recompress with the **same** settings/format. Recompressed
  size changes are fine only if the container stores lengths/offsets and you
  update them.
- Do not guess encryption keys or XOR patterns. Use the game's own code path
  (invoke its decrypt function) or documented format tooling.
- Some engines sign saves; editing may break online features. Keep edits to
  local single-player data.

## Cloud, locks and traps

- Steam Cloud / Epic / GOG Galaxy may replace the file on launch or upload a
  conflict copy. Close the client or disable sync for the profile while testing.
- OneDrive/Dropbox/antivirus can lock or restore files mid-edit. Retry after
  closing them.
- Windows sharing violations: close the game, wait a second, retry; do not force
  delete a file another process holds.
- Autosave and quicksave slots overwrite quickly — identify the exact slot.
- Saves may embed a profile id or Steam id; copying between accounts can fail.
- Backups made by the game itself may be hidden (`.bak`, `backup/`, `*.old`).

## Tooling in this skill

`scripts/safe_save_file.py`:

| command | purpose |
| --- | --- |
| `backup FILE` | timestamped copy, SHA-256 verified, no overwrite |
| `hash FILE` | SHA-256 |
| `verify FILE --sha256 HEX` | check an expected hash |
| `diff OLD NEW` | differing byte ranges, old/new hex |
| `install NEW --to TARGET` | backup target, atomic replace, verify |
| `restore BACKUP --to TARGET` | atomic restore, verify |
| `snapshot DIR --manifest FILE` | hash every file for later comparison |
| `check DIR --manifest FILE` | report added/removed/changed files |

All writes go through `.tmp` + `rename` in the same directory and preserve the
target's permission bits. `--dry-run` is available for `install`/`restore`.

For Bakin specifically, do not hand-roll a parser: use the
`bakin-save-editor` skill's `bakin_probe.py` and `bakin_save.py`, which know the
`YUKRDATA` container and variable table.

See `references/engine-signatures.md` for engine save locations, magic bytes and
checksum heuristics.
