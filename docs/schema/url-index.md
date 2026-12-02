# `url_index` v1

Canonical JSON Schema: <https://ocx.sh/schemas/url-index/v1.json>.

## Example

```json
{
  "versions": {
    "0.10.0": {
      "prerelease": false,
      "assets": {
        "shellcheck-v0.10.0.linux.x86_64.tar.xz": "https://github.com/koalaman/shellcheck/releases/download/v0.10.0/shellcheck-v0.10.0.linux.x86_64.tar.xz"
      }
    }
  }
}
```

## Fields

### Top level

| Field | Type | Required | Notes |
|---|---|---|---|
| `versions` | object | yes | Map of version-string → version entry. Keys are arbitrary strings; consumers compare them lexicographically or with semver, not as numbers. |

### Version entry

| Field | Type | Required | Default | Notes |
|---|---|---|---|---|
| `prerelease` | bool | no | `false` | Hint for downstream consumers. The `ocx-mirror` binary may skip prereleases by default. |
| `assets` | object | yes | — | Map of asset filename → download URL string or asset object. The filename becomes the OCI artifact tag — don't rename between runs. |
| `sbom` | SBOM reference | no | — | Default SBOM for every platform whose asset carries no `sbom` of its own. |

### Asset object

An asset is either a URL string or an object. Only `url` is required.

| Field | Type | Required | Notes |
|---|---|---|---|
| `url` | string | yes | Download URL. |
| `sha256` | string | no | 64 hex characters, integrity hash of the asset. |
| `sbom` | SBOM reference | no | Overrides the version-level `sbom` for the platform this asset serves. |

### SBOM reference

An SBOM reference is a URL string or an object `{url, sha256}`.
The `sha256` field is required in the object form.

```json
{
  "versions": {
    "1.2.0": {
      "sbom": "https://example.com/sbom/1.2.0.cdx.json",
      "assets": {
        "tool-linux-x86_64.tar.gz": {
          "url": "https://example.com/tool-linux-x86_64.tar.gz",
          "sbom": {"url": "https://example.com/sbom/linux.cdx.json", "sha256": "<64 hex characters>"}
        },
        "tool-macos-arm64.tar.gz": "https://example.com/tool-macos-arm64.tar.gz"
      }
    }
  }
}
```

Documents without `sbom` stay valid. The fields are additive: the format is still
url-index v1 with the same `$id`.

## SDK round-trip

`IndexBuilder.emit()` produces JSON that validates against this schema.
The test suite verifies the round trip:

```bash
ocx exec -- task test  # tests/test_schema.py validates IndexBuilder output
```

## Versioning

- **v1** (current): forward-additive. New optional fields may appear.
- **v2**: when the upstream Rust crate cuts v2, this SDK ships a new
  major version. Within v1, generators remain compatible.
