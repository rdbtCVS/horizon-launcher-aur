#!/usr/bin/env python3
"""Pin the newest stable launcher release, its assets, checksums and SRCINFO.

Releases come from Horizon's download host: `releases.json` lists official releases and
`launchers.json` the stopgap `launcher@X.Y.Z-mirror.N` builds made while GitHub hides Horizon.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
DOWNLOADS = "https://dl.playhorizon.dev"
RELEASE_LISTS = ("releases.json", "launchers.json")
UPSTREAM_RAW = "https://gitlab.com/horizon-rust/horizon/-/raw"
ASSET = "horizon-launcher-linux-x86_64.tar.gz"
LOCAL_SOURCES = (
    "horizon-launcher.sh", "horizon-launcher.desktop", "horizon.desktop",
    "horizon.svg", "LICENSE.upstream", "OFL-Geist.txt", "LICENSE",
)
UPSTREAM_FILES = {
    "horizon.svg": "packaging/icons/hicolor/scalable/apps/horizon.svg",
    "LICENSE.upstream": "LICENSE",
    "OFL-Geist.txt": "crates/horizon-theme/fonts/OFL-Geist.txt",
}


def parse_tag(tag):
    match = (re.fullmatch(r"launcher@(\d+)\.(\d+)\.(\d+)(?:-mirror\.(\d+))?", tag)
             or re.fullmatch(r"launcher-v(\d+)\.(\d+)\.(\d+)()", tag))
    if not match:
        return None
    *numbers, mirror = match.groups()
    return tuple(map(int, numbers)), int(mirror) if mirror else None


def mirror_rank(mirror):
    # A -mirror.N build sorts below the official release of its version, as upstream orders them.
    return (1, 0) if mirror is None else (0, mirror)


def release_key(tag):
    parsed = parse_tag(tag)
    if parsed is None:
        raise ValueError("Use a stable tag such as launcher@0.2.1, launcher@0.2.1-mirror.1 or launcher-v0.17.0")
    # Upstream reset 0.17.0 to 0.2.0 when switching to launcher@ tags.
    return (1 if tag.startswith("launcher@") else 0, parsed[0], mirror_rank(parsed[1]))


def pkgver(tag):
    numbers, mirror = parse_tag(tag)
    # pacman sorts 0.2.109mirror4 after 0.2.108 and before 0.2.109.
    return ".".join(map(str, numbers)) + (f"mirror{mirror}" if mirror is not None else "")


def package_key(text):
    current = re.search(r"^pkgver=(\d+)\.(\d+)\.(\d+)(?:mirror(\d+))?$", text, re.M)
    if not current:
        raise ValueError("Unsupported PKGBUILD version field")
    epoch = re.search(r"^epoch=(\d+)$", text, re.M)
    *numbers, mirror = current.groups()
    return (int(epoch[1]) if epoch else 0, tuple(map(int, numbers)),
            mirror_rank(int(mirror) if mirror else None))


def is_newer(text, tag):
    incoming, current = release_key(tag), package_key(text)
    if incoming < current:
        raise ValueError("Refusing to downgrade the package")
    return incoming > current


def newest_release(releases):
    stable = [r for r in releases if parse_tag(r["tag_name"]) is not None
              and not r.get("draft") and not r.get("prerelease")]
    if not stable:
        raise ValueError("No stable launcher@X.Y.Z, launcher@X.Y.Z-mirror.N or launcher-vX.Y.Z release found")
    return max(stable, key=lambda r: release_key(r["tag_name"]))


def fetch(url):
    headers = {"User-Agent": "horizon-launcher-aur"}
    # Only the packaging repository itself is read through GitHub's API (watch.py).
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Accept"] = "application/vnd.github+json"
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def release_url(tag, name):
    return f"{DOWNLOADS}/{quote(tag, safe='')}/{name}"


def find_release(tag=None):
    if tag:
        release_key(tag)
    releases = [release for name in RELEASE_LISTS
                for release in json.loads(fetch(f"{DOWNLOADS}/{name}"))]
    if tag:
        releases = [release for release in releases if release["tag_name"] == tag]
        if not releases:
            raise ValueError(f"{tag} is not listed on {DOWNLOADS}")
    return newest_release(releases)


def checked_asset(release):
    tag = release["tag_name"]
    asset = next((a for a in release["assets"] if a["name"] == ASSET), None)
    if asset is None:
        raise ValueError(f"{tag} has no {ASSET}; publication may still be in progress")
    expected_url = release_url(tag, ASSET)
    if asset.get("browser_download_url", expected_url) != expected_url:
        raise ValueError("Unexpected release download URL")
    sums = fetch(release_url(tag, "SHA256SUMS")).decode()
    published = next((line.split()[0] for line in sums.splitlines()
                      if line.split()[1:] == [ASSET]), None)
    if published is None:
        raise ValueError(f"{tag}'s SHA256SUMS does not list {ASSET}")
    data = fetch(expected_url)
    digest = hashlib.sha256(data).hexdigest()
    if published != digest:
        raise ValueError("Downloaded archive differs from the release's SHA256SUMS")
    return data, digest


def upstream_ref(tag):
    # Mirror builds have no tag in the GitLab repository.
    return "main" if parse_tag(tag)[1] is not None else tag


def updated_pkgbuild(text, tag, checksums):
    if is_newer(text, tag):
        text = re.sub(r"^pkgver=.*$", f"pkgver={pkgver(tag)}", text, flags=re.M)
        text = re.sub(r"^pkgrel=.*$", "pkgrel=1", text, flags=re.M)
    if release_key(tag)[0] == 1:
        if re.search(r"^epoch=", text, re.M):
            text = re.sub(r"^epoch=.*$", "epoch=1", text, flags=re.M)
        else:
            text = re.sub(r"^pkgver=", "epoch=1\npkgver=", text, flags=re.M)
    if re.search(r"^_tag=", text, re.M):
        text = re.sub(r"^_tag=.*$", f"_tag={tag}", text, flags=re.M)
    else:
        text = re.sub(r"^(pkgrel=.*)$", rf"\1\n_tag={tag}", text, flags=re.M)
    sums = "sha256sums=(\n" + "".join(f"    '{s}'\n" for s in checksums) + ")"
    text, count = re.subn(r"^sha256sums=\(.*?^\)", sums, text, flags=re.M | re.S)
    if count != 1:
        raise ValueError("Expected one checksum array")
    return text


def release_status(text, release):
    tag = release["tag_name"]
    newer = is_newer(text, tag)
    ready = any(asset["name"] == ASSET for asset in release.get("assets", []))
    return {
        "current": re.search(r"^pkgver=(.*)$", text, re.M)[1],
        "tag": tag,
        "changed": newer and ready,
        "status": "update-available" if newer and ready else
                  "waiting-for-linux-asset" if newer else "up-to-date",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="Pin a specific stable launcher tag")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="Refresh assets/checksums at the current version")
    mode.add_argument("--check", action="store_true", help="Check release metadata without downloading or modifying the package")
    args = parser.parse_args()
    release = find_release(args.tag)
    tag = release["tag_name"]
    pkgbuild = ROOT / "PKGBUILD"
    old_text = pkgbuild.read_text()
    if args.check:
        status = release_status(old_text, release)
        print(json.dumps(status, sort_keys=True))
        if output := os.environ.get("GITHUB_OUTPUT"):
            with open(output, "a") as stream:
                stream.write(f"changed={str(status['changed']).lower()}\ntag={tag}\n")
        return
    if not is_newer(old_text, tag) and not args.refresh:
        print(f"Already tracking {tag}")
        return
    archive, digest = checked_asset(release)
    # Fetch everything before changing the package so partial publication cannot
    # leave a mixture of release versions on disk.
    resources = {name: fetch(f"{UPSTREAM_RAW}/{upstream_ref(tag)}/{path}")
                 for name, path in UPSTREAM_FILES.items()}
    checksums = [digest] + [hashlib.sha256(resources.get(name, (ROOT / name).read_bytes())).hexdigest()
                            for name in LOCAL_SOURCES]
    text = updated_pkgbuild(old_text, tag, checksums)
    for name, data in resources.items():
        (ROOT / name).write_bytes(data)
    pkgbuild.write_text(text)
    # Keep a verified archive locally for makepkg; it is excluded from Git.
    with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as temp:
        temp.write(archive)
        archive_temp = Path(temp.name)
    archive_temp.replace(ROOT / f"horizon-launcher-{pkgver(tag)}-linux-x86_64.tar.gz")
    result = subprocess.run(["makepkg", "--printsrcinfo"], cwd=ROOT, check=True, capture_output=True, text=True)
    (ROOT / ".SRCINFO").write_text(result.stdout)
    print(f"Pinned {tag}, SHA-256 {digest}")


if __name__ == "__main__":
    main()
