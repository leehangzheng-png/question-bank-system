"""Read only the bounded Equation Native stream; never instantiate an OLE server."""
from io import BytesIO
import struct

from docx.oxml.ns import qn
from loguru import logger
import olefile

from app.exceptions import BadRequestError
from app.services.mtef_math import MAX_BYTES, mtef_to_latex

OLE = '{urn:schemas-microsoft-com:office:office}OLEObject'
MAX_OLE_BYTES = 1024 * 1024


def read_equation(part, element):
    objects = list(element.iter(OLE))
    if not objects:
        return None
    if len(objects) != 1:
        return None
    obj = objects[0]
    rid = obj.get(qn('r:id'))
    if not rid:
        return None
    rel = part.rels.get(rid)
    if rel is None or rel.is_external or not rel.reltype.endswith('/oleObject') or obj.get('Type') != 'Embed':
        raise BadRequestError('Word公式对象关系缺失或为外部链接；请将公式嵌入文档后导入')
    data = rel.target_part.blob
    if len(data) > MAX_OLE_BYTES or not data.startswith(olefile.MAGIC):
        return None
    try:
        with olefile.OleFileIO(BytesIO(data), raise_defects=olefile.DEFECT_INCORRECT) as container:
            stream = ['Equation Native']
            if not container.exists(stream):
                return None
            size = container.get_size(stream)
            if not 28 <= size <= MAX_BYTES+28:
                return None
            with container.openstream(stream) as incoming:
                payload = incoming.read(MAX_BYTES+29)
        header_size, version, _, body_size = struct.unpack_from('<IHHI', payload)
        if header_size != 28 or version != 2 or body_size != len(payload)-28:
            return None
        return mtef_to_latex(payload[28:])
    except (OSError, ValueError, struct.error, RecursionError, IndexError, KeyError):
        # No binary/source content in logs. The caller retains the original preview.
        logger.warning('旧式公式未通过完整二进制解析，保留来源预览')
        return None
