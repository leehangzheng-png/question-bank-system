"""Public image-save APIs preserve distinct assets and compensate failed writes."""
import asyncio
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import pytest

from app.config import settings
from app.services.image_service import ImageService
from tests.image_fixtures import make_image


@pytest.mark.asyncio
async def test_stream_image_saves_are_unique_at_same_time(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr("time.time", lambda: 1234.0)
    service = ImageService()
    first, second = make_image(color="red"), make_image(color="blue")
    paths = await asyncio.gather(
        asyncio.to_thread(service.save, BytesIO(first), 1, 0, "first.png"),
        asyncio.to_thread(service.save, BytesIO(second), 1, 0, "second.png"),
    )
    assert paths[0] != paths[1]
    assert (tmp_path / paths[0]).read_bytes() == first
    assert (tmp_path / paths[1]).read_bytes() == second


def test_explicit_asset_id_collision_does_not_overwrite_existing_image(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    service = ImageService()
    first, second = make_image(color="red"), make_image(color="blue")
    path = service.save_bytes(first, 1, 0, asset_id="a" * 32)
    with pytest.raises(FileExistsError):
        service.save_bytes(second, 1, 0, asset_id="a" * 32)
    assert (tmp_path / path).read_bytes() == first


def test_failed_stream_read_does_not_create_asset(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    service = ImageService()
    data = make_image()
    preserved = service.save(BytesIO(data), 1, 0)

    class BrokenStream(BytesIO):
        calls = 0
        def read(self, size=-1):
            self.calls += 1
            if self.calls == 2:
                raise OSError("injected source read failure")
            return super().read(size)

    with pytest.raises(OSError, match="injected"):
        service.save(BrokenStream(data), 1, 1)
    assert list(tmp_path.rglob("*.png")) == [tmp_path / preserved]
    assert (tmp_path / preserved).read_bytes() == data


def test_failed_asset_write_removes_only_its_partial_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    service = ImageService()
    data = make_image()
    preserved = service.save_bytes(data, 1, 0)
    real_open = Path.open

    @contextmanager
    def failed_write(path, *args, **kwargs):
        with real_open(path, *args, **kwargs) as output:
            class BrokenWriter:
                def write(self, payload):
                    output.write(payload[:len(payload) // 2])
                    raise OSError("injected destination write failure")
            yield BrokenWriter()

    def open_with_failure(path, mode="r", *args, **kwargs):
        if mode == "xb":
            return failed_write(path, mode, *args, **kwargs)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_with_failure)
    with pytest.raises(OSError, match="injected destination"):
        service.save_bytes(data, 1, 1)
    assert list(tmp_path.rglob("*.png")) == [tmp_path / preserved]
    assert (tmp_path / preserved).read_bytes() == data
