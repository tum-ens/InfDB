"""Public Zenodo downloads with checksums and an atomic local cache."""

import fcntl
import hashlib
import json
import shutil
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Iterator
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from requests.auth import AuthBase
from urllib3.util.retry import Retry

from .settings import Settings


class AnonymousAuth(AuthBase):
    """Prevent requests from using machine-level Zenodo credentials."""

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        """Keep the request anonymous while retaining proxy/environment support."""
        request.headers.pop("Authorization", None)
        return request


def digest(path: Path, algorithm: str) -> str:
    """Compute a file digest without loading the file into memory."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, lambda: hashlib.new(algorithm, usedforsecurity=False)).hexdigest()


def checksum_parts(checksum: str) -> tuple[str, str]:
    """Parse Zenodo's plain MD5 or algorithm-prefixed checksum."""
    algorithm, value = checksum.split(":", 1) if ":" in checksum else ("md5", checksum)
    if algorithm not in {"md5", "sha256"}:
        raise ValueError("Unsupported Zenodo checksum algorithm")
    expected = 32 if algorithm == "md5" else 64
    if len(value) != expected or any(char not in "0123456789abcdef" for char in value.lower()):
        raise ValueError("Invalid Zenodo checksum")
    return algorithm, value.lower()


def get_response(session: requests.Session, url: str, settings: Settings, stream: bool = False) -> requests.Response:
    """Issue an anonymous GET only to the configured public Zenodo host."""
    if urlsplit(url).scheme != "https" or urlsplit(url).netloc != urlsplit(settings.base_url).netloc:
        raise ValueError("Zenodo returned a file URL outside the configured HTTPS host")
    headers = {"User-Agent": "InfDB-synthetic-building-import/0.1"}
    response = session.get(
        url, headers=headers, auth=AnonymousAuth(), timeout=(15, 120), stream=stream, allow_redirects=False
    )
    # Use the API-provided content URL directly; do not follow unexpected redirects.
    if response.status_code != 200:
        response.close()
        raise RuntimeError(
            f"Zenodo request failed (HTTP {response.status_code}); the record and file must be published and public"
        )
    return response


def file_metadata(session: requests.Session, settings: Settings) -> dict:
    """Resolve a file and checksum through the anonymous published-record API."""
    endpoint = f"{settings.base_url}/api/records/{settings.record_id}"
    with get_response(session, endpoint, settings) as response:
        files = response.json()["files"]
    matches = [item for item in files if item["key"] == settings.filename]
    if len(matches) != 1:
        raise ValueError("Configured file was not uniquely found in the Zenodo record")
    item = matches[0]
    links = item["links"]
    return {
        "checksum": item["checksum"],
        "size": int(item.get("filesize", item.get("size", 0))),
        "url": links.get("download") or links["self"],
    }


def download(session: requests.Session, settings: Settings, metadata: dict, destination: Path) -> None:
    """Verify a cached file or download and verify before replacing it."""
    algorithm, expected = checksum_parts(metadata["checksum"])
    if destination.exists() and not settings.refresh and digest(destination, algorithm) == expected:
        return
    partial = destination.with_name(destination.name + ".partial")
    try:
        with get_response(session, metadata["url"], settings, stream=True) as response, partial.open("wb") as handle:
            for chunk in response.iter_content(1024 * 1024):
                handle.write(chunk)
        if metadata["size"] and partial.stat().st_size != metadata["size"]:
            raise ValueError("Zenodo download size mismatch")
        if digest(partial, algorithm) != expected:
            raise ValueError("Zenodo download checksum mismatch")
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)


def extract_geopackage(archive: Path, destination: Path) -> None:
    """Extract exactly one GeoPackage without trusting ZIP directory names."""
    partial = destination.with_suffix(".partial")
    try:
        with zipfile.ZipFile(archive) as zipped:
            members = [
                item
                for item in zipped.infolist()
                if not item.is_dir()
                and item.filename.endswith(".gpkg")
                and "__MACOSX" not in PurePosixPath(item.filename).parts
                and not PurePosixPath(item.filename).name.startswith("._")
            ]
            if len(members) != 1:
                raise ValueError("ZIP must contain exactly one .gpkg file")
            with zipped.open(members[0]) as source, partial.open("wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)


@contextmanager
def cached_dataset(settings: Settings) -> Iterator[tuple[Path, dict]]:
    """Lock the shared cache and return a verified GeoPackage plus provenance."""
    directory = settings.data_dir / settings.mode / settings.record_id
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".lock").open("a") as lock, requests.Session() as session:
        fcntl.flock(lock, fcntl.LOCK_EX)
        session.mount(
            "https://",
            HTTPAdapter(
                max_retries=Retry(
                    total=3,
                    backoff_factor=1,
                    status_forcelist=[429, 500, 502, 503, 504],
                    allowed_methods=["GET"],
                )
            ),
        )
        metadata = file_metadata(session, settings)
        # Cache by checksum as well as record ID to detect any changed file.
        _, checksum = checksum_parts(metadata["checksum"])
        directory = directory / checksum
        directory.mkdir(exist_ok=True)
        archive = directory / settings.filename
        download(session, settings, metadata, archive)
        geopackage = archive
        if settings.filename.endswith(".zip"):
            geopackage = directory / settings.filename.removesuffix(".zip")
            extract_geopackage(archive, geopackage)
        provenance = {
            "record_id": settings.record_id,
            "mode": settings.mode,
            "base_url": settings.base_url,
            "filename": settings.filename,
            "checksum": metadata["checksum"],
            "gpkg_sha256": digest(geopackage, "sha256"),
        }
        (directory / "source.json").write_text(json.dumps(provenance, indent=2) + "\n")
        yield geopackage, provenance
