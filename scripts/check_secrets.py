#!/usr/bin/env python3
"""Fail if git-tracked or staged files contain something that looks like a credential.

Run: python scripts/check_secrets.py   (also part of `python scripts/dev.py test`)
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PATTERNS = [
    ("OpenAI-style key", re.compile(r"sk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}")),
    ("Bearer token", re.compile(r"(?i)authorization:\s*bearer\s+[A-Za-z0-9._\-]{20,}")),
    ("Private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("Non-empty OPENAI_API_KEY assignment", re.compile(r"^[ \t]*OPENAI_API_KEY[ \t]*=[ \t]*['\"]?[^'\"\s#]+", re.MULTILINE)),
]

# Files that are allowed to *mention* the patterns (this scanner and its tests).
ALLOWLIST = {"scripts/check_secrets.py", "services/backend/tests/unit/test_secret_scan.py"}
BINARY_SUFFIXES = {".png", ".jpg", ".gif", ".ico", ".pdf", ".woff2", ".lock"}


def candidate_files() -> list[Path]:
    try:
        output = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        names = [line for line in output.splitlines() if line.strip()]
    except (OSError, subprocess.CalledProcessError):
        names = [str(p.relative_to(ROOT)).replace("\\", "/") for p in ROOT.rglob("*") if p.is_file()]
    return [ROOT / name for name in names]


def scan(paths: list[Path]) -> list[str]:
    findings: list[str] = []
    for path in paths:
        rel = str(path.relative_to(ROOT)).replace("\\", "/")
        if rel in ALLOWLIST or path.suffix in BINARY_SUFFIXES or not path.is_file():
            continue
        if rel.startswith(("node_modules/", "apps/web/node_modules/")) or "/.venv/" in f"/{rel}":
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pattern in PATTERNS:
            for match in pattern.finditer(text):
                line_no = text.count("\n", 0, match.start()) + 1
                findings.append(f"{rel}:{line_no}: {label}")
    return findings


def main() -> int:
    findings = scan(candidate_files())
    if findings:
        print("Possible credentials found (values not shown):")
        for finding in findings:
            print(f"  {finding}")
        return 1
    print("check_secrets: no credentials found in tracked or untracked (non-ignored) files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
