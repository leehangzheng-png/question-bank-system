"""最小有效 WMF/EMF 线段，不包含用户题目或外部资源。"""
import struct


def wmf_line(width=100, height=50, inch=100):
    def record(kind, *values):
        return struct.pack('<IH', 3 + len(values), kind) + struct.pack('<' + 'h' * len(values), *values)
    records = [record(0x0103, 8), record(0x020B, 0, 0), record(0x020C, height, width),
               record(0x0214, 5, 10), record(0x0213, height - 5, width - 10), record(0)]
    header = struct.pack('<HHHIHIH', 1, 9, 0x300, 9 + sum(len(r) // 2 for r in records),
                         0, max(len(r) // 2 for r in records), 0)
    placeable = struct.pack('<IHhhhhHI', 0x9AC6CDD7, 0, 0, 0, width, height, inch, 0)
    checksum = 0
    for value in struct.unpack('<10H', placeable):
        checksum ^= value
    return placeable + struct.pack('<H', checksum) + header + b''.join(records)


def emf_line(width=100, height=50, frame_width=2540, frame_height=1270):
    records = [struct.pack('<IIii', 27, 16, 10, 5),
               struct.pack('<IIii', 54, 16, width - 10, height - 5),
               struct.pack('<IIIII', 14, 20, 0, 0, 20)]
    header = struct.pack('<II4i4iIIIIHHIII4i', 1, 88, 0, 0, width, height,
                         0, 0, frame_width, frame_height, 0x464D4520, 0x10000,
                         88 + sum(map(len, records)), 1 + len(records), 1, 0,
                         0, 0, 0, width, height, 25, 12)
    return header + b''.join(records)


def standard_wmf_text():
    """Four separated glyphs in an externally sized MM_ANISOTROPIC picture."""
    def record(kind, body=b''):
        body += b'\0' * (len(body) % 2)
        return struct.pack('<IH', 3 + len(body)//2, kind) + body
    font = struct.pack('<5h8B32s', -384, 0, 0, 0, 400, 0, 0, 0, 0, 0, 2, 0, 16, b'Times New Roman')
    records = [record(0x0102,struct.pack('<h',1)), record(0x020B,struct.pack('<hh',0,0)),
        record(0x020C,struct.pack('<hh',500,2400)),record(0x02FB,font),record(0x012D,struct.pack('<H',0)),
        record(0x012E,struct.pack('<H',25)),record(0x0214,struct.pack('<hh',400,100)),
        record(0x0A32,struct.pack('<4h',0,0,4,0)+b'WWWW'+struct.pack('<4h',500,500,500,500)),
        record(0x01F0,struct.pack('<H',0)),record(0)]
    header = struct.pack('<HHHIHIH',1,9,0x300,9+sum(len(r)//2 for r in records),1,max(len(r)//2 for r in records),0)
    return header+b''.join(records)
