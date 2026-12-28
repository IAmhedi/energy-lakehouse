"""One folder per source and year, holding the raw response and its manifest.

data/bronze/prices/year=2019/response.json.gz   the exact response body, compressed
data/bronze/prices/year=2019/_manifest.json     where it came from

Spark reads `year=2019` as a column and ignores files that start with an underscore.
"""

import gzip
import hashlib
import json
import os
import zlib
from pathlib import Path


def year_folder(root: Path, source: str, year: int) -> Path:
    return root / source / f"year={year}"


def write_atomically(path: Path, content: bytes) -> None:
    """Write beside the target, then swap it in, so the target is never half-written."""
    temporary = path.with_name(f"_{path.name}.tmp")
    with open(temporary, "wb") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def save(folder: Path, body: bytes, manifest: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {**manifest, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    # If we are stopped between these two writes, the checksum no longer matches the
    # manifest, so the next run downloads the year again.
    write_atomically(folder / "response.json.gz", gzip.compress(body, mtime=0))
    write_atomically(
        folder / "_manifest.json",
        json.dumps(manifest, indent=2, ensure_ascii=False).encode() + b"\n",
    )


def load(folder: Path) -> tuple[bytes, dict] | None:
    """Return the body and manifest, or None if either is missing, damaged or mismatched."""
    try:
        manifest = json.loads((folder / "_manifest.json").read_bytes())
        body = gzip.decompress((folder / "response.json.gz").read_bytes())
        intact = manifest["sha256"] == hashlib.sha256(body).hexdigest()
    except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError):
        return None
    return (body, manifest) if intact else None
