# acmake — Arduino CMake builder

Python CLI that resolves an **FQBN**, discovers locally installed **Arduino cores and libraries**, generates **CMake + Ninja** build files from `platform.txt` / `boards.txt` recipes, compiles sketches, and can run **upload** patterns.

## Requirements

- Python 3.10+
- **CMake** 3.20+ and **Ninja** on `PATH`
- Arduino packages in the usual data directory (e.g. `~/Library/Arduino15` on macOS)
- Optional: **`arduino-preprocessor`** on `PATH` (or next to `arduino-cli`) for `.ino` prototype generation

## How to run the program

Use any one of these; the CLI is the same (`compile`, `upload`, `cache-clear`, `board`).

| Method | When |
|--------|------|
| `acmake …` | After `pip install -e .` or a normal install; `acmake` is on `PATH`. |
| `python -m acmake …` | Installed package; avoids shadowing by a local `acmake.py`. |
| `python3 acmake.py …` | From this repository root, without installing (prepends `src/` on `sys.path`). |
| `chmod +x acmake.py && ./acmake.py …` | Same as above if the file is executable. |
| `python3 arduino_cmake.py …` | **Portable** single file in the repo root (or copy it anywhere). Extracts the bundled `acmake` package under `~/.cache/arduino_cmake_portable/<id>/` on first use. |
| `./arduino_cmake.py …` | After `chmod +x arduino_cmake.py`. |

To rebuild `arduino_cmake.py` after changing sources under `src/acmake/`:

```bash
python3 tools/gen_arduino_cmake_portable.py
```

### Install (editable, for development)

```bash
pip install -e ".[dev]"
```

## Global options (all subcommands)

These apply before the subcommand name:

| Option | Description |
|--------|-------------|
| `-h`, `--help` | Show help for the top-level parser or `acmake <subcommand> -h`. |
| `-v` / `-vv` | Increase verbosity (`-v`: print CMake configure/build commands; `-vv`: more internal detail). |
| `--data-dir DIR` | Arduino **data** directory (Board Manager cores, tools). Default: `ARDUINO_DIRECTORIES_DATA` or OS default (e.g. `~/Library/Arduino15`). |
| `--user-dir DIR` | Sketchbook / **user** directory (sketches, user `hardware/`, `libraries/`). Default: `ARDUINO_DIRECTORIES_USER`, else **`~/Arduino`** on Linux or **`~/Documents/Arduino`** on macOS and Windows. |

## `acmake compile`

Generate CMake in the build directory, run CMake + Ninja, run optional post-build hooks, then print size / library summaries.

| Option | Required | Description |
|--------|----------|-------------|
| `--fqbn` | yes | Board FQBN, e.g. `arduino:avr:uno` or `espressif:esp32:esp32s3:PartitionScheme=default,CPUFreq=240`. **Quote** the whole value in the shell so commas stay in one argument. |
| `--sketch` | yes | Path to the sketch folder (the directory that contains the `.ino` files). |
| `--build-path` | no | Build output directory (same as `arduino-cli --build-path`). Default: `<sketch>/build`. |
| `--output-dir` | no | Alias for `--build-path` when `--build-path` is not set. |
| `--ide-version` | no | Value for `runtime.ide.version` style defines (default: `10607`). |
| `--clean` | no | Delete the build directory before configuring. |
| `--no-preprocessor` | no | Skip `arduino-preprocessor`; concatenates `.ino` files only (may break link if the sketch needs prototypes). |
| `--export-binaries` | no | After a successful build, copy the built artifacts (files named after `build.project_name`) to `<sketch>/build/<vendor>.<arch>.<board>`, bracketed by `recipe.hooks.savehex.presavehex` / `postsavehex` (same idea as `arduino-cli --export-binaries`). |
| `--export-dir DIR` | no | Export built artifacts to `DIR` (implies `--export-binaries`; same as `arduino-cli --export-dir`). |
| `--no-object-cache` | no | Keep all `.o` files and `core.a` under the sketch build dir instead of the shared temp cache (see below). |
| `--warnings LEVEL` | no | One of `none`, `default`, `more`, `all`: sets ``compiler.warning_flags`` from ``compiler.warning_flags.<LEVEL>`` in ``platform.txt`` (same as arduino-cli ``--warnings``). With the shared object cache on, this selects a separate cache subtree so flags stay consistent. |
| `--build-property KEY=VALUE` | no | Override a merged platform/board property (repeatable; same as arduino-cli ``--build-property``). First ``=`` separates key from value, so values may contain ``=``. Changes the object-cache bucket when the shared cache is on. |

