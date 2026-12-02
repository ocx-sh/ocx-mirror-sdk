# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 The OCX Authors

"""``ocx-mirror-sbom-syft``: an `ocx-mirror` SBOM command built on a pinned syft.

Scans ``OCX_MIRROR_SBOM_CONTENT`` with syft, then adds what syft misses for
Python wheels: the lock's SHA-256 per installed wheel and the shared libraries
auditwheel / delocate bundle (``*.libs``, ``.dylibs``). The CycloneDX document
is written exclusively to ``OCX_MIRROR_SBOM_OUTPUT``.

``--report`` adds a measurement record. The mirror publishes only the output
document and discards anything else written beside it, so a bare ``--report``
prints the record as one JSON line on stdout, which the mirror shows on its own
stderr. ``--report PATH`` writes the same document, pretty-printed, to ``PATH``.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from ocx_mirror_sdk.errors import SbomCommandError

SYFT_VERSION = "1.57.2"
SYFT_PACKAGE = f"ocx.sh/anchore/syft:{SYFT_VERSION}_20261116"
VERSION_PROPERTY = "ocx-mirror-sdk:syft-version"

ENV_CONTENT = "OCX_MIRROR_SBOM_CONTENT"
ENV_OUTPUT = "OCX_MIRROR_SBOM_OUTPUT"
ENV_LOCK = "OCX_MIRROR_SBOM_LOCK"
ENV_PLATFORM = "OCX_MIRROR_SBOM_PLATFORM"

_LIB_DIRS = (".dylibs",)
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _normalize_version(version: str) -> str:
    # shortcut: PEP 440-lite (case, leading "v"); "1.0" != "1.0.0", upgrade to `packaging` if that bites.
    return version.strip().lower().removeprefix("v")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        raise SbomCommandError(f"cannot read {path}: {e}") from e


def _inside(path: Path, root: Path) -> bool:
    """A regular, non-symlink path that resolves inside ``root``."""
    return not path.is_symlink() and path.resolve().is_relative_to(root)


def _purl_key(purl: str) -> str:
    return purl.split("?", 1)[0].split("#", 1)[0].lower()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_lib_dir(name: str) -> bool:
    return name.endswith(".libs") or name in _LIB_DIRS


def _run_syft(content: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ocx-mirror-sbom-") as tmp:
        target = Path(tmp) / "syft.cdx.json"
        argv = [
            "ocx",
            "package",
            "exec",
            SYFT_PACKAGE,
            "--",
            "syft",
            "scan",
            f"dir:{content}",
            "-o",
            f"cyclonedx-json={target}",
        ]
        try:
            env = {**os.environ, "SYFT_CHECK_FOR_APP_UPDATE": "false"}
            proc = subprocess.run(argv, capture_output=True, text=True, check=False, env=env)
        except OSError as e:
            raise SbomCommandError(f"cannot run ocx: {e}") from e
        if proc.returncode != 0:
            lines = (proc.stderr or "").strip().splitlines()
            detail = lines[-1][:200] if lines else "no output"
            raise SbomCommandError(f"syft via ocx failed with exit {proc.returncode}: {detail}")
        try:
            doc = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SbomCommandError(f"unparsable syft output: {e}") from e
    if not isinstance(doc, dict):
        raise SbomCommandError("unparsable syft output: not a JSON object")
    return doc


def _lock_index(lock: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Lock packages by normalised name; refuses a lock whose shape is not PEP 751."""
    packages = lock.get("packages", [])
    if not isinstance(packages, list) or not all(isinstance(p, dict) for p in packages):
        raise SbomCommandError("malformed lock: packages must be a list of tables")
    index: dict[str, list[dict[str, Any]]] = {}
    for package in packages:
        name, version, wheels = package.get("name"), package.get("version"), package.get("wheels", [])
        if not isinstance(name, str) or not isinstance(version, (str, type(None))):
            raise SbomCommandError("malformed lock: package name and version must be strings")
        if not isinstance(wheels, list) or not all(isinstance(w, dict) for w in wheels):
            raise SbomCommandError(f"malformed lock: wheels of {name} must be a list of tables")
        if not all(isinstance(w.get("hashes", {}), dict) for w in wheels):
            raise SbomCommandError(f"malformed lock: wheel hashes of {name} must be tables")
        index.setdefault(_normalize(name), []).append(package)
    return index


