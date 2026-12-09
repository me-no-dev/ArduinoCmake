"""Invalidate shared object cache when platform or library inputs change (per cache subtree).

The cache is shared by every sketch that resolves to the same FQBN/config subtree.
Invalidation is deliberately **per translation unit**, not per wipe: a changed
header removes only the cached objects whose depfile lists it, so a one-line edit
does not cost a full core + library rebuild.

Content, not mtimes, decides whether an input changed.  A per-file hash cache
(stamped with size + mtime) avoids re-reading unchanged files, and re-hashes a
file whose stat changed (``git checkout``, ``touch``, indexers) so that
mtime-only churn never invalidates anything.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

from acmake.fqbn import path_component_from_label
from acmake.libraries import (
    Library,
    _LIB_SOURCE_EXTS,
    _is_excluded_lib_scan_path,
)
from acmake.parse_txt import load_properties_file

_HEADER_SUFFIX = frozenset({".h", ".hh", ".hpp", ".hxx", ".H"})

# Bumped when the stamp layout or hashing rules change.  Older stamps are
# adopted (or migrated from the legacy ``.acmake_hdr_fp`` digest) without a
# blanket rebuild.
_STAMP_VERSION = 2


def core_version_for_cache(expanded: dict[str, str], platform_root: Path) -> str:
    """Board package / core version string for cache partitioning."""
    for k in ("version", "runtime.platform.version", "platform.version"):
        v = (expanded.get(k) or "").strip()
        if v:
            return v
    raw = load_properties_file(platform_root / "platform.txt")
    v = (raw.get("version") or "").strip()
    if v:
        return v
    return (raw.get("name") or "unknown").strip() or "unknown"


def _norm(path: Path | str) -> str:
    """Canonical key for dependency comparison (``/var`` vs ``/private/var``)."""
    try:
        return os.path.realpath(str(path))
    except OSError:
        return os.path.abspath(str(path))


class _FileHashCache:
    """Content hashes keyed by path, revalidated through size + mtime.

    A touched-but-unchanged file is re-read once, its hash stays the same, and
    the new stat is recorded: mtime churn never invalidates cached objects.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._data: dict[str, list[int | str]] = {}
        self._dirty = False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data = {
                    str(k): v for k, v in raw.items() if isinstance(v, list) and len(v) == 3
                }
        except (OSError, ValueError):
            self._data = {}

    def sha(self, path: Path) -> str:
        key = _norm(path)
        try:
            st = os.stat(key)
        except OSError:
            self._data.pop(key, None)
            self._dirty = True
            return ""
        entry = self._data.get(key)
        if entry is not None and entry[0] == st.st_size and entry[1] == st.st_mtime_ns:
            return str(entry[2])
        try:
            digest = hashlib.sha256(Path(key).read_bytes()).hexdigest()
        except OSError:
            return ""
        self._data[key] = [st.st_size, st.st_mtime_ns, digest]
        self._dirty = True
        return digest

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._data, sort_keys=True), encoding="utf-8")
            self._dirty = False
        except OSError:
            pass


def _hash_files(paths: list[Path], hashes: _FileHashCache) -> dict[str, str]:
    """Manifest ``{canonical path: content sha}`` for *paths*."""
    out: dict[str, str] = {}
    for p in paths:
        digest = hashes.sha(p)
        if digest:
            out[_norm(p)] = digest
    return out


def _changed_files(old: Mapping[str, str], new: Mapping[str, str]) -> set[str]:
    """Paths whose content differs, plus paths added or removed."""
    changed = {p for p, sha in new.items() if old.get(p) != sha}
    changed.update(p for p in old if p not in new)
    return changed


def _platform_header_paths(core_path: Path, variant_path: Path) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for root in (core_path, variant_path):
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if not p.is_file() or p.suffix not in _HEADER_SUFFIX:
                continue
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(p)
    out.sort(key=lambda x: str(x.resolve()).lower())
    return out


def _library_cache_input_paths(lib: Library) -> list[Path]:
    """Source and header paths under the library install (same coverage as compile inputs)."""
    roots: set[Path] = {lib.root.resolve()}
    for ir in lib.include_roots:
        roots.add(ir.resolve())
    seen: set[Path] = set()
    out: list[Path] = []
    for root in sorted(roots, key=lambda x: str(x).lower()):
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            if _is_excluded_lib_scan_path(p, root):
                continue
            suf = p.suffix.lower()
            if suf not in _LIB_SOURCE_EXTS:
                continue
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(p)
    out.sort(key=lambda x: str(x.resolve()).lower())
    return out


