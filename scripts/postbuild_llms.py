from __future__ import annotations

import re
import sys
from pathlib import Path

_ANGLE_LINK_RE = re.compile(r"\]\(<((?:https?://|#)[^>\s]+)>\)")


def _strip_angle_links(text: str) -> str:
    out: list[str] = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        if not in_fence:
            line = _ANGLE_LINK_RE.sub(r"](\1)", line)
        out.append(line)
    return "".join(out)


def main() -> None:
    site_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("site")
    targets = [
        site_dir / "llms.txt",
        site_dir / "llms-full.txt",
        *site_dir.rglob("*.md"),
    ]
    for path in targets:
        if not path.is_file():
            continue
        original = path.read_text(encoding="utf-8")
        cleaned = _strip_angle_links(original)
        if cleaned != original:
            path.write_text(cleaned, encoding="utf-8")


if __name__ == "__main__":
    main()