def _wheel_file_name(wheel: dict[str, Any]) -> str:
    """PEP 751: ``name`` is optional; the file name then comes from ``url``, else ``path``."""
    name = wheel.get("name")
    if isinstance(name, str) and name:
        return name
    for key in ("url", "path"):
        value = wheel.get(key)
        if isinstance(value, str) and value:
            segment = urllib.parse.unquote(value if key == "path" else urllib.parse.urlsplit(value).path)
            return segment.rstrip("/").rsplit("/", 1)[-1]
    return ""


def _installed_wheels(content: Path, lock: dict[str, Any]) -> list[dict[str, Any]]:
    """Lock wheels that are installed in ``content``, with their dist-info."""
    index = _lock_index(lock)
    root = content.resolve()
    found = []
    seen: set[tuple[str, str]] = set()
    for wheel_file in sorted(content.rglob("*.dist-info/WHEEL")):
        info = wheel_file.parent
        if not _inside(wheel_file, root) or not _inside(info, root):
            continue
        name, _, version = info.name.removesuffix(".dist-info").rpartition("-")
        key = (_normalize(name), _normalize_version(version))
        package = next(
            (
                p
                for p in index.get(key[0], [])
                if p.get("version") is None or _normalize_version(p["version"]) == key[1]
            ),
            None,
        )
        if package is None or key in seen:
            continue
        wheels = package.get("wheels", [])
        tags = {
            line.split(":", 1)[1].strip() for line in _read_text(wheel_file).splitlines() if line.startswith("Tag:")
        }
        match = None
        for wheel in wheels:
            parts = _wheel_file_name(wheel).removesuffix(".whl").split("-")
            wheel_tags = (
                {
                    f"{py}-{abi}-{plat}"
                    for py in parts[-3].split(".")
                    for abi in parts[-2].split(".")
                    for plat in parts[-1].split(".")
                }
                if len(parts) >= 5
                else set()
            )
            if tags & wheel_tags:
                match = wheel
                break
        if match is None and len(wheels) == 1:
            match = wheels[0]
        if match is not None:
            seen.add(key)
            found.append({"name": key[0], "version": version, "wheel": match, "info": info})
    return found


def _record_libs(info: Path, content: Path) -> set[str]:
    record = info / "RECORD"
    if not record.is_file() or not _inside(record, content.resolve()):
        return set()
    libs = set()
    for line in _read_text(record).splitlines():
        rel = PurePosixPath(line.split(",", 1)[0])
        if not line or rel.is_absolute() or ".." in rel.parts:
            continue
        if any(_is_lib_dir(part) for part in rel.parts[:-1]):
            libs.add((info.parent / rel).relative_to(content).as_posix())
    return libs


def _lib_files(content: Path) -> dict[str, Path]:
    found = {}
    for path in sorted(content.rglob("*")):
        rel = path.relative_to(content)
        if path.is_file() and not path.is_symlink() and any(_is_lib_dir(part) for part in rel.parts[:-1]):
            found[rel.as_posix()] = path
    return found


def _sha(component: dict[str, Any]) -> str | None:
    for h in component.get("hashes", []):
        if str(h.get("alg", "")).upper().replace("-", "") == "SHA256":
            return str(h.get("content", "")).lower()
    return None


