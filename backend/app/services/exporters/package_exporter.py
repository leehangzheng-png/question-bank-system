"""Write portable JSON and original image bytes using content-addressed members."""
import hashlib
import json
import zipfile
from pydantic import ValidationError

from app.exceptions import BadRequestError, PayloadTooLargeError
from app.schemas.exchange import ExchangeManifest
from app.services.asset_paths import resolve_image_path
from app.services.exchange_package import MAX_ARCHIVE_BYTES, MAX_MANIFEST_BYTES, MAX_UNPACKED_BYTES
from app.services.exporters.budgeted_output import BudgetedOutput
from app.services.exporters.render_error import ExportRenderError
from app.services.image_validation import read_image_limited, validate_image


class PackageExporter:
    def __init__(self, image_root):
        self.image_root = image_root

    def export_to_file(self, rows, target):
        subjects, questions, assets, by_path = {}, [], {}, {}
        image_bytes = manifest_bytes = 0
        for row in rows:
            if len(questions) >= 10000:
                raise PayloadTooLargeError('题库包最多10000题')
            for subject in row['subject_path']:
                old = subjects.setdefault(subject['id'], subject)
                if old != subject:
                    raise BadRequestError('科目快照不一致')
            item = {key: row[key] for key in ('id', 'type', 'subject_id', 'difficulty', 'content',
                'options', 'answer', 'answer_status', 'answer_review_original', 'explanation', 'tags')}
            item['images'] = []
            for reference in row['images'] or []:
                if reference not in by_path:
                    with resolve_image_path(self.image_root, reference).open('rb') as source:
                        data = read_image_limited(source)
                    validate_image(data)
                    digest = hashlib.sha256(data).hexdigest()
                    if digest not in assets:
                        image_bytes += len(data)
                        if image_bytes > MAX_UNPACKED_BYTES or len(assets) >= 10000:
                            raise PayloadTooLargeError('题库包图片预算超限')
                        assets[digest] = data
                    by_path[reference] = digest
                item['images'].append(by_path[reference])
            manifest_bytes += len(json.dumps(item, ensure_ascii=False).encode('utf-8'))
            if manifest_bytes > MAX_MANIFEST_BYTES:
                raise PayloadTooLargeError('题库清单不能超过8MiB')
            questions.append(item)
        try:
            manifest = ExchangeManifest(format='question-bank-exchange', version=1,
                subjects=sorted(subjects.values(), key=lambda s: s['id']), questions=questions,
                assets=[{'sha256': digest, 'size': len(data)} for digest, data in sorted(assets.items())])
        except ValidationError:
            raise ExportRenderError('package_validation') from None
        encoded = manifest.model_dump_json().encode('utf-8')
        if len(encoded) > MAX_MANIFEST_BYTES or len(encoded) + image_bytes > MAX_UNPACKED_BYTES:
            raise PayloadTooLargeError('题库包解包预算超限')
        with zipfile.ZipFile(BudgetedOutput(target, MAX_ARCHIVE_BYTES), 'w', compression=zipfile.ZIP_STORED,
                allowZip64=False) as archive:
            archive.writestr(zipfile.ZipInfo('manifest.json'), encoded)
            for digest, data in sorted(assets.items()):
                archive.writestr(zipfile.ZipInfo(f'assets/{digest}'), data)
