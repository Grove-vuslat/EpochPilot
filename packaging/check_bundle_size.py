"""Fail a build when the frozen bundle grows past its budget."""

from __future__ import annotations

import sys
from pathlib import Path

MIB = 1024 * 1024
DEFAULT_LIMIT_MB = 150.0
TOP_N = 10


def dir_size_mb(path: Path) -> float:
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return total / MIB


def _largest_children(path: Path) -> list[tuple[str, float]]:
    entries: list[tuple[str, float]] = []
    for child in path.iterdir():
        if child.is_dir():
            entries.append((child.name, dir_size_mb(child)))
            for sub in child.iterdir():
                label = f"{child.name}/{sub.name}"
                if sub.is_dir():
                    entries.append((label, dir_size_mb(sub)))
                else:
                    entries.append((label, sub.stat().st_size / MIB))
        else:
            entries.append((child.name, child.stat().st_size / MIB))
    entries.sort(key=lambda item: item[1], reverse=True)
    return entries[:TOP_N]


def assert_under(path: Path, limit_mb: float = DEFAULT_LIMIT_MB) -> None:
    size = dir_size_mb(path)
    if size <= limit_mb:
        return
    lines = [f"bundle {path} is {size:.1f} MB, over the {limit_mb:.0f} MB limit"]
    lines.extend(f"  {name}: {child_size:.1f} MB" for name, child_size in _largest_children(path))
    raise AssertionError("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: check_bundle_size.py DIR [--limit MB]", file=sys.stderr)
        return 2
    path = Path(args[0])
    limit = DEFAULT_LIMIT_MB
    if "--limit" in args:
        limit = float(args[args.index("--limit") + 1])
    try:
        assert_under(path, limit)
    except AssertionError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{path} is {dir_size_mb(path):.1f} MB (limit {limit:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
