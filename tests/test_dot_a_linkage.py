"""Tests for Arduino library.properties ``dot_a_linkage=true`` support."""

from __future__ import annotations

import os
import time
from pathlib import Path

from acmake.build import BuildPlan, SourceObject, _library_bundle_dir, prepare_build
from acmake.cache_invalidate import _library_bundle_path, maybe_refresh_object_cache
from acmake.cmakegen import (
    _expand_combine,
    link_combine_object_paths,
    resolve_library_archives,
    write_cmake,
)
from acmake.config import ArduinoPaths
from acmake.fqbn import FQBN
from acmake.libraries import Library, discover_libraries


def _make_library_on_disk(
    parent: Path,
    folder: str,
    *,
    prop_name: str | None = None,
    dot_a: str | None = "true",
    use_src_dir: bool = True,
    sources: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Path:
    root = parent / folder
    code_dir = (root / "src") if use_src_dir else root
    code_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f"name={prop_name or folder}",
        "version=1.0.0",
        "architectures=*",
    ]
    if dot_a is not None:
        lines.append(f"dot_a_linkage={dot_a}")
    (root / "library.properties").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for rel, body in (headers or {}).items():
        hp = code_dir / rel
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(body, encoding="utf-8")
    for rel, body in (sources or {}).items():
        sp = code_dir / rel
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(body, encoding="utf-8")
    return root


def test_discover_parses_dot_a_linkage_and_requires_15_src_layout(tmp_path: Path) -> None:
    libs = tmp_path / "libs"
    _make_library_on_disk(libs, "ModTrue", dot_a="true", use_src_dir=True)
    _make_library_on_disk(libs, "ModCaps", dot_a=" TRUE ", use_src_dir=True)
    _make_library_on_disk(libs, "ModFalse", dot_a="false", use_src_dir=True)
    _make_library_on_disk(libs, "ModUnset", dot_a=None, use_src_dir=True)
    _make_library_on_disk(libs, "LegacyFlat", dot_a="true", use_src_dir=False)

    found = discover_libraries([libs])
    assert found["modtrue"].dot_a_linkage is True
    assert found["modtrue"].uses_dot_a_linkage is True
    assert found["modcaps"].uses_dot_a_linkage is True
    assert found["modfalse"].dot_a_linkage is False
    assert found["modfalse"].uses_dot_a_linkage is False
    assert found["modunset"].dot_a_linkage is False
    assert found["modunset"].uses_dot_a_linkage is False
    # arduino-cli ignores dot_a_linkage=true on legacy flat libraries without src/
    assert found["legacyflat"].dot_a_linkage is True
    assert found["legacyflat"].uses_dot_a_linkage is False


def test_archive_name_uses_folder_name_and_preserves_link_order(tmp_path: Path) -> None:
    libs_dir = tmp_path / "libs"
    dota_root = _make_library_on_disk(
        libs_dir,
        "AsyncUDP",
        prop_name="ESP32 Async UDP",
        dot_a="true",
        sources={"A.cpp": "//\n", "B.cpp": "//\n"},
    )
    loose_root = _make_library_on_disk(
        libs_dir,
        "Wire",
        dot_a="false",
        sources={"Wire.cpp": "//\n"},
    )
    found = discover_libraries([libs_dir])
    lib_dota = found["asyncudp"]
    lib_loose = found["wire"]

    bd = tmp_path / "build"
    sources = [
        SourceObject(bd / "pins.cpp", bd / "pins.o", bd / "pins.d", "variant"),
        SourceObject(dota_root / "src/A.cpp", bd / "A.o", bd / "A.d", "lib", lib=lib_dota),
        SourceObject(dota_root / "src/B.cpp", bd / "B.o", bd / "B.d", "lib", lib=lib_dota),
        SourceObject(loose_root / "src/Wire.cpp", bd / "Wire.o", bd / "Wire.d", "lib", lib=lib_loose),
        SourceObject(bd / "sketch.cpp", bd / "sketch.o", bd / "sketch.d", "sketch"),
        SourceObject(bd / "core.cpp", bd / "core.o", bd / "core.d", "core"),
    ]
    plan = BuildPlan(
        fqbn=FQBN.parse("espressif:esp32:esp32c6"),
        platform_root=tmp_path / "plat",
        sketch_dir=tmp_path / "sk",
        build_dir=bd,
        expanded={"recipe.c.combine.pattern": "g++ -o out.elf {object_files}"},
        sources=sources,
        libraries=[lib_dota, lib_loose],
    )

    ordered = link_combine_object_paths(plan)
    assert [p.name for p in ordered] == ["sketch.o", "AsyncUDP.a", "Wire.o", "pins.o"]
    assert ordered[1] == bd / "libraries" / "AsyncUDP" / "AsyncUDP.a"

    cmd = _expand_combine(plan, ordered)
    assert "AsyncUDP.a" in cmd
    assert "A.o" not in cmd
    assert "B.o" not in cmd
    assert "Wire.o" in cmd


