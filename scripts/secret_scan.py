from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "OpenAI key": re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    "GitHub token": re.compile(r"\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{20,}\b"),
    "Private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "Telegram token": re.compile(r"\b\d{7,12}:[A-Za-z0-9_-]{30,}\b"),
    "Assigned secret": re.compile(
        r"(?i)(?:api[_-]?key|client[_-]?secret|bot[_-]?token|password)[ \t]*[:=][ \t]*['\"]?(?![ \t\r\n]|$|example|changeme)[^\s'\"]{12,}"
    ),
}
TEXT_SUFFIXES = {
    ".py",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".md",
    ".txt",
    ".ini",
    ".service",
    ".example",
    ".sh",
}
TEXT_FILENAMES = {"Dockerfile"}


def tracked_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [Path(line) for line in result.stdout.splitlines() if line]


def main() -> int:
    failures: list[str] = []
    for path in tracked_files():
        if not path.is_file() or (
            path.suffix not in TEXT_SUFFIXES and path.name not in TEXT_FILENAMES
        ):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                failures.append(f"{path}:{line}: possible {label}")
    if failures:
        print("\n".join(failures))
        return 1
    print("Secret scan passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
