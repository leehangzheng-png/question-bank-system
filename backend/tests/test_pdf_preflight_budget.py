"""IMP-15: reject a PDF before text/image payload extraction exceeds budget."""

from io import BytesIO

import fitz
from PIL import Image
import pytest

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.smart_doc_parser import SmartDocParser


def make_pdf(path, *, size=(4, 4), image_count=1, vector=False, page_count=1):
    output = BytesIO()
    with Image.new("RGB", size, "red") as image:
        image.save(output, format="PNG")
    with fitz.open() as document:
        for _ in range(page_count):
            page = document.new_page(width=600, height=800)
            page.insert_text((30, 30), "1. Read the source diagram.")
            for index in range(image_count):
                page.insert_image(fitz.Rect(30 + index * 30, 60, 50 + index * 30, 80),
                                  stream=output.getvalue())
            if vector:
                page.draw_line((50, 150), (150, 150))
        document.save(path)


def test_unused_null_xobject_does_not_reject_valid_scan_resources(tmp_path,monkeypatch):
    from app.services.pdf_source_budget import check_pdf_source_budget
    path=tmp_path/'dangling.pdf'
    make_pdf(path)
    with fitz.open(path) as document:
        page=document[0]
        resources=int(document.xref_get_key(page.xref,'Resources')[1].split()[0])
        null=document.get_new_xref()
        document.update_object(null,'null')
        document.xref_set_key(resources,'XObject/Unused',f'{null} 0 R')
        assert check_pdf_source_budget(document)==[1]
        monkeypatch.setattr(settings,'IMAGE_MAX_FRAME_PIXELS',15)
        with pytest.raises(PayloadTooLargeError): check_pdf_source_budget(document)


def test_null_mask_remains_invalid(tmp_path):
    from app.services.pdf_source_budget import check_pdf_source_budget
    path=tmp_path/'null-mask.pdf'
    make_pdf(path)
    with fitz.open(path) as document:
        image=document[0].get_images()[0][0]
        null=document.get_new_xref();document.update_object(null,'null')
        document.xref_set_key(image,'SMask',f'{null} 0 R')
        with pytest.raises(BadRequestError): check_pdf_source_budget(document)


def make_transparency_group(path, *, mask_size=(17, 1), resources_kind="indirect"):
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Source diagram with transparency.")
        mask = document.get_new_xref()
        document.update_object(mask, f"<< /Type /XObject /Subtype /Image /Width {mask_size[0]} "
                               f"/Height {mask_size[1]} /ColorSpace /DeviceGray /BitsPerComponent 8 >>")
        document.update_stream(mask, b"\xff" * (mask_size[0] * mask_size[1]))
        image = document.get_new_xref()
        document.update_object(image, "<< /Type /XObject /Subtype /Image /Width 4 /Height 4 "
                               f"/ColorSpace /DeviceGray /BitsPerComponent 8 /SMask {mask} 0 R >>")
        document.update_stream(image, b"\xff" * 16)
        group = document.get_new_xref()
        document.update_object(group, "<< /Type /XObject /Subtype /Form /BBox [0 0 595 842] "
                               "/Group << /S /Transparency /CS /DeviceGray >> "
                               f"/Resources << /XObject << /Im {image} 0 R >> >> >>")
        document.update_stream(group, b"q 20 0 0 20 30 60 cm /Im Do Q")
        state = document.get_new_xref()
        document.update_object(state, f"<< /Type /ExtGState /SMask << /S /Alpha /G {group} 0 R >> >>")
        resources = int(document.xref_get_key(page.xref, "Resources")[1].split()[0])
        document.xref_set_key(resources, "ExtGState", f"<< /GS {state} 0 R >>")
        if resources_kind == "direct":
            document.xref_set_key(page.xref, "Resources", document.xref_object(resources))
        elif resources_kind == "inherited":
            parent = int(document.xref_get_key(page.xref, "Parent")[1].split()[0])
            document.xref_set_key(parent, "Resources", f"{resources} 0 R")
            document.xref_set_key(page.xref, "Resources", "null")
        contents = document.get_new_xref()
        document.update_object(contents, "<< >>")
        document.update_stream(contents, b"q /GS gs 1 0 0 rg 30 60 20 20 re f Q")
        document.xref_set_key(page.xref, "Contents", f"[{page.get_contents()[0]} 0 R {contents} 0 R]")
        assert page.get_images(full=True) == []
        assert page.get_image_info()[0]["width"] == 4
        document.save(path)