def enrich(doc: dict[str, Any], content: Path, lock: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Merge wheel hashes and bundled libraries into ``doc``; return per-wheel report rows."""
    components = doc.get("components")
    if not isinstance(components, list):
        components = doc["components"] = []
    by_purl = {_purl_key(c["purl"]): c for c in components if c.get("purl")}
    lib_files = _lib_files(content)
    syft_names = {c.get("name") for c in components}
    syft_shas = {s for c in components if (s := _sha(c))}
    listed_libs = {rel for rel, p in lib_files.items() if rel in syft_names or _sha256_file(p) in syft_shas}

    report = []
    for w in _installed_wheels(content, lock) if lock is not None else []:
        purl = f"pkg:pypi/{w['name']}@{urllib.parse.quote(w['version'], safe='')}"
        raw_sha = w["wheel"].get("hashes", {}).get("sha256")
        lock_sha = raw_sha.lower() if isinstance(raw_sha, str) and _SHA256_RE.fullmatch(raw_sha) else ""
        existing = by_purl.get(_purl_key(purl))
        listed = existing is not None
        if existing is None:
            component: dict[str, Any] = {"type": "library", "name": w["name"], "version": w["version"], "purl": purl}
            url = w["wheel"].get("url")
            if isinstance(url, str) and url:
                component["externalReferences"] = [{"type": "distribution", "url": url}]
            existing = component
            components.append(component)
            by_purl[_purl_key(purl)] = component
        hash_matches = False
        if lock_sha:
            current = _sha(existing)
            hash_matches = current == lock_sha
            if current is None:
                existing.setdefault("hashes", []).append({"alg": "SHA-256", "content": lock_sha})
        libs = _record_libs(w["info"], content)
        report.append(
            {
                "wheel": f"{w['name']}@{w['version']}",
                "syft_listed": listed,
                "syft_hash_matches_lock": hash_matches,
                "bundled_libs_found": len(libs),
                "bundled_libs_listed_by_syft": len(libs & listed_libs),
            }
        )

    for rel, path in lib_files.items():
        if rel not in listed_libs:
            components.append(
                {"type": "file", "name": rel, "hashes": [{"alg": "SHA-256", "content": _sha256_file(path)}]}
            )

    metadata = doc.get("metadata")
    if not isinstance(metadata, dict):
        metadata = doc["metadata"] = {}
    props = metadata.get("properties")
    if not isinstance(props, list):
        props = metadata["properties"] = []
    props[:] = [p for p in props if p.get("name") != VERSION_PROPERTY]
    props.append({"name": VERSION_PROPERTY, "value": SYFT_VERSION})
    return report


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SbomCommandError(f"required environment variable {name} is not set")
    return value


def _resolved(path: Path) -> Path:
    return path.parent.resolve() / path.name


def _write_exclusive(path: Path, text: str) -> None:
    """Publish ``text`` at ``path`` atomically: a temp file beside it, hard-linked into place."""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(text)
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(tmp, 0o666 & ~umask)
        os.link(tmp, path)
    except FileExistsError as e:
        raise SbomCommandError(f"file already exists: {path}") from e
    except OSError as e:
        raise SbomCommandError(f"cannot write {path}: {e}") from e
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def run(report: str | None) -> None:
    content = Path(_required_env(ENV_CONTENT))
    output = Path(_required_env(ENV_OUTPUT))
    report_path = Path(report) if report else None
    lock_env = os.environ.get(ENV_LOCK)
    root = content.resolve()
    for target in (output, report_path):
        if target is not None and _resolved(target).is_relative_to(root):
            raise SbomCommandError(f"refusing to write inside the content tree: {target}")
    for label, target in (("output", output), ("report", report_path)):
        if target is not None and (target.exists() or target.is_symlink()):
            raise SbomCommandError(f"{label} file already exists: {target}")
    lock = None
    if lock_env:
        try:
            lock = tomllib.loads(Path(lock_env).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SbomCommandError(f"cannot read lock {lock_env}: {e}") from e
    doc = _run_syft(content)
    record = {"platform": os.environ.get(ENV_PLATFORM), "wheels": enrich(doc, content, lock)}
    if report_path is not None:
        _write_exclusive(report_path, json.dumps(record, indent=2) + "\n")
    try:
        _write_exclusive(output, json.dumps(doc, indent=2) + "\n")
    except SbomCommandError:
        if report_path is not None:
            report_path.unlink(missing_ok=True)
        raise
    if report == "":
        print(json.dumps(record, separators=(",", ":")), flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ocx-mirror-sbom-syft", description=__doc__)
    parser.add_argument(
        "--report",
        nargs="?",
        const="",
        default=None,
        metavar="PATH",
        help="measurement record: one JSON line on stdout, or pretty-printed to PATH",
    )
    args = parser.parse_args(argv)
    try:
        run(args.report)
    except SbomCommandError as e:
        print(f"ocx-mirror-sbom-syft: {' '.join(str(e).split())}", file=sys.stderr)
        return 1
    except Exception as e:  # CLI boundary: a traceback must never reach the mirror's log
        print(f"ocx-mirror-sbom-syft: unexpected {type(e).__name__}: {' '.join(str(e).split())}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
