#!/usr/bin/env python3
"""Repository policy checks that need the whole repo (run on the host, stdlib only).

1. Text-only product: no voice/audio dependencies in manifests and no microphone,
   speech or audio APIs in application source.
2. Normal mode has no private-network egress exception: the base compose.yaml must not
   mention the fixture site, EGRESS_ALLOW_ADDRESSES or unsafe_allow_private_ranges.
3. Shell scripts use LF line endings (they run inside Linux containers).

Run: python scripts/check_policy.py   (also part of `python scripts/dev.py test`)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VOICE_PACKAGE_PATTERN = re.compile(
    r"(speech|whisper|pyaudio|sounddevice|soundfile|pydub|vosk|deepgram|elevenlabs|twilio|"
    r"assemblyai|livekit|webrtc|audio|tts|stt|microphone|recorder)",
    re.IGNORECASE,
)
VOICE_SOURCE_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"getUserMedia",
        r"SpeechRecognition",
        r"speechSynthesis",
        r"MediaRecorder",
        r"AudioContext",
        r"<audio\b",
        r"\bmicrophone\b",
        r"audio\.speech",
        r"audio\.transcriptions",
        r"realtime\.connect",
    )
]


def python_direct_dependencies() -> list[str]:
    text = (ROOT / "services/backend/pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"dependencies\s*=\s*\[(.*?)\]", text, re.DOTALL)
    names = re.findall(r'"([A-Za-z0-9_.\-\[\]]+)', block.group(1)) if block else []
    return [re.split(r"[\[<>=]", name)[0] for name in names]


def node_dependencies() -> list[str]:
    manifest = json.loads((ROOT / "apps/web/package.json").read_text(encoding="utf-8"))
    return list(manifest.get("dependencies", {})) + list(manifest.get("devDependencies", {}))


def check_voice() -> list[str]:
    problems = []
    for dep in python_direct_dependencies() + node_dependencies():
        if VOICE_PACKAGE_PATTERN.search(dep):
            problems.append(f"voice/audio-like dependency declared: {dep}")
    source_roots = [ROOT / "apps/web/src", ROOT / "services/backend/app"]
    for source_root in source_roots:
        for path in source_root.rglob("*"):
            if path.suffix not in {".ts", ".tsx", ".py", ".css", ".html"} or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for pattern in VOICE_SOURCE_PATTERNS:
                if pattern.search(text):
                    rel = path.relative_to(ROOT)
                    problems.append(f"voice/audio API reference in {rel}: /{pattern.pattern}/")
    return problems


def check_base_compose() -> list[str]:
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    problems = []
    for forbidden in ("EGRESS_ALLOW_ADDRESSES", "unsafe_allow_private_ranges", "fixture-site", "fixture_net",
                      "ALLOW_PRIVATE"):
        # Comments may explain the overlay; only non-comment lines count.
        for line in text.splitlines():
            if forbidden in line and not line.lstrip().startswith("#"):
                problems.append(f"compose.yaml (normal mode) must not configure {forbidden!r}: {line.strip()}")
    entrypoint = (ROOT / "infra/egress/entrypoint.sh").read_text(encoding="utf-8")
    if "unsafe_allow_private_ranges" in entrypoint.replace("# ", ""):
        problems.append("egress entrypoint must never enable unsafe_allow_private_ranges")
    return problems


def check_line_endings() -> list[str]:
    problems = []
    for path in list(ROOT.rglob("*.sh")) + list(ROOT.rglob("*Dockerfile")):
        if "node_modules" in path.parts or ".venv" in path.parts:
            continue
        if b"\r\n" in path.read_bytes():
            problems.append(f"CRLF line endings in {path.relative_to(ROOT)}")
    return problems


def main() -> int:
    problems = check_voice() + check_base_compose() + check_line_endings()
    if problems:
        print("Policy check failed:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("check_policy: text-only, normal-mode egress and line-ending checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