@pytest.mark.parametrize("budget", ["frame", "page", "document"])
def test_transparency_group_masks_are_checked_before_text(tmp_path, monkeypatch, budget):
    path = tmp_path / "transparency-group.pdf"
    make_transparency_group(path, mask_size=(17, 1) if budget == "frame" else (4, 4))
    if budget == "frame":
        monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    else:
        field = "SMART_DOC_OCR_PAGE_PIXELS" if budget == "page" else "SMART_DOC_OCR_TOTAL_PIXELS"
        monkeypatch.setattr(settings, field, 6)
    monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                        pytest.fail("transparent group mask escaped the source pixel preflight"))
    with pytest.raises(PayloadTooLargeError, match="源图片"):
        SmartDocParser()._parse_pdf(path)


def make_annotation_pdf(path, *, mask_size=(17, 1), state_dict=False):
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Annotated source diagram.")
        annotation = page.add_stamp_annot(fitz.Rect(30, 60, 100, 100))
        appearance = int(document.xref_get_key(annotation.xref, "AP/N")[1].split()[0])
        mask = document.get_new_xref()
        width, height = mask_size
        document.update_object(mask, f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
                               "/ColorSpace /DeviceGray /BitsPerComponent 8 >>")
        document.update_stream(mask, b"\xff" * (width * height))
        image = document.get_new_xref()
        document.update_object(image, "<< /Type /XObject /Subtype /Image /Width 4 /Height 4 "
                               f"/ColorSpace /DeviceGray /BitsPerComponent 8 /SMask {mask} 0 R >>")
        document.update_stream(image, b"\0" * 16)
        document.xref_set_key(appearance, "Resources", f"<< /XObject << /Im {image} 0 R >> >>")
        document.xref_set_key(appearance, "BBox", "[0 0 20 20]")
        document.update_stream(appearance, b"q 20 0 0 20 0 0 cm /Im Do Q")
        if state_dict:
            document.xref_set_key(annotation.xref, "AP/N", f"<< /On {appearance} 0 R >>")
            document.xref_set_key(annotation.xref, "AS", "/On")
        assert page.get_images(full=True) == []
        assert page.get_image_info()[0]['width'] == 4
        assert page.get_pixmap(annots=True).samples != page.get_pixmap(annots=False).samples
        document.save(path)


@pytest.mark.parametrize("budget", ["frame", "page", "document", "exact", "state-dict"])
def test_annotation_appearance_source_pixels_are_checked_before_text(tmp_path, monkeypatch, budget):
    path = tmp_path / "appearance.pdf"
    make_annotation_pdf(path, mask_size=(17, 1) if budget == "frame" else (4, 4),
                        state_dict=budget == "state-dict")
    if budget == "frame":
        monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    else:
        field = "SMART_DOC_OCR_PAGE_PIXELS" if budget == "page" else "SMART_DOC_OCR_TOTAL_PIXELS"
        monkeypatch.setattr(settings, field, 8 if budget == "exact" else 6)
    if budget == "exact":
        text, images = SmartDocParser(max_images=1)._parse_pdf(path)
        assert len(images) == 1 and "{{img:0}}" in text
        return
    monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                        pytest.fail("annotation source pixels escaped preflight"))
    with pytest.raises(PayloadTooLargeError, match="源图片"):
        SmartDocParser()._parse_pdf(path)


@pytest.mark.parametrize("resources_kind", ["direct", "indirect", "inherited"])
@pytest.mark.parametrize("limit", [7, 8])
def test_transparency_group_direct_inherited_and_exact_budget(
    tmp_path, monkeypatch, resources_kind, limit,
):
    path = tmp_path / "group-resource.pdf"
    make_transparency_group(path, mask_size=(4, 4), resources_kind=resources_kind)
    render_page_pixels = settings.SMART_DOC_OCR_PAGE_PIXELS
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    monkeypatch.setattr(settings, "SMART_DOC_OCR_PAGE_PIXELS", limit)
    if limit == 7:
        monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                            pytest.fail("resource mask cumulative budget must precede text"))
        with pytest.raises(PayloadTooLargeError, match="源图片"):
            SmartDocParser()._parse_pdf(path)
    else:
        from app.services.pdf_source_budget import check_pdf_source_budget
        with fitz.open(path) as document:
            assert check_pdf_source_budget(document) == [1]
        # This fixture also paints a vector rectangle. Check source equality
        # separately, then restore the independent render-pixel budget.
        monkeypatch.setattr(settings, "SMART_DOC_OCR_PAGE_PIXELS", render_page_pixels)
        text, images = SmartDocParser(max_images=2)._parse_pdf(path)
        assert len(images) == 2 and "{{img:0}}" in text and "{{img:1}}" in text