def test_header_only_dot_a_library_emits_no_archive(tmp_path: Path) -> None:
    libs_dir = tmp_path / "libs"
    _make_library_on_disk(
        libs_dir,
        "HeaderOnly",
        dot_a="true",
        headers={"HeaderOnly.h": "#pragma once\n"},
        sources={},
    )
    lib_hdr = discover_libraries([libs_dir])["headeronly"]
    bd = tmp_path / "build"
    sk = SourceObject(bd / "sk.cpp", bd / "sk.o", bd / "sk.d", "sketch")
    sk.source.parent.mkdir(parents=True, exist_ok=True)
    sk.source.write_text("//\n", encoding="utf-8")

    plan = BuildPlan(
        fqbn=FQBN.parse("espressif:esp32:esp32c6"),
        platform_root=tmp_path / "plat",
        sketch_dir=tmp_path / "sk",
        build_dir=bd,
        expanded={
            "runtime.os": "linux",
            "build.path": str(bd),
            "compiler.ar.cmd": "ar",
            "recipe.cpp.o.pattern": 'g++ -c "{source_file}" -o "{object_file}"',
            "recipe.c.combine.pattern": 'g++ -o "{build.path}/out.elf" {object_files}',
        },
        sources=[sk],
        elf_path=bd / "out.elf",
        libraries=[lib_hdr],
    )
    assert resolve_library_archives(plan) == {}
    cmake = write_cmake(plan).read_text(encoding="utf-8")
    assert "HeaderOnly.a" not in cmake


def test_write_cmake_emits_library_archive_rule_and_milestone_deps(tmp_path: Path) -> None:
    libs_dir = tmp_path / "libs"
    usb_root = _make_library_on_disk(
        libs_dir,
        "USB",
        dot_a="true",
        headers={"USB.h": "#pragma once\n"},
        sources={"USBAudio.cpp": "//\n", "USBHID.cpp": "//\n"},
    )
    lib_usb = discover_libraries([libs_dir])["usb"]
    bd = tmp_path / "build"
    cache = tmp_path / "cache"
    bundle = _library_bundle_dir(cache, lib_usb)

    s1 = SourceObject(
        usb_root / "src/USBAudio.cpp",
        bundle / "o/USBAudio.o",
        bundle / "o/USBAudio.d",
        "lib",
        lib=lib_usb,
    )
    s2 = SourceObject(
        usb_root / "src/USBHID.cpp",
        bundle / "o/USBHID.o",
        bundle / "o/USBHID.d",
        "lib",
        lib=lib_usb,
    )
    sk = SourceObject(bd / "sk.cpp", bd / "sk.o", bd / "sk.d", "sketch")
    sk.source.parent.mkdir(parents=True, exist_ok=True)
    sk.source.write_text("//\n", encoding="utf-8")

    # Mark s1 fresh in object cache to verify fresh TUs still feed USB.a DEPENDS
    s1.object_path.parent.mkdir(parents=True, exist_ok=True)
    s1.object_path.write_bytes(b"obj")
    t = 1_700_000_000
    os.utime(s1.source, (t, t))
    os.utime(s1.object_path, (t + 50, t + 50))

    usb_ar = bundle / "USB.a"
    plan = BuildPlan(
        fqbn=FQBN.parse("espressif:esp32:esp32c6"),
        platform_root=tmp_path / "plat",
        sketch_dir=tmp_path / "sk",
        build_dir=bd,
        expanded={
            "runtime.os": "linux",
            "build.path": str(bd),
            "compiler.path": "/usr/bin/",
            "compiler.ar.cmd": "ar",
            "recipe.cpp.o.pattern": 'g++ -c "{source_file}" -o "{object_file}"',
            "recipe.c.combine.pattern": 'g++ -o "{build.path}/out.elf" {object_files}',
        },
        sources=[sk, s1, s2],
        elf_path=bd / "out.elf",
        libraries=[lib_usb],
        library_archives={usb_root.resolve(): usb_ar},
        object_cache_dir=cache,
    )

    cmake = write_cmake(plan).read_text(encoding="utf-8")
    usb_ar_str = str(usb_ar).replace("\\", "/")
    assert f"# library archive USB.a (dot_a_linkage)" in cmake
    assert f'OUTPUT "{usb_ar_str}"' in cmake
    assert "-E rm -f" in cmake
    assert str(s1.object_path).replace("\\", "/") in cmake
    assert str(s2.object_path).replace("\\", "/") in cmake

    lib_stage_line = next(
        ln
        for ln in cmake.splitlines()
        if ln.startswith("add_custom_target(acmake_libraries_objects")
    )
    assert usb_ar_str in lib_stage_line


