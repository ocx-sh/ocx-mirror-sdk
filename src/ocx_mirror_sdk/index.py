# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 The OCX Authors

"""Typed builder for url_index JSON, backed by schema-generated types."""

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TextIO

from ocx_mirror_sdk import _schema
from ocx_mirror_sdk._schema import RemoteIndex, RemoteVersionEntry
from ocx_mirror_sdk.errors import SchemaError

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def _check_url(url: str, field: str) -> None:
    if not url:
        raise SchemaError("url must not be empty", field=field)


def _check_sha256(sha256: str | None, field: str) -> None:
    if sha256 is not None and not _SHA256.fullmatch(sha256):
        raise SchemaError("sha256 must be 64 hex characters", field=field)


@dataclass(frozen=True, slots=True)
class SbomRef:
    """Reference to an SBOM document: a URL, optionally with its SHA-256."""

    url: str
    sha256: str | None = None

    def __post_init__(self) -> None:
        _check_url(self.url, "sbom.url")
        _check_sha256(self.sha256, "sbom.sha256")


@dataclass(frozen=True, slots=True)
class IndexAsset:
    """A url-index asset with optional integrity hash and SBOM reference."""

    url: str
    sha256: str | None = None
    sbom: SbomRef | str | None = None

    def __post_init__(self) -> None:
        _check_url(self.url, "asset.url")
        _check_sha256(self.sha256, "asset.sha256")
        if isinstance(self.sbom, str):
            _check_url(self.sbom, "asset.sbom")


def _sbom(ref: SbomRef | str | None) -> _schema.SbomRef | None:
    # The string form is emitted whenever no sha256 is set.
    if isinstance(ref, SbomRef):
        return _schema.SbomRef1(url=ref.url, sha256=ref.sha256) if ref.sha256 else ref.url
    if ref is not None:
        _check_url(ref, "sbom")
    return ref


def _asset(asset: str | IndexAsset) -> _schema.IndexAsset:
    if isinstance(asset, str):
        _check_url(asset, "asset.url")
        return asset
    sbom = _sbom(asset.sbom)
    if asset.sha256 is None and sbom is None:
        return asset.url
    return _schema.IndexAsset1(url=asset.url, sha256=asset.sha256, sbom=sbom)


def _dump(value: object) -> object:
    if isinstance(value, _schema.SbomRef1):
        return {"url": value.url, "sha256": value.sha256}
    if isinstance(value, _schema.IndexAsset1):
        out: dict[str, object] = {"url": value.url}
        if value.sha256 is not None:
            out["sha256"] = value.sha256
        if value.sbom is not None:
            out["sbom"] = _dump(value.sbom)
        return out
    return value


class IndexBuilder:
    """Build a url_index JSON document with type-safe version entries."""

    def __init__(self) -> None:
        self._versions: dict[str, RemoteVersionEntry] = {}

    def add_version(
        self,
        version: str,
        *,
        assets: Mapping[str, str | IndexAsset],
        prerelease: bool = False,
        sbom: SbomRef | str | None = None,
    ) -> None:
        """Add a version with its assets.

        Args:
            version: Semver version string (e.g., "22.15.0").
            assets: Map of asset filename to download URL or :class:`IndexAsset`.
            prerelease: Whether this is a pre-release.
            sbom: Version-level SBOM reference (URL or :class:`SbomRef`).

        Raises:
            SchemaError: An empty URL or a malformed sha256.
        """
        if not assets:
            return
        self._versions[version] = RemoteVersionEntry(
            assets={name: _asset(a) for name, a in assets.items()},
            prerelease=prerelease,
            sbom=_sbom(sbom),
        )

    def __len__(self) -> int:
        return len(self._versions)

    def build(self) -> RemoteIndex:
        """Return the constructed :class:`RemoteIndex`.

        The returned object holds a snapshot copy of the builder's state.
        Mutating the builder after :meth:`build` does not affect previously
        returned indexes, and vice versa.
        """
        return RemoteIndex(versions=dict(self._versions))

    def emit(self, file: TextIO = sys.stdout) -> None:
        """Serialize to JSON and write to the given file (default: stdout)."""
        index = self.build()
        versions: dict[str, dict[str, object]] = {}
        for ver, entry in index.versions.items():
            doc: dict[str, object] = {
                "prerelease": entry.prerelease,
                "assets": {name: _dump(a) for name, a in entry.assets.items()},
            }
            if entry.sbom is not None:
                doc["sbom"] = _dump(entry.sbom)
            versions[ver] = doc
        json.dump({"versions": versions}, file, indent=2)
        file.write("\n")