@pytest.mark.parametrize("scenario", ["shared-mask", "cross-page", "different-masks"])
@pytest.mark.parametrize("extra", [0, -1])
def test_mask_deduplication_and_cumulative_exact_limits(tmp_path, monkeypatch, scenario, extra):
    path = tmp_path / "mask-accounting.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Transparent diagrams.")
        xref = None
        for index in range(2):
            if scenario == "cross-page" and index:
                page = document.new_page()
                page.insert_text((30, 30), "2. More transparent diagrams.")
            if xref is None or scenario == "different-masks":
                output = BytesIO()
                with Image.new("RGBA", (4, 4), (255, index * 50, 0, 100 + index * 30)) as image:
                    image.save(output, format="PNG")
                xref = page.insert_image(fitz.Rect(30 + index * 30, 60, 50 + index * 30, 80),
                                         stream=output.getvalue())
            else:
                page.insert_image(fitz.Rect(30 + index * 30, 60, 50 + index * 30, 80), xref=xref)
        document.save(path)
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    if scenario == "cross-page":
        monkeypatch.setattr(settings, "SMART_DOC_OCR_TOTAL_PIXELS", 16 + extra)
    else:
        monkeypatch.setattr(settings, "SMART_DOC_OCR_PAGE_PIXELS",
                            (12 if scenario == "shared-mask" else 16) + extra)
    if extra:
        monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                            pytest.fail("mask cumulative rejection must precede text"))
        with pytest.raises(PayloadTooLargeError, match="源图片"):
            SmartDocParser()._parse_pdf(path)
    else:
        text, images = SmartDocParser(max_images=2)._parse_pdf(path)
        assert len(images) == 2 and text.count("{{img:") == 2


@pytest.mark.parametrize("limit", ["depth", "nodes"])
def test_resource_graph_has_fixed_traversal_bounds(tmp_path, monkeypatch, limit):
    path = tmp_path / "resources.pdf"
    make_pdf(path)
    with fitz.open(path) as document:
        page = document[0]
        resources = int(document.xref_get_key(page.xref, "Resources")[1].split()[0])
        previous = None
        for _ in range(18 if limit == "depth" else 1):
            form = document.get_new_xref()
            resource = f"/Resources << /XObject << /F {previous} 0 R >> >>" if previous else ""
            document.update_object(form, f"<< /Type /XObject /Subtype /Form /BBox [0 0 20 20] {resource} >>")
            document.update_stream(form, b"")
            previous = form
        if limit == "nodes":
            entries = " ".join(f"/F{index} {previous} 0 R" for index in range(10001))
            document.xref_set_key(resources, "XObject", f"<< {entries} >>")
        else:
            document.xref_set_key(resources, "XObject/F", f"{previous} 0 R")
        document.saveIncr()
    monkeypatch.setattr(fitz.Page, "get_image_info", lambda *a, **kw:
                        pytest.fail("over-complex resources must fail before TextPage metadata"))
    with pytest.raises(PayloadTooLargeError, match="资源引用.*预算"):
        SmartDocParser()._parse_pdf(path)


def test_source_pixel_budget_precedes_even_ocr_detection_text(tmp_path, monkeypatch):
    path = tmp_path / "oversize.pdf"
    make_pdf(path, size=(17, 1))
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                        pytest.fail("text extraction started before source pixel rejection"))
    monkeypatch.setattr(fitz.Page, "get_image_info", lambda *a, **kw:
                        pytest.fail("named oversized image must fail before TextPage metadata"))
    with pytest.raises(PayloadTooLargeError, match="源图片"):
        SmartDocParser()._parse_pdf(path)


def test_invalid_mask_reference_is_a_client_error(tmp_path, monkeypatch):
    path = tmp_path / "missing-mask.pdf"
    make_pdf(path)
    with fitz.open(path) as document:
        xref = document[0].get_images()[0][0]
        document.xref_set_key(xref, "SMask", "999999 0 R")
        document.saveIncr()
    monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                        pytest.fail("broken mask must fail before text extraction"))
    with pytest.raises(BadRequestError, match="遮罩.*无效"):
        SmartDocParser()._parse_pdf(path)


@pytest.mark.parametrize("scope", ["page", "document"])
def test_cumulative_source_budget_checks_all_pages_before_text(tmp_path, monkeypatch, scope):
    path = tmp_path / "cumulative.pdf"
    make_pdf(path, image_count=2 if scope == "page" else 1,
             page_count=2 if scope == "document" else 1)
    setting = "SMART_DOC_OCR_PAGE_PIXELS" if scope == "page" else "SMART_DOC_OCR_TOTAL_PIXELS"
    monkeypatch.setattr(settings, setting, 7)  # Existing source limit is 4 * render pixels.
    monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                        pytest.fail("cumulative source rejection must precede all text"))
    with pytest.raises(PayloadTooLargeError, match="源图片"):
        SmartDocParser()._parse_pdf(path)


