"""Project-local Python startup: bind the verified SQLite library before coverage."""
from sqlite_runtime import load_sqlite_library

load_sqlite_library()
