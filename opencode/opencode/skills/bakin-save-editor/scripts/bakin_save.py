#!/usr/bin/env python3
"""Inspect and patch RPG Developer Bakin (YUKAR / Yukar engine) save files (.sgs).

Bakin save layout (version 3), as written by Yukar.Common.GameDataManager:

    "YUKRDATA" (8 bytes)
    int32 version (3)
    repeated: int32 chunk_length, chunk bytes

Slot saves (`Save_01.sgs`, `Save_auto.sgs`) hold 3 chunks:
    Party, SystemData, StartSettings
Cross-save (`Save_xx.sgs`) holds 3 chunks:
    CrossSaveVariable, ConfigData, InputBindingsData

The variable chunk starts with an int32 count, then per entry:
    BinaryWriter string name   (7-bit byte length + UTF-8)
    byte type                  0 = double, 1 = string
    double value               (type 0 only)
    BinaryWriter string value  (type 1 only)

This tool parses the variable chunk in place. Doubles are fixed width, so patching
never changes a chunk length or any other chunk's bytes.

Commands:
    info   FILE
    list   FILE [--contains TEXT] [--nonzero] [--json]
    set    FILE NAME VALUE [--no-backup]
    unlock FILE [--match TEXT]... [--keep TEXT]... [--value FLOAT]
                [--dry-run] [--no-backup]
    verify FILE --backup BACKUP

Exit status is 0 on success, 1 on a refused/unsafe edit, 2 on a usage or parse error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

SIGNATURE = b"YUKRDATA"
SUPPORTED_VERSION = 3


# --------------------------------------------------------------------------- #
# container
# --------------------------------------------------------------------------- #

@dataclass
class Container:
    path: str
    version: int
    chunks: list[bytearray]


def read_container(path: str) -> Container:
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 12 or data[:8] != SIGNATURE:
        raise ValueError(f"{path}: not a Bakin save (missing YUKRDATA signature)")
    version = struct.unpack_from("<i", data, 8)[0]
    if version != SUPPORTED_VERSION:
        raise ValueError(
            f"{path}: save version {version}, this tool knows version "
            f"{SUPPORTED_VERSION}; decompile the game's common.dll first"
        )
    chunks: list[bytearray] = []
    off = 12
    while off < len(data):
        if off + 4 > len(data):
            raise ValueError(f"{path}: truncated chunk length at {off}")
        (length,) = struct.unpack_from("<i", data, off)
        off += 4
        if length < 0 or off + length > len(data):
            raise ValueError(f"{path}: bad chunk length {length} at {off - 4}")
        chunks.append(bytearray(data[off:off + length]))
        off += length
    return Container(path, version, chunks)


def write_container(container: Container) -> None:
    out = bytearray(SIGNATURE)
    out += struct.pack("<i", container.version)
    for chunk in container.chunks:
        out += struct.pack("<i", len(chunk))
        out += chunk
    tmp = container.path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(out)
    os.replace(tmp, container.path)


# --------------------------------------------------------------------------- #
# BinaryWriter string / variable entries
# --------------------------------------------------------------------------- #

def decode_string(buf: bytes | bytearray, off: int) -> tuple[str, int]:
    """Read a BinaryWriter.Write(string): 7-bit byte length, then UTF-8 bytes."""
    length = 0
    shift = 0
    start = off
    while True:
        if off >= len(buf):
            raise ValueError(f"string length runs past end at {start}")
        byte = buf[off]
        off += 1
        length |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            break
        if shift > 28:
            raise ValueError(f"string length too long at {start}")
    if off + length > len(buf):
        raise ValueError(f"string body runs past end at {off}")
    return bytes(buf[off:off + length]).decode("utf-8"), off + length


def encode_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    out = bytearray()
    length = len(raw)
    while True:
        byte = length & 0x7F
        length >>= 7
        out.append(byte | (0x80 if length else 0))
        if not length:
            break
    return bytes(out) + raw


@dataclass
class Entry:
    name: str
    type: int
    value: object
    name_off: int
    type_off: int
    value_off: int


def parse_variable_chunk(chunk: bytes | bytearray) -> Optional[list[Entry]]:
    """Return entries if the whole chunk is exactly a variable table, else None."""
    if len(chunk) < 4:
        return None
    (count,) = struct.unpack_from("<i", chunk, 0)
    if count < 0 or count > 1_000_000:
        return None
    if count == 0:
        # A fresh cross-save with no variables is exactly a zero count.
        return [] if len(chunk) == 4 else None
    off = 4
    entries: list[Entry] = []
    try:
        for _ in range(count):
            name_off = off
            name, off = decode_string(chunk, off)
            type_off = off
            typ = chunk[off]
            off += 1
            if typ == 0:
                if off + 8 > len(chunk):
                    return None
                value_off = off
                (value,) = struct.unpack_from("<d", chunk, off)
                off += 8
            elif typ == 1:
                value_off = off
                value, off = decode_string(chunk, off)
            else:
                return None
            entries.append(Entry(name, typ, value, name_off, type_off, value_off))
    except ValueError:
        return None
    return entries if off == len(chunk) else None


def find_variable_chunk(container: Container) -> tuple[int, list[Entry]]:
    found: list[tuple[int, list[Entry]]] = []
    for index, chunk in enumerate(container.chunks):
        entries = parse_variable_chunk(chunk)
        if entries is not None:
            found.append((index, entries))
    if not found:
        raise ValueError(
            "no chunk parses as a Bakin variable table; this save may belong to "
            "another engine version (decompile common.dll to confirm)"
        )
    if len(found) > 1:
        # Prefer a non-empty table whose names look like game variables rather
        # than coincidental binary data.
        found.sort(key=lambda item: _name_score(item[1]), reverse=True)
        found.sort(key=lambda item: len(item[1]), reverse=True)
    return found[0]


def _name_score(entries: list[Entry]) -> int:
    score = 0
    for entry in entries:
        name = entry.name
        if not name or len(name) > 200:
            continue
        if all(32 <= ord(c) < 0x7F or ord(c) > 0x2E7F for c in name):
            score += 1
    return score


def patch_doubles(chunk: bytearray, entries: list[Entry],
                  wanted: dict[str, float]) -> list[tuple[str, float, float]]:
    """Set 8-byte doubles in place. Returns (name, old, new) for each change."""
    changed: list[tuple[str, float, float]] = []
    by_name = {entry.name: entry for entry in entries}
    for name, new_value in wanted.items():
        entry = by_name.get(name)
        if entry is None:
            raise KeyError(name)
        if entry.type != 0:
            raise ValueError(
                f"{name!r} is a string variable; this tool only sets doubles"
            )
        old = float(entry.value)
        if old == new_value:
            continue
        struct.pack_into("<d", chunk, entry.value_off, float(new_value))
        changed.append((name, old, float(new_value)))
    return changed


# --------------------------------------------------------------------------- #
# backup / hashing
# --------------------------------------------------------------------------- #

def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def make_backup(path: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{path}.bak.{stamp}"
    with open(path, "rb") as src, open(backup, "wb") as dst:
        dst.write(src.read())
    os.utime(backup, (os.stat(path).st_atime, os.stat(path).st_mtime))
    if sha256(path) != sha256(backup):
        raise IOError(f"backup verification failed for {backup}")
    return backup


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def cmd_info(args: argparse.Namespace) -> int:
    container = read_container(args.file)
    print(f"file:    {args.file}")
    print(f"version: {container.version}")
    print(f"chunks:  {len(container.chunks)}")
    for index, chunk in enumerate(container.chunks):
        kind = "?"
        entries = parse_variable_chunk(chunk)
        if entries is not None:
            non_zero = sum(1 for e in entries if e.type == 0 and e.value != 0)
            kind = f"variable table ({len(entries)} entries, {non_zero} non-zero)"
        print(f"  [{index}] {len(chunk):>8} bytes  {kind}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    container = read_container(args.file)
    chunk_index, entries = find_variable_chunk(container)
    selected = [
        e for e in entries
        if (not args.contains or args.contains in e.name)
        and (not args.nonzero or (e.type == 0 and e.value != 0))
    ]
    if args.json:
        payload = {
            "file": args.file,
            "chunk": chunk_index,
            "variables": [
                {"name": e.name, "type": "double" if e.type == 0 else "string",
                 "value": e.value}
                for e in selected
            ],
        }
        json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
        print()
        return 0
    print(f"# {args.file}: chunk {chunk_index}, {len(entries)} variables")
    for entry in selected:
        value = entry.value
        if entry.type == 0:
            print(f"{entry.name}\t{double_text(value)}")
        else:
            print(f"{entry.name}\t{value!r} (string)")
    return 0


def double_text(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(value)


def cmd_set(args: argparse.Namespace) -> int:
    container = read_container(args.file)
    chunk_index, entries = find_variable_chunk(container)
    try:
        new_value = float(args.value)
    except ValueError:
        print(f"error: {args.value!r} is not a number", file=sys.stderr)
        return 2
    try:
        changed = patch_doubles(container.chunks[chunk_index], entries,
                                {args.name: new_value})
    except KeyError:
        print(f"error: no variable named {args.name!r}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not changed:
        print(f"{args.name} is already {double_text(new_value)}; nothing to do")
        return 0
    backup = "" if args.no_backup else make_backup(args.file)
    write_container(container)
    for name, old, new in changed:
        print(f"{name}: {double_text(old)} -> {double_text(new)}")
    if backup:
        print(f"backup: {backup}")
    print(f"restore: cp {backup!r} {args.file!r}")
    return 0


def cmd_unlock(args: argparse.Namespace) -> int:
    if not args.match and not args.all:
        print(
            "error: give --match TEXT to choose variables (repeatable), or "
            "--all to set every double. Refusing a blanket edit by accident.",
            file=sys.stderr,
        )
        return 2
    container = read_container(args.file)
    chunk_index, entries = find_variable_chunk(container)
    matches = args.match or []
    keeps = args.keep or []
    wanted: dict[str, float] = {}
    for entry in entries:
        if entry.type != 0:
            continue
        if matches and not any(token in entry.name for token in matches):
            continue
        if any(token in entry.name for token in keeps):
            continue
        wanted[entry.name] = float(args.value)
    if not wanted:
        print("error: no double variables matched", file=sys.stderr)
        return 1
    changed = patch_doubles(container.chunks[chunk_index], entries, wanted)
    if args.dry_run:
        for name in wanted:
            entry = next(e for e in entries if e.name == name)
            print(f"{name}: {double_text(entry.value)} -> {double_text(wanted[name])}")
        print(f"dry run: would set {len(wanted)} variable(s); file untouched")
        return 0
    backup = "" if args.no_backup else make_backup(args.file)
    write_container(container)
    for name, old, new in changed:
        print(f"{name}: {double_text(old)} -> {double_text(new)}")
    print(f"set {len(wanted)} variable(s) to {double_text(float(args.value))}")
    if backup:
        print(f"backup: {backup}")
        print(f"restore: cp {backup!r} {args.file!r}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    current = read_container(args.file)
    before = read_container(args.backup)
    ok = True
    if current.version != before.version:
        print(f"MISMATCH version {before.version} -> {current.version}")
        ok = False
    if len(current.chunks) != len(before.chunks):
        print(f"MISMATCH chunk count {len(before.chunks)} -> {len(current.chunks)}")
        return 1
    print(f"version: {current.version}, chunks: {len(current.chunks)}")
    for index, (old_chunk, new_chunk) in enumerate(zip(before.chunks, current.chunks)):
        same = old_chunk == new_chunk
        print(f"  [{index}] {len(old_chunk)} -> {len(new_chunk)} bytes "
              f"{'identical' if same else 'CHANGED'}")
        if len(old_chunk) != len(new_chunk):
            print(f"  [{index}] length changed; refusing further checks")
            ok = False
            continue
        old_entries = parse_variable_chunk(old_chunk)
        new_entries = parse_variable_chunk(new_chunk)
        if old_entries is None and new_entries is None:
            if not same:
                print(f"  [{index}] opaque chunk changed")
                ok = False
            continue
        if old_entries is None or new_entries is None:
            print(f"  [{index}] variable table became unreadable")
            ok = False
            continue
        old_map = {e.name: e for e in old_entries}
        new_map = {e.name: e for e in new_entries}
        if old_map.keys() != new_map.keys():
            print(f"  [{index}] variable name set changed")
            ok = False
            continue
        changed = [
            (name, old_map[name].value, new_map[name].value)
            for name in old_map
            if old_map[name].value != new_map[name].value
            or old_map[name].type != new_map[name].type
        ]
        for name, old_value, new_value in changed:
            print(f"      {name}: {old_value!r} -> {new_value!r}")
        if len(changed) == 0:
            print(f"  [{index}] no variable changes")
    if not ok:
        print("VERIFY FAILED")
        return 1
    print("verify: OK")
    return 0


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Inspect and patch RPG Developer Bakin (.sgs) saves",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    info = sub.add_parser("info", help="show container version and chunks")
    info.add_argument("file")
    info.set_defaults(func=cmd_info)

    listing = sub.add_parser("list", help="print variables and values")
    listing.add_argument("file")
    listing.add_argument("--contains", metavar="TEXT",
                         help="only names containing TEXT")
    listing.add_argument("--nonzero", action="store_true",
                         help="only non-zero doubles")
    listing.add_argument("--json", action="store_true", help="JSON output")
    listing.set_defaults(func=cmd_list)

    setter = sub.add_parser("set", help="set one double variable")
    setter.add_argument("file")
    setter.add_argument("name")
    setter.add_argument("value", help="number, e.g. 1 or 1.0")
    setter.add_argument("--no-backup", action="store_true",
                        help="skip the timestamped backup (not recommended)")
    setter.set_defaults(func=cmd_set)

    unlock = sub.add_parser("unlock", help="set matching double variables")
    unlock.add_argument("file")
    unlock.add_argument("--match", action="append", metavar="TEXT",
                        help="only names containing TEXT (repeatable)")
    unlock.add_argument("--all", action="store_true",
                        help="set every double variable (use with --keep)")
    unlock.add_argument("--keep", action="append", metavar="TEXT",
                        help="skip names containing TEXT (repeatable)")
    unlock.add_argument("--value", default="1.0", help="value to write (default 1.0)")
    unlock.add_argument("--dry-run", action="store_true",
                        help="show changes without writing")
    unlock.add_argument("--no-backup", action="store_true")
    unlock.set_defaults(func=cmd_unlock)

    verify = sub.add_parser("verify", help="compare a patched save to its backup")
    verify.add_argument("file")
    verify.add_argument("--backup", required=True)
    verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, KeyError, IOError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