Examples:

```bash
acmake compile --fqbn arduino:avr:uno --sketch /path/to/Blink
acmake compile --fqbn arduino:avr:uno --sketch /path/to/Blink --clean
acmake compile --fqbn arduino:avr:uno --sketch /path/to/Blink --build-path /tmp/mybuild
acmake compile --fqbn arduino:avr:uno --sketch /path/to/Blink --no-preprocessor
acmake compile --fqbn arduino:avr:uno --sketch /path/to/Blink --export-binaries
acmake -v compile --fqbn arduino:avr:uno --sketch /path/to/Blink
acmake compile --fqbn 'espressif:esp32:esp32s3:USBMode=default' --sketch /path/to/MySketch \
  --data-dir ~/Library/Arduino15 --user-dir ~/Documents/Arduino
acmake compile --fqbn espressif:esp32:esp32s3 --sketch /path/to/Sketch \
  --build-property 'compiler.warning_flags.all=-Wall -Werror=all -Wextra'
```

### Platform hooks (`recipe.hooks.*`)

All Arduino platform-spec hook phases are supported and run at their documented boundaries:

| Phase | Runs |
|-------|------|
| `recipe.hooks.prebuild` | before sketch preprocessing and library discovery |
| `recipe.hooks.sketch.prebuild` | immediately before sketch compilation |
| `recipe.hooks.sketch.postbuild` | immediately after sketch compilation |
| `recipe.hooks.libraries.prebuild` | immediately before library compilation |
| `recipe.hooks.libraries.postbuild` | immediately after library compilation |
| `recipe.hooks.core.prebuild` | immediately before core/variant compilation |
| `recipe.hooks.core.postbuild` | immediately after core/variant compilation (`core.a` built) |
| `recipe.hooks.linking.prelink` | immediately before linking |
| `recipe.hooks.linking.postlink` | immediately after linking |
| `recipe.hooks.objcopy.preobjcopy` | after `linking.postlink`, before `recipe.objcopy.*` |
| `recipe.hooks.objcopy.postobjcopy` | after all `recipe.objcopy.*` outputs |
| `recipe.hooks.savehex.presavehex` | before exporting binaries (`--export-binaries` / `--export-dir`) |
| `recipe.hooks.savehex.postsavehex` | after exporting binaries |

Hook commands are expanded with the merged platform/board properties (plus runtime tool paths) and run from the build directory, in numeric `NUMBER` order, through the platform’s shell (`/bin/sh`, or `cmd`/`bash` on Windows). `{...}` placeholders are expanded before execution.

Sketch, library, core, and linking hooks need exact ordering, so when any of them exist acmake builds one Ninja milestone target per stage (sketch → libraries → core → link → objcopy) and runs the matching hooks between stages. When none of those hooks are defined, acmake keeps the faster single-invocation parallel build. `objcopy` hooks are always embedded in the generated CMake/Ninja graph.

### Shared object cache (default on)

