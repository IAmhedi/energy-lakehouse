"""One folder per response, holding the raw body and its manifest.

data/bronze/prices/year=2019/response.json.gz            the exact response body, compressed
data/bronze/prices/year=2019/_manifest.json              where it came from
data/bronze/prices/year=2027/month=01/response.json.gz   prices of the current year come by month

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


def month_folder(root: Path, source: str, year: int, month: int) -> Path:
    return year_folder(root, source, year) / f"month={month:02}"


def folders(root: Path, source: str, year: int) -> list[Path]:
    """Every folder of a year that holds files, even damaged ones, in date order."""
    year_first = year_folder(root, source, year)
    found = [year_first, *sorted(year_first.glob("month=*"))]
    return [folder for folder in found if any(folder.glob("*.gz")) or any(folder.glob("_manifest.json"))]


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


def remove(folder: Path) -> None:
    """Delete the response and manifest in this folder, but nothing in folders below it."""
    for name in ("response.json.gz", "_manifest.json"):
        (folder / name).unlink(missing_ok=True)


def load(folder: Path) -> tuple[bytes, dict] | None:
    """Return the body and manifest, or None if either is missing, damaged or mismatched."""
    try:
        manifest = json.loads((folder / "_manifest.json").read_bytes())
        body = gzip.decompress((folder / "response.json.gz").read_bytes())
        intact = manifest["sha256"] == hashlib.sha256(body).hexdigest()
    except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError):
        return None
    return (body, manifest) if intact else None
