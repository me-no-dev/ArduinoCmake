from pathlib import Path

from acmake.cmakegen import _argv_set_depfile_mf, _content_stamp_dep, _emit_depfile


def test_argv_set_depfile_mf(tmp_path: Path) -> None:
    dep = tmp_path / "x" / "out.d"
    dep.parent.mkdir(parents=True)
    argv = ["g++", "-MMD", "-MF", "/wrong/path.d", "-c", "a.cpp"]
    out = _argv_set_depfile_mf(argv, dep)
    assert out[3] == str(dep.resolve())


def test_argv_set_depfile_mf_relative_to_build_dir(tmp_path: Path) -> None:
    bd = tmp_path / "build"
    bd.mkdir()
    dep = bd / ".acmake_deps" / "src__Foo.cpp.o.d"
    dep.parent.mkdir(parents=True)
    argv = ["g++", "-MMD", "-MF", "/wrong/path.d", "-c", "a.cpp"]
    out = _argv_set_depfile_mf(argv, dep, mf_relative_to=bd)
    assert out[3] == ".acmake_deps/src__Foo.cpp.o.d"


def test_depfile_only_when_mf_matches(tmp_path: Path) -> None:
    dep = tmp_path / "out.o.d"
    assert not _emit_depfile(dep, ["g++", "-c", "a.cpp"])
    assert not _emit_depfile(dep, ["g++", "-MMD", "-c", "a.cpp"])
    assert _emit_depfile(
        dep,
        ["g++", "-MMD", "-MF", str(dep), "-c", "a.cpp", "-o", str(tmp_path / "out.o")],
    )


def test_argv_adds_mf_when_recipe_has_mmd_only(tmp_path: Path) -> None:
    """ESP32 recipes carry ``-MMD`` without ``-MF``; acmake must pin the depfile."""
    dep = tmp_path / "cache" / "src__Foo.cpp.d"
    argv = ["g++", "-MMD", "-c", "a.cpp", "-o", "/tmp/a.o"]
    out = _argv_set_depfile_mf(argv, dep)
    assert out[:4] == ["g++", "-MMD", "-MF", str(dep.resolve())]
    assert _emit_depfile(dep, out)


def test_argv_adds_mf_for_md_only(tmp_path: Path) -> None:
    dep = tmp_path / "out.d"
    out = _argv_set_depfile_mf(["gcc", "-MD", "-c", "a.c"], dep)
    assert "-MF" in out
    assert out[out.index("-MF") + 1] == str(dep.resolve())


def test_argv_leaves_argv_without_dep_flag_alone(tmp_path: Path) -> None:
    dep = tmp_path / "out.d"
    argv = ["gcc", "-c", "a.c", "-o", "a.o"]
    assert _argv_set_depfile_mf(argv, dep) == argv


def test_argv_rewrites_combined_mf(tmp_path: Path) -> None:
    dep = tmp_path / "out.d"
    out = _argv_set_depfile_mf(["g++", "-MMD", "-MFold.d", "-c", "a.cpp"], dep)
    assert "-MF" + str(dep.resolve()) in out
    assert "-MFold.d" not in out


def test_content_stamp_ignores_mtime_churn(tmp_path: Path) -> None:
    bd = tmp_path / "build"
    bd.mkdir()
    stamps = bd / ".acmake_deps"
    opts = bd / "file_opts"
    opts.write_text("", encoding="utf-8")

    stamp_path = _content_stamp_dep(str(opts), bd, stamps)
    assert stamp_path.startswith(str(stamps))
    first = Path(stamp_path).stat().st_mtime_ns

    # A platform hook rewriting identical bytes must not dirty the rule.
    opts.write_text("", encoding="utf-8")
    assert _content_stamp_dep(str(opts), bd, stamps) == stamp_path
    assert Path(stamp_path).stat().st_mtime_ns == first


def test_content_stamp_tracks_empty_to_content_and_back(tmp_path: Path) -> None:
    bd = tmp_path / "build"
    bd.mkdir()
    stamps = bd / ".acmake_deps"
    opts = bd / "file_opts"
    opts.write_text("", encoding="utf-8")

    stamp_path = Path(_content_stamp_dep(str(opts), bd, stamps))
    empty_digest = stamp_path.read_text(encoding="utf-8")

    opts.write_text("-DFOO=1\n", encoding="utf-8")
    _content_stamp_dep(str(opts), bd, stamps)
    with_content = stamp_path.read_text(encoding="utf-8")
    assert with_content != empty_digest

    opts.write_text("", encoding="utf-8")
    _content_stamp_dep(str(opts), bd, stamps)
    assert stamp_path.read_text(encoding="utf-8") == empty_digest


def test_content_stamp_keeps_external_and_missing_paths(tmp_path: Path) -> None:
    bd = tmp_path / "build"
    bd.mkdir()
    outside = tmp_path / "sdk" / "flags"
    outside.parent.mkdir()
    outside.write_text("-DARCH\n", encoding="utf-8")
    assert _content_stamp_dep(str(outside), bd, bd / ".acmake_deps") == str(outside)

    missing = bd / "missing.h"
    assert _content_stamp_dep(str(missing), bd, bd / ".acmake_deps") == str(missing)
