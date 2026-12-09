"""Build a complete stable Claude Desktop release directly from Anthropic."""

import argparse
import base64
import concurrent.futures
import email.utils
import hashlib
import http.client
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


API = "https://api.anthropic.com/api/desktop"
CHANNELS = [
    ("darwin", "macos", "universal", "dmg", "Claude-mac-universal.dmg"),
    ("win32", "windows", "x64", "msix", "Claude-win-x64.msix"),
    ("win32", "windows", "arm64", "msix", "Claude-win-arm64.msix"),
    ("linux", "linux", "x64", "deb", "Claude-linux-x64.deb"),
    ("linux", "linux", "arm64", "deb", "Claude-linux-arm64.deb"),
]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, method="GET"):
    headers = {"User-Agent": "Claude-Desktop-Mirror/1.0", "Accept-Encoding": "identity"}
    return urllib.request.build_opener(NoRedirect).open(
        urllib.request.Request(url, method=method, headers=headers), timeout=120)


def resolve(channel):
    platform, group, arch, extension, asset = channel
    endpoint = f"{API}/{platform}/{arch}/{extension}/latest/redirect"
    try:
        with request(endpoint):
            raise ValueError(f"Expected an official redirect for {asset}")
    except urllib.error.HTTPError as error:
        with error:
            if error.code not in (301, 302, 303, 307, 308):
                raise
            url = error.headers.get("Location", "")
    parsed = urlsplit(url)
    pattern = rf"/releases/{platform}/{arch}/(\d+\.\d+\.\d+)/(Claude-([0-9a-f]{{40}})\.{extension})"
    match = re.fullmatch(pattern, parsed.path)
    if parsed.scheme != "https" or parsed.netloc != "downloads.claude.ai" or parsed.query or parsed.fragment or not match:
        raise ValueError(f"Unexpected Anthropic download for {asset}")
    with request(url, "HEAD") as response:
        length = int(response.headers["Content-Length"])
        if length < 1 or length >= 2**31:
            raise ValueError(f"Invalid file size for {asset}")
        hashes = ",".join(response.headers.get_all("x-goog-hash") or [])
        match_md5 = re.search(r"(?:^|,\s*)md5=([A-Za-z0-9+/=]+)", hashes)
        md5 = response.headers.get("Content-MD5") or (match_md5.group(1) if match_md5 else None)
        if md5 and len(base64.b64decode(md5, validate=True)) != 16:
            raise ValueError(f"Invalid source checksum for {asset}")
        return group, {"platform": platform, "arch": arch, "format": extension, "version": match[1],
                       "fileName": match[2], "buildHash": match[3], "assetName": asset, "redirect": endpoint,
                       "url": url, "contentLength": length, "etag": response.headers.get("ETag"),
                       "lastModified": response.headers.get("Last-Modified"), "md5": md5}


def discover():
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        sources = {}
        for group, record in pool.map(resolve, CHANNELS):
            sources.setdefault(group, {})[record["arch"]] = record
    versions = {record["version"] for record in records(sources)}
    if len(versions) != 1:
        raise ValueError(f"Stable rollout is incomplete: {sorted(versions)}")
    return versions.pop(), sources


def records(sources):
    return [record for platforms in sources.values() for record in platforms.values()]


def digest(path, record):
    if path.stat().st_size != record["contentLength"]:
        raise ValueError(f"Wrong byte count for {path.name}")
    sha = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            sha.update(chunk)
            md5.update(chunk)
    if record["md5"] and base64.b64encode(md5.digest()).decode() != record["md5"]:
        raise ValueError(f"Official MD5 mismatch for {path.name}")
    return sha.hexdigest()


def fetch(directory, record):
    filename = record["assetName"]
    final = directory / filename
    if final.exists() and record["md5"]:
        try:
            record["sha256"] = digest(final, record)
            return
        except ValueError:
            pass
    partial = final.with_suffix(final.suffix + ".part")
    for attempt in range(3):
        try:
            with request(record["url"]) as response, partial.open("wb") as stream:
                if response.status != 200 or int(response.headers["Content-Length"]) != record["contentLength"]:
                    raise ValueError(f"Download headers disagree for {filename}")
                size = 0
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > record["contentLength"]:
                        raise ValueError(f"Oversized download for {filename}")
                    stream.write(chunk)
            record["sha256"] = digest(partial, record)
            partial.replace(final)
            print(f"Verified official file: {filename} ({size:,} bytes)", flush=True)
            return
        except (OSError, ValueError, http.client.HTTPException) as error:
            partial.unlink(missing_ok=True)
            if attempt == 2:
                raise
            print(f"{filename}: retry after {type(error).__name__}", flush=True)
            time.sleep(2 ** attempt)


