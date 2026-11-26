"""Pure image-slot validation shared by normal writes and offline audits."""
import re

_PLACEHOLDER = re.compile(r'\{\{img:(0|[1-9][0-9]*)\}\}')


def image_references_error(fields, image_count):
    for field, text in fields:
        if not isinstance(text, str): return f'{field}必须为文本'
        for marker in re.finditer(r'\{\{img:', text):
            match = _PLACEHOLDER.match(text, marker.start())
            if match is None:
                return f'{field}中的图片占位符格式错误，请使用 {{{{img:0}}}} 等格式'
            index, bound = match.group(1), str(image_count)
            if len(index) > len(bound) or (len(index) == len(bound) and index >= bound):
                return f'{field}中的图片编号越界，请修正引用'
    return None
