#!/usr/bin/env python3
"""Upload the GitHub releases missing on Nexus Mods, oldest first.

Reads the repository's published releases from the GitHub API and the versions
already on the Nexus Mods mod file from the v3 API. Every release with a .zip
asset whose version is not on Nexus Mods is uploaded, so a new release is
published and an older missing one is backfilled on the next run.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request

GITHUB_API = "https://api.github.com"
NEXUS_API = "https://api.nexusmods.com/v3"
USER_AGENT = "Haddy18-nexus-release-sync"


def fail(message: str) -> None:
    print(f"::error::{message}", flush=True)
    sys.exit(1)


def http(method: str, url: str, headers: dict | None = None, data: bytes | None = None, timeout: int = 180):
    request = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} -> HTTP {exc.code}: {body[:800]}") from None


def nexus(api_key: str, method: str, path: str, payload: dict | None = None) -> dict:
    headers = {"apikey": api_key, "Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    _, _, body = http(method, NEXUS_API + path, headers, data)
    return json.loads(body) if body else {}


def github(token: str, path: str, raw: bool = False) -> bytes:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/octet-stream" if raw else "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    _, _, body = http("GET", GITHUB_API + path, headers, timeout=600)
    return body


def list_releases(token: str, repo: str) -> list[dict]:
    releases: list[dict] = []
    page = 1
    while True:
        batch = json.loads(github(token, f"/repos/{repo}/releases?per_page=100&page={page}"))
        releases.extend(batch)
        if len(batch) < 100:
            return releases
        page += 1


def normalise(version: str | None) -> str:
    version = (version or "").strip()
    return version[1:] if version[:1] in ("v", "V") else version


def upload_file(api_key: str, file_path: str, filename: str) -> str:
    upload = nexus(api_key, "POST", "/uploads/multipart", {
        "filename": filename,
        "size_bytes": os.path.getsize(file_path),
    })["data"]
    upload_id = upload["id"]
    part_size = int(upload["part_size_bytes"])
    part_urls = upload["part_presigned_urls"]
    print(f"upload {upload_id}: {os.path.getsize(file_path)} bytes in {len(part_urls)} part(s)")

    parts: list[tuple[int, str]] = []
    with open(file_path, "rb") as handle:
        for number, url in enumerate(part_urls, 1):
            chunk = handle.read(part_size)
            if not chunk:
                raise RuntimeError(f"unexpected end of file at part {number}/{len(part_urls)}")
            _, headers, _ = http("PUT", url, {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(chunk)),
            }, chunk, timeout=600)
            etag = headers.get("ETag")
            if not etag:
                raise RuntimeError(f"no ETag for part {number}")
            parts.append((number, etag.strip('"')))

    lines = ["<CompleteMultipartUpload>"]
    for number, etag in parts:
        lines.append("  <Part>")
        lines.append(f"    <PartNumber>{number}</PartNumber>")
        lines.append(f"    <ETag>{etag}</ETag>")
        lines.append("  </Part>")
    lines.append("</CompleteMultipartUpload>")
    http("POST", upload["complete_presigned_url"], {"Content-Type": "application/xml"},
         "\n".join(lines).encode("utf-8"), timeout=600)

    nexus(api_key, "POST", f"/uploads/{upload_id}/finalise")

    delay = 2
    for _ in range(60):
        state = nexus(api_key, "GET", f"/uploads/{upload_id}")["data"]["state"]
        if state == "available":
            return upload_id
        print(f"upload {upload_id}: state={state}, next check in {delay}s")
        time.sleep(delay)
        delay = min(int(delay * 1.5), 30)
    raise RuntimeError(f"upload {upload_id} did not become available")


def publish(api_key: str, token: str, repo: str, file_id: str, mod_id: str, release: dict) -> None:
    version = normalise(release.get("tag_name"))
    display_name = (release.get("name") or release.get("tag_name") or version).strip()
    changelog = (release.get("body") or "").strip()
    asset = next(a for a in release["assets"] if (a.get("name") or "").lower().endswith(".zip"))

    workdir = tempfile.mkdtemp(prefix="nexus-release-")
    try:
        file_path = os.path.join(workdir, os.path.basename(asset["name"]))
        print(f"downloading {asset['name']} ({asset.get('size')} bytes)")
        data = github(token, f"/repos/{repo}/releases/assets/{asset['id']}", raw=True)
        with open(file_path, "wb") as handle:
            handle.write(data)

        upload_id = upload_file(api_key, file_path, asset["name"])

        nexus(api_key, "POST", f"/mod-files/{file_id}/versions", {
            "upload_id": upload_id,
            "name": display_name,
            "version": version,
            "file_category": "main",
            "archive_existing_file": True,
            "primary_mod_manager_download": True,
            "allow_mod_manager_download": True,
            "update_mod_version": True,
        })
        print(f"published version {version} ({display_name}) on Nexus Mods file {file_id}")

        if changelog and mod_id:
            nexus(api_key, "POST", f"/mods/{mod_id}/changelogs", {
                "version": version,
                "changelog": changelog,
            })
            print(f"changelog added for version {version}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main() -> None:
    dry_run = "--dry-run" in sys.argv or os.environ.get("DRY_RUN", "").strip().lower() == "true"
    api_key = os.environ.get("NEXUSMODS_API_KEY", "").strip()
    file_id = os.environ.get("NEXUSMODS_FILE_ID", "").strip()
    mod_id = os.environ.get("NEXUSMODS_MOD_ID", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()

    missing = [name for name, value in (
        ("NEXUSMODS_API_KEY", api_key),
        ("NEXUSMODS_FILE_ID", file_id),
        ("GITHUB_REPOSITORY", repo),
        ("GH_TOKEN", token),
    ) if not value]
    if missing:
        fail("Missing required setting(s): " + ", ".join(missing))

    versions = nexus(api_key, "GET", f"/mod-files/{file_id}/versions").get("data", {}).get("versions") or []
    existing = {normalise(v.get("version")) for v in versions}
    print(f"Nexus Mods file {file_id} has {len(existing)} version(s): {', '.join(sorted(existing)) or '-'}")

    releases = [r for r in list_releases(token, repo) if not r.get("draft") and not r.get("prerelease")]
    releases.sort(key=lambda r: r.get("published_at") or r.get("created_at") or "")

    pending = [r for r in releases if normalise(r.get("tag_name")) and normalise(r.get("tag_name")) not in existing]
    if not pending:
        print("Nothing to upload: every published release is already on Nexus Mods.")
        return

    for release in pending:
        tag = release.get("tag_name")
        if dry_run:
            print(f"would upload {tag} (dry run)")
            continue
        if not any((a.get("name") or "").lower().endswith(".zip") for a in release.get("assets", [])):
            print(f"::warning::Release {tag} has no .zip asset; skipping")
            continue
        try:
            publish(api_key, token, repo, file_id, mod_id, release)
        except Exception as exc:  # noqa: BLE001
            fail(f"Release {tag}: {exc}")
        existing.add(normalise(tag))

    if dry_run:
        print("Dry run: no uploads made.")


if __name__ == "__main__":
    main()
