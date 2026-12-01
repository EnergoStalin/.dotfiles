---
name: bakin-save-editor
description: detect RPG Developer Bakin (YUKAR / Yukar engine) games and read or patch their save files (.sgs). use when a user asks whether a game is a Bakin game, to unlock a gallery or recollection room, set switches or variables, edit flags, inspect save state, or otherwise modify savedata for a Bakin game such as 生贄聖女 / Sacrificial Saint Charlotte. covers the YUKRDATA binary layout, cross-save Save_xx.sgs, slot saves Save_01.sgs and Save_auto.sgs, and safe backup and verification.
---

# Bakin (YUKAR) Save Editor

## Purpose

Bakin stores saves as small binary files with the `YUKRDATA` signature. Patch them
directly to unlock galleries, set switches, or change game variables. Always back
up first and verify the result re-parses.

For a non-Bakin save, or for the generic backup/verify/atomic-replace discipline,
use the `savegame-safe-modification` skill.

Tools and format reference live next to this file:

- `scripts/bakin_probe.py` — detect a Bakin game, engine version, save files.
- `scripts/bakin_save.py` — inspect, list, set, unlock, verify.
- `references/yukar-save-format.md` — IL-derived layout and reverse-engineering notes.

## Detect first

Given a game folder (or its `data` folder, or a path inside it):

```sh
python3 ~/.dotfiles/opencode/opencode/skills/bakin-save-editor/scripts/bakin_probe.py GAME_ROOT
python3 .../bakin_probe.py GAME_ROOT --json
```

It checks for `bakinplayer.exe`, `bakinengine.dll`, `common.dll`, the resource
pack and `savedata`, reads the engine version out of `common.dll`, and reports
every `.sgs` save with its container version, chunk sizes, variable count,
non-zero count and gallery-like names. Exit status `0` means Bakin was detected,
`1` means it was not. It only reads; it never launches the game.

If the probe reports `game running: yes`, close the game before editing: it
rewrites saves from memory when it saves.

## Layout

All six save methods are on `Yukar.Common.GameDataManager` in `data/common.dll`.
Decompile it with `monodis --output=common.il data/common.dll` (or ilspycmd) to
confirm the format if a game differs.

Files live in the game's `data/savedata/`:

- `Save_xx.sgs` — cross-save variables (`GetDataPathForCrossSave()`). This is
  usually the file that matters for galleries and global unlocks.
- `Save_{NN}.sgs` (e.g. `Save_01.sgs`) — normal slot saves.
- `Save_auto.sgs` — autosave when the game has `autoSave`.

### Container

```
[8 bytes  ] "YUKRDATA"                    SIGNATURE
[4 bytes  ] int32 version                 3 as of Bakin 2.7
[4 bytes  ] int32 chunkLength_0
[...      ] chunk 0 bytes
[4 bytes  ] int32 chunkLength_1
[...      ] chunk 1 bytes
[4 bytes  ] int32 chunkLength_2
[...      ] chunk 2 bytes
```

Each chunk is `saveChunk`: an `int32` byte length followed by that many bytes.

Chunk order differs by file type:

- Slot save (`GameDataManager::Save`): `Party`, `SystemData`, `StartSettings`.
- Cross-save (`SaveCrossSaveVariables`): `CrossSaveVariable` (the variable
  table), `ConfigData`, `InputBindingsData`.

Do not assume which chunk holds the variables. Try to parse each one as a
variable table; the real table parses to exactly its own length.

### Variable chunk (`SystemData/CrossSaveVariable.save()`)

```
int32 count
repeat count times:
  string name            // BinaryWriter.Write(string): 7-bit-encoded length + UTF-8
  byte   type
  if type == 0: double value
  if type == 1: string value
```

`type 0` = double, so switches are stored as `1.0` (on) / `0.0` (off). In one real
game (`生贄聖女`), 223 cross-save variables named `cs_*` lived in chunk 0 — the
gallery scene flags and story switches. Slot saves use the same per-value
encoding but pack the variables inside the much larger `SystemData` chunk.

## Workflow

1. Close the game. It rewrites `Save_xx.sgs` from memory when it saves.
2. Back up and verify the copy (the script does this automatically, but for a
   manual edit):
   ```sh
   cd data/savedata
   cp -p Save_xx.sgs "Save_xx.sgs.bak.$(date +%Y%m%d-%H%M%S)"
   sha256sum Save_xx.sgs Save_xx.sgs.bak.*
   ```
3. Inspect with the script:
   ```sh
   S=~/.dotfiles/opencode/opencode/skills/bakin-save-editor/scripts/bakin_save.py
   python3 "$S" info data/savedata/Save_xx.sgs
   python3 "$S" list data/savedata/Save_xx.sgs --contains ギャラリー
   ```
4. Patch. `unlock` needs an explicit selector so a typo cannot rewrite every
   variable:
   ```sh
   # All cs_ flags except numeric 深度 (corruption-depth) counters:
   python3 "$S" unlock data/savedata/Save_xx.sgs \
       --match cs_ --keep 深度 --dry-run
   python3 "$S" unlock data/savedata/Save_xx.sgs --match cs_ --keep 深度

   # Or one variable:
   python3 "$S" set data/savedata/Save_xx.sgs 'cs_ギャラリー全解放' 1
   ```
   Keep numeric counters (stats named `深度` = corruption depth, play counts,
   damage totals) untouched — setting them to `1` can corrupt stats or endings.
5. Verify. The script only rewrites 8-byte doubles, so chunk lengths and every
   other chunk must be unchanged:
   ```sh
   python3 "$S" verify data/savedata/Save_xx.sgs \
       --backup data/savedata/Save_xx.sgs.bak.<stamp>
   ```
6. Tell the user the exact restore command printed by the script:
   `cp data/savedata/Save_xx.sgs.bak.<stamp> data/savedata/Save_xx.sgs`.

## Notes

- A fresh install may have no `savedata` at all. Launch the game once (or let an
  autosave happen) so `Save_xx.sgs` exists, then patch it while closed.
- Cross-save variables propagate to new games and slot loads, so patching
  `Save_xx.sgs` unlocks the gallery regardless of which slot is loaded.
- If the game runs under Wine/Proton, do not launch it from an editor session to
  verify; parse the binary instead. If the user tests in-game and the gallery is
  still locked, patch again after the game writes the file, or inspect the
  gallery map in `data.rbpack`.
- Never re-encode string variables by hand; use the script so offsets stay valid.
- A version other than `3` means the format may differ — decompile the game's own
  `common.dll` before editing.

See `references/yukar-save-format.md` for full IL evidence, the observed
`生贄聖女` example, and slot-save caveats.
