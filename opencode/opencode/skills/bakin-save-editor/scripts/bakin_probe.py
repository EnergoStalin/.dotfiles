#!/usr/bin/env python3
"""Detect an RPG Developer Bakin game and report its saves.

A Bakin runtime ships `data/bakinplayer.exe`, `data/bakinengine.dll`,
`data/common.dll` and a `data/data.rbpack` or `data/bakinplayer.pak` resource
pack. Saves are `data/savedata/Save_*.sgs` with the `YUKRDATA` signature.

Usage:
    bakin_probe.py [GAME_ROOT] [--json] [--quiet]

GAME_ROOT may be the game folder, its `data` folder, or any path inside it.
Exit status: 0 if Bakin is detected, 1 if not, 2 on a bad path.

The probe only reads files. It never writes or launches anything.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Optional

SIGNATURE = b"YUKRDATA"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:\.\d+)?$")
GALLERY_KEYWORDS = ("ギャラリー", "回想", "gallery", "recollection", "recollect")


# --------------------------------------------------------------------------- #
# detection
# --------------------------------------------------------------------------- #

def version_strings(raw: bytes) -> dict[str, int]:
    """Count version-looking UTF-16LE strings in a PE file without pefile."""
    counts: dict[str, int] = {}
    for match in re.finditer(rb"(?:[\x20-\x7e]\x00){3,}", raw):
        try:
            text = match.group().decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        if VERSION_RE.match(text):
            counts[text] = counts.get(text, 0) + 1
    return counts


def best_version(raw: bytes) -> Optional[str]:
    counts = version_strings(raw)
    if not counts:
        return None

    def rank(item: tuple[str, int]) -> tuple[int, int, int]:
        text, count = item
        parts = tuple(int(p) for p in text.split("."))
        four = 1 if len(parts) == 4 else 0
        return (count, four, sum(parts))

    return max(counts.items(), key=rank)[0]


def read_head(path: Path, limit: int = 32 * 1024 * 1024) -> bytes:
    with open(path, "rb") as f:
        return f.read(limit)


def detect_engine(data_dir: Optional[Path]) -> dict:
    result = {"name": "RPG Developer Bakin", "version": None, "source": None}
    if data_dir is None:
        return result
    for name in ("common.dll", "bakinplayer.exe", "bakinengine.dll"):
        candidate = data_dir / name
        if not candidate.is_file():
            continue
        try:
            version = best_version(read_head(candidate))
        except OSError:
            continue
        if version:
            result["version"] = version
            result["source"] = str(candidate)
            return result
    return result


def resolve_root(start: Path) -> tuple[Path, Optional[Path]]:
    path = start.expanduser()
    if path.is_file():
        path = path.parent
    path = path.resolve()

    if (path / "bakinplayer.exe").is_file():
        return path.parent, path
    if (path / "data" / "bakinplayer.exe").is_file():
        return path, path / "data"
    if path.name.lower() == "data" and (path / "common.dll").is_file():
        return path.parent, path
    data = path / "data"
    return path, data if data.is_dir() else None


def collect_signals(root: Path, data_dir: Optional[Path]) -> list[dict]:
    checks = [
        ("runtime", "data/bakinplayer.exe", 25),
        ("engine", "data/bakinengine.dll", 25),
        ("common", "data/common.dll", 20),
        ("pack", "data/data.rbpack", 20),
        ("pack_alt", "data/bakinplayer.pak", 10),
        ("savedata", "data/savedata", 5),
        ("log", "data/bakinplayer_log.txt", 5),
        ("translation", "data/translation", 3),
    ]
    if data_dir is not None and data_dir.parent != root:
        checks = [(key, path, weight) for key, path, weight in checks]
    signals = []
    for key, relative, weight in checks:
        path = root / relative
        signals.append({
            "id": key,
            "path": relative,
            "present": path.exists(),
            "weight": weight,
        })
    readme_hits = []
    for pattern in ("README*", "readme*", "Readme*"):
        for path in root.glob(pattern):
            if not path.is_file() or path.stat().st_size > 2_000_000:
                continue
            try:
                text = path.read_text(errors="ignore")
            except OSError:
                continue
            if "RPG Developer Bakin" in text or "Bakin" in text:
                readme_hits.append(path.name)
                break
    signals.append({
        "id": "readme",
        "path": ", ".join(readme_hits) if readme_hits else "README*",
        "present": bool(readme_hits),
        "weight": 5,
    })
    return signals


def verdict(signals: list[dict], data_dir: Optional[Path]) -> tuple[bool, str]:
    present = {signal["id"] for signal in signals if signal["present"]}
    score = sum(signal["weight"] for signal in signals if signal["present"])
    definitive = (
        "runtime" in present and ("engine" in present or "common" in present)
    )
    likely = (
        "runtime" in present
        or ("engine" in present and "common" in present)
        or ("pack" in present and ("common" in present or "engine" in present))
    )
    if definitive:
        return True, "definitive"
    if likely:
        return True, "likely"
    if score >= 20 and data_dir is not None:
        return False, "possible"
    return False, "no"


# --------------------------------------------------------------------------- #
# save inspection (read-only)
# --------------------------------------------------------------------------- #

def decode_string(buf: bytes, off: int) -> tuple[str, int]:
    length = 0
    shift = 0
    while True:
        if off >= len(buf):
            raise ValueError("string length past end")
        byte = buf[off]
        off += 1
        length |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            break
        if shift > 28:
            raise ValueError("string length too long")
    if off + length > len(buf):
        raise ValueError("string body past end")
    return buf[off:off + length].decode("utf-8"), off + length


def parse_variable_chunk(chunk: bytes) -> Optional[list[tuple[str, int, object]]]:
    if len(chunk) < 4:
        return None
    (count,) = struct.unpack_from("<i", chunk, 0)
    if count < 0 or count > 1_000_000:
        return None
    if count == 0:
        return [] if len(chunk) == 4 else None
    off = 4
    entries = []
    try:
        for _ in range(count):
            name, off = decode_string(chunk, off)
            typ = chunk[off]
            off += 1
            if typ == 0:
                if off + 8 > len(chunk):
                    return None
                (value,) = struct.unpack_from("<d", chunk, off)
                off += 8
            elif typ == 1:
                value, off = decode_string(chunk, off)
            else:
                return None
            entries.append((name, typ, value))
    except (ValueError, IndexError):
        return None
    return entries if off == len(chunk) else None


def inspect_save(path: Path) -> dict:
    info = {
        "file": path.name,
        "path": str(path),
        "size": path.stat().st_size,
        "kind": classify_save(path.name),
    }
    try:
        raw = path.read_bytes()
    except OSError as exc:
        info["error"] = str(exc)
        return info
    if raw[:8] != SIGNATURE:
        info["error"] = "missing YUKRDATA signature"
        return info
    if len(raw) < 12:
        info["error"] = "truncated header"
        return info
    (version,) = struct.unpack_from("<i", raw, 8)
    info["version"] = version
    chunks = []
    off = 12
    while off < len(raw):
        if off + 4 > len(raw):
            info["error"] = f"truncated chunk length at {off}"
            break
        (length,) = struct.unpack_from("<i", raw, off)
        off += 4
        if length < 0 or off + length > len(raw):
            info["error"] = f"bad chunk length {length} at {off - 4}"
            break
        chunks.append(raw[off:off + length])
        off += length
    info["chunks"] = [len(chunk) for chunk in chunks]
    if info.get("error"):
        return info

    best_index, best_entries = None, []
    for index, chunk in enumerate(chunks):
        entries = parse_variable_chunk(chunk)
        if entries is not None and len(entries) >= len(best_entries):
            best_index, best_entries = index, entries
    if best_index is None:
        info["variable_chunk"] = None
        info["variables"] = None
        return info

    gallery = [
        {"name": name, "value": value}
        for name, typ, value in best_entries
        if typ == 0 and any(word.lower() in name.lower()
                            for word in GALLERY_KEYWORDS)
    ]
    info.update({
        "variable_chunk": best_index,
        "variable_count": len(best_entries),
        "non_zero": sum(1 for _, typ, value in best_entries
                        if typ == 0 and value != 0),
        "gallery_like": gallery,
    })
    return info


def classify_save(name: str) -> str:
    lower = name.lower()
    if lower == "save_xx.sgs":
        return "cross-save"
    if lower == "save_auto.sgs":
        return "autosave"
    if re.match(r"^save_\d\d\.sgs$", lower):
        return "slot"
    return "save"


def scan_saves(save_dir: Optional[Path]) -> tuple[list[dict], list[str]]:
    if save_dir is None or not save_dir.is_dir():
        return [], []
    saves, backups = [], []
    for path in sorted(save_dir.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() == ".sgs" and not path.name.endswith(".tmp"):
            saves.append(inspect_save(path))
        elif ".bak." in path.name or path.name.endswith(".backup"):
            backups.append(path.name)
    return saves, backups


def game_running() -> Optional[bool]:
    """Best-effort check for a live bakinplayer process."""
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq bakinplayer.exe"],
                capture_output=True, text=True, timeout=10,
            ).stdout.lower()
            return "bakinplayer.exe" in out
        if shutil.which("pgrep"):
            out = subprocess.run(
                ["pgrep", "-af", "bakinplayer"],
                capture_output=True, text=True, timeout=10,
            ).stdout.splitlines()
            own = str(os.getpid())
            for line in out:
                if line.startswith(own + " "):
                    continue
                if "bakin_probe" in line:
                    continue
                return True
            return False
    except (OSError, subprocess.SubprocessError):
        return None
    return None


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #

def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024
    return f"{size} B"


def build_report(root: Path, data_dir: Optional[Path]) -> dict:
    signals = collect_signals(root, data_dir)
    bakin, confidence = verdict(signals, data_dir)
    engine = detect_engine(data_dir)
    save_dir = data_dir / "savedata" if data_dir is not None else None
    saves, backups = scan_saves(save_dir)
    present = {signal["id"] for signal in signals if signal["present"]}

    runtime_files = [
        name for name in ("bakinplayer.exe", "bakinengine.dll", "common.dll")
        if data_dir is not None and (data_dir / name).is_file()
    ]
    packs = []
    if data_dir is not None:
        for name in ("data.rbpack", "bakinplayer.pak"):
            path = data_dir / name
            if path.is_file():
                packs.append({"file": str(path), "size": path.stat().st_size})
    return {
        "bakin": bakin,
        "confidence": confidence,
        "root": str(root),
        "data_dir": str(data_dir) if data_dir is not None else None,
        "engine": engine,
        "signals": signals,
        "runtime_files": runtime_files,
        "packs": packs,
        "save_dir": str(save_dir) if save_dir is not None else None,
        "saves": saves,
        "backups": backups,
        "game_running": game_running() if bakin else None,
        "next_commands": next_commands(save_dir, saves),
    }


def next_commands(save_dir: Optional[Path], saves: list[dict]) -> list[str]:
    script = Path(__file__).with_name("bakin_save.py")
    if save_dir is None or not saves:
        return []
    cross = next((s["path"] for s in saves if s["kind"] == "cross-save"), None)
    target = cross or saves[0]["path"]
    return [
        f"python3 {script} info '{target}'",
        f"python3 {script} list '{target}' --contains ギャラリー",
        f"python3 {script} unlock '{target}' --match cs_ --keep 深度 --dry-run",
    ]


def print_report(report: dict) -> None:
    yes = "yes" if report["bakin"] else "no"
    print(f"RPG Developer Bakin: {yes} ({report['confidence']})")
    print(f"game root:  {report['root']}")
    print(f"data dir:   {report['data_dir'] or '(not found)'}")
    engine = report["engine"]
    if engine["version"]:
        print(f"engine:     {engine['name']} {engine['version']}")
        print(f"version in: {engine['source']}")
    else:
        print(f"engine:     {engine['name']} (version not found)")
    if report["runtime_files"]:
        print(f"runtime:    {', '.join(report['runtime_files'])}")
    for pack in report["packs"]:
        print(f"pack:       {pack['file']} ({human_size(pack['size'])})")
    if report["save_dir"]:
        print(f"saves dir:  {report['save_dir']}")
    if report["saves"]:
        for save in report["saves"]:
            line = (f"  {save['file']}  {human_size(save['size'])}  "
                    f"{save['kind']}")
            if "version" in save:
                line += f"  v{save['version']}"
            if save.get("chunks"):
                line += "  chunks " + ",".join(str(n) for n in save["chunks"])
            if save.get("variable_count") is not None:
                line += (f"  variables {save['variable_count']}"
                         f" ({save['non_zero']} non-zero)")
            if save.get("error"):
                line += f"  ERROR {save['error']}"
            print(line)
            gallery = save.get("gallery_like") or []
            if gallery:
                shown = ", ".join(
                    f"{entry['name']}={entry['value']:g}" for entry in gallery[:4]
                )
                more = "" if len(gallery) <= 4 else f" (+{len(gallery) - 4} more)"
                print(f"      gallery-like: {shown}{more}")
    elif report["save_dir"]:
        print("  (no .sgs saves yet; launch the game once so it writes one)")
    if report["backups"]:
        print(f"backups:    {len(report['backups'])}")
    running = report["game_running"]
    if running is True:
        print("game running: yes - close it before editing saves")
    elif running is False:
        print("game running: no")
    if report["next_commands"]:
        print("next:")
        for command in report["next_commands"]:
            print(f"  {command}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Detect an RPG Developer Bakin game and inspect its saves",
    )
    parser.add_argument("root", nargs="?", default=".",
                        help="game folder, data folder, or a path inside either")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--quiet", action="store_true",
                        help="print nothing; use the exit status only")
    args = parser.parse_args(argv)

    start = Path(args.root)
    if not start.exists():
        print(f"error: no such path: {start}", file=sys.stderr)
        return 2
    root, data_dir = resolve_root(start)
    report = build_report(root, data_dir)
    if args.json:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        print()
    elif not args.quiet:
        print_report(report)
    return 0 if report["bakin"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
