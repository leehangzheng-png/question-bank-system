"""Standard-library-only, called inside the admitted Windows metafile worker."""


def framed_wmf_to_emf(data, width, height, dpi):
    """Supply the Word picture frame when GDI resolves WMF font metrics.

    A WMF has no physical frame. Passing NULL METAFILEPICT makes Windows use
    the device surface instead, which can stretch glyphs while text advances
    retain their original positions. xExt/yExt are hundredths of a millimetre.
    """
    import ctypes as C
    from ctypes import wintypes as W

    class MetafilePict(C.Structure):
        _fields_ = [('mm', C.c_int), ('xExt', C.c_int), ('yExt', C.c_int), ('hMF', W.HANDLE)]

    if not (0 < width <= 65535 and 0 < height <= 65535 and dpi > 0):
        raise ValueError('Invalid metafile output dimensions')
    gdi = C.WinDLL('gdi32', use_last_error=True)
    gdi.CreateCompatibleDC.argtypes = [W.HDC]
    gdi.CreateCompatibleDC.restype = W.HDC
    gdi.DeleteDC.argtypes = [W.HDC]
    gdi.DeleteDC.restype = W.BOOL
    gdi.SetWinMetaFileBits.argtypes = [W.UINT, C.c_void_p, W.HDC, C.POINTER(MetafilePict)]
    gdi.SetWinMetaFileBits.restype = W.HANDLE
    gdi.GetEnhMetaFileBits.argtypes = [W.HANDLE, W.UINT, C.c_void_p]
    gdi.GetEnhMetaFileBits.restype = W.UINT
    gdi.DeleteEnhMetaFile.argtypes = [W.HANDLE]
    gdi.DeleteEnhMetaFile.restype = W.BOOL

    payload = data[22:] if data.startswith(b'\xd7\xcd\xc6\x9a') else data
    frame = MetafilePict(8, max(1, round(width * 2540 / dpi)), max(1, round(height * 2540 / dpi)), None)
    dc = gdi.CreateCompatibleDC(None)
    if not dc:
        raise OSError('Metafile reference context unavailable')
    handle = None
    try:
        raw = C.create_string_buffer(payload)
        handle = gdi.SetWinMetaFileBits(len(payload), raw, dc, C.byref(frame))
        if not handle:
            raise OSError('Framed metafile conversion failed')
        size = gdi.GetEnhMetaFileBits(handle, 0, None)
        if not 88 <= size <= 8 * 1024**2:
            raise ValueError('Converted metafile byte budget exceeded')
        output = C.create_string_buffer(size)
        if gdi.GetEnhMetaFileBits(handle, size, output) != size:
            raise OSError('Converted metafile output incomplete')
        return output.raw
    finally:
        if handle:
            gdi.DeleteEnhMetaFile(handle)
        gdi.DeleteDC(dc)
