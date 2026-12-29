# -*- coding: utf-8 -*-
"""GtaSub Linux updater (stdlib only).

Manifest format matches the Windows native updater (`latest.json`):
    {"version": "1.6.10", "notes": "...", "url": "https://.../GtaSub.tar.gz",
     "sha256": "...", "size": 123456}

The update is downloaded and staged under `<mod_dir>/.update/`, then applied
on the next sidecar start (before the worker launches). Existing user config
(`gtasub.ini`), logs and overlay files are never overwritten.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_FEED = "https://gallery.439999.asia/gtasub/native/linux/latest.json"
MAX_DOWNLOAD_BYTES = 800 * 1024 * 1024
UA = "GtaSub-Linux-Updater/1.0"


def read_version(mod_dir: Path) -> str:
    try:
        text = (Path(mod_dir) / "mod.toml").read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^\s*version\s*=\s*"([^"]+)"', text, re.M)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return "0.0.0"


def parse_version(v: str):
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))]
    return tuple(nums) if nums else (0,)


def _version_newer(remote: str, local: str) -> bool:
    a, b = parse_version(remote), parse_version(local)
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def _safe_extract(archive: Path, dest: Path):
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    name = archive.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                target = (dest / info.filename).resolve()
                if target != dest and dest not in target.parents:
                    raise ValueError(f"unsafe zip member: {info.filename}")
            zf.extractall(dest)
        return
    with tarfile.open(archive, "r:*") as tf:
        for m in tf.getmembers():
            target = (dest / m.name).resolve()
            if target != dest and dest not in target.parents:
                raise ValueError(f"unsafe tar member: {m.name}")
            if m.issym() or m.islnk():
                continue
        try:
            tf.extractall(dest, filter="data")
        except TypeError:
            tf.extractall(dest)


def _find_package_root(extract_dir: Path) -> Path | None:
    hits = sorted(extract_dir.rglob("mod.toml"), key=lambda p: len(p.parts))
    for hit in hits:
        root = hit.parent
        if (root / "libgtasub.so").is_file() or (root / "linux").is_dir():
            return root
    return hits[0].parent if hits else None


def _download(url: str, dst: Path, log) -> None:
    log(f"update: downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp, open(dst, "wb") as out:
        total = 0
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError("download too large")
            out.write(chunk)
        log(f"update: downloaded {total} bytes")


def check_for_update(mod_dir: Path, feed_url: str, log,
                     auto_download: bool = True, timeout: int = 20) -> dict:
    """Check the manifest; download + stage a newer package if auto_download."""
    mod_dir = Path(mod_dir).resolve()
    feed_url = (feed_url or "").strip() or DEFAULT_FEED
    current = read_version(mod_dir)
    req = urllib.request.Request(feed_url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(1024 * 1024)
        manifest = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        return {"status": "error", "message": f"检查更新失败：{exc}", "local": current}
    remote = str(manifest.get("version") or "").strip()
    if not remote:
        return {"status": "error", "message": "检查更新失败：更新清单缺少 version", "local": current}
    if not _version_newer(remote, current):
        return {"status": "latest", "message": f"当前已是最新版本 {current}", "local": current, "remote": remote}
    notes = str(manifest.get("notes") or "").strip()
    if not auto_download:
        return {"status": "available", "message": f"发现新版本 {remote}", "local": current, "remote": remote, "notes": notes}
    url = str(manifest.get("url") or "").strip()
    if not url:
        return {"status": "error", "message": f"发现新版本 {remote}，但清单缺少下载地址 url", "local": current, "remote": remote}

    update_dir = mod_dir / ".update"
    download_dir = update_dir / "download"
    extract_dir = update_dir / "extract"
    staged_dir = update_dir / "staged"
    try:
        shutil.rmtree(download_dir, ignore_errors=True)
        shutil.rmtree(extract_dir, ignore_errors=True)
        download_dir.mkdir(parents=True, exist_ok=True)
        ext = ".zip" if url.lower().split("?", 1)[0].endswith(".zip") else ".tar.gz"
        archive = download_dir / ("GtaSub-" + remote + ext)
        _download(url, archive, log)
        if manifest.get("size") is not None and int(manifest["size"]) > 0:
            actual = archive.stat().st_size
            if actual != int(manifest["size"]):
                raise ValueError(f"size mismatch: got {actual}, expected {manifest['size']}")
        want_sha = str(manifest.get("sha256") or "").strip().lower()
        if want_sha:
            h = hashlib.sha256()
            with open(archive, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            got_sha = h.hexdigest().lower()
            if got_sha != want_sha:
                raise ValueError(f"sha256 mismatch: got {got_sha}, expected {want_sha}")
        _safe_extract(archive, extract_dir)
        root = _find_package_root(extract_dir)
        if root is None:
            raise ValueError("压缩包里没找到 mod.toml")
        shutil.rmtree(staged_dir, ignore_errors=True)
        ignore = shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.log", "overlay", ".update", "AudioProbe.*",
            "sidecar.lock", "native-focus.state", "toast.queue", "update.check",
        )
        shutil.copytree(root, staged_dir, ignore=ignore)
        pending = {
            "version": remote,
            "notes": notes,
            "staged_at": time.time(),
            "url": url,
        }
        update_dir.mkdir(parents=True, exist_ok=True)
        tmp = update_dir / "pending.json.tmp"
        tmp.write_text(json.dumps(pending, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, update_dir / "pending.json")
        shutil.rmtree(download_dir, ignore_errors=True)
        shutil.rmtree(extract_dir, ignore_errors=True)
        log(f"update: staged {remote} under {staged_dir}")
        return {"status": "staged", "message": f"已下载新版本 {remote}，下次启动游戏自动生效", "local": current, "remote": remote, "notes": notes}
    except Exception as exc:
        log(f"update: failed: {exc}")
        shutil.rmtree(download_dir, ignore_errors=True)
        shutil.rmtree(extract_dir, ignore_errors=True)
        return {"status": "error", "message": f"更新下载失败：{exc}", "local": current, "remote": remote}


def _should_skip_rel(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return True
    if any(p in (".update", "overlay") for p in parts):
        return True
    name = parts[-1]
    if name in ("gtasub.ini", "sidecar.lock", "native-focus.state", "toast.queue", "update.check"):
        return True
    if fnmatch.fnmatch(name, "AudioProbe.*") or fnmatch.fnmatch(name, "*.log"):
        return True
    if "__pycache__" in parts or name.endswith(".pyc"):
        return True
    return False


def apply_pending(mod_dir: Path, log) -> str | None:
    """Apply a previously staged update. Returns the new version or None."""
    mod_dir = Path(mod_dir).resolve()
    update_dir = mod_dir / ".update"
    pending_path = update_dir / "pending.json"
    staged_dir = update_dir / "staged"
    if not pending_path.is_file() or not staged_dir.is_dir():
        return None
    try:
        data = json.loads(pending_path.read_text(encoding="utf-8"))
        version = str(data.get("version") or "").strip() or "unknown"
        log(f"update: applying staged {version}")
        count = 0
        for src in sorted(staged_dir.rglob("*")):
            if not src.is_file():
                continue
            rel = src.relative_to(staged_dir)
            if _should_skip_rel(rel):
                continue
            dst = mod_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".new")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            count += 1
        # keep executable bits on launcher/sidecar scripts
        for rel_exec in ("linux/gtasub_linux.py", "install.sh"):
            p = mod_dir / rel_exec
            if p.is_file():
                try:
                    p.chmod(p.stat().st_mode | 0o111)
                except Exception:
                    pass
        shutil.rmtree(staged_dir, ignore_errors=True)
        try:
            pending_path.unlink()
        except OSError:
            pass
        log(f"update: applied {count} files for {version}")
        return version
    except Exception as exc:
        log(f"update: apply failed: {exc}")
        return None
