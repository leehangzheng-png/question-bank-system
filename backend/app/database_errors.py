"""Recognize transient database contention without exposing SQL or parameters."""


def is_database_busy(exc) -> bool:
    original = getattr(exc, 'orig', exc)
    code = getattr(original, 'sqlite_errorcode', None)
    if isinstance(code, int) and code & 255 in (5, 6):
        return True
    args = getattr(original, 'args', ())
    return bool(args and args[0] in (1205, 1213, 3572))
