"""限流器不得按系统代码页二次解码 backend/.env。

历史故障：slowapi 在 config_filename 未指定且当前目录存在 .env 时，会把 .env 交给
Starlette 的 Config，而后者用 open() 的默认编码读取；简体中文 Windows（cp936）下
.env 一旦出现非 ASCII 字节，import app.limiter 就 UnicodeDecodeError 退出。
限流器不需要从文件读任何配置，这条回归把「根本不读那个文件」钉住。
"""
import importlib

import app.limiter


def test_limiter_does_not_read_the_dotenv_with_the_system_codepage(tmp_path, monkeypatch):
    # 0xff/0xfe 在 UTF-8 和 GBK 下都不是合法字节：任何代码页读它都会抛解码错误
    (tmp_path / '.env').write_bytes(b'LEGACY_NOTE=\xff\xfe\x00\n')
    monkeypatch.chdir(tmp_path)

    try:
        module = importlib.reload(app.limiter)
        assert not module.limiter.app_config.file_values, \
            '限流器不该从 .env 读任何配置：它没有需要从那里取的键'
    finally:
        # 无论断言成败都回到原工作目录重新加载，别把替身模块留给后面的用例
        monkeypatch.undo()
        importlib.reload(app.limiter)