def _library_meta_digest(lib: Library) -> str:
    """Hash of everything that can change a compile *command line*.

    Content lives in the per-file manifest; this digest covers the install path,
    include roots, and ``library.properties`` (``depends=`` / ``includes=`` /
    version), all of which can change the ``-I`` set without touching a source.
    """
    h = hashlib.sha256()
    h.update(str(lib.root.resolve()).encode("utf-8"))
    h.update(b"\0")
    for ir in sorted({str(p.resolve()) for p in lib.include_roots}):
        h.update(ir.encode("utf-8"))
        h.update(b"\0")
    prop = lib.root / "library.properties"
    h.update(prop.read_bytes() if prop.is_file() else b"")
    return h.hexdigest()


def _legacy_library_content_fingerprint(lib: Library) -> str:
    """Pre-v2 content digest, kept solely to migrate existing cache stamps.

    The old stamp hashed the whole install tree on every build.  Migration
    recomputes it once: equal bytes mean the cached objects are still valid and
    are adopted without a rebuild.
    """
    h = hashlib.sha256()
    h.update(str(lib.root.resolve()).encode("utf-8"))
    h.update(b"\0")
    prop = lib.root / "library.properties"
    if prop.is_file():
        try:
            h.update(prop.read_bytes())
        except OSError:
            pass
    h.update(b"\n")
    lib_root = lib.root.resolve()
    for p in _library_cache_input_paths(lib):
        try:
            rel = str(p.resolve().relative_to(lib_root)).replace("\\", "/").lower()
        except ValueError:
            rel = p.name.lower()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(p.read_bytes())
        except OSError:
            pass
        h.update(b"\n")
    return h.hexdigest()


def _sdk_config_input_paths(sdk_path: Path) -> list[Path]:
    """Config-affecting files under an ESP-style SDK (``compiler.sdk.path``).

    The generated ``sdkconfig`` plus every file under ``flags/`` (``defines``,
    ``includes``, ``c_flags``, ``cpp_flags``, ``S_flags``, …). The recipe bakes these
    straight onto every compile line via ``@flags/defines`` / ``@flags/*_flags`` and the
    ``sdkconfig.h`` regenerated from ``sdkconfig`` is ``#include``-d by the core and
    bundled libraries, so their bytes fully determine preprocessor config. They are small
    (tens of KB total) and change whenever the SDK is regenerated with a different Kconfig.
    The large precompiled ``lib/`` and ``ld/`` trees are intentionally excluded: they only
    affect the (uncached) final link, not the ``.o`` files this cache stores.
    """
    out: list[Path] = []
    sc = sdk_path / "sdkconfig"
    if sc.is_file():
        out.append(sc)
    flags = sdk_path / "flags"
    if flags.is_dir():
        for p in sorted(flags.iterdir(), key=lambda x: x.name.lower()):
            if p.is_file():
                out.append(p)
    return out


def sdk_config_fingerprint(expanded: Mapping[str, str]) -> str:
    """SHA-256 hex digest of the platform SDK config inputs, or ``""`` when there is none.

    Resolves ``compiler.sdk.path`` from *expanded* properties and hashes the **contents**
    of the config files under it (see ``_sdk_config_input_paths``), keyed by filename only
    so the digest is stable across install locations. Toolchains that do not define
    ``compiler.sdk.path`` (or whose SDK tree is absent) return ``""``, which leaves
    ``FQBN.object_cache_key`` unchanged for them.
    """
    raw = (expanded.get("compiler.sdk.path") or "").strip()
    if not raw:
        return ""
    sdk_path = Path(raw)
    h = hashlib.sha256()
    any_file = False
    for p in _sdk_config_input_paths(sdk_path):
        try:
            data = p.read_bytes()
        except OSError:
            continue
        any_file = True
        h.update(p.name.encode("utf-8"))
        h.update(b"\0")
        h.update(data)
        h.update(b"\n")
    if not any_file:
        return ""
    return h.hexdigest()


