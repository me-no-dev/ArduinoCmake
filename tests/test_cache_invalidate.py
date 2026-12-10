"""Object cache invalidation fingerprints and per-TU dependency invalidation."""

import hashlib
import os
from pathlib import Path

from acmake.cache_invalidate import (
    _build_opt_fingerprint,
    _legacy_library_content_fingerprint,
    _library_bundle_path,
    _load_stamp,
    _parse_depfile,
    clear_entire_object_cache,
    maybe_refresh_object_cache,
    sdk_config_fingerprint,
)
from acmake.libraries import Library


def _make_sdk(root: Path, *, sdkconfig: bytes, defines: bytes) -> Path:
    """Minimal ESP-style SDK tree: root ``sdkconfig`` + ``flags/defines``."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "sdkconfig").write_bytes(sdkconfig)
    flags = root / "flags"
    flags.mkdir(exist_ok=True)
    (flags / "defines").write_bytes(defines)
    return root


def _make_lib(root: Path, name: str, *, version: str = "1") -> Library:
    root.mkdir(parents=True, exist_ok=True)
    (root / "library.properties").write_text(
        f"name={name}\nversion={version}\narchitectures=*\n", encoding="utf-8"
    )
    (root / "src").mkdir(exist_ok=True)
    return Library(
        root=root.resolve(),
        name=name,
        architectures="*",
        depends=(),
        includes_override=None,
        version=version,
    )


def _add_obj(bundle: Path, name: str, deps: list[Path]) -> Path:
    """Cached object plus the depfile GCC would have written next to it."""
    o_dir = bundle / "o"
    o_dir.mkdir(parents=True, exist_ok=True)
    obj = o_dir / f"{name}.o"
    obj.write_bytes(b"o")
    # Forward slashes match GCC ``-MMD`` on every host, including Windows.
    lines = [f"{obj.as_posix()}: \\"]
    lines += [f" {d.as_posix()} \\" for d in deps]
    lines.append("")
    (o_dir / f"{name}.d").write_text("\n".join(lines), encoding="utf-8")
    return obj


def _refresh(cache: Path, bd: Path, core: Path, var: Path, libs: list[Library]) -> None:
    maybe_refresh_object_cache(
        cache, build_dir=bd, core_path=core, variant_path=var, libraries=libs
    )


def test_parse_depfile_keeps_windows_drive_paths(tmp_path: Path) -> None:
    """Backslash path separators must not be treated as Make escape sequences."""
    dep = tmp_path / "a.cpp.d"
    dep.write_text(
        "C:\\cache\\o\\a.cpp.o: C:\\libs\\USB\\src\\USB.h C:\\core\\Arduino.h\n",
        encoding="utf-8",
    )
    deps = _parse_depfile(dep)
    assert [d.replace("/", "\\") for d in deps] == [
        r"C:\libs\USB\src\USB.h",
        r"C:\core\Arduino.h",
    ]


def test_sdk_config_fingerprint_empty_without_sdk_path() -> None:
    assert sdk_config_fingerprint({}) == ""
    assert sdk_config_fingerprint({"compiler.sdk.path": "   "}) == ""


def test_sdk_config_fingerprint_empty_when_tree_absent(tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    assert sdk_config_fingerprint({"compiler.sdk.path": str(missing)}) == ""


def test_sdk_config_fingerprint_changes_with_sdkconfig(tmp_path: Path) -> None:
    sdk = _make_sdk(
        tmp_path / "sdk",
        sdkconfig=b"CONFIG_BT_AUDIO=n\n",
        defines=b"-DCONFIG_FOO=1\n",
    )
    before = sdk_config_fingerprint({"compiler.sdk.path": str(sdk)})
    (sdk / "sdkconfig").write_bytes(b"CONFIG_BT_AUDIO=y\n")
    after = sdk_config_fingerprint({"compiler.sdk.path": str(sdk)})
    assert before != after


def test_sdk_config_fingerprint_changes_with_flags_defines(tmp_path: Path) -> None:
    sdk = _make_sdk(
        tmp_path / "sdk",
        sdkconfig=b"CONFIG_BT_AUDIO=n\n",
        defines=b"-DCONFIG_BT_AUDIO=0\n",
    )
    before = sdk_config_fingerprint({"compiler.sdk.path": str(sdk)})
    (sdk / "flags" / "defines").write_bytes(b"-DCONFIG_BT_AUDIO=1\n")
    after = sdk_config_fingerprint({"compiler.sdk.path": str(sdk)})
    assert before != after


def test_sdk_config_fingerprint_stable_and_location_independent(tmp_path: Path) -> None:
    sdk_a = _make_sdk(
        tmp_path / "a" / "esp32s3",
        sdkconfig=b"CONFIG_BT_AUDIO=y\n",
        defines=b"-DCONFIG_BT_AUDIO=1\n",
    )
    sdk_b = _make_sdk(
        tmp_path / "b" / "esp32s3",
        sdkconfig=b"CONFIG_BT_AUDIO=y\n",
        defines=b"-DCONFIG_BT_AUDIO=1\n",
    )
    fp_a = sdk_config_fingerprint({"compiler.sdk.path": str(sdk_a)})
    assert fp_a
    assert fp_a == sdk_config_fingerprint({"compiler.sdk.path": str(sdk_a)})
    # Keyed by filename + content only, so an identical SDK at a different path matches.
    assert fp_a == sdk_config_fingerprint({"compiler.sdk.path": str(sdk_b)})


def test_sdk_config_fingerprint_ignores_lib_and_ld(tmp_path: Path) -> None:
    sdk = _make_sdk(
        tmp_path / "sdk",
        sdkconfig=b"CONFIG_BT_AUDIO=y\n",
        defines=b"-DCONFIG_BT_AUDIO=1\n",
    )
    before = sdk_config_fingerprint({"compiler.sdk.path": str(sdk)})
    lib = sdk / "lib"
    lib.mkdir()
    (lib / "libbt.a").write_bytes(b"\x00binary-archive-bytes\x00")
    ld = sdk / "ld"
    ld.mkdir()
    (ld / "memory.ld").write_bytes(b"MEMORY { }\n")
    after = sdk_config_fingerprint({"compiler.sdk.path": str(sdk)})
    assert before == after


def test_build_opt_fingerprint_changes_with_bytes(tmp_path: Path) -> None:
    bd = tmp_path / "build"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    a = _build_opt_fingerprint(bd)
    (bd / "build_opt.h").write_bytes(b"-DFOO\n")
    b = _build_opt_fingerprint(bd)
    assert a != b


def test_build_opt_fingerprint_same_bytes_different_paths(tmp_path: Path) -> None:
    """Two sketch build dirs: identical ``build_opt.h`` bytes → same digest (path-independent)."""
    payload = b"-DCONFIG_CHIP=42\n"
    bd1 = tmp_path / "a" / "build"
    bd1.mkdir(parents=True)
    (bd1 / "build_opt.h").write_bytes(payload)
    bd2 = tmp_path / "b" / "build"
    bd2.mkdir(parents=True)
    (bd2 / "build_opt.h").write_bytes(payload)
    assert _build_opt_fingerprint(bd1) == _build_opt_fingerprint(bd2)


def test_platform_header_change_removes_only_dependents(tmp_path: Path) -> None:
    """Editing one core header must not wipe core.a or unrelated library objects."""
    cache = tmp_path / "acmake_objcache" / "plat"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    hdr = core / "X.h"
    hdr.write_text("// v1\n", encoding="utf-8")
    var = tmp_path / "variant"
    var.mkdir()

    lib = _make_lib(tmp_path / "Lib", "Lib")
    (lib.root / "src" / "Lib.h").write_text("// lib\n", encoding="utf-8")
    bundle = _library_bundle_path(cache, lib)

    core_obj = _add_obj(cache / "core", "core__x.cpp", [hdr])
    lib_obj = _add_obj(bundle, "lib__a.cpp", [lib.root / "src" / "Lib.h"])

    _refresh(cache, bd, core, var, [lib])
    assert core_obj.is_file() and lib_obj.is_file()

    hdr.write_text("// v2\n", encoding="utf-8")
    _refresh(cache, bd, core, var, [lib])
    assert not core_obj.is_file()
    assert lib_obj.is_file(), "unrelated library object was invalidated"


def test_platform_header_touch_only_keeps_objects(tmp_path: Path) -> None:
    """mtime-only churn (touch / checkout / indexer) must not invalidate anything."""
    cache = tmp_path / "acmake_objcache" / "plat_mtime"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    hdr = core / "X.h"
    hdr.write_text("// stable\n", encoding="utf-8")
    var = tmp_path / "variant"
    var.mkdir()

    obj = _add_obj(cache / "core" / "o", "core__x.cpp", [hdr])
    _refresh(cache, bd, core, var, [])
    assert obj.is_file()

    st = hdr.stat()
    os.utime(hdr, (st.st_atime + 500, st.st_mtime + 500))
    _refresh(cache, bd, core, var, [])
    assert obj.is_file()


def test_library_header_change_invalidates_cross_library_dependents(tmp_path: Path) -> None:
    """A header owned by library A must invalidate objects compiled in library B."""
    cache = tmp_path / "acmake_objcache" / "cross"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    lib_a = _make_lib(tmp_path / "A", "A")
    lib_b = _make_lib(tmp_path / "B", "B")
    a_hdr = lib_a.root / "src" / "A.h"
    a_hdr.write_text("// a1\n", encoding="utf-8")
    b_hdr = lib_b.root / "src" / "B.h"
    b_hdr.write_text("// b\n", encoding="utf-8")

    bundle_a = _library_bundle_path(cache, lib_a)
    bundle_b = _library_bundle_path(cache, lib_b)
    a_obj = _add_obj(bundle_a, "a__a.cpp", [a_hdr])
    b_on_a = _add_obj(bundle_b, "b__uses_a.cpp", [a_hdr])
    b_own = _add_obj(bundle_b, "b__own.cpp", [b_hdr])

    _refresh(cache, bd, core, var, [lib_a, lib_b])
    assert a_obj.is_file() and b_on_a.is_file() and b_own.is_file()

    a_hdr.write_text("// a2\n", encoding="utf-8")
    _refresh(cache, bd, core, var, [lib_a, lib_b])
    assert not a_obj.is_file(), "changed header did not rebuild its own library TU"
    assert not b_on_a.is_file(), "cross-library dependent was left stale"
    assert b_own.is_file(), "unrelated object in the dependent library was invalidated"


def test_library_touch_only_keeps_objects(tmp_path: Path) -> None:
    cache = tmp_path / "acmake_objcache" / "lib_mtime"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    lib = _make_lib(tmp_path / "Touch", "Touch")
    hdr = lib.root / "src" / "Touch.h"
    hdr.write_text("// stable\n", encoding="utf-8")
    bundle = _library_bundle_path(cache, lib)
    obj = _add_obj(bundle, "touch.cpp", [hdr])

    _refresh(cache, bd, core, var, [lib])
    assert obj.is_file()

    st = hdr.stat()
    os.utime(hdr, (st.st_atime + 900, st.st_mtime + 900))
    _refresh(cache, bd, core, var, [lib])
    assert obj.is_file()


def test_library_metadata_change_wipes_bundle_and_dependents(tmp_path: Path) -> None:
    """``library.properties`` can change the include set, so its dependents must rebuild."""
    cache = tmp_path / "acmake_objcache" / "meta"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    lib = _make_lib(tmp_path / "Meta", "Meta", version="1")
    hdr = lib.root / "src" / "Meta.h"
    hdr.write_text("// m\n", encoding="utf-8")
    other = _make_lib(tmp_path / "Other", "Other")
    other_hdr = other.root / "src" / "Other.h"
    other_hdr.write_text("// o\n", encoding="utf-8")

    bundle = _library_bundle_path(cache, lib)
    other_bundle = _library_bundle_path(cache, other)
    own = _add_obj(bundle, "meta.cpp", [hdr])
    dependent = _add_obj(other_bundle, "other_uses_meta.cpp", [hdr])

    _refresh(cache, bd, core, var, [lib, other])
    assert own.is_file() and dependent.is_file()

    (lib.root / "library.properties").write_text(
        "name=Meta\nversion=2\narchitectures=*\ndepends=Other\n", encoding="utf-8"
    )
    lib2 = _make_lib(tmp_path / "Meta", "Meta", version="2")
    _refresh(cache, bd, core, var, [lib2, other])
    assert not own.is_file()
    assert not dependent.is_file()


def test_build_opt_change_wipes_affected_library_bundle(tmp_path: Path) -> None:
    """A caller that reuses one cache root for a different build_opt must not mix flags."""
    cache = tmp_path / "acmake_objcache" / "bo"
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    lib = _make_lib(tmp_path / "Flags", "Flags")
    bundle = _library_bundle_path(cache, lib)
    obj = _add_obj(bundle, "flags.cpp", [lib.root / "src" / "Flags.h"])

    bd_a = tmp_path / "A" / "build"
    bd_a.mkdir(parents=True)
    (bd_a / "build_opt.h").write_bytes(b"")
    _refresh(cache, bd_a, core, var, [lib])
    assert obj.is_file()

    bd_b = tmp_path / "B" / "build"
    bd_b.mkdir(parents=True)
    (bd_b / "build_opt.h").write_bytes(b"-DUSE_LIB_FEATURE\n")
    _refresh(cache, bd_b, core, var, [lib])
    assert not obj.is_file()


def test_first_run_seeds_without_wipe(tmp_path: Path) -> None:
    cache = tmp_path / "acmake_objcache" / "seed"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()
    lib = _make_lib(tmp_path / "Seed", "Seed")
    bundle = _library_bundle_path(cache, lib)
    obj = _add_obj(bundle, "seed.cpp", [lib.root / "src" / "Seed.h"])

    _refresh(cache, bd, core, var, [lib])
    assert obj.is_file()
    assert _load_stamp(bundle / ".acmake_stamp.json") is not None


def test_legacy_stamp_migration_keeps_matching_bundle(tmp_path: Path) -> None:
    """An existing pre-v2 stamp whose digest still matches must adopt the objects."""
    cache = tmp_path / "acmake_objcache" / "legacy_ok"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    lib = _make_lib(tmp_path / "Legacy", "Legacy")
    bundle = _library_bundle_path(cache, lib)
    obj = _add_obj(bundle, "legacy.cpp", [lib.root / "src" / "Legacy.h"])
    legacy = hashlib.sha256(
        f"{_legacy_library_content_fingerprint(lib)}\0{_build_opt_fingerprint(bd)}".encode(
            "ascii"
        )
    ).hexdigest()
    (bundle / ".acmake_hdr_fp").write_text(legacy + "\n", encoding="utf-8")

    _refresh(cache, bd, core, var, [lib])
    assert obj.is_file()
    assert not (bundle / ".acmake_hdr_fp").exists()
    assert _load_stamp(bundle / ".acmake_stamp.json") is not None


def test_legacy_stamp_migration_wipes_changed_bundle(tmp_path: Path) -> None:
    cache = tmp_path / "acmake_objcache" / "legacy_bad"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    lib = _make_lib(tmp_path / "LegacyBad", "LegacyBad")
    bundle = _library_bundle_path(cache, lib)
    obj = _add_obj(bundle, "legacy.cpp", [lib.root / "src" / "LegacyBad.h"])
    (bundle / ".acmake_hdr_fp").write_text("stale\n", encoding="utf-8")

    _refresh(cache, bd, core, var, [lib])
    assert not obj.is_file()


def test_clear_entire_object_cache_respects_temp_parent(tmp_path: Path) -> None:
    root = tmp_path / "acmake_objcache"
    root.mkdir()
    (root / "marker").write_text("x", encoding="utf-8")
    clear_entire_object_cache(temp_parent=str(tmp_path))
    assert not root.exists()
