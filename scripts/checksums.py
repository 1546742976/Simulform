"""Write SHA-256 digests for the current release, relative to dist/."""

from hashlib import file_digest
from pathlib import Path

from simulform import __version__

root = Path(__file__).resolve().parents[1] / "dist"
artifacts = [
    root / f"Simulform-{__version__}-{name}" for name in ("windows-x64.zip", "linux-x86_64.tar.gz")
]

if __name__ == "__main__":
    evidence = root / f"Simulform-{__version__}-verification.zip"
    if evidence.is_file():
        artifacts.append(evidence)
    rows = []
    for file in artifacts:
        with file.open("rb") as source:
            rows.append(file_digest(source, "sha256").hexdigest() + "  " + file.name)
    text = "\n".join(rows) + "\n"
    print(text)
    (root / f"Simulform-{__version__}-SHA256SUMS").write_text(text, encoding="ascii", newline="\n")
