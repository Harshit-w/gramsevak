"""Lightweight committed-file guard; reports locations, never credential values.

Enable GitHub secret scanning/push protection too: regexes cannot detect every
credential or replace history scanning. Also run this before the first commit.
"""

from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PATTERNS = (
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(rb"(?<![A-Za-z0-9])(?:gsk_[A-Za-z0-9]{20,}|tvly-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16}|sk-[A-Za-z0-9_-]{24,})"),
)
PRIVATE_PARTS = {".venv", ".venv-app", ".venv-test", "venv", "secrets", "node_modules"}
EXAMPLE_ENVS = {".env.example", ".env.production.example"}


def private_file(name):
    path = Path(name)
    return (
        bool(PRIVATE_PARTS.intersection(path.parts))
        or (path.name.startswith(".env") and path.name not in EXAMPLE_ENVS)
        or path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".pem", ".key"}
        or name.replace("\\", "/").startswith(("data/uploads/", "data/personal_uploads/", "data/chromadb/"))
    ) and path.name != ".gitkeep"


def main():
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True,
    )
    tracked = set(result.stdout.split(b"\0")) - {b""}
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=ROOT, check=True, capture_output=True,
    )
    findings = []
    for raw in sorted(tracked | (set(untracked.stdout.split(b"\0")) - {b""})):
        name = raw.decode("utf-8")
        if private_file(name):
            findings.append(f"{name}: private file must not be tracked")
            continue
        # Inspect the Git index too, so a safe working copy cannot hide a staged
        # credential. CI's checkout contains the same blobs as its index.
        indexed = subprocess.run(["git", "show", f":{name}"], cwd=ROOT, check=True, capture_output=True).stdout if raw in tracked else b""
        working = ROOT / name
        for content in (indexed, working.read_bytes() if working.is_file() else b""):
            for pattern in PATTERNS:
                match = pattern.search(content)
                if match:
                    line = content[:match.start()].count(b"\n") + 1
                    findings.append(f"{name}:{line}: potential credential")
    if findings:
        print("\n".join(sorted(set(findings))))
        return 1
    print("Repository secret guard passed (pattern-based, index and nonignored working files).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