Object files for **core**, **variant**, and **each linked library** are shared under the system temp directory. The cache directory name is **32 hex characters**: SHA-256 (first 32 hex chars) of ``FQBN.to_string()`` + a NUL + the board package **version** string from ``platform.txt`` / expanded properties (so different core package versions never share the same cache tree). The SHA-256 **hex digest of ``build_opt.h`` bytes** in the current sketch ``build/`` directory is also mixed in (same bytes → same subtree, including across different examples; different bytes → a separate subtree). When the platform defines ``compiler.sdk.path`` (e.g. the ESP32 core's ``esp32-arduino-libs``), a ``sdk=…`` digest of that SDK's config inputs — the generated ``sdkconfig`` plus the ``flags/*`` define / include files — is mixed in as well, so regenerating the SDK with a different Kconfig (which does **not** bump the core package version) gets its own subtree instead of reusing ``.o`` files compiled against the old ``sdkconfig``. If you pass ``--warnings <LEVEL>``, a ``warnings=<LEVEL>`` segment is mixed into that hash so cached objects are not reused across different warning levels. If you pass one or more ``--build-property`` flags, a digest of those strings is added as ``props=…`` for the same reason. The **per-sketch build dir** defaults to ``<sketch>/build`` (override with ``--build-path``).

Layout (sketch ``.o`` files stay under the sketch build dir):

- ``<temp>/acmake_objcache/<32-hex-key>/core/o/…`` and ``…/core/core.a``
- ``<temp>/acmake_objcache/<32-hex-key>/variant/o/…``
- ``<temp>/acmake_objcache/<32-hex-key>/lib/<LibraryName>_<hash>/o/…`` (plus ``…/<LibraryFolder>.a`` for 1.5 libraries with ``dot_a_linkage=true``)

**Invalidation (before each compile):** fingerprints under ``<cache>/.acmake_stamps/`` track when to delete cached ``.o`` (Ninja then rebuilds). Invalidation is **per translation unit**: a changed header deletes only the cached objects whose depfile lists it, so editing one file never wipes the core or unrelated libraries.

1. **Content, not mtimes:** a per-file hash cache (``<cache>/.acmake_stamps/file_hashes.json``) records size + mtime + SHA-256. Files whose stat changed are re-hashed; if the bytes are the same (``touch``, a fresh clone, an indexer), nothing is invalidated. Changed **core / variant headers** are tracked in ``platform_hdr.json``; changed **library sources / headers** in each bundle's ``.acmake_stamp.json``. The objects that depend on a changed file — in any bundle, including across libraries — are removed through their depfiles. ``build_opt.h`` **contents** select a **different** cache subtree (see the cache key paragraph above), so toggling flags does not destroy another subtree’s objects. ``build_opt.h`` is **not** scanned as a C header; it is **not** given default ``#pragma once`` or other boilerplate—only your sketch’s ``build_opt.h`` is copied when present, otherwise an **empty** file is created for recipes that ``-include`` it (build flags / defines only).
2. **Per core ``.o``:** After invalidation, each core object is rebuilt when its **``.c`` / ``.cpp`` / …** is newer than the ``.o`` (see ``cache_compile.py``). If the cached ``.o`` is already not older than the source, CMake omits that compile custom command so Ninja does not spawn ``cache_compile.py``; the path is still a link / ``core.a`` input.
3. **Per library subtree:** each bundle's ``.acmake_stamp.json`` records its install path, include roots, ``library.properties`` bytes, the **``build_opt.h`` content** digest for the current sketch ``build/`` copy, and the per-file content manifest. Content changes are resolved per object (1). A change to the metadata or ``build_opt`` only rebuilds that bundle (plus every object that includes its headers), because the compile command itself may have changed. In normal use the cache subtree already matches those digests (see cache key); the stamp still catches odd cases (e.g. one cache path reused with different ``build_dir`` values).
4. **Per library ``.o``:** Same mtime rule as (2) for the translation unit source.

**CMake** still runs ``<python> <path/to/cache_compile.py> …`` for cached compiles (no ``acmake`` package needed on ``PYTHONPATH``). Cached depfiles are written next to the shared ``.o`` (``-MF`` is added when a recipe only has ``-MMD``) so they survive a new sketch build dir and drive (1). Ninja **DEPFILE** is not used for those rules on purpose: a fresh build dir has no ``.ninja_deps`` record, which would force a rebuild. Sketch objects do use Ninja **DEPFILE**, under ``<sketch build>/.acmake_deps/``.

- **Clear everything:** ``acmake cache-clear`` removes the entire ``<temp>/acmake_objcache`` directory (all FQBNs / versions).
- Disable cache for one build: ``acmake compile … --no-object-cache`` (``upload`` has the same flag).
- Environment: ``ACMAKE_OBJECT_CACHE=0`` (``false``, ``no``, ``off`` also turn it off).
- ``ccache``: if ``ccache`` is on ``PATH``, compile recipes are prefixed with it (Arduino custom commands, not ``CMAKE_C_COMPILER_LAUNCHER``). Disable with ``ACMAKE_CCACHE=0``.
- ``-v`` logs the resolved cache path as ``object cache: …``.

``build_opt.h`` is copied from the sketch only when bytes differ (so mtimes do not churn every run). ``sketch.cpp`` from the preprocessor is written only when output bytes differ. Library discovery and CMake dependency lists use deterministic ordering so ``CMakeLists.txt`` stays stable when nothing real changed. For shared-cached **core, variant, and library** compiles, paths under the sketch ``build_dir`` from recipe ``@…`` stubs (e.g. ``build_opt.h``) are omitted from Ninja ``DEPENDS`` so a brand-new example ``build/`` does not make Ninja re-run those TUs; the compiler argv still includes those files, and (1)–(3) still invalidate when they matter. Sketch translation units keep the full DEPENDS list. Each cached library TU also gets its own ``-I`` list (core + variant + that library + others it pulls in via ``depends=`` or ``#include`` tokens among **already linked** libraries), not the whole sketch link set, so ``WiFi.cpp`` compiles the same across examples that add unrelated libraries. For those same rules, ``-MF`` points next to the shared ``.o`` (an absolute path inside the cache subtree), so the rule text is identical for every sketch that shares the cache and the depfile survives a new example's ``build/`` directory. ESP32 also puts ``-I{build.source.path}`` in ``compiler.cpreprocessor.flags``; that flag is **removed** from cached core/variant/lib recipes only (sketch translation units keep it) so the rule text does not embed each example’s ``.ino`` directory path. ``cmake -S … -B …`` runs only until ``CMakeCache.txt`` and ``build.ninja`` exist; later builds use ``cmake --build`` only.

## `acmake cache-clear`

Deletes the whole shared object cache directory (``<temp>/acmake_objcache``). No arguments. Use after toolchain upgrades or if you want a clean slate for all boards.

## `acmake upload`

Resolves the same FQBN/sketch/build layout as `compile`, then runs the platform’s `upload.tool` recipe (e.g. `esptool`, `avrdude`).

| Option | Required | Description |
|--------|----------|-------------|
| `--fqbn` | yes | Same as `compile`. |
| `--sketch` | yes | Sketch directory. |
| `--port` | yes | Serial device, e.g. `/dev/cu.usbmodem14101` or `COM3`. |
| `--build-path` | no | Build directory (default: same as `compile`, `<sketch>/build`). |
| `--output-dir` | no | Alias for `--build-path` when `--build-path` is not set. |
| `--ide-version` | no | Same default as `compile`. |
| `--no-preprocessor` | no | Same meaning as `compile` (must match how the build was produced if you rely on sketch.cpp layout). |
| `--dry-run` | no | Print the upload command only; do not run it. |
| `--no-object-cache` | no | Same as for `compile`: skip the shared object cache when resolving the build plan. |
| `--warnings LEVEL` | no | Same as `compile`: ``compiler.warning_flags.<LEVEL>`` from ``platform.txt``. |
| `--build-property KEY=VALUE` | no | Same as `compile`: override one platform/board property (repeatable). |

Examples:

```bash
acmake upload --fqbn arduino:avr:uno --sketch /path/to/Blink --port /dev/cu.usbmodem14101
acmake upload --fqbn espressif:esp32:esp32s3 --sketch /path/to/Sketch --port /dev/cu.usbserial-* --dry-run
acmake upload --fqbn arduino:avr:uno --sketch /path/to/Blink --port COM5 --build-path /tmp/mybuild
```

## `acmake board`

List installed board FQBNs discovered from the data directory, user directory, and optional sketch-local `hardware/` trees.

| Option | Required | Description |
|--------|----------|-------------|
| `--sketch DIR` | no | Repeatable. For each sketch, also list boards under `<sketch>/hardware/…`. |

Examples:

```bash
acmake board
acmake board --sketch /path/to/MySketch
acmake board --sketch /path/to/A --sketch /path/to/B
```

## Environment variables

Same semantics as Arduino CLI:

- **`ARDUINO_DIRECTORIES_DATA`** — data directory (cores, built-in tools).
- **`ARDUINO_DIRECTORIES_USER`** — user directory (sketchbook, user `hardware/`, `libraries/`). If unset, acmake uses **`~/Arduino`** on Linux and **`~/Documents/Arduino`** on macOS and Windows (same idea as Arduino IDE defaults).

You can override per invocation with `--data-dir` and `--user-dir`.

## Custom cores next to a sketch

If a core lives under the sketch (portable layout), put it at:

`<sketch>/hardware/<vendor>/<arch>/<version>/` (with `platform.txt` and `boards.txt` like Board Manager packages).

`compile` / `upload` resolve **sketch `hardware/` first**, then the sketchbook `hardware/` folder, then `Arduino15/packages/`. When choosing a version folder under `hardware/<vendor>/<arch>/`, only subdirectories that contain **`platform.txt`** are considered (so a sibling **`libraries/`** tree does not get mistaken for a core release).

Tools are still resolved from `packages/` and from that platform’s own `tools/` directory when present.

## Limitations

Cores that do not use `recipe.c.combine.pattern` / standard objcopy recipes may need extra support. Conformance is validated incrementally against installed `arduino-cli` where available.
