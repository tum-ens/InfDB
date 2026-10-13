"""Per-resource aria2 results and serialized, verifiable conditional-GET caches."""

import fcntl
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen


class DownloadBatchError(RuntimeError):
    def __init__(self, failures):
        self.failures = failures
        details = ", ".join(f"{name} (aria2 code {code})" for name, code in failures)
        super().__init__("Required downloads failed: " + details)


def _read_state(directory):
    try:
        state = json.loads((directory / ".infdb-aria2-cache.json").read_text())
        if state.get("version") == 2 and isinstance(state.get("files"), dict):
            return state["files"]
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def _write_state(directory, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as temporary:
        json.dump({"version": 2, "files": state}, temporary)
    os.replace(temporary.name, directory / ".infdb-aria2-cache.json")


def _trusted(directory, state, url, name):
    path = directory / name
    control = Path(str(path) + ".aria2")
    if control.exists():
        control.unlink()
        return False  # An interrupted file cannot prove an unchanged provider version.
    entry = state.get(name)
    if not path.is_file() or not isinstance(entry, dict):
        return False
    stat = path.stat()
    try:
        timestamp = parsedate_to_datetime(entry.get("last_modified")).timestamp()
        if timestamp > time.time() or stat.st_mtime_ns != int(timestamp) * 1_000_000_000:
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    return entry == {
        "url": url,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "last_modified": entry.get("last_modified"),
    } and isinstance(entry.get("last_modified"), str)


def _verified_entry(directory, target):
    """Trust an actual server timestamp, never a fallback local download time.

    HEAD unsupported, missing/malformed headers, future timestamps, and a
    provider changing between GET and HEAD all conservatively disable reuse.
    """
    url, name = target
    path = directory / name
    if urlparse(url).scheme not in ("http", "https") or not path.is_file():
        return None
    try:
        with urlopen(Request(url, method="HEAD"), timeout=30) as response:  # nosec B310
            if response.status != 200:
                return None
            modified = response.headers.get("Last-Modified")
            timestamp = parsedate_to_datetime(modified).timestamp()
            stat = path.stat()
            if timestamp > time.time() or stat.st_mtime_ns != int(timestamp) * 1_000_000_000:
                return None
            size = response.headers.get("Content-Length")
            if size is not None and int(size) != stat.st_size:
                return None
            return {"url": url, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "last_modified": modified}
    except (OSError, TypeError, ValueError, OverflowError):
        return None


class _Aria2:
    def __init__(self, lock_fd, count, quiet):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        self.token = "token:" + secrets.token_hex(24)
        self.endpoint = f"http://127.0.0.1:{port}/jsonrpc"
        self.http = build_opener(ProxyHandler({}))  # RPC must not travel through an HTTP proxy.
        self.process = subprocess.Popen(
            [
                "aria2c",
                "--no-conf=true",
                "--enable-rpc=true",
                "--rpc-listen-all=false",
                f"--rpc-listen-port={port}",
                f"--rpc-secret={self.token[6:]}",
                f"--max-download-result={count}",
                "--max-concurrent-downloads=5",
                "--summary-interval=0",
                f"--console-log-level={'warn' if quiet else 'info'}",
                f"--stop-with-process={os.getpid()}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(lock_fd,),
        )
        try:
            deadline = time.monotonic() + 10
            while True:
                try:
                    self.rpc("aria2.getVersion")
                    break
                except OSError:
                    if self.process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Could not start the local aria2 RPC process") from None
                    time.sleep(0.05)
        except BaseException:
            self.close()
            raise

    def rpc(self, method, *params):
        parameters = ([self.token] if method.startswith("aria2.") else []) + list(params)
        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": "infdb",
                "method": method,
                "params": parameters,
            }
        ).encode()
        request = Request(self.endpoint, data=payload, headers={"Content-Type": "application/json"})
        with self.http.open(request, timeout=5) as response:
            reply = json.load(response)
        if "error" in reply:
            raise RuntimeError("aria2 RPC operation failed: " + method)
        return reply["result"]

    def download(self, jobs):
        gids = [self.rpc("aria2.addUri", [url], {**options, "pause": "true"}) for url, options in jobs]
        self.rpc("aria2.unpauseAll")
        remaining = dict(enumerate(gids))
        results = {}
        while remaining:
            indices = list(remaining)
            calls = [
                {"methodName": "aria2.tellStatus", "params": [self.token, remaining[index], ["status", "errorCode"]]}
                for index in indices
            ]
            replies = self.rpc("system.multicall", calls)
            for index, reply in zip(indices, replies, strict=True):
                if not isinstance(reply, list) or len(reply) != 1:
                    raise RuntimeError("Missing per-resource aria2 download status")
                status = reply[0]
                if status["status"] in ("complete", "error", "removed"):
                    results[index] = status
                    del remaining[index]
            if remaining:
                if self.process.poll() is not None:
                    raise RuntimeError("aria2 stopped before all resource results were available")
                time.sleep(0.1)
        return [results[index] for index in range(len(jobs))]

    def close(self):
        try:
            if self.process.poll() is None:
                try:
                    self.rpc("aria2.forceShutdown")
                    self.process.wait(timeout=5)
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait()
        finally:
            self.http = None


