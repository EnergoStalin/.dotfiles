#!/usr/bin/env python3
"""Safe primitives for editing game save files.

Every write goes through a temporary file in the destination directory and an
atomic rename. Backups are timestamped, SHA-256 verified, and never overwritten.
Nothing here understands a particular save format; use it around a format-aware
tool (for Bakin, see the bakin-save-editor skill).

Commands:
    backup   FILE [--dir DIR]
    hash     FILE
    verify   FILE --sha256 HEX
    diff     OLD NEW [--json]
    install  NEW --to TARGET [--dry-run] [--no-backup]
    restore  BACKUP --to TARGET [--dry-run]
    snapshot DIR --manifest FILE
    check    DIR --manifest FILE

Exit status: 0 success/no differences, 1 differences, 2 usage or I/O error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def unique_backup_path(source: Path, directory: Optional[Path]) -> Path:
    directory = directory or source.parent
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = directory / f"{source.name}.bak.{stamp}"
    counter = 1
    while candidate.exists():
        candidate = directory / f"{source.name}.bak.{stamp}-{counter}"
        counter += 1
    return candidate


def copy_verified(source: Path, destination: Path) -> str:
    """Copy bytes, preserve mode/timestamps, then verify the hash."""
    shutil.copy2(source, destination)
    source_hash = sha256(source)
    if sha256(destination) != source_hash:
        destination.unlink(missing_ok=True)
        raise OSError(f"backup verification failed for {destination}")
    return source_hash


def atomic_write(target: Path, data: bytes, mode: Optional[int] = None) -> None:
    """Write data through a temporary file in the same directory, then rename."""
    target = target.resolve()
    directory = target.parent
    if not directory.is_dir():
        raise OSError(f"destination folder does not exist: {directory}")
    temp = directory / f".{target.name}.tmp.{os.getpid()}"
    try:
        with open(temp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(temp, stat.S_IMODE(mode))
        elif target.exists():
            os.chmod(temp, stat.S_IMODE(target.stat().st_mode))
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def make_backup(path: Path, directory: Optional[Path] = None) -> Path:
    backup = unique_backup_path(path, directory)
    copy_verified(path, backup)
    return backup


def normalize_hash(text: str) -> str:
    value = text.strip().lower()
    if value.startswith("sha256:"):
        value = value[7:]
    return value


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def cmd_backup(args: argparse.Namespace) -> int:
    source = Path(args.file)
    if not source.is_file():
        print(f"error: not a file: {source}", file=sys.stderr)
        return 2
    directory = Path(args.dir) if args.dir else None
    if directory is not None and not directory.is_dir():
        print(f"error: backup folder does not exist: {directory}", file=sys.stderr)
        return 2
    backup = make_backup(source, directory)
    digest = sha256(source)
    print(f"backup:  {backup}")
    print(f"sha256:  {digest}")
    print(f"restore: python3 {Path(__file__).resolve()} restore {backup} --to {source}")
    return 0


def cmd_hash(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"error: not a file: {path}", file=sys.stderr)
        return 2
    print(sha256(path))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"error: not a file: {path}", file=sys.stderr)
        return 2
    expected = normalize_hash(args.sha256)
    actual = sha256(path)
    if len(expected) != 64:
        print("error: --sha256 must be 64 hex characters", file=sys.stderr)
        return 2
    if actual == expected:
        print("verify: OK")
        return 0
    print(f"verify: FAILED actual={actual} expected={expected}", file=sys.stderr)
    return 1


def read_bytes(path: Path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def diff_ranges(old: bytes, new: bytes) -> list[tuple[int, bytes, bytes]]:
    limit = min(len(old), len(new))
    ranges: list[tuple[int, bytes, bytes]] = []
    start: Optional[int] = None
    for index in range(limit):
        if old[index] != new[index]:
            if start is None:
                start = index
        elif start is not None:
            ranges.append((start, old[start:index], new[start:index]))
            start = None
    if start is not None:
        ranges.append((start, old[start:limit], new[start:limit]))
    if len(old) != len(new):
        start = limit
        ranges.append((start, old[limit:], new[limit:]))
    return ranges


def hex_preview(data: bytes, limit: int = 48) -> str:
    text = data[:limit].hex(" ")
    return text + (" ..." if len(data) > limit else "")


def cmd_diff(args: argparse.Namespace) -> int:
    old_path, new_path = Path(args.old), Path(args.new)
    for path in (old_path, new_path):
        if not path.is_file():
            print(f"error: not a file: {path}", file=sys.stderr)
            return 2
    old, new = read_bytes(old_path), read_bytes(new_path)
    ranges = diff_ranges(old, new)
    if args.json:
        payload = {
            "old": str(old_path),
            "new": str(new_path),
            "old_size": len(old),
            "new_size": len(new),
            "identical": not ranges,
            "ranges": [
                {"offset": offset, "old": old_hex.hex(), "new": new_hex.hex()}
                for offset, old_hex, new_hex in ranges
            ],
        }
        json.dump(payload, sys.stdout, indent=2)
        print()
    else:
        print(f"old: {old_path} ({len(old)} bytes)")
        print(f"new: {new_path} ({len(new)} bytes)")
        if not ranges:
            print("identical")
        else:
            print(f"differences: {len(ranges)} range(s)")
            for offset, old_hex, new_hex in ranges:
                print(f"  offset 0x{offset:X} ({offset}), {len(old_hex)} byte(s)")
                print(f"    old: {hex_preview(old_hex)}")
                print(f"    new: {hex_preview(new_hex)}")
    return 0 if not ranges else 1


def cmd_install(args: argparse.Namespace) -> int:
    source = Path(args.new)
    target = Path(args.to)
    if not source.is_file():
        print(f"error: not a file: {source}", file=sys.stderr)
        return 2
    if source.resolve() == target.resolve():
        print("error: source and target are the same file", file=sys.stderr)
        return 2
    if not target.parent.is_dir():
        print(f"error: target folder does not exist: {target.parent}", file=sys.stderr)
        return 2
    backup = None
    if target.exists() and not args.no_backup:
        backup = make_backup(target)
    if args.dry_run:
        print(f"dry run: would replace {target} with {source}")
        if backup:
            print(f"dry run: would back up the target to {backup}")
        return 0
    data = read_bytes(source)
    atomic_write(target, data)
    expected = sha256(source)
    actual = sha256(target)
    if actual != expected:
        print(f"error: written hash mismatch ({actual} != {expected})",
              file=sys.stderr)
        return 2
    print(f"installed: {source} -> {target}")
    print(f"sha256:    {actual}")
    if backup:
        print(f"backup:    {backup}")
        print(f"restore:   python3 {Path(__file__).resolve()} restore "
              f"{backup} --to {target}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    backup = Path(args.backup)
    target = Path(args.to)
    if not backup.is_file():
        print(f"error: not a file: {backup}", file=sys.stderr)
        return 2
    if not target.parent.is_dir():
        print(f"error: target folder does not exist: {target.parent}",
              file=sys.stderr)
        return 2
    if args.dry_run:
        print(f"dry run: would restore {backup} -> {target}")
        return 0
    data = read_bytes(backup)
    atomic_write(target, data)
    expected = sha256(backup)
    actual = sha256(target)
    if actual != expected:
        print(f"error: restored hash mismatch ({actual} != {expected})",
              file=sys.stderr)
        return 2
    print(f"restored: {backup} -> {target}")
    print(f"sha256:   {actual}")
    return 0


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            yield path


def cmd_snapshot(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    manifest_path = Path(args.manifest)
    if not directory.is_dir():
        print(f"error: not a folder: {directory}", file=sys.stderr)
        return 2
    files = {}
    for path in iter_files(directory):
        if path.resolve() == manifest_path.resolve():
            continue
        relative = path.relative_to(directory).as_posix()
        files[relative] = {
            "size": path.stat().st_size,
            "sha256": sha256(path),
        }
    manifest = {
        "root": str(directory.resolve()),
        "created": datetime.now().isoformat(timespec="seconds"),
        "files": files,
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    print(f"snapshot: {len(files)} file(s) -> {manifest_path}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    manifest_path = Path(args.manifest)
    if not manifest_path.is_file():
        print(f"error: no manifest: {manifest_path}", file=sys.stderr)
        return 2
    if not directory.is_dir():
        print(f"error: not a folder: {directory}", file=sys.stderr)
        return 2
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    expected = manifest.get("files", {})
    current = {}
    for path in iter_files(directory):
        relative = path.relative_to(directory).as_posix()
        current[relative] = {"size": path.stat().st_size, "sha256": sha256(path)}
    added = sorted(current.keys() - expected.keys())
    removed = sorted(expected.keys() - current.keys())
    changed = sorted(
        name for name in current.keys() & expected.keys()
        if current[name] != expected[name]
    )
    for name in added:
        print(f"added:   {name}")
    for name in removed:
        print(f"removed: {name}")
    for name in changed:
        print(f"changed: {name}")
    if not (added or removed or changed):
        print("check: OK, no changes")
        return 0
    print(f"check: {len(added)} added, {len(removed)} removed, "
          f"{len(changed)} changed")
    return 1


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safe backup, diff, install and restore for game save files",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    backup = sub.add_parser("backup", help="timestamped, verified copy")
    backup.add_argument("file")
    backup.add_argument("--dir", help="put the backup here instead of beside the save")
    backup.set_defaults(func=cmd_backup)

    digest = sub.add_parser("hash", help="print SHA-256")
    digest.add_argument("file")
    digest.set_defaults(func=cmd_hash)

    verify = sub.add_parser("verify", help="check SHA-256")
    verify.add_argument("file")
    verify.add_argument("--sha256", required=True)
    verify.set_defaults(func=cmd_verify)

    diff = sub.add_parser("diff", help="show differing byte ranges")
    diff.add_argument("old")
    diff.add_argument("new")
    diff.add_argument("--json", action="store_true")
    diff.set_defaults(func=cmd_diff)

    install = sub.add_parser("install", help="atomic replace of the target")
    install.add_argument("new")
    install.add_argument("--to", required=True)
    install.add_argument("--dry-run", action="store_true")
    install.add_argument("--no-backup", action="store_true")
    install.set_defaults(func=cmd_install)

    restore = sub.add_parser("restore", help="atomic restore from a backup")
    restore.add_argument("backup")
    restore.add_argument("--to", required=True)
    restore.add_argument("--dry-run", action="store_true")
    restore.set_defaults(func=cmd_restore)

    snapshot = sub.add_parser("snapshot", help="hash every file in a folder")
    snapshot.add_argument("dir")
    snapshot.add_argument("--manifest", required=True)
    snapshot.set_defaults(func=cmd_snapshot)

    check = sub.add_parser("check", help="compare a folder to a snapshot")
    check.add_argument("dir")
    check.add_argument("--manifest", required=True)
    check.set_defaults(func=cmd_check)

    return parser


def main(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
