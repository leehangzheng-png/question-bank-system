# Project SQLite runtime

SQLite 3.53.4 is public domain: https://www.sqlite.org/copyright.html

Official downloads: https://www.sqlite.org/download.html

- `https://www.sqlite.org/2026/sqlite-dll-win-x64-3530400.zip`
  SHA3-256: `deddee963c810d1eeac3ce5e15c7c41da21a1c54d7a39cf54fbf577d2f50de3a`
  Extracted `win-x64/sqlite3.dll` SHA256:
  `ab57d0437795ecc757cb693f32ea224173fa9856594d95cfa6b5033e645cd1ec`
- `https://www.sqlite.org/2026/sqlite-amalgamation-3530400.zip`
  SHA3-256: `628a44cfe82c66aed1ccbbe85a562d2e33ebe64b3288981ed76285612227934e`
  Pinned source archive for Linux CI/container builds.

`sitecustomize.py` loads the x64 DLL before `_sqlite3`, when this backend directory
is on `PYTHONPATH` at startup (required for pytest/coverage, which imports SQLite
before the application). The `app` package also invokes the same minimal loader for
entry points that import the application first. This does not replace system
Python or its DLL. SQLite WAL admission rejects an already-loaded affected version.
Other platforms must supply a patched SQLite runtime before starting export tasks.

Linux builds use `python tools/build_sqlite.py --output <private-runtime-directory>`.
The script verifies SHA3 and the declared 3.53.4 version before compiling the two
exact source members; set `LD_LIBRARY_PATH` to that directory before Python starts.
It never replaces the system SQLite or Python. Docker builds into `/opt/qbank-sqlite`;
CI uses a runner temporary directory. `--verify-only` also runs on Windows.

Reason: snapshot reads must coexist with durable cancellation/progress writes.
SQLite's WAL-reset fix is required: https://www.sqlite.org/wal.html#walresetbug