def download_targets(
    directory: Path,
    targets: list[tuple[str, str]],
    log,
    *,
    connections=8,
    split=8,
    use_cache=True,
    allow_overwrite=True,
    auto_file_renaming=False,
    quiet=True,
    allow_missing=False,
):
    """Download all targets; only an explicit policy tolerates HTTP 404.

    The lock is retained by the aria2 child as well. If Python is killed, the
    child stops with its parent and cannot race a new owner of the directory.
    """
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    targets = list(dict.fromkeys(targets))
    names = [name for _url, name in targets]
    if any(not name or name in (".", "..") or "/" in name or "\\" in name for name in names) or (
        len(set(names)) != len(names)
    ):
        raise ValueError("Download targets require distinct, non-empty local filenames")
    if not targets:
        return set()
    with open(directory / ".infdb-aria2.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _read_state(directory)
        jobs = []
        for url, name in targets:
            trusted = _trusted(directory, state, url, name)
            jobs.append(
                (
                    url,
                    {
                        "dir": str(directory),
                        "out": name,
                        "conditional-get": str(use_cache and trusted).lower(),
                        "remote-time": "true",
                        "continue": "false",
                        "allow-overwrite": str(allow_overwrite).lower(),
                        "auto-file-renaming": str(auto_file_renaming).lower(),
                        "max-connection-per-server": str(connections),
                        "split": str(split),
                        "follow-torrent": "false",
                        "follow-metalink": "false",
                    },
                )
            )
        aria = _Aria2(lock.fileno(), len(jobs), quiet)
        try:
            results = aria.download(jobs)
        finally:
            aria.close()

        successes, failures, missing_urls = [], [], set()
        for (url, name), result in zip(targets, results, strict=True):
            state.pop(name, None)
            if result["status"] == "complete" and (directory / name).is_file():
                successes.append((url, name))
                continue
            code = result.get("errorCode", "unknown")
            # RESOURCE_NOT_FOUND (3) maps to HTTP 404, not HTTP 403/5xx.
            missing = allow_missing and code == "3" and urlparse(url).scheme in ("http", "https")
            if allow_overwrite:
                (directory / name).unlink(missing_ok=True)
                Path(str(directory / name) + ".aria2").unlink(missing_ok=True)
                encoded_name = urlparse(url).path.rsplit("/", 1)[-1]
                if encoded_name != name and unquote(encoded_name) == name:
                    # LoD2 also recognizes old caches using the encoded URL name.
                    (directory / encoded_name).unlink(missing_ok=True)
                    Path(str(directory / encoded_name) + ".aria2").unlink(missing_ok=True)
            if missing:
                missing_urls.add(url)
                log.warning("Expected tile absent (HTTP 404): %s", name)
            else:
                failures.append((name, code))

        with ThreadPoolExecutor(max_workers=5) as pool:
            entries = pool.map(lambda target: _verified_entry(directory, target), successes)
            for (_url, name), entry in zip(successes, entries, strict=True):
                if entry is not None:
                    state[name] = entry
        _write_state(directory, state)
        if failures:
            raise DownloadBatchError(failures)
        return missing_urls
