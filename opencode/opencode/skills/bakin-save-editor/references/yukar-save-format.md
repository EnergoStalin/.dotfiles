# YUKAR (RPG Developer Bakin) save format — IL-derived notes

Everything below was read out of `Yukar.Common.dll` (shipped as
`data/common.dll`) for Bakin 2.7.x. Confirm a different game before editing it;
the serializer lives in that one assembly.

## Decompiling the serializer

```sh
cd data
monodis --output=/tmp/bakin/common.il common.dll
# or: ikdasm common.dll > common.il
# or: dotnet tool install -g ilspycmd && ilspycmd -o /tmp/bakin common.dll
```

Useful members in `Yukar.Common.GameDataManager`:

| member | what it tells you |
| --- | --- |
| `GetDataPath(int, bool)` | maps index → `Save_auto.sgs`, `Save_{NN}.sgs` |
| `GetDataPathForCrossSave()` | the `Save_xx.sgs` path |
| `Save(GameDataManager, int)` | slot-save container layout |
| `SaveCrossSaveVariables(GameDataManager)` | cross-save container layout |
| `saveChunk` / `readChunk` | chunk = `int32 length` + bytes |
| `SIGNATURE` | `"YUKRDATA"` |
| `SystemData/CrossSaveVariable.save()` | variable-table layout |
| `DoubleValue.save()` / `StringValue.save()` | per-variable value layout |
| `VariableType` | `DOUBLE=0`, `STRING=1`, `ReadOnly=2` (flags) |

`Save()` writes the signature and `int32 3` unconditionally, then three chunks.
`GetDataPathForCrossSave()` formats `"Save_{0:D2}.sgs"` with `"xx"`.

## Container

```
offset  size  content
0       8     "YUKRDATA"
8       4     int32 version (3 as of Bakin 2.7)
12      ...   repeated: int32 chunk_length, then chunk_length bytes
```

Read chunks until EOF. Version 3 games use exactly three chunks, but treat the
count as data rather than a constant.

### Chunk order

Slot save (`Save_01.sgs`, `Save_auto.sgs`), from `GameDataManager::Save`:

```
chunk 0  Party.save()
chunk 1  SystemData.save()
chunk 2  StartSettings.save()
```

Cross-save (`Save_xx.sgs`), from `SaveCrossSaveVariables`:

```
chunk 0  SystemData/CrossSaveVariable.save()   <- the variable table
chunk 1  SystemData/ConfigData.save()           <- volumes, message speed, flags (24 bytes typical)
chunk 2  SystemData/InputBindingsData.save()    <- key/pad bindings (hundreds of bytes)
```

Do not hard-code the variable chunk index. Try to parse each chunk as a variable
table and keep the one that parses to exactly its own length.

## Variable table (`CrossSaveVariable.save`)

```
int32 count
repeat count times:
    string name        BinaryWriter.Write(string)
    byte   type        0 = double, 1 = string
    if type == 0:
        float64 value  little-endian IEEE-754
    else:
        string  value  BinaryWriter.Write(string)
```

`BinaryWriter.Write(string)` is a 7-bit-encoded **byte** length followed by that
many UTF-8 bytes. A 21-byte Japanese name is one length byte `0x15`, then 21
bytes. `DoubleValue` always writes type `0`; `StringValue` always writes type `1`.
The `ReadOnly` flag exists in the enum but these concrete classes do not emit it.

Switches and numeric game variables are doubles: `0.0` off, `1.0` on. Counters
(damage taken, corruption depth, play counts) are also doubles — do not blanket
set them to `1.0`.

## Editing safely

Only rewrite the 8 bytes of a chosen double. The chunk length and the rest of the
file stay identical, which makes verification trivial:

1. Copy every chunk byte-for-byte; patch only the target double offsets inside
   the variable chunk.
2. Rebuild with the same chunk lengths.
3. Re-parse and assert every other chunk is byte-identical to the backup.

`scripts/bakin_save.py` implements this:

```sh
S=~/.dotfiles/opencode/opencode/skills/bakin-save-editor/scripts/bakin_save.py
GAME=data/savedata

$S info   "$GAME/Save_xx.sgs"
$S list   "$GAME/Save_xx.sgs" --contains ギャラリー
$S unlock "$GAME/Save_xx.sgs" --match cs_ --keep 深度 --dry-run
$S unlock "$GAME/Save_xx.sgs" --match cs_ --keep 深度
$S verify "$GAME/Save_xx.sgs" --backup "$GAME/Save_xx.sgs.bak.YYYYMMDD-HHMMSS"
```

`set` and `unlock` make a timestamped `.bak.<stamp>` next to the save, verify its
SHA-256, then write atomically via `.tmp` + `rename`.

## Real example: 生贄聖女 ～シャルロッテ～ (Sacrificial Saint Charlotte)

Bakin 2.7.0.4. Only `data/savedata/Save_xx.sgs` existed (10,211 bytes), written
at game launch. It held version 3 with chunks `[8880, 24, 1283]`; chunk 0 is a
223-entry variable table. All 223 entries were type `0` (double), and every value
was `0.0` — nothing had been unlocked.

Names are the game's script variables:

- `cs_ギャラリー全解放` — gallery all-unlock (the main flag)
- `cs_聖衣壊放ギャラリー解放` — costume-break gallery unlock
- `cs_グッドエンド`, `cs_バッドエンド`, `cs_処女クリア特典`, `cs_エクストラ` — ending flags
- `cs_Hイベ*`, `cs_雑魚敗北*`, `cs_ボス敗北*`, `cs_5_*` — per-scene gallery flags
- `cs_牝堕ち深度（通常）`, `cs_牝堕ち深度（陰核堕ち）` — numeric counters; keep them

Working command:

```sh
python3 .../scripts/bakin_save.py unlock data/savedata/Save_xx.sgs \
    --match cs_ --keep 深度
```

This set 221 flags to `1.0` and left the two `深度` counters at `0.0`. The file
stayed 10,211 bytes; chunks 1 and 2 were byte-identical to the backup.

## Operational pitfalls

- **Patch while the game is closed.** The game rewrites `Save_xx.sgs` from memory
  when it saves. If it was running during the edit, it can overwrite the patch.
  After it loads the patched file once, later saves keep the new values.
- **A brand-new install may have no `savedata` yet.** Launch the game once so it
  writes `Save_xx.sgs` (or a slot save), then patch.
- **Cross-save flags are shared.** They apply to every slot and to new games.
  That is why `Save_xx.sgs` alone can unlock a gallery before any slot exists.
- **Slot saves use the same variable encoding but a much larger SystemData
  chunk.** The cross-save table parser will not match it. For slot saves, find
  the encoded name + type byte + double in the SystemData chunk and patch those
  8 bytes, or add a full `SystemData.load` parser. Verify by re-reading the
  double and checking every other byte of the file is unchanged.
- **Never edit string variables by hand.** Re-encode with the 7-bit length if you
  must; length changes shift every following offset.
- **Version mismatch.** If the int32 is not `3`, stop and decompile the game's own
  `common.dll`; chunk order and value encodings may differ.

## Restore

```sh
cp data/savedata/Save_xx.sgs.bak.<stamp> data/savedata/Save_xx.sgs
```

The backup is a byte-for-byte copy of the original; no other files are touched by
the patch.
