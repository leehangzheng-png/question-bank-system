"""Conservative field-by-field comparison against the locally extracted source.

Formatting and answer normalization are allowed; summarizing, translating,
moving text to another field, and reordering questions are not.
"""
import re
from collections import Counter

from app.services.answer_format import normalize_answer_for_write, normalize_and_validate_answer_for_write


def _text(value):
    text = re.sub(r'\[附图(\d+)\]', r'{{img:\1}}', str(value or ''))
    # Source image ownership is checked separately. Extracted Word images may
    # occupy their own paragraph while the same anchor is inline in model JSON.
    text = re.sub(r'\{\{img:\d+\}\}', '', text)
    return '\n'.join(line for line in text.replace('\r\n', '\n').strip().split('\n') if line.strip())


def _field(question, name, default=None):
    if isinstance(question, dict):
        if name == 'content':
            return question.get('content_full', question.get('content', default))
        return question.get(name, default)
    return getattr(question, name, default)


def native_text_retained(source, target):
    """Allow image transcription beside its anchor, preserving native literals.

OCR may be corrected from pixels, but native Word/PDF text is authoritative.
Only an existing source image provides a seam for additional visual text.
"""
    source = source or ''
    target = target or ''
    if not re.search(r'\{\{img:\d+\}\}', source):
        return _text(source) == _text(target)
    anchor = r'\{\{img:\d+\}\}'
    if re.findall(anchor, source) != re.findall(anchor, target):
        return False
    old_parts, new_parts = re.split(anchor, source), re.split(anchor, target)
    for index, (old, new) in enumerate(zip(old_parts, new_parts)):
        old, new = _text(old), _text(new)
        if index == 0 and not new.startswith(old):
            return False
        if index == len(old_parts)-1 and not new.endswith(old):
            return False
        if 0 < index < len(old_parts)-1 and old not in new:
            return False
    return True


def faithful_questions(source, candidates):
    """Require exact source order and text in each field, including every option.

This intentionally prefers a complete rule preview to accepting a plausible
model rewrite. No length ratio or fuzzy similarity can validate a negation.
"""
    if len(source) != len(candidates):
        return False
    for original, candidate in zip(source, candidates):
        def images(question):
            fields = [_field(question, 'content'), _field(question, 'explanation'),
                      *(_field(question, 'options') or []), _field(question, 'answer')]
            return Counter(left or right for left, right in
                           re.findall(r'\{\{img:(\d+)\}\}|\[附图(\d+)\]', str(fields)))
        if images(original) != images(candidate):
            return False
        if any(_text(_field(original, field)) != _text(_field(candidate, field))
               for field in ('content', 'explanation')):
            return False
        old_options = _field(original, 'options') or []
        new_options = _field(candidate, 'options') or []
        if not isinstance(new_options, list) or len(old_options) != len(new_options):
            return False
        def option_text(option):
            return _text(re.sub(r'^\s*([A-F])[.、)）]\s*', r'\1. ', option))
        if list(map(option_text, old_options)) != list(map(option_text, new_options)):
            return False
        qtype = _field(candidate, 'type')
        def answer(question):
            value = _field(question, 'answer', '')
            if isinstance(value, str):
                value = _text(value)
            if qtype in (1, 2) and value:
                options = _field(question, 'options') or []
                try:
                    normalized = normalize_and_validate_answer_for_write(value, qtype, options)
                except ValueError:
                    return value
                if qtype == 2:
                    # The shared writer accepts legacy prefixed multi-choice
                    # tokens. Fidelity must not erase extra reasoning in them.
                    tokens = value if isinstance(value, list) else [value]
                    if any(not re.fullmatch(r'[A-Za-z\s,，、;；|]+', token)
                           and token.strip() not in options for token in tokens):
                        return value
                return normalized
            return normalize_answer_for_write(value, qtype)
        old_answer, new_answer = answer(original), answer(candidate)
        if isinstance(old_answer, str) and isinstance(new_answer, str):
            if _text(old_answer) != _text(new_answer):
                return False
        elif old_answer != new_answer:
            return False
    return True
