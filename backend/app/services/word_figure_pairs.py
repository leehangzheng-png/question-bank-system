"""Resolve a shared row of two captioned figures in adjacent numbered fill-ins."""
import json
from pathlib import Path
import re
import subprocess
import sys

from docx.oxml.ns import qn

from app.config import settings
from app.exceptions import BadRequestError
from app.services import office_conversion

PAIR = re.compile(r'\{\{img:(\d+)\}\}[ \t]*\{\{img:(\d+)\}\}')
CAPTION = re.compile(r'第\s*([1-9][0-9]{0,3})\s*题')


def drawing_caption(node):
    labels = []
    for box in node.iter(qn('w:txbxContent')):
        for paragraph in box.findall(qn('w:p')):
            text = ''.join(run.text or '' for run in paragraph.iter(qn('w:t')))
            if match := CAPTION.fullmatch(text.strip()):
                labels.append(int(match[1]))
    return labels[0] if len(labels) == 1 else None


def read_captions(indices, images):
    # Only bounded PNG pairs are eligible. Keep their original bytes for review.
    if len(indices) > 16 or any(not images[i].startswith(b'\x89PNG\r\n\x1a\n') or
                                len(images[i]) > 1024**2 for i in indices):
        return {}
    try:
        with office_conversion.office_workspace(prefix='qbank-figure-labels-') as (engine, work):
            for n, index in enumerate(indices):
                (work / f'figure-{n}.png').write_bytes(images[index])
            office_conversion.run_office(engine, work, min(30, settings.OFFICE_CONVERT_TIMEOUT_SECONDS),
                worker=Path(__file__).with_name('word_figure_labels_worker.py'),
                extra_args=(Path(sys.prefix) / 'Lib/site-packages', len(indices)))
            output = work / 'captions.json'
            if not output.is_file() or output.is_symlink() or output.stat().st_size > 512:
                return {}
            labels = json.loads(output.read_text(encoding='utf-8'))
    except (BadRequestError, subprocess.SubprocessError, OSError, UnicodeError, json.JSONDecodeError):
        # A safely released optional worker may fall back to manual review.
        # OfficeRuntimeSafetyError must reach the caller and quarantine the slot.
        return {}
    if not isinstance(labels, list) or len(labels) != len(indices):
        return {}
    return {index: value for index, value in zip(indices, labels)
            if type(value) is int and 1 <= value <= 9999}


def resolve_figure_pairs(body_items, rows, images, references):
    candidates = []
    for (_, kind), questions in body_items.items():
        if kind != 4:
            continue
        for number, content in questions.items():
            previous = questions.get(number - 1, '')
            if '如图' not in previous or '如图' not in content:
                continue
            # A note or continuation may follow the shared drawing paragraph.
            after_reference = content.partition('如图')[2]
            for line in after_reference.splitlines():
                if line in rows:
                    pair, native = rows[line]
                    if all(references[f'{{{{img:{index}}}}}'] == 1 for index in pair):
                        candidates.append((questions, number, line, pair, native))
    if not candidates:
        return []

    labels = read_captions([i for _,_,_,pair,_ in candidates for i in pair], images)
    unassigned = []
    for questions, number, line, pair, native in candidates:
        replacement = ''
        if ({labels.get(i) for i in pair} == {number-1, number}
                and all(labels.get(i) == n for i,n in native.items())):
            for index in pair:
                marker = f'{{{{img:{index}}}}}'
                if labels[index] == number:
                    replacement = marker
                else:
                    questions[number - 1] += '\n' + marker
        else:
            unassigned.extend(pair)
        # Retain the current chart at its original position before any continuation.
        parts = [replacement if part == line else part for part in questions[number].splitlines()]
        questions[number] = '\n'.join(parts).strip()
    return unassigned
