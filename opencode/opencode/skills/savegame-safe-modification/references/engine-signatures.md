# Engine save locations, markers and magic bytes

Verify against the actual game folder before editing. Paths vary with store,
Proton/Wine prefix, and portable builds. A trailing `*` means one file per slot.

## Quick identification

| Engine | Game-folder markers | Save location | Container / magic |
| --- | --- | --- | --- |
| RPG Developer Bakin | `data/bakinplayer.exe`, `data/bakinengine.dll`, `data/common.dll`, `data/data.rbpack` or `bakinplayer.pak` | `data/savedata/Save_*.sgs` | `YUKRDATA`, int32 version, length-prefixed chunks |
| RPG Maker MV | `www/` (or root), `js/rpg_core.js`, `package.json` | `www/save/file*.rpgsave`, `config.rpgsave`, `global.rpgsave` | base64, usually LZString/JSON; decode with the game's `StorageManager`/`JsonEx` |
| RPG Maker MZ | `js/rmmz_core.js`, `package.json` | `save/file*.rmmzsave`, `config.rmmzsave`, `global.rmmzsave` | base64 compressed JSON; decode with the game's `StorageManager` |
| RPG Maker VX Ace | `Game.ini`, `Data/`, `RGSS300.dll` | `Save*.rvdata2` (game root) | Ruby Marshal `04 08` |
| RPG Maker VX | `Game.ini`, `Data/`, `RGSS202E.dll` | `Save*.rvdata` | Ruby Marshal `04 08` |
| RPG Maker XP | `Game.ini`, `Data/`, `RGSS104E.dll` | `Save*.rxdata` | Ruby Marshal `04 08` |
| RPG Maker 2000/2003 | `RPG_RT.exe`, `RPG_RT.ldb`, `RPG_RT.lmt` | `Save*.lsd` | binary; confirm with hexdump |
| Wolf RPG Editor | `Game.exe`, `Data.wolf` (often), `BasicData/` | `SaveData/` (`*.sav`/`*.dat`, profile folders) | engine binary; verify by timestamp |
| Unity | `*_Data/`, `UnityPlayer.dll`, `globalgamemanagers`, `Assembly-CSharp.dll` | `Application.persistentDataPath`: Windows `%USERPROFILE%\AppData\LocalLow\<Company>\<Product>\`; Linux/Proton `.../drive_c/users/<user>/AppData/LocalLow/<Company>/<Product>/`; Linux native `~/.config/unity3d/<Company>/<Product>/`; macOS `~/Library/Application Support/<Company>/<Product>/` | PlayerPrefs, JSON/XML, Easy Save `.es3`, BinaryFormatter `00 01 00 00 00 FF FF FF FF` |
| Unreal Engine | `*.uproject`, `Binaries/`, `Content/Paks/` | `Saved/SaveGames/*.sav`, `Saved/Config/` | `GVAS` header, versioned property stream |
| Ren'Py | `renpy/`, `game/`, `*.rpy` | `game/saves/*.save`, `game/saves/persistent` | ZIP (`PK\x03\x04`) containing pickled state |
| Godot | `project.godot`, `*.pck` | `user://`: Linux `~/.local/share/godot/app_userdata/<Project>/` or `~/.local/share/<Project>/`; Windows `%APPDATA%\<Project>\`; macOS `~/Library/Application Support/<Project>/` | custom JSON/binary, `ConfigFile` text `.cfg` |
| GameMaker | `data.win`, `options.ini` | Windows `%LOCALAPPDATA%\<GameName>\`; Linux/Proton `.../drive_c/users/<user>/AppData/Local/<GameName>/` | `.ini`, `.json`, custom `save.dat` |
| NScripter | `nscript.dat`, `*.nsa` | `save*.dat` in game folder | engine binary |
| KiriKiri | `*.xp3`, `data.xp3` | `savedata/` | engine binary, often with a thumbnail |
| RPG Maker 95 | `RPG.EXE`, `Data/` | `Save*.dat` | binary; verify |

When the engine is unknown, start from the game folder and its Proton prefix:

```sh
find "$GAME" -maxdepth 3 -iname '*save*' -o -iname '*.sav' -o -iname '*.dat'
find "$WINEPREFIX/drive_c/users/$USER/AppData" -maxdepth 4 -iname '*save*' 2>/dev/null
```

## Common magic bytes

| Offset bytes | Format |
| --- | --- |
| `59 55 4B 52 44 41 54 41` | `YUKRDATA` (RPG Developer Bakin) |
| `50 4B 03 04` | ZIP (Ren'Py saves, many packages) |
| `1F 8B` | gzip |
| `78 01`, `78 9C`, `78 DA` | zlib (default, best, fastest) |
| `42 5A 68` | bzip2 |
| `FD 37 7A 58 5A 00` | xz |
| `28 B5 2F FD` | zstd |
| `04 22 4D 18` | lz4 frame |
| `04 08` | Ruby Marshal 4.8 (RPG Maker XP/VX/VX Ace) |
| `00 01 00 00 00 FF FF FF FF` | .NET BinaryFormatter |
| `47 56 41 53` (`GVAS`) | Unreal Engine save game |
| `53 51 4C 69 74 65 20 66 6F 72 6D 61 74 20 33 00` | SQLite database |
| `62 70 6C 69 73 74` | Apple binary plist |
| `7B` or `5B` | JSON object/array (possibly after whitespace or BOM) |
| `3C` | XML/HTML |
| `FF FE` / `FE FF` | UTF-16 LE/BE text with BOM |

A base64 text save (RPG Maker MV/MZ) starts with characters such as `eyJ`
(`{"`), `N4Ig`, `eJ`, or `H4sI`. Decode once, then check the result's magic.

## Checksum and hash heuristics

- A 4-byte field near the start or end that changes when anything else changes:
  usually CRC32 or Adler-32. Try `zlib.crc32` and `zlib.adler32` over the
  payload range (often everything except the field itself).
- 16/20/32 bytes: MD5, SHA-1, SHA-256. Try the obvious ranges with hashlib.
- A header `uint32` that equals the remaining file size, or the payload size:
  update it after any resize.
- Engine strings often name the check: search the executable/assemblies for
  `crc`, `checksum`, `hash`, `md5`, `sha`, `adler`, `digest`.
- If the game rejects an edited copy but accepts the original, assume a check
  and find it in the engine code before editing further.

## Decompiling engine code

- .NET (Unity Mono, Bakin, custom): `monodis --output=game.il Game.dll` or
  `ilspycmd -o out Game.dll`; search for `Save`, `Load`, `Serialize`, `CRC`.
- Unity IL2CPP: `global-metadata.dat` + `GameAssembly.dll`; use Il2CppDumper to
  recover names, then read the recovered structs.
- Unreal: `GVAS` is self-describing but versioned; use UAssetAPI/FModel tooling
  or the game's own save class names from `strings`.
- RPG Maker MV/MZ: `js/rpg_managers.js` (`StorageManager`, `DataManager`) shows
  the exact compression/encryption pipeline.
- Ren'Py: saves are pickles inside a zip; use the game's `renpy.loadsave` code or
  `pickle` with the game's classes on `sys.path`. Never unpickle untrusted saves.
- Godot: search the project source (`*.gd`) or decompile the `.pck` with
  `godotpcktool` for the exact `FileAccess`/`ConfigFile` calls.

## Saving without breaking the file

- Prefer in-place edits of fixed-width values. Keep the byte length identical.
- For length-prefixed strings, update the prefix; if the value grows, update any
  following offsets or move the data and fix all references.
- Recompress with the same algorithm and settings, then fix container lengths.
- Recompute checksums over the exact range the engine uses.
- Write through a temporary file in the same directory and rename; never edit
  the live file in place byte-by-byte.
- Keep a verified backup until the game loads, saves again, and reloads.
