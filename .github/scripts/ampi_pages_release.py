#!/usr/bin/env python3
"""Build a public, credential-free release manifest for the AMPI website."""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

VERSION = re.compile(r"v?[0-9][0-9A-Za-z.+_-]{0,40}\Z")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
ASSET_PATTERNS = {
    "windows": re.compile(r"AMPI-Setup-[A-Za-z0-9.+_-]+\.exe\Z", re.I),
    "macos": re.compile(r"AMPI-[A-Za-z0-9.+_-]+-macos-arm64\.dmg\Z", re.I),
    "linux": re.compile(r"AMPI-[A-Za-z0-9.+_-]+-linux-x86_64\.tar\.gz\Z", re.I),
}

def checked_url(value, repository, endpoint):
    if not isinstance(value, str):
        return None
    parsed = urlparse(value)
    prefix = f"/{repository}/releases/{endpoint}/"
    if (
        parsed.scheme == "https"
        and parsed.netloc == "github.com"
        and parsed.path.startswith(prefix)
        and len(parsed.path) > len(prefix)
        and not parsed.fragment
    ):
        return value
    return None

def manifest(release, repository):
    if not isinstance(release, dict):
        raise ValueError("Invalid release format")
    version = release.get("tag_name")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Unsupported release tag")
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("Not a stable published release")
    url = checked_url(release.get("html_url"), repository, "tag")
    if not url:
        raise ValueError("Unexpected release URL")
    matches = {}
    for asset in release.get("assets", []):
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        state = asset.get("state")
        asset_url = checked_url(asset.get("browser_download_url"), repository, "download")
        if not asset_url or not isinstance(name, str) or state != "uploaded":
            continue
        for platform, regex in ASSET_PATTERNS.items():
            if regex.fullmatch(name) and platform not in matches:
                matches[platform] = asset_url
    return {"version": version, "url": url, "assets": matches}

def load_latest(repository, token):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "AMPI-Pages-Release-Manifest",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/releases/latest",
        headers=headers,
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fixture", type=Path, help="Local test fixture instead of making a network request")
    args = parser.parse_args()
    if not REPOSITORY.fullmatch(args.repo):
        parser.error("Expected owner/repository")
    try:
        release = json.loads(args.fixture.read_text()) if args.fixture else load_latest(args.repo, os.environ.get("GH_TOKEN"))
        result = manifest(release, args.repo)
    except (OSError, ValueError, TypeError, urllib.error.URLError, json.JSONDecodeError):
        # Do not log request headers, tokens, or arbitrary data from the response.
        print("::warning::Latest release metadata unavailable. The webpage will retain GitHub Releases links.", file=sys.stderr)
        result = {"version": None, "url": f"https://github.com/{args.repo}/releases/latest", "assets": {}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Release metadata generated:", result["version"] or "fallback", "assets:", ", ".join(sorted(result["assets"])) or "none")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
