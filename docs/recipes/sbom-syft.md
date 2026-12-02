# SBOM with syft

`ocx-mirror-sbom-syft` is a console script that `ocx-mirror` runs as its
`sbom:` command. It writes a CycloneDX SBOM for the package content.
See the [`sbom:` reference](https://github.com/ocx-sh/ocx-mirror/blob/main/docs/reference/mirror-yml.md#sbom)
for the block itself.

## What it does

1. Runs the pinned `ocx.sh/anchore/syft:1.57.2_20261116` through `ocx package exec`.
2. Adds every installed wheel of `OCX_MIRROR_SBOM_LOCK`, with its hash from the lock. A wheel whose lock entry has no hash is added without one. Symlinked `WHEEL` and `RECORD` files, and dist-info directories outside the content root, are ignored.
3. Adds every regular file (no symlinks) under a `*.libs` or `.dylibs` directory with its SHA-256, unless syft listed it.
4. Sets the metadata property `ocx-mirror-sdk:syft-version`.

The helper writes only `OCX_MIRROR_SBOM_OUTPUT` and, with `--report PATH`, that report file. Both are written atomically and never overwrite an existing file. The command fails if either path exists or lies inside the content directory. The mirror publishes only the output document and discards anything else written beside it, so a bare `--report` prints on stdout instead.

## Environment

`ocx-mirror` sets these variables.

| Variable | Meaning |
|---|---|
| `OCX_MIRROR_SBOM_CONTENT` | Directory with the package content to scan. |
| `OCX_MIRROR_SBOM_OUTPUT` | File the SBOM is written to. |
| `OCX_MIRROR_SBOM_PACKAGE` | Package being mirrored. |
| `OCX_MIRROR_SBOM_VERSION` | Version being mirrored. |
| `OCX_MIRROR_SBOM_PLATFORM` | Platform being mirrored. |
| `OCX_MIRROR_SBOM_LOCK` | PEP 751 lock file. Set for PyPI sources only. |

Without `OCX_MIRROR_SBOM_LOCK`, the wheel step is skipped.

## `mirror.yml`

While the SDK is unreleased, run it from Git:

```yaml
sbom:
  command: ["uvx", "--from", "git+https://github.com/ocx-sh/ocx-mirror-sdk@<commit-sha>", "ocx-mirror-sbom-syft"]
```

Pin a full commit SHA. The command runs code fetched at run time.

## Measurement record

`--report [PATH]` emits a JSON record: `{"platform": ..., "wheels": [...]}`, where `platform` is
`OCX_MIRROR_SBOM_PLATFORM` or `null`. Without `PATH`, the record is one compact JSON line on stdout,
printed after the SBOM was written. `ocx-mirror` shows the command's stdout on its own stderr, so the
line lands in the job log; nothing else is ever printed on stdout. With `PATH`, the same record is
written there, pretty-printed (a path the mirror does not publish is lost with its staging directory,
so use it for local runs). One row per installed wheel under `wheels`:

| Field | Meaning |
|---|---|
| `wheel` | `name@version`. |
| `syft_listed` | Syft listed the wheel. |
| `syft_hash_matches_lock` | The hash syft reported equals the lock hash. |
| `bundled_libs_found` | Bundled libraries named in the wheel's `RECORD`. |
| `bundled_libs_listed_by_syft` | Those that syft listed. |

## Exit behavior

Exit `0` on success. On failure the command exits non-zero and prints one line
starting `ocx-mirror-sbom-syft:` to stderr. The failure is a
[`SbomCommandError`](../api/errors.md).
