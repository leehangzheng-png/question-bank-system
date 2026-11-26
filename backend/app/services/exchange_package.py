"""Bounded, non-extracting reader for portable question packages."""
from dataclasses import dataclass
import hashlib
import io
import json
import stat
import struct
import zipfile
import zlib

from pydantic import ValidationError

from app.exceptions import AppError, BadRequestError, PayloadTooLargeError
from app.schemas.exchange import ExchangeManifest
from app.services.image_validation import validate_image

MAX_ARCHIVE_BYTES = 30 * 1024 * 1024
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 10001


@dataclass(frozen=True)
class ExchangePackage:
    manifest: ExchangeManifest
    assets: dict[str, bytes]


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON键重复')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('JSON不能包含非有限数值')


def _check_directory(data):
    # Bound the directory count before ZipFile allocates per-member objects.
    marker = data.rfind(b'PK\x05\x06', max(0, len(data) - 65557))
    if marker < 0 or marker + 22 > len(data):
        raise ValueError('ZIP目录缺失')
    _, disk, start_disk, count_disk, count, size, offset, comment = struct.unpack_from('<4s4H2LH', data, marker)
    if disk or start_disk or count != count_disk or marker + 22 + comment != len(data):
        raise ValueError('不支持分卷或尾部附加数据')
    if count > MAX_ENTRIES:
        raise PayloadTooLargeError('题库包成员数量超限')
    if offset + size != marker or not data.startswith(b'PK\x03\x04'):
        raise ValueError('不支持ZIP64或附加前缀')
    # EOCD counts are untrusted: ZipFile actually allocates from directory size.
    cursor, actual = offset, 0
    while cursor < marker:
        if cursor + 46 > marker or data[cursor:cursor + 4] != b'PK\x01\x02':
            raise ValueError('ZIP目录记录不完整')
        name_size, extra_size, comment_size = struct.unpack_from('<HHH', data, cursor + 28)
        end = cursor + 46 + name_size + extra_size + comment_size
        if end > marker or not name_size:
            raise ValueError('ZIP目录字段长度无效')
        if b'\x00' in data[cursor + 46:cursor + 46 + name_size]:
            raise ValueError('ZIP成员名包含空字符')
        actual += 1
        if actual > MAX_ENTRIES:
            raise PayloadTooLargeError('题库包成员数量超限')
        cursor = end
    if actual != count:
        raise ValueError('ZIP目录成员数量不一致')
    return count


def read_package(data: bytes) -> ExchangePackage:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise PayloadTooLargeError('题库包不能超过30MiB')
    try:
        count = _check_directory(data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(infos) != count or len(set(names)) != len(names) or 'manifest.json' not in names:
                raise ValueError('ZIP成员重复或缺少清单')
            if sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
                raise PayloadTooLargeError('题库包解包大小超过64MiB')
            for info in infos:
                mode = stat.S_IFMT(info.external_attr >> 16)
                if (info.orig_filename != info.filename or info.is_dir() or mode not in (0, stat.S_IFREG) or info.flag_bits & 1
                        or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ValueError('成员必须是未加密的普通文件')
            manifest_info = archive.getinfo('manifest.json')
            if manifest_info.file_size > MAX_MANIFEST_BYTES:
                raise PayloadTooLargeError('题库清单不能超过8MiB')
            with archive.open(manifest_info) as stream:
                raw = stream.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise PayloadTooLargeError('题库清单不能超过8MiB')
            manifest = ExchangeManifest.model_validate(json.loads(raw.decode('utf-8'),
                object_pairs_hook=_object, parse_constant=_invalid_constant))
            expected = {'manifest.json'} | {f'assets/{asset.sha256}' for asset in manifest.assets}
            if set(names) != expected:
                raise ValueError('ZIP成员与清单不一致')
            assets = {}
            for asset in manifest.assets:
                info = archive.getinfo(f'assets/{asset.sha256}')
                if info.file_size != asset.size:
                    raise ValueError('图片大小不一致')
                with archive.open(info) as stream:
                    payload = stream.read(asset.size + 1)
                if len(payload) != asset.size or hashlib.sha256(payload).hexdigest() != asset.sha256:
                    raise ValueError('图片摘要不一致')
                validate_image(payload)
                assets[asset.sha256] = payload
            return ExchangePackage(manifest, assets)
    except PayloadTooLargeError:
        raise
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, RecursionError, EOFError, struct.error, zlib.error,
            zipfile.BadZipFile, ValidationError, AppError) as exc:
        raise BadRequestError('题库包格式、版本、字段或图片校验失败') from exc
