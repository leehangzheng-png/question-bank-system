"""Prepare pinned offline math models; never called from an upload request.

Install requirements-math-ocr.txt into the app interpreter separately, then run
this command. --source-cache can copy an existing official download offline.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import urllib.request

BACKEND = Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-cache',type=Path)
    args=parser.parse_args()
    root=BACKEND/'.runtime/math-ocr/models'
    manifest=json.loads((BACKEND/'app/services/math_ocr_models.json').read_text(encoding='utf-8'))
    for item in manifest['files']:
        target=root/item['path']
        if any(p.is_symlink() for p in (target,*target.parents)):
            raise ValueError('Refusing linked runtime model path')
        if target.is_file() and target.stat().st_size==item['size']:
            with target.open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest()==item['sha256']:
                    print('Verified',item['path']); continue
        target.parent.mkdir(parents=True,exist_ok=True)
        temporary=target.with_suffix(target.suffix+'.part')
        try:
            source=(args.source_cache/item['path']).open('rb') if args.source_cache else urllib.request.urlopen(item['url'],timeout=30)
            with source, temporary.open('xb') as output:
                size=0; digest=hashlib.sha256()
                while chunk:=source.read(1024**2):
                    size+=len(chunk)
                    if size>item['size']: raise ValueError('Model exceeds pinned size')
                    digest.update(chunk); output.write(chunk)
            if size!=item['size'] or digest.hexdigest()!=item['sha256']:
                raise ValueError('Model digest mismatch')
            temporary.replace(target)
            print('Prepared',item['path'])
        finally:
            temporary.unlink(missing_ok=True)
    print('Models verified. Set MATH_OCR_ENABLED=true to enable offline math OCR.')


if __name__=='__main__': main()
