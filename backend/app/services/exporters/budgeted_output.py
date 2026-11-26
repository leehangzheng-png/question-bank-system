"""A binary sink bounds maximum file extent, including archive seek-back writes."""
from app.exceptions import PayloadTooLargeError

class BudgetedOutput:
    def __init__(self, target, max_bytes):
        if max_bytes < 1:
            raise ValueError('输出预算必须为正数')
        self.target = target
        self.max_bytes = max_bytes
        position = target.tell()
        extent = target.seek(0, 2)
        target.seek(position)
        if extent > max_bytes:
            raise PayloadTooLargeError('导出结果超出输出预算')
        self.max_extent = extent

    def write(self, data):
        view = memoryview(data).cast('B')
        if self.target.tell() + view.nbytes > self.max_bytes:
            raise PayloadTooLargeError('导出结果超出输出预算')
        written = self.target.write(view)
        self.max_extent = max(self.max_extent, self.target.tell())
        return written

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def seek(self, offset, whence=0):
        previous = self.target.tell()
        position = self.target.seek(offset, whence)
        if position > self.max_bytes:
            self.target.seek(previous)
            raise PayloadTooLargeError('导出结果超出输出预算')
        return position

    def tell(self):
        return self.target.tell()

    def flush(self):
        return self.target.flush()

    def truncate(self, size=None):
        size = self.tell() if size is None else size
        if size > self.max_bytes:
            raise PayloadTooLargeError('导出结果超出输出预算')
        return self.target.truncate(size)

    def __getattr__(self, name):
        return getattr(self.target, name)
