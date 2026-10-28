"""Copy the desk's Claude Code slash commands into .claude/commands/.

Usage:  python -m scripts.install_claude_commands
"""
from __future__ import annotations

import shutil

from desk.config import ROOT


def main() -> None:
    dest = ROOT / ".claude" / "commands"
    dest.mkdir(parents=True, exist_ok=True)
    for src in sorted((ROOT / "claude_commands").glob("*.md")):
        shutil.copyfile(src, dest / src.name)
        print(f"installed /{src.stem} -> {dest / src.name}")


if __name__ == "__main__":
    main()
