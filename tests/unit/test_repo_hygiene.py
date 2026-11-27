"""Tracked files must work on every checkout and must not leak local details."""

import ipaddress
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# This file holds the examples the patterns must catch.
SELF = Path(__file__).resolve().relative_to(ROOT).as_posix()
# Home directories on macOS, Linux and Windows (also with escaped backslashes).
USER_PATH = re.compile(rb"/Users/[^/\s'\"]+|/home/[^/\s'\"]+|\b[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[^\\/\s'\"]+")
# jovyan and postgres are fixed service users inside the Jupyter and TimescaleDB Docker images, not people.
ALLOWED_USER_PATHS = {b"/home/jovyan", b"/home/postgres"}
# Private IPv4 ranges (RFC 1918). Examples in docs use 192.0.2.0/24 (RFC 5737) instead.
PRIVATE_NETWORKS = [ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
# A trailing sentence period ends the address; a fifth number group does not (version strings).
IPV4 = re.compile(rb"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\d|\.\d)")
DOCS = ROOT / "docs/mkdocs/docs"
IMAGE = re.compile(r'src="([^"]+)"|!\[[^\]]*\]\(([^)\s]+)')


def tracked_files():
    output = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return [name for name in output.decode().split("\0") if name]


def tracked_text_files():
    for name in tracked_files():
        path = ROOT / name
        if name != SELF and path.is_file():
            content = path.read_bytes()
            if b"\0" not in content:
                yield name, content


def user_paths(content):
    return [match for match in USER_PATH.findall(content) if match not in ALLOWED_USER_PATHS]


def case_collisions(names):
    """Return groups of paths that differ only in letter case."""
    groups = {}
    for name in names:
        groups.setdefault(name.casefold(), []).append(name)
    return sorted(sorted(group) for group in groups.values() if len(group) > 1)


def private_addresses(content):
    found = []
    for match in IPV4.findall(content):
        try:
            address = ipaddress.ip_address(match.decode())
        except ValueError:
            continue
        if any(address in network for network in PRIVATE_NETWORKS):
            found.append(str(address))
    return found


class CaseCollisionTest(unittest.TestCase):
    # macOS and Windows check out case-insensitively, so one of two such paths would silently replace the other.
    def test_no_tracked_paths_differ_only_in_case(self):
        self.assertEqual(case_collisions(tracked_files()), [])

    def test_detects_a_collision(self):
        self.assertEqual(case_collisions(["a/Logo.png", "a/logo.png", "b.png"]), [["a/Logo.png", "a/logo.png"]])


class NoLocalUserPathsTest(unittest.TestCase):
    # Paths into a personal home directory do not work elsewhere and reveal user names (e.g. Zotero file fields).
    def test_no_home_directory_paths_in_tracked_files(self):
        found = {name: user_paths(content) for name, content in tracked_text_files()}
        self.assertEqual({name: paths for name, paths in found.items() if paths}, {})

    def test_pattern_matches_home_directories(self):
        content = (
            rb"file = {/Users/jdoe/Zotero/a.pdf} /home/jdoe/x C:\\Users\\jdoe\\x D:\Users\jdoe"
            + b' home: "/home/jovyan"'
        )
        self.assertEqual(user_paths(content), [b"/Users/jdoe", b"/home/jdoe", rb"C:\\Users\\jdoe", rb"D:\Users\jdoe"])
        self.assertEqual(user_paths(b"~/Zotero/a.pdf /usr/home ./Users/"), [])


class NoPrivateAddressesTest(unittest.TestCase):
    # Addresses from an internal network say nothing to other users and reveal the internal layout.
    def test_no_private_ipv4_addresses_in_tracked_files(self):
        found = {name: private_addresses(content) for name, content in tracked_text_files()}
        self.assertEqual({name: addresses for name, addresses in found.items() if addresses}, {})

    def test_pattern_matches_private_addresses(self):
        content = b"host 10.1.2.3, 172.20.0.5:5432 and 192.168.178.1. Not 172.32.0.1, 192.0.2.10, 127.0.0.1"
        self.assertEqual(private_addresses(content), ["10.1.2.3", "172.20.0.5", "192.168.178.1"])
        self.assertEqual(private_addresses(b"version 1.10.0.1.2 and 999.10.0.0"), [])


def missing_doc_images():
    """Return (page, reference) for local images in the MkDocs pages that do not exist."""
    missing = []
    for page in sorted(DOCS.rglob("*.md")):
        for match in IMAGE.finditer(page.read_text(encoding="utf-8")):
            reference = (match.group(1) or match.group(2)).split("#")[0].split("?")[0]
            if reference and not re.match(r"[a-z]+:|/|.*\{", reference) and not (page.parent / reference).exists():
                missing.append((page.relative_to(ROOT).as_posix(), reference))
    return missing


class DocsImagesTest(unittest.TestCase):
    # Removing one of two case-colliding files on macOS also removes the other one from the working tree.
    def test_local_images_in_the_docs_exist(self):
        self.assertEqual(missing_doc_images(), [])


if __name__ == "__main__":
    unittest.main()