def _build_opt_bytes(build_dir: Path) -> bytes:
    """Raw ``build_opt.h`` bytes from *build_dir* (missing file is treated like empty).

    Only **contents** matter for fingerprints; mtimes and path are ignored, so two
    sketches with separate ``build/`` copies but identical bytes get the same digest.
    """
    p = build_dir / "build_opt.h"
    if not p.is_file():
        return b""
    try:
        return p.read_bytes()
    except OSError:
        return b""


def _build_opt_fingerprint(build_dir: Path) -> str:
    """SHA-256 hex digest of ``build_opt.h`` **contents** under *build_dir*.

    Uses ``read_bytes()`` only (no mtime). Two different sketch build directories with
    byte-identical ``build_opt.h`` produce the same fingerprint.
    """
    return hashlib.sha256(_build_opt_bytes(build_dir)).hexdigest()


def _wipe_bundle_archives(bundle_dir: Path) -> None:
    if not bundle_dir.is_dir():
        return
    for p in bundle_dir.glob("*.a"):
        if p.is_file():
            p.unlink(missing_ok=True)


def _wipe_object_dir(o_dir: Path) -> None:
    _wipe_bundle_archives(o_dir.parent)
    if not o_dir.is_dir():
        return
    for p in o_dir.iterdir():
        if p.is_file():
            p.unlink(missing_ok=True)


def _library_bundle_path(cache_root: Path, lib: Library) -> Path:
    """Match ``acmake.build._library_bundle_dir`` (avoid import cycle)."""
    h = hashlib.sha1(str(lib.root.resolve()).encode()).hexdigest()[:12]
    lab = path_component_from_label(lib.name)
    return cache_root / "lib" / f"{lab}_{h}"


