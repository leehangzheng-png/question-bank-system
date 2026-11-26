"""Image-bearing text fields share the question's ordered images array."""
import json


def answer_source_text(answer):
    if isinstance(answer, str):
        return answer
    if isinstance(answer, list):
        return '\n'.join(answer_source_text(value) for value in answer)
    return json.dumps(answer, ensure_ascii=False)


def question_image_texts(question, *, include_answer=True):
    # Preserve the established content/options/explanation image order; answer-only
    # assets follow those fields and reuse earlier indices when referenced again.
    fields = [question.get('content_full') or question.get('content') or '',
              *(question.get('options') or []), question.get('explanation') or '']
    if include_answer:
        fields.append(answer_source_text(question.get('answer')))
    return fields


def map_answer_text(answer, transform):
    if isinstance(answer, str):
        return transform(answer)
    if isinstance(answer, list):
        return [map_answer_text(value, transform) for value in answer]
    return answer
