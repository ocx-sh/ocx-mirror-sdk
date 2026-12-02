# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 The OCX Authors

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from ocx_mirror_sdk.sbom import syft

LIB_BYTES = b"shared-object"
LIB_SHA = hashlib.sha256(LIB_BYTES).hexdigest()
WHEEL_SHA = "c" * 64
PURL = "pkg:pypi/numpy@2.1.0"
LOCK = f"""
lock-version = "1.0"
[[packages]]
name = "NumPy"
version = "2.1.0"
[[packages.wheels]]
name = "numpy-2.1.0-cp313-cp313-manylinux_2_28_x86_64.whl"
url = "https://files.example/numpy-linux.whl"
hashes = {{ sha256 = "{WHEEL_SHA}" }}
[[packages.wheels]]
name = "numpy-2.1.0-cp313-cp313-macosx_14_0_arm64.whl"
url = "https://files.example/numpy-mac.whl"
hashes = {{ sha256 = "{"d" * 64}" }}
"""


def _syft_doc(*, purl: bool = False, purl_hash: bool = False, lib: bool = False) -> dict:
    components: list[dict] = [{"type": "library", "name": "other", "purl": "pkg:pypi/other@1"}]
    if purl:
        c: dict = {"type": "library", "name": "numpy", "version": "2.1.0", "purl": PURL}
        if purl_hash:
            c["hashes"] = [{"alg": "SHA-256", "content": WHEEL_SHA}]
        components.append(c)
    if lib:
        components.append(
            {"type": "file", "name": "numpy.libs/libx.so", "hashes": [{"alg": "SHA-256", "content": LIB_SHA}]}
        )
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "components": components}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Content tree, lock, fake ocx on PATH and the command environment."""
    content = tmp_path / "content"
    site = content / "lib"
    (site / "numpy-2.1.0.dist-info").mkdir(parents=True)
    (site / "numpy-2.1.0.dist-info" / "WHEEL").write_text(
        "Wheel-Version: 1.0\nTag: cp313-cp313-manylinux_2_28_x86_64\n"
    )
    (site / "numpy-2.1.0.dist-info" / "RECORD").write_text("numpy.libs/libx.so,sha256=x,1\nnumpy/__init__.py,,\n")
    (site / "numpy.libs").mkdir()
    (site / "numpy.libs" / "libx.so").write_bytes(LIB_BYTES)
    lock = tmp_path / "pylock.toml"
    lock.write_text(LOCK)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv(syft.ENV_CONTENT, str(content))
    monkeypatch.setenv(syft.ENV_OUTPUT, str(out_dir / "linux-amd64.cdx.json"))
    monkeypatch.setenv(syft.ENV_LOCK, str(lock))
    monkeypatch.setenv("OCX_MIRROR_SBOM_PLATFORM", "linux/amd64")
    return type(
        "Env", (), {"bin": bin_dir, "tmp": tmp_path, "out": out_dir / "linux-amd64.cdx.json", "content": content}
    )


def _fake_ocx(env, doc: dict | None = None, *, exit_code: int = 0, raw: str | None = None, stderr: str = "") -> Path:
    payload = raw if raw is not None else json.dumps(doc)
    args_file = env.tmp / "argv.json"
    script = env.bin / "ocx"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"open({str(args_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"open({str(env.tmp / 'env.json')!r}, 'w').write(json.dumps(dict(os.environ)))\n"
        f"sys.stderr.write({stderr!r})\n"
        "target = [a for a in sys.argv if a.startswith('cyclonedx-json=')][0].split('=', 1)[1]\n"
        f"if {exit_code} == 0:\n    open(target, 'w').write({payload!r})\n"
        f"sys.exit({exit_code})\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return args_file


def _out(env) -> dict:
    return json.loads(env.out.read_text())


def test_success_adds_wheel_hash_libs_and_property(env, capsys):
    argv_file = _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    argv = json.loads(argv_file.read_text())
    assert argv[:5] == ["package", "exec", syft.SYFT_PACKAGE, "--", "syft"]
    assert argv[5:8] == ["scan", f"dir:{env.content}", "-o"]
    assert argv[8].startswith("cyclonedx-json=") and str(env.content) not in argv[8].split("=", 1)[1]
    doc = _out(env)
    wheel = next(c for c in doc["components"] if c.get("purl") == PURL)
    assert wheel["hashes"] == [{"alg": "SHA-256", "content": WHEEL_SHA}]
    assert wheel["externalReferences"] == [{"type": "distribution", "url": "https://files.example/numpy-linux.whl"}]
    lib = next(c for c in doc["components"] if c["type"] == "file")
    assert lib == {"type": "file", "name": "lib/numpy.libs/libx.so", "hashes": [{"alg": "SHA-256", "content": LIB_SHA}]}
    props = doc["metadata"]["properties"]
    assert {"name": "ocx-mirror-sdk:syft-version", "value": "1.57.2"} in props
    assert not any(p["name"].startswith("ocx-mirror:") for p in props)
    assert doc["bomFormat"] == "CycloneDX" and doc["specVersion"] == "1.6"
    assert capsys.readouterr().err == ""


def test_existing_purl_gets_hash_without_duplicate(env):
    _fake_ocx(env, _syft_doc(purl=True))

    assert syft.main([]) == 0

    matches = [c for c in _out(env)["components"] if c.get("purl") == PURL]
    assert len(matches) == 1
    assert matches[0]["hashes"] == [{"alg": "SHA-256", "content": WHEEL_SHA}]


def test_syft_listed_purl_with_hash_and_lib_not_duplicated(env):
    # syft lists the lib under its content-relative path
    doc = _syft_doc(purl=True, purl_hash=True)
    doc["components"].append({"type": "file", "name": "lib/numpy.libs/libx.so"})
    _fake_ocx(env, doc)

    assert syft.main([]) == 0

    comps = _out(env)["components"]
    assert len([c for c in comps if c.get("purl") == PURL]) == 1
    assert len([c for c in comps if c["type"] == "file"]) == 1


def test_lib_listed_by_hash_only_is_not_duplicated(env):
    doc = _syft_doc(lib=True)
    _fake_ocx(env, doc)

    assert syft.main([]) == 0

    assert len([c for c in _out(env)["components"] if c["type"] == "file"]) == 1


def test_non_pypi_has_no_wheels_but_libs_and_property(env, monkeypatch):
    monkeypatch.delenv(syft.ENV_LOCK)
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    comps = _out(env)["components"]
    assert [c["name"] for c in comps if c["type"] == "library"] == ["other"]
    assert any(c["type"] == "file" for c in comps)
    assert _out(env)["metadata"]["properties"][-1]["name"] == "ocx-mirror-sdk:syft-version"


def test_wheel_not_installed_is_not_added(env):
    (env.content / "lib" / "numpy-2.1.0.dist-info" / "WHEEL").write_text("Tag: cp313-cp313-win_amd64\n")
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert not any(c.get("purl") == PURL for c in _out(env)["components"])


def test_single_lock_wheel_needs_no_tag_match(env):
    lock = env.tmp / "pylock.toml"
    head, first, _second = LOCK.split("[[packages.wheels]]")
    lock.write_text(head + "[[packages.wheels]]" + first.replace("manylinux_2_28_x86_64", "win_amd64"))
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert any(c.get("purl") == PURL for c in _out(env)["components"])


def test_url_only_lock_wheels_match_by_url_file_name(env):
    lock = env.tmp / "pylock.toml"
    lock.write_text(
        LOCK.replace(
            'name = "numpy-2.1.0-cp313-cp313-manylinux_2_28_x86_64.whl"\nurl = "https://files.example/numpy-linux.whl"',
            'url = "https://files.example/p/numpy-2.1.0-cp313-cp313-manylinux_2_28_x86_64.whl"',
        ).replace(
            'name = "numpy-2.1.0-cp313-cp313-macosx_14_0_arm64.whl"\nurl = "https://files.example/numpy-mac.whl"',
            'url = "https://files.example/p/numpy-2.1.0-cp313-cp313-macosx_14_0_arm64.whl"',
        )
    )
    assert 'name = "numpy-2.1.0-' not in lock.read_text().split("[[packages.wheels]]", 1)[1]
    _fake_ocx(env, _syft_doc(purl=True))

    assert syft.main([]) == 0

    wheel = next(c for c in _out(env)["components"] if c.get("purl") == PURL)
    assert wheel["hashes"] == [{"alg": "SHA-256", "content": WHEEL_SHA}]


ROW = {
    "wheel": "numpy@2.1.0",
    "syft_listed": True,
    "syft_hash_matches_lock": False,
    "bundled_libs_found": 1,
    "bundled_libs_listed_by_syft": 0,
}


def test_report_file_form_carries_platform_and_rows(env):
    _fake_ocx(env, _syft_doc(purl=True))

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    assert json.loads((env.tmp / "report.json").read_text()) == {"platform": "linux/amd64", "wheels": [ROW]}


def test_bare_report_prints_one_json_line_and_writes_nothing_beside_the_output(env, capsys, monkeypatch):
    """The runner publishes only the output document and discards its staging directory."""
    _fake_ocx(env, _syft_doc(purl=True))
    staging = env.tmp / "staging"
    staging.mkdir()
    monkeypatch.setenv(syft.ENV_OUTPUT, str(staging / "output.cdx.json"))

    assert syft.main(["--report"]) == 0

    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert len(lines) == 1 and captured.err == ""
    assert json.loads(lines[0]) == {"platform": "linux/amd64", "wheels": [ROW]}
    assert [p.name for p in staging.iterdir()] == ["output.cdx.json"]


def test_bare_report_platform_is_null_when_unset(env, capsys, monkeypatch):
    _fake_ocx(env, _syft_doc())
    monkeypatch.delenv("OCX_MIRROR_SBOM_PLATFORM")

    assert syft.main(["--report"]) == 0

    assert json.loads(capsys.readouterr().out)["platform"] is None


def test_bare_report_is_not_printed_when_the_output_write_fails(env, capsys):
    _fake_ocx(env, _syft_doc())
    env.out.write_text("taken")

    assert syft.main(["--report"]) == 1

    assert capsys.readouterr().out == ""


def test_no_report_prints_nothing_on_stdout(env, capsys):
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert capsys.readouterr().out == ""


def test_report_explicit_relative_path_and_syft_hash_match(env, monkeypatch):
    _fake_ocx(env, _syft_doc(purl=True, purl_hash=True, lib=True))
    monkeypatch.chdir(env.tmp)

    assert syft.main(["--report", "r.json"]) == 0

    row = json.loads((env.tmp / "r.json").read_text())["wheels"][0]
    assert row["syft_hash_matches_lock"] is True
    assert row["bundled_libs_listed_by_syft"] == 1


def test_no_report_by_default(env):
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert [p.name for p in env.out.parent.iterdir()] == ["linux-amd64.cdx.json"]


@pytest.mark.parametrize("missing", [syft.ENV_CONTENT, syft.ENV_OUTPUT])
def test_missing_required_variable(env, monkeypatch, capsys, missing):
    monkeypatch.delenv(missing)

    assert syft.main([]) == 1

    err = capsys.readouterr().err
    assert err.count("\n") == 1 and missing in err


def test_ocx_not_found(env, capsys):
    assert syft.main([]) == 1

    assert capsys.readouterr().err.count("\n") == 1


def test_syft_failure_single_line(env, capsys):
    _fake_ocx(env, exit_code=3, stderr="boom\nsecond line\nlast line\n")

    assert syft.main([]) == 1

    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "exit 3" in err and "last line" in err
    assert not env.out.exists()


def test_unparsable_syft_output(env, capsys):
    _fake_ocx(env, raw="not json{")

    assert syft.main([]) == 1

    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "unparsable" in err
    assert not env.out.exists()


def test_output_already_exists(env, capsys):
    argv_file = _fake_ocx(env, _syft_doc())
    env.out.write_text("keep")

    assert syft.main([]) == 1

    assert capsys.readouterr().err.count("\n") == 1
    assert env.out.read_text() == "keep"
    assert not argv_file.exists()


def _tree_snapshot(root: Path) -> dict[str, bytes | str]:
    return {
        p.relative_to(root).as_posix(): (os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else "dir")
        for p in sorted(root.rglob("*"))
    }


def _files(doc: dict) -> list[str]:
    return [c["name"] for c in doc["components"] if c["type"] == "file"]


def _one_line_failure(capsys) -> str:
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "Traceback" not in err and err.startswith("ocx-mirror-sbom-syft:")
    return err


def test_lock_wheel_without_hash_is_added_without_hashes(env):
    lock = env.tmp / "pylock.toml"
    lock.write_text(LOCK.replace(f'hashes = {{ sha256 = "{WHEEL_SHA}" }}\n', ""))
    _fake_ocx(env, _syft_doc())

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    wheel = next(c for c in _out(env)["components"] if c.get("purl") == PURL)
    assert "hashes" not in wheel
    row = json.loads((env.tmp / "report.json").read_text())["wheels"][0]
    assert row["syft_hash_matches_lock"] is False


def test_record_absolute_and_dotdot_lines_are_skipped(env):
    record = env.content / "lib" / "numpy-2.1.0.dist-info" / "RECORD"
    record.write_text("/etc/numpy.libs/libx.so,,\n../../numpy.libs/libx.so,,\n\nnumpy.libs/libx.so,sha256=x,1\n")
    _fake_ocx(env, _syft_doc(purl=True))

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    row = json.loads((env.tmp / "report.json").read_text())["wheels"][0]
    assert row["bundled_libs_found"] == 1


def test_record_keys_match_lib_files_keys(env):
    doc = _syft_doc(purl=True)
    doc["components"].append({"type": "file", "name": "lib/numpy.libs/libx.so"})
    _fake_ocx(env, doc)

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    row = json.loads((env.tmp / "report.json").read_text())["wheels"][0]
    assert row["bundled_libs_listed_by_syft"] == 1


@pytest.mark.parametrize(
    "lock_text",
    [
        'packages = "x"\n',
        "packages = [1]\n",
        '[[packages]]\nname = "numpy"\nwheels = "x"\n',
        '[[packages]]\nname = "numpy"\nwheels = [1]\n',
        '[[packages]]\nname = "numpy"\n[[packages.wheels]]\nname = "numpy-2.1.0-py3-none-any.whl"\nhashes = "x"\n',
        "[[packages]]\nname = 5\n",
        "not = [toml",
    ],
)
def test_malformed_lock_fails_with_one_line(env, capsys, lock_text):
    (env.tmp / "pylock.toml").write_text(lock_text)
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 1

    _one_line_failure(capsys)
    assert not env.out.exists()


def test_non_utf8_wheel_file_fails_with_one_line(env, capsys):
    (env.content / "lib" / "numpy-2.1.0.dist-info" / "WHEEL").write_bytes(b"\xff\xfe\x00bad")
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 1

    _one_line_failure(capsys)


def test_non_utf8_record_fails_with_one_line(env, capsys):
    (env.content / "lib" / "numpy-2.1.0.dist-info" / "RECORD").write_bytes(b"\xff\xfe\x00bad")
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 1

    _one_line_failure(capsys)


def test_unexpected_exception_becomes_one_line(env, capsys, monkeypatch):
    def boom(_report):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(syft, "run", boom)

    assert syft.main([]) == 1

    assert "kaboom" in _one_line_failure(capsys)


def test_two_dist_info_dirs_same_wheel_yield_one_component(env):
    other = env.content / "other" / "numpy-2.1.0.dist-info"
    other.mkdir(parents=True)
    (other / "WHEEL").write_text("Tag: cp313-cp313-manylinux_2_28_x86_64\n")
    _fake_ocx(env, _syft_doc())

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    assert len([c for c in _out(env)["components"] if c.get("purl") == PURL]) == 1
    assert len(json.loads((env.tmp / "report.json").read_text())["wheels"]) == 1


def test_lock_keyed_by_name_and_version(env):
    lock = env.tmp / "pylock.toml"
    lock.write_text(
        LOCK
        + '[[packages]]\nname = "numpy"\nversion = "1.0.0"\n'
        + '[[packages.wheels]]\nname = "numpy-1.0.0-py3-none-any.whl"\n'
        + f'hashes = {{ sha256 = "{"e" * 64}" }}\n'
    )
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    wheel = next(c for c in _out(env)["components"] if c.get("purl") == PURL)
    assert wheel["hashes"] == [{"alg": "SHA-256", "content": WHEEL_SHA}]


def test_version_compare_ignores_case_and_leading_v(env):
    lock = env.tmp / "pylock.toml"
    lock.write_text(LOCK.replace('version = "2.1.0"', 'version = "V2.1.0"'))
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert any(c.get("purl") == PURL for c in _out(env)["components"])


def test_purl_version_is_percent_encoded(env):
    info = env.content / "lib" / "numpy-2.1.0.dist-info"
    info.rename(info.with_name("numpy-2.1.0+local.dist-info"))
    (env.tmp / "pylock.toml").write_text(LOCK.replace('version = "2.1.0"', 'version = "2.1.0+local"'))
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert any(c.get("purl") == "pkg:pypi/numpy@2.1.0%2Blocal" for c in _out(env)["components"])


def test_symlink_in_libs_dir_is_not_added(env):
    libs = env.content / "lib" / "numpy.libs"
    (libs / "link.so").symlink_to(libs / "libx.so")
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert _files(_out(env)) == ["lib/numpy.libs/libx.so"]


def test_dylibs_directory_files_are_added(env):
    dy = env.content / "lib" / "numpy" / ".dylibs"
    dy.mkdir(parents=True)
    (dy / "liby.dylib").write_bytes(b"y")
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert "lib/numpy/.dylibs/liby.dylib" in _files(_out(env))


def test_symlinked_wheel_file_is_skipped(env):
    info = env.content / "lib" / "numpy-2.1.0.dist-info"
    real = env.tmp / "outside-WHEEL"
    real.write_text("Tag: cp313-cp313-manylinux_2_28_x86_64\n")
    (info / "WHEEL").unlink()
    (info / "WHEEL").symlink_to(real)
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    assert not any(c.get("purl") == PURL for c in _out(env)["components"])


def test_symlinked_record_is_not_read(env):
    info = env.content / "lib" / "numpy-2.1.0.dist-info"
    real = env.tmp / "outside-RECORD"
    real.write_text("numpy.libs/libx.so,,\n")
    (info / "RECORD").unlink()
    (info / "RECORD").symlink_to(real)
    _fake_ocx(env, _syft_doc(purl=True))

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    row = json.loads((env.tmp / "report.json").read_text())["wheels"][0]
    assert row["bundled_libs_found"] == 0


@pytest.mark.parametrize("doc", [{"bomFormat": "CycloneDX"}, {"components": None, "metadata": "x"}])
def test_syft_document_without_components_or_metadata(env, doc):
    _fake_ocx(env, doc)

    assert syft.main([]) == 0

    out = _out(env)
    assert any(c.get("purl") == PURL for c in out["components"])
    assert out["metadata"]["properties"][-1]["name"] == "ocx-mirror-sdk:syft-version"


@pytest.mark.parametrize("target", ["output", "report"])
def test_output_inside_content_tree_is_refused(env, monkeypatch, capsys, target):
    inside = env.content / "sbom.json"
    argv: list[str] = []
    if target == "output":
        monkeypatch.setenv(syft.ENV_OUTPUT, str(inside))
    else:
        argv = ["--report", str(inside)]
    argv_file = _fake_ocx(env, _syft_doc())

    assert syft.main(argv) == 1

    _one_line_failure(capsys)
    assert not inside.exists() and not argv_file.exists()


def test_content_tree_is_unchanged_after_run(env):
    _fake_ocx(env, _syft_doc(purl=True, lib=True))
    before = _tree_snapshot(env.content)

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    assert _tree_snapshot(env.content) == before


def test_child_env_inherits_and_disables_syft_update_check(env, monkeypatch):
    monkeypatch.setenv("OCX_SENTINEL", "kept")
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    child = json.loads((env.tmp / "env.json").read_text())
    assert child["SYFT_CHECK_FOR_APP_UPDATE"] == "false" and child["OCX_SENTINEL"] == "kept"


def test_syft_stderr_line_is_truncated(env, capsys):
    _fake_ocx(env, exit_code=2, stderr="x" * 500 + "\n")

    assert syft.main([]) == 1

    err = _one_line_failure(capsys)
    assert "x" * 200 in err and "x" * 201 not in err


def test_failed_report_write_leaves_no_output_and_no_temp(env, capsys):
    _fake_ocx(env, _syft_doc())

    assert syft.main(["--report", str(env.tmp / "missing-dir" / "r.json")]) == 1

    _one_line_failure(capsys)
    assert list(env.out.parent.iterdir()) == []


def test_output_created_during_run_is_not_overwritten(env, capsys, monkeypatch):
    _fake_ocx(env, _syft_doc())
    real = syft._run_syft

    def racing(content):
        doc = real(content)
        env.out.write_text("winner")
        return doc

    monkeypatch.setattr(syft, "_run_syft", racing)

    assert syft.main([]) == 1

    _one_line_failure(capsys)
    assert env.out.read_text() == "winner" and [p.name for p in env.out.parent.iterdir()] == [env.out.name]


@pytest.mark.parametrize("bad", ["5", '"abc"', '"' + "z" * 64 + '"'])
def test_lock_hash_not_64_hex_is_treated_as_no_hash(env, bad):
    lock = env.tmp / "pylock.toml"
    lock.write_text(LOCK.replace(f'sha256 = "{WHEEL_SHA}"', f"sha256 = {bad}"))
    _fake_ocx(env, _syft_doc())

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    wheel = next(c for c in _out(env)["components"] if c.get("purl") == PURL)
    assert "hashes" not in wheel
    row = json.loads((env.tmp / "report.json").read_text())["wheels"][0]
    assert row["syft_hash_matches_lock"] is False


def test_output_mode_follows_umask(env):
    _fake_ocx(env, _syft_doc())
    old = os.umask(0o027)
    try:
        assert syft.main([]) == 0
    finally:
        os.umask(old)

    assert stat.S_IMODE(env.out.stat().st_mode) == 0o640


def test_report_already_exists_fails_before_syft(env, capsys):
    argv_file = _fake_ocx(env, _syft_doc())
    report = env.tmp / "report.json"
    report.write_text("keep")

    assert syft.main(["--report", str(report)]) == 1

    assert "report file already exists" in capsys.readouterr().err
    assert report.read_text() == "keep"
    assert not argv_file.exists()


def test_output_write_failure_removes_the_report_just_written(env, monkeypatch, capsys):
    _fake_ocx(env, _syft_doc())
    real = syft._write_exclusive

    def fail_output(path, text):
        if path == env.out:
            raise syft.SbomCommandError("cannot write output")
        real(path, text)

    monkeypatch.setattr(syft, "_write_exclusive", fail_output)

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 1

    assert not (env.tmp / "report.json").exists()
    assert not env.out.exists()


def test_lock_wheel_url_not_a_string_is_omitted(env):
    lock = env.tmp / "pylock.toml"
    lock.write_text(LOCK.replace('url = "https://files.example/numpy-linux.whl"', "url = 5"))
    _fake_ocx(env, _syft_doc())

    assert syft.main([]) == 0

    wheel = next(c for c in _out(env)["components"] if c.get("purl") == PURL)
    assert "externalReferences" not in wheel


def test_lock_package_without_version_matches_by_name(env):
    lock = env.tmp / "pylock.toml"
    lock.write_text(LOCK.replace('version = "2.1.0"\n', "", 1))
    _fake_ocx(env, _syft_doc())

    assert syft.main(["--report", str(env.tmp / "report.json")]) == 0

    wheel = next(c for c in _out(env)["components"] if c.get("purl") == PURL)
    assert wheel["hashes"] == [{"alg": "SHA-256", "content": WHEEL_SHA}]
    assert len(json.loads((env.tmp / "report.json").read_text())["wheels"]) == 1