def remote_current(repo, tag, sources):
    """Only skip when this release contains five matching official identities and all seven assets."""
    endpoint = f"repos/{repo}/releases/tags/{tag}"
    result = subprocess.run(["gh", "api", endpoint], capture_output=True)
    if result.returncode:
        if b"(HTTP 404)" in result.stderr:
            return False
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    release = json.loads(result.stdout)
    if release["draft"]:
        return False
    names = {record["assetName"] for record in records(sources)} | {"release-manifest.json", "SHA256SUMS.txt"}
    assets = {asset["name"]: asset for asset in release["assets"]}
    if release["prerelease"] or set(assets) != names or len(assets) != len(release["assets"]):
        raise ValueError(f"Published {tag} has incomplete or conflicting assets")
    for asset in assets.values():
        if asset["state"] != "uploaded" or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
            raise ValueError(f"Invalid published asset {asset['name']}")
    def metadata(name):
        asset = assets[name]
        if not 0 < asset["size"] < 1024 * 1024:
            raise ValueError(f"Invalid size for published {name}")
        data = subprocess.check_output(["gh", "api", "-H", "Accept: application/octet-stream",
                                        f"repos/{repo}/releases/assets/{asset['id']}"])
        if len(data) != asset["size"] or "sha256:" + hashlib.sha256(data).hexdigest() != asset["digest"]:
            raise ValueError(f"Published {name} failed download validation")
        return data
    saved = json.loads(metadata("release-manifest.json"))
    if saved.get("releaseTag") != tag:
        raise ValueError("Manifest points to another release")
    lines = metadata("SHA256SUMS.txt").decode().splitlines()
    expected = {f"{assets[name]['digest'][7:]}  {name}" for name in names - {"SHA256SUMS.txt"}}
    if len(lines) != len(expected) or set(lines) != expected:
        raise ValueError("Published checksum list does not match the GitHub assets")
    for group, platform in sources.items():
        for arch, record in platform.items():
            previous = saved["sources"][group][arch]
            asset = assets[record["assetName"]]
            if (any(previous.get(k) != record[k] for k in ("version", "buildHash", "url", "assetName", "contentLength", "md5", "etag"))
                    or asset["size"] != record["contentLength"] or asset["digest"] != "sha256:" + previous["sha256"]):
                raise ValueError(f"Immutable release conflicts with upstream: {record['assetName']}")
    return True


def build(args):
    if args.repo and not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", args.repo):
        raise ValueError("Invalid GitHub repository")
    version, sources = discover()
    tag = f"claude-app-v{version}"
    if args.expected_version and version != args.expected_version:
        raise ValueError(f"Official stable is {version}, expected {args.expected_version}")
    folder = args.output / tag
    directory = folder / "assets"
    current = args.skip_current and remote_current(args.repo, tag, sources)
    if not current:
        directory.mkdir(parents=True, exist_ok=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda record: fetch(directory, record), records(sources)))
        dates = [email.utils.parsedate_to_datetime(r["lastModified"]) for r in records(sources) if r["lastModified"]]
        body = {"schemaVersion": 1, "version": version, "releaseTag": tag,
                "generatedAt": max(dates).isoformat() if dates else None, "updateApiBase": API, "sources": sources}
        manifest = json.dumps(body, ensure_ascii=False, indent=2).encode() + b"\n"
        (directory / "release-manifest.json").write_bytes(manifest)
        sums = {r["assetName"]: r["sha256"] for r in records(sources)}
        sums["release-manifest.json"] = hashlib.sha256(manifest).hexdigest()
        (directory / "SHA256SUMS.txt").write_bytes("".join(f"{sha}  {name}\n" for name, sha in sorted(sums.items())).encode())
        if {p.name for p in directory.iterdir()} != set(sums) | {"SHA256SUMS.txt"}:
            raise ValueError("Unexpected files in release directory")
        notes = [f"# Claude Desktop {version}", "", "官方下载包与 SHA-256 校验文件。", "",
                 "| 系统 | 架构 | 下载 | 大小 |", "| --- | --- | --- | ---: |"]
        for record in records(sources):
            filename = record["assetName"]
            url = f"https://github.com/{args.repo}/releases/download/{tag}/{filename}"
            notes.append(f"| {record['platform']} | {record['arch']} | [{filename}]({url}) | {record['contentLength']:,} B |")
        notes.extend(["", "下载后可用 SHA256SUMS.txt 校验安装包与版本清单。"])
        (folder / "notes.md").write_bytes(("\n".join(notes) + "\n").encode())
    print(f"{tag}: {'already verified' if current else directory}", flush=True)
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            out.write(f"tag={tag}\ncurrent={str(bool(current)).lower()}\n")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, default=Path("out"))
    cli.add_argument("--repo", required=True)
    cli.add_argument("--expected-version")
    cli.add_argument("--skip-current", action="store_true")
    cli.add_argument("--github-output", type=Path)
    try:
        build(cli.parse_args())
    except (RuntimeError, OSError, ValueError, KeyError, http.client.HTTPException, subprocess.SubprocessError) as error:
        sys.exit(str(error))
