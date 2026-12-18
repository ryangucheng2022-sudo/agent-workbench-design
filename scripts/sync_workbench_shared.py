#!/usr/bin/env python3
"""Synchronize and verify SSOT workbench trace modules across downstream workbenches."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
DEFAULT_REPOS_ROOT = Path(__file__).resolve().parents[4]

SHARED_MAPPINGS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "trace_reader.py",
        (
            "analytics-workbench/workbench/trace_reader.py",
            "finance-workbench/workbench/trace_reader.py",
        ),
    ),
    (
        "trace_panel.ts",
        (
            "analytics-workbench/workbench/ui/src/trace_panel.ts",
            "finance-workbench/workbench/ui/src/trace_panel.ts",
        ),
    ),
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_mappings(config_path: Path | None) -> list[tuple[str, tuple[str, ...]]]:
    if config_path is None:
        return list(SHARED_MAPPINGS)
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Mapping config JSON must be an object of {source_filename: [target_paths...]}")
    return [(str(k), tuple(str(x) for x in v)) for k, v in raw.items()]


def run_shared_sync(
    mode: str = "check",
    repos_root: Path | None = None,
    templates_dir: Path | None = None,
    mappings: list[tuple[str, tuple[str, ...]]] | None = None,
) -> tuple[int, list[str]]:
    """Verify or copy SSOT trace files to downstream workbench repositories."""
    root = (repos_root or DEFAULT_REPOS_ROOT).resolve()
    tdir = (templates_dir or TEMPLATES_DIR).resolve()
    active_mappings = mappings if mappings is not None else list(SHARED_MAPPINGS)
    messages: list[str] = []
    drifted = 0

    for src_name, targets in active_mappings:
        src = tdir / src_name
        if not src.is_file():
            messages.append(f"[ERROR] Missing SSOT template: {src}")
            drifted += 1
            continue
        src_hash = _sha256(src)
        for rel_dst in targets:
            dst = root / rel_dst
            if mode == "sync":
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                messages.append(f"[SYNC] {src_name} -> {rel_dst} ({src_hash[:12]})")
            else:
                if not dst.is_file():
                    messages.append(f"[DRIFT] Missing target: {rel_dst}")
                    drifted += 1
                elif _sha256(dst) != src_hash:
                    messages.append(
                        f"[DRIFT] Hash mismatch: {rel_dst} ({_sha256(dst)[:12]} != {src_hash[:12]})"
                    )
                    drifted += 1
                else:
                    messages.append(f"[OK] {rel_dst} ({src_hash[:12]})")

    return (0 if drifted == 0 else 1), messages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync or check SSOT workbench shared files.")
    grp = parser.add_mutually_exclusive_group()
    grp.add_argument("--check", action="store_true", help="Check SHA-256 consistency (default).")
    grp.add_argument("--sync", action="store_true", help="Copy SSOT templates into downstream workbenches.")
    parser.add_argument("--repos-root", type=Path, default=None, help="Override downstream repos root directory.")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional JSON mapping file: {\"trace_reader.py\": [\"repo-a/workbench/trace_reader.py\"]}",
    )
    args = parser.parse_args(argv)

    mode = "sync" if args.sync else "check"
    mappings = _load_mappings(args.config)
    rc, msgs = run_shared_sync(mode=mode, repos_root=args.repos_root, mappings=mappings)
    for line in msgs:
        print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