def test_exact_source_pixels_and_repeated_image_count_are_accepted(tmp_path, monkeypatch):
    path = tmp_path / "exact.pdf"
    make_pdf(path, image_count=2)
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    monkeypatch.setattr(settings, "SMART_DOC_OCR_PAGE_PIXELS", 8)
    monkeypatch.setattr(settings, "SMART_DOC_OCR_TOTAL_PIXELS", 8)
    text, images = SmartDocParser(max_images=2)._parse_pdf(path)
    assert len(images) == 2
    assert images[0] == images[1]
    assert text.count("{{img:") == 2


def test_inline_images_are_counted_without_xrefs(tmp_path, monkeypatch):
    path = tmp_path / "inline.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Inline source diagrams.")
        contents = page.get_contents()[0]
        stream = document.xref_stream(contents)
        for x in (30, 60):
            stream += f"\nq 20 0 0 20 {x} 100 cm BI /W 4 /H 4 /CS /RGB /BPC 8 ID ".encode()
            stream += b"\xff\0\0" * 16 + b"\nEI Q\n"
        document.update_stream(contents, stream)
        assert page.get_images() == []
        assert len(page.get_image_info()) == 2
        document.save(path)
    original = fitz.Page.get_text

    def guarded(page, option="text", *args, **kwargs):
        assert option != "dict", "inline image count must precede payload extraction"
        return original(page, option, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_text", guarded)
    with pytest.raises(BadRequestError, match="图片数量"):
        SmartDocParser(max_images=1)._parse_pdf(path)


@pytest.mark.parametrize("rotation", [0, 90])
@pytest.mark.parametrize("x", [590, 700])
@pytest.mark.parametrize("cropped", [False, True])
def test_metadata_count_matches_native_output_for_cropped_pages(
    tmp_path, monkeypatch, rotation, x, cropped,
):
    path = tmp_path / "off-page.pdf"
    make_pdf(path)
    with fitz.open(path) as document:
        page = document[0]
        xref = page.get_images()[0][0]
        page.insert_image(fitz.Rect(x, 60, x + 20, 80), xref=xref)
        if cropped:
            page.set_cropbox(fitz.Rect(10, 10, 580, 780))
        page.set_rotation(rotation)
        document.saveIncr()
    with fitz.open(path) as document:
        # Preserve the installed parser's real output, including its treatment
        # of partly/fully off-page images; do not infer this from bounding boxes.
        expected = sum(block.get("type") == 1 and bool(block.get("image"))
                       for block in document[0].get_text("dict")["blocks"])
        assert expected > 0
    text, images = SmartDocParser(max_images=expected)._parse_pdf(path)
    assert len(images) == expected and text.count("{{img:") == expected
    original = fitz.Page.get_text

    def guarded(page, option="text", *args, **kwargs):
        assert option != "dict", "native output count must be checked before payload extraction"
        return original(page, option, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_text", guarded)
    with pytest.raises(BadRequestError, match="图片数量"):
        SmartDocParser(max_images=expected - 1)._parse_pdf(path)


def test_vector_pixels_precede_bitmap_payload_extraction(tmp_path, monkeypatch):
    path = tmp_path / "vector-pixels.pdf"
    make_pdf(path, size=(2, 2), vector=True)
    monkeypatch.setattr(settings, "SMART_DOC_OCR_TOTAL_PIXELS", 1)
    original = fitz.Page.get_text

    def guarded(page, option="text", *args, **kwargs):
        assert option != "dict", "vector pixel budget must precede bitmap payload"
        return original(page, option, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_text", guarded)
    with pytest.raises(BadRequestError, match="矢量图.*预算"):
        SmartDocParser()._parse_pdf(path)


@pytest.mark.parametrize("width", ["direct", "indirect", "invalid"])
def test_mask_dimensions_and_exact_combined_pixels(tmp_path, monkeypatch, width):
    path = tmp_path / "valid-mask.pdf"
    output = BytesIO()
    with Image.new("RGBA", (4, 4), (255, 0, 0, 100)) as image:
        image.save(output, format="PNG")
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Transparent diagram.")
        page.insert_image(fitz.Rect(30, 60, 50, 80), stream=output.getvalue())
        mask = page.get_images(full=True)[0][1]
        if width == "indirect":
            dimension = document.get_new_xref()
            document.update_object(dimension, "4")
            document.xref_set_key(mask, "Width", f"{dimension} 0 R")
        elif width == "invalid":
            document.xref_set_key(mask, "Width", "null")
        document.save(path)
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    monkeypatch.setattr(settings, "SMART_DOC_OCR_PAGE_PIXELS", 8)
    monkeypatch.setattr(settings, "SMART_DOC_OCR_TOTAL_PIXELS", 8)
    if width == "invalid":
        monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                            pytest.fail("invalid mask must fail before text extraction"))
        with pytest.raises(BadRequestError, match="遮罩尺寸无效"):
            SmartDocParser()._parse_pdf(path)
    else:
        text, images = SmartDocParser(max_images=1)._parse_pdf(path)
        assert len(images) == 1 and "{{img:0}}" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["frame", "group", "invalid-mask", "annotation"])
async def test_http_source_budget_rejects_before_ai_and_removes_upload(
    client, auth_headers, tmp_path, monkeypatch, kind,
):
    from pathlib import Path
    from unittest.mock import AsyncMock

    from app.api import imports
    from app import database
    from app.services import document_vision

    path = tmp_path / "http.pdf"
    if kind == "group":
        make_transparency_group(path)
    elif kind == "annotation":
        make_annotation_pdf(path)
    else:
        make_pdf(path, size=(17, 1) if kind == "frame" else (4, 4))
        if kind == "invalid-mask":
            with fitz.open(path) as document:
                xref = document[0].get_images()[0][0]
                document.xref_set_key(xref, "SMask", "999999 0 R")
                document.saveIncr()
    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    monkeypatch.setattr(imports, "_evict_durable_doc_sessions", AsyncMock())
    parse = AsyncMock(side_effect=AssertionError("rejected PDF must not reach AI"))
    monkeypatch.setattr(document_vision, "parse_document_text", parse)
    monkeypatch.setattr(database, "async_session_factory", lambda:
                        pytest.fail("rejected PDF must not create a durable session"))
    temporary_files = []
    original = imports.tempfile.NamedTemporaryFile

    def tracked_upload(**kwargs):
        result = original(dir=tmp_path, **kwargs)
        temporary_files.append(Path(result.name))
        return result

    monkeypatch.setattr(imports.tempfile, "NamedTemporaryFile", tracked_upload)
    response = await client.post("/api/imports/smart-doc", headers=auth_headers,
                                 files={"file": ("http.pdf", path.read_bytes(), "application/pdf")})
    assert response.status_code == (400 if kind == "invalid-mask" else 413)
    assert "源图片" in response.json()["msg"]
    parse.assert_not_awaited()
    assert temporary_files and all(not item.exists() for item in temporary_files)
    assert not list(upload_root.rglob("img_*"))


@pytest.mark.parametrize("vector", [False, True])
def test_native_image_count_precedes_binary_extraction(tmp_path, monkeypatch, vector):
    path = tmp_path / "too-many.pdf"
    make_pdf(path, image_count=1 if vector else 2, vector=vector)
    original = fitz.Page.get_text

    def guarded(page, option="text", *args, **kwargs):
        if option in ("dict", "rawdict", "json", "rawjson"):
            pytest.fail("image bytes extracted before native image count rejection")
        return original(page, option, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_text", guarded)
    with pytest.raises(BadRequestError, match="图片数量"):
        SmartDocParser(max_images=1)._parse_pdf(path)


@pytest.mark.parametrize("mask_kind", ["SMask", "Mask"])
def test_oversize_transparency_mask_rejected_before_payload(tmp_path, monkeypatch, mask_kind):
    path = tmp_path / "mask.pdf"
    output = BytesIO()
    with Image.new("RGBA", (4, 4), (255, 0, 0, 100)) as image:
        image.save(output, format="PNG")
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "1. Read the transparent diagram.")
        xref = page.insert_image(fitz.Rect(30, 60, 50, 80), stream=output.getvalue())
        mask = page.get_images(full=True)[0][1]
        document.xref_set_key(mask, "Width", "17")
        document.xref_set_key(mask, "Height", "1")
        if mask_kind == "Mask":
            document.xref_set_key(xref, "SMask", "null")
            document.xref_set_key(xref, "Mask", f"{mask} 0 R")
        document.save(path)
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    monkeypatch.setattr(fitz.Page, "get_text", lambda *a, **kw:
                        pytest.fail("source mask escaped the pixel preflight"))
    with pytest.raises(PayloadTooLargeError, match="源图片"):
        SmartDocParser()._parse_pdf(path)
