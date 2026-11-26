"""Bounded binary mysqldump streaming; never expose client diagnostics."""
import gzip
import logging
import subprocess
import sys
import threading

from app.exceptions import BadRequestError, PayloadTooLargeError

logger = logging.getLogger(__name__)


def dump_to_gzip(command, environment, destination, *, timeout, max_raw_bytes, max_archive_bytes):
    # Open before spawning: an existing recovery point must never be touched.
    output = destination.open('xb')
    process = None
    timer = None
    expired = threading.Event()
    successful = False
    try:
        with output:
            try:
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           env=environment, close_fds=True,
                                           creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
            except OSError:
                raise BadRequestError('MySQL备份客户端不可用') from None

            def expire():
                expired.set()
                try:
                    process.kill()
                except OSError as exc:
                    logger.warning('MySQL备份超时终止未完成: %s', type(exc).__name__)

            timer = threading.Timer(timeout, expire)
            timer.daemon = True
            timer.start()
            total = 0
            with gzip.GzipFile(fileobj=output, mode='wb') as compressed:
                while chunk := process.stdout.read(min(256 * 1024, max_raw_bytes - total + 1)):
                    total += len(chunk)
                    if total > max_raw_bytes:
                        raise PayloadTooLargeError('MySQL备份转储超过大小限制')
                    compressed.write(chunk)
                    if output.tell() > max_archive_bytes:
                        raise PayloadTooLargeError('MySQL备份压缩文件超过大小限制')
            returncode = process.wait()
            if expired.is_set():
                raise BadRequestError('MySQL备份超时，请稍后重试')
            if returncode != 0 or total == 0:
                raise BadRequestError('MySQL备份失败，请检查数据库权限与连接')
            if output.tell() > max_archive_bytes:
                raise PayloadTooLargeError('MySQL备份压缩文件超过大小限制')
        successful = True
    except OSError:
        raise BadRequestError('MySQL备份文件暂不可用') from None
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()
        output.close()
        if not successful:
            try:
                destination.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning('MySQL备份暂存文件清理未完成: %s', type(exc).__name__)