def test_cache_invalidation_removes_cached_library_archive_on_source_delete_or_prop_change(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "acmake_objcache" / "sub"
    bd = tmp_path / "bd"
    bd.mkdir()
    (bd / "build_opt.h").write_bytes(b"")
    core = tmp_path / "core"
    core.mkdir()
    var = tmp_path / "variant"
    var.mkdir()

    libs_dir = tmp_path / "libs"
    root = _make_library_on_disk(
        libs_dir,
        "USB",
        dot_a="true",
        headers={"USB.h": "// v1\n"},
        sources={"A.cpp": "// a\n", "Dead.cpp": "// dead\n"},
    )
    lib = discover_libraries([libs_dir])["usb"]
    bundle = _library_bundle_path(cache, lib)
    o_dir = bundle / "o"
    o_dir.mkdir(parents=True)
    (o_dir / "src__A.cpp.o").write_bytes(b"o")
    (o_dir / "src__A.cpp.d").write_text(
        f"{(o_dir / 'src__A.cpp.o').as_posix()}: "
        f"{(root / 'src' / 'A.cpp').as_posix()} {(root / 'src' / 'USB.h').as_posix()}\n",
        encoding="utf-8",
    )
    usb_ar = bundle / "USB.a"
    usb_ar.write_bytes(b"!<arch>\n")

    maybe_refresh_object_cache(
        cache, build_dir=bd, core_path=core, variant_path=var, libraries=[lib]
    )
    assert usb_ar.is_file()

    # Case 1: Delete Dead.cpp (no remaining .d file references Dead.cpp!) -> USB.a must be dropped
    (root / "src" / "Dead.cpp").unlink()
    maybe_refresh_object_cache(
        cache, build_dir=bd, core_path=core, variant_path=var, libraries=[lib]
    )
    assert not usb_ar.is_file(), "deleting a library TU must invalidate cached <Lib>.a"

    # Case 2: Recreate USB.a, then toggle dot_a_linkage in library.properties -> meta changes -> wiped
    usb_ar.write_bytes(b"!<arch>\n")
    time.sleep(0.01)
    (root / "library.properties").write_text(
        "name=USB\nversion=1.0.0\narchitectures=*\ndot_a_linkage=false\n",
        encoding="utf-8",
    )
    lib2 = discover_libraries([libs_dir])["usb"]
    maybe_refresh_object_cache(
        cache, build_dir=bd, core_path=core, variant_path=var, libraries=[lib2]
    )
    assert not usb_ar.is_file()


def test_prepare_build_populates_library_archives_with_and_without_cache(
    tmp_path: Path,
) -> None:
    hw = tmp_path / "sketchbook" / "hardware" / "acme" / "demo"
    (hw / "cores" / "arduino").mkdir(parents=True)
    (hw / "cores" / "arduino" / "Arduino.h").write_text("#pragma once\n", encoding="utf-8")
    (hw / "cores" / "arduino" / "main.cpp").write_text("int main(){return 0;}\n", encoding="utf-8")
    (hw / "variants" / "std").mkdir(parents=True)
    (hw / "boards.txt").write_text(
        "b.name=Board\nb.build.core=arduino\nb.build.variant=std\nb.build.board=B\n",
        encoding="utf-8",
    )
    (hw / "platform.txt").write_text(
        "name=Demo\nversion=1.0.0\n"
        "compiler.path=\ncompiler.ar.cmd=ar\n"
        'recipe.cpp.o.pattern=g++ -c {includes} "{source_file}" -o "{object_file}"\n'
        'recipe.c.combine.pattern=g++ -o "{build.path}/{build.project_name}.elf" {object_files} "{archive_file_path}"\n',
        encoding="utf-8",
    )
    _make_library_on_disk(
        hw / "libraries",
        "MyArchiveLib",
        prop_name="My Archive Library",
        dot_a="true",
        headers={"MyArchiveLib.h": "#pragma once\n"},
        sources={"Used.cpp": "//\n", "Unused.cpp": "//\n"},
    )

    sk = tmp_path / "Sk"
    sk.mkdir()
    (sk / "Sk.ino").write_text(
        '#include <MyArchiveLib.h>\nvoid setup(){}\nvoid loop(){}\n',
        encoding="utf-8",
    )
    paths = ArduinoPaths(
        data_dir=tmp_path / "data",
        user_dir=tmp_path / "sketchbook",
    )
    fqbn = FQBN.parse("acme:demo:b")

    plan_no_cache = prepare_build(
        fqbn, sk, tmp_path / "out_nocache", paths, use_preprocessor=False, use_object_cache=False
    )
    assert len(plan_no_cache.library_archives) == 1
    ar_no_cache = next(iter(plan_no_cache.library_archives.values()))
    assert ar_no_cache == (tmp_path / "out_nocache" / "libraries" / "MyArchiveLib" / "MyArchiveLib.a").resolve()

    plan_cached = prepare_build(
        fqbn, sk, tmp_path / "out_cached", paths, use_preprocessor=False, use_object_cache=True
    )
    assert len(plan_cached.library_archives) == 1
    ar_cached = next(iter(plan_cached.library_archives.values()))
    assert ar_cached.name == "MyArchiveLib.a"
    assert "acmake_objcache" in str(ar_cached)
