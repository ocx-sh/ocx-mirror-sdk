# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 The OCX Authors

"""Round-trip test: builder output must validate against the JSON Schema.

The schema lives at ``schemas/url-index.v1.json``, mirrored from
https://ocx.sh/schemas/url-index/v1.json. Run ``task codegen`` to refresh
both ``_schema.py`` and the snapshot used here.
"""

import io
import json
from pathlib import Path

import jsonschema
import pytest

from ocx_mirror_sdk import IndexAsset, IndexBuilder, SbomRef

SCHEMA_PATH = Path(__file__).parent.parent / "schemas" / "url-index.v1.json"


def _load_schema() -> dict:
    with SCHEMA_PATH.open(encoding="utf-8") as fp:
        return json.load(fp)


def test_empty_index_validates() -> None:
    builder = IndexBuilder()
    out = io.StringIO()
    builder.emit(file=out)

    data = json.loads(out.getvalue())
    jsonschema.validate(instance=data, schema=_load_schema())
    assert data == {"versions": {}}


def test_single_version_validates() -> None:
    builder = IndexBuilder()
    builder.add_version(
        "1.2.3",
        assets={"linux-amd64.tar.gz": "https://example.com/v1.2.3/linux-amd64.tar.gz"},
    )
    out = io.StringIO()
    builder.emit(file=out)

    data = json.loads(out.getvalue())
    jsonschema.validate(instance=data, schema=_load_schema())
    assert data["versions"]["1.2.3"]["prerelease"] is False
    assert data["versions"]["1.2.3"]["assets"]["linux-amd64.tar.gz"].startswith("https://")


def test_prerelease_flag_validates() -> None:
    builder = IndexBuilder()
    builder.add_version("2.0.0-rc1", assets={"any.zip": "https://example.com/rc.zip"}, prerelease=True)
    out = io.StringIO()
    builder.emit(file=out)

    data = json.loads(out.getvalue())
    jsonschema.validate(instance=data, schema=_load_schema())
    assert data["versions"]["2.0.0-rc1"]["prerelease"] is True


def test_invalid_payload_rejected() -> None:
    """Sanity check that the schema actually rejects malformed data."""
    bad = {"versions": {"1.0.0": {"prerelease": "not-a-bool", "assets": {}}}}
    try:
        jsonschema.validate(instance=bad, schema=_load_schema())
    except jsonschema.ValidationError:
        return
    raise AssertionError("schema accepted invalid prerelease type")


def _validate(builder: IndexBuilder) -> dict:
    out = io.StringIO()
    builder.emit(file=out)
    data = json.loads(out.getvalue())
    jsonschema.validate(instance=data, schema=_load_schema())
    return data


def test_sbom_at_version_and_asset_level_validates() -> None:
    sha = "b" * 64
    builder = IndexBuilder()
    builder.add_version(
        "1.0.0",
        assets={
            "plain": "https://x/plain",
            "rich": IndexAsset("https://x/rich", sha256=sha, sbom=SbomRef("https://x/rich.cdx.json", sha)),
            "str": IndexAsset("https://x/str", sbom="https://x/str.cdx.json"),
        },
        sbom=SbomRef("https://x/v.cdx.json", sha),
    )
    builder.add_version("2.0.0", assets={"a": "https://x/a"}, sbom="https://x/v2.cdx.json")

    data = _validate(builder)
    assert data["versions"]["1.0.0"]["sbom"]["sha256"] == sha
    assert data["versions"]["2.0.0"]["sbom"] == "https://x/v2.cdx.json"


def test_sbom_object_without_sha256_rejected() -> None:
    bad = {"versions": {"1.0.0": {"prerelease": False, "assets": {"a": "https://x/a"}, "sbom": {"url": "https://x/s"}}}}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=bad, schema=_load_schema())
