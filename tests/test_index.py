# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 The OCX Authors

import io
import json

import pytest

from ocx_mirror_sdk import IndexAsset, IndexBuilder, OcxMirrorError, SbomRef, SchemaError


def test_add_version():
    builder = IndexBuilder()
    builder.add_version(
        "1.0.0",
        assets={"tool-linux.tar.gz": "https://example.com/tool-linux.tar.gz"},
    )

    index = builder.build()
    assert "1.0.0" in index.versions
    assert index.versions["1.0.0"].prerelease is False
    assert len(index.versions["1.0.0"].assets) == 1


def test_add_prerelease():
    builder = IndexBuilder()
    builder.add_version(
        "2.0.0-rc1",
        assets={"tool.tar.gz": "https://example.com/tool.tar.gz"},
        prerelease=True,
    )

    index = builder.build()
    assert index.versions["2.0.0-rc1"].prerelease is True


def test_skip_empty_assets():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={})

    index = builder.build()
    assert len(index.versions) == 0


def test_emit_json():
    builder = IndexBuilder()
    builder.add_version(
        "1.0.0",
        assets={"tool-linux.tar.gz": "https://example.com/tool-linux.tar.gz"},
    )

    output = io.StringIO()
    builder.emit(file=output)

    data = json.loads(output.getvalue())
    assert "versions" in data
    assert "1.0.0" in data["versions"]
    assert data["versions"]["1.0.0"]["prerelease"] is False
    assert "tool-linux.tar.gz" in data["versions"]["1.0.0"]["assets"]


def test_multiple_versions():
    builder = IndexBuilder()
    builder.add_version(
        "1.0.0",
        assets={"tool-1.tar.gz": "https://example.com/tool-1.tar.gz"},
    )
    builder.add_version(
        "2.0.0",
        assets={"tool-2.tar.gz": "https://example.com/tool-2.tar.gz"},
    )

    index = builder.build()
    assert len(index.versions) == 2


def test_build_returns_snapshot_decoupled_from_builder():
    """Mutating the builder after ``build()`` must not affect the returned index."""
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a.tgz": "https://x/a"})

    index = builder.build()
    builder.add_version("2.0.0", assets={"b.tgz": "https://x/b"})

    assert set(index.versions) == {"1.0.0"}, "builder mutation leaked into returned index"


# --- SBOM references and rich assets -------------------------------------

_SHA = "a" * 64


def _emit(builder: IndexBuilder) -> dict:
    out = io.StringIO()
    builder.emit(file=out)
    assert out.getvalue().endswith("}\n")
    return json.loads(out.getvalue())["versions"]["1.0.0"]


def test_emit_plain_string_asset_unchanged():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a.tgz": "https://x/a"})

    assert _emit(builder) == {"prerelease": False, "assets": {"a.tgz": "https://x/a"}}


def test_emit_url_only_index_asset_is_string():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a.tgz": IndexAsset("https://x/a")})

    assert _emit(builder)["assets"]["a.tgz"] == "https://x/a"


def test_emit_asset_with_sha256():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a.tgz": IndexAsset("https://x/a", sha256=_SHA.upper())})

    assert _emit(builder)["assets"]["a.tgz"] == {"url": "https://x/a", "sha256": _SHA.upper()}


def test_emit_asset_with_sbom_string():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a.tgz": IndexAsset("https://x/a", sbom="https://x/a.cdx.json")})

    assert _emit(builder)["assets"]["a.tgz"] == {"url": "https://x/a", "sbom": "https://x/a.cdx.json"}


def test_emit_asset_with_sbom_object():
    builder = IndexBuilder()
    sbom = SbomRef("https://x/a.cdx.json", sha256=_SHA)
    builder.add_version("1.0.0", assets={"a.tgz": IndexAsset("https://x/a", sbom=sbom)})

    assert _emit(builder)["assets"]["a.tgz"]["sbom"] == {"url": "https://x/a.cdx.json", "sha256": _SHA}


def test_emit_version_sbom_string_and_object():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a": "https://x/a"}, sbom="https://x/v.cdx.json")
    assert _emit(builder)["sbom"] == "https://x/v.cdx.json"

    builder.add_version("1.0.0", assets={"a": "https://x/a"}, sbom=SbomRef("https://x/v.cdx.json", _SHA))
    assert _emit(builder)["sbom"] == {"url": "https://x/v.cdx.json", "sha256": _SHA}


def test_emit_sbom_ref_without_sha256_is_string():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a": "https://x/a"}, sbom=SbomRef("https://x/v.cdx.json"))

    assert _emit(builder)["sbom"] == "https://x/v.cdx.json"


def test_emit_omits_sbom_when_unset():
    builder = IndexBuilder()
    builder.add_version("1.0.0", assets={"a": "https://x/a"})

    assert "sbom" not in _emit(builder)


@pytest.mark.parametrize(
    "make",
    [
        lambda: IndexAsset(""),
        lambda: IndexAsset("https://x/a", sha256="abc"),
        lambda: IndexAsset("https://x/a", sha256="g" * 64),
        lambda: IndexAsset("https://x/a", sbom=""),
        lambda: SbomRef(""),
        lambda: SbomRef("https://x/s", sha256="short"),
    ],
)
def test_construction_rejects_bad_values(make):
    with pytest.raises(SchemaError):
        make()


def test_add_version_rejects_empty_sbom_string():
    with pytest.raises(OcxMirrorError):
        IndexBuilder().add_version("1.0.0", assets={"a": "https://x/a"}, sbom="")


def test_add_version_rejects_empty_plain_asset_url():
    with pytest.raises(SchemaError):
        IndexBuilder().add_version("1.0.0", assets={"a": ""})