def _load_stamp(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("v") != _STAMP_VERSION:
        return None
    if not isinstance(raw.get("files"), dict):
        return None
    return raw


def _write_stamp(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


def _object_dirs(cache_root: Path) -> list[Path]:
    """Every directory that can hold shared cached objects (and their depfiles)."""
    dirs = [cache_root / "core" / "o", cache_root / "variant" / "o"]
    lib_top = cache_root / "lib"
    if lib_top.is_dir():
        for bundle in sorted(lib_top.iterdir(), key=lambda p: p.name.lower()):
            if bundle.is_dir():
                dirs.append(bundle / "o")
    return [d for d in dirs if d.is_dir()]


def _parse_depfile(path: Path) -> list[str]:
    """Dependency paths from a GCC ``-MMD`` depfile (make syntax, line continuations)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    text = text.replace("\\\r\n", " ").replace("\\\n", " ")
    # The rule separator is a colon followed by whitespace.  A Windows drive
    # colon (``C:\`` / ``C:/``) is followed by a path separator, so it cannot
    # be mistaken for it.
    sep = -1
    for i, c in enumerate(text):
        if c == ":" and (i + 1 >= len(text) or text[i + 1].isspace()):
            sep = i
            break
    if sep < 0:
        return []
    tokens: list[str] = []
    cur: list[str] = []
    i = sep + 1
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            # Make escapes remaining after line-join: ``\\``, ``\ ``, ``\#``.
            # A backslash followed by a letter is a Windows path separator
            # (``C:\Users\foo.h``) and must be kept.
            if nxt in ("\\", " ", "#"):
                cur.append(nxt)
                i += 2
                continue
            cur.append(c)
            i += 1
            continue
        if c.isspace():
            if cur:
                tokens.append("".join(cur))
                cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        tokens.append("".join(cur))
    return tokens


def _invalidate_dependents(cache_root: Path, changed: set[str]) -> int:
    """Delete cached objects whose depfile mentions a changed path.

    This is the cross-library half of the cache: a header owned by library A can
    be included by objects compiled for library B, so invalidation follows the
    recorded dependency graph instead of wiping every bundle.

    Returns the number of objects removed.
    """
    if not changed:
        return 0
    removed = 0
    for o_dir in _object_dirs(cache_root):
        dir_dirty = False
        for dep_file in o_dir.glob("*.d"):
            deps = _parse_depfile(dep_file)
            if not deps:
                continue
            if any(_norm(dep) in changed for dep in deps):
                dep_file.with_suffix(".o").unlink(missing_ok=True)
                dep_file.unlink(missing_ok=True)
                removed += 1
                dir_dirty = True
        if dir_dirty:
            _wipe_bundle_archives(o_dir.parent)
    return removed


def maybe_refresh_object_cache(
    cache_root: Path,
    *,
    build_dir: Path,
    core_path: Path,
    variant_path: Path,
    libraries: list[Library],
) -> None:
    """Drop stale cached objects when platform or library inputs change.

    **Content** drives invalidation, at per-file granularity:

    * platform (core + variant) headers: a changed header deletes only the
      objects whose depfile lists it;
    * library sources/headers: same rule, across every bundle (a BLE header
      invalidates BLEAudio objects that include it);
    * a library's metadata or the current ``build_opt.h`` bytes: that bundle's
      compile command may have changed, so the bundle is rebuilt and its
      dependents are invalidated.

    ``build_opt.h`` **bytes** and the SDK config still pick a different cache
    subtree in ``prepare_build`` (see ``FQBN.object_cache_key``); this function
    additionally guards the case where one caller reuses a *cache_root* for
    several ``build_dir`` values.
    """
    cache_root.mkdir(parents=True, exist_ok=True)
    stamps = cache_root / ".acmake_stamps"
    stamps.mkdir(parents=True, exist_ok=True)
    hashes = _FileHashCache(stamps / "file_hashes.json")
    build_opt = _build_opt_fingerprint(build_dir)

    # --- Platform headers (core + variant) ---------------------------------
    hdr_paths = _platform_header_paths(core_path, variant_path)
    hdr_manifest = _hash_files(hdr_paths, hashes)
    hdr_stamp = stamps / "platform_hdr.json"
    old_hdr = _load_stamp(hdr_stamp)
    if old_hdr is not None:
        changed = _changed_files(old_hdr["files"], hdr_manifest)
        _invalidate_dependents(cache_root, changed)
    # Legacy mtime-based stamp: seed fresh, never trigger a mass wipe.
    (stamps / "platform_hdr_fp").unlink(missing_ok=True)
    _write_stamp(hdr_stamp, {"v": _STAMP_VERSION, "files": hdr_manifest})

    # --- Libraries ---------------------------------------------------------
    for lib in libraries:
        bundle = _library_bundle_path(cache_root, lib)
        if not bundle.is_dir():
            continue
        meta = _library_meta_digest(lib)
        files = _hash_files(_library_cache_input_paths(lib), hashes)
        stamp_path = bundle / ".acmake_stamp.json"
        legacy_path = bundle / ".acmake_hdr_fp"
        old = _load_stamp(stamp_path)
        if old is None:
            # Migration: the legacy digest hashed content + build_opt.  Equal
            # means the objects are still valid; a difference means the old
            # code would have wiped this bundle, so do the same once.
            if legacy_path.is_file():
                try:
                    legacy = legacy_path.read_text(encoding="utf-8").strip()
                except OSError:
                    legacy = ""
                current = hashlib.sha256(
                    f"{_legacy_library_content_fingerprint(lib)}\0{build_opt}".encode("ascii")
                ).hexdigest()
                if legacy and legacy != current:
                    _wipe_object_dir(bundle / "o")
                    _invalidate_dependents(cache_root, set(files))
        else:
            if old.get("meta") != meta or old.get("build_opt") != build_opt:
                # The compile command itself may differ (include roots / flags):
                # rebuild this bundle and everything that consumes it.
                _wipe_object_dir(bundle / "o")
                _invalidate_dependents(
                    cache_root, set(files) | {_norm(p) for p in old["files"]}
                )
            else:
                changed_lib = _changed_files(old["files"], files)
                if changed_lib:
                    # A deleted TU has no remaining depfile, so drop any cached <Lib>.a too.
                    _wipe_bundle_archives(bundle)
                _invalidate_dependents(cache_root, changed_lib)
        legacy_path.unlink(missing_ok=True)
        _write_stamp(
            stamp_path,
            {
                "v": _STAMP_VERSION,
                "meta": meta,
                "build_opt": build_opt,
                "files": files,
            },
        )

    hashes.save()


def clear_entire_object_cache(temp_parent: Path | None = None) -> Path:
    """Remove ``<temp>/acmake_objcache``. Returns the path removed or that would be removed."""
    import tempfile

    base = Path(temp_parent or tempfile.gettempdir()) / "acmake_objcache"
    if base.is_dir():
        shutil.rmtree(base)
    return base
