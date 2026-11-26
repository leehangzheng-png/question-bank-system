import type { QuickImportQuestion, SmartParseQuestion, SmartParseResponse } from './imports'

export function displayImportAnswer(answer: SmartParseQuestion['answer']): string {
  return Array.isArray(answer) ? answer.join(',') : typeof answer === 'string' ? answer : JSON.stringify(answer ?? '')
}

export function answerForImport(question: { answer: string; sourceFields?: { answer: SmartParseQuestion['answer'] } }): SmartParseQuestion['answer'] {
  const original = question.sourceFields?.answer
  // Display separators are ambiguous inside option text. Preserve the original
  // array (and false boolean) whenever the answer field has not been changed.
  return original !== undefined && question.answer === displayImportAnswer(original) ? original : question.answer
}

export interface SmartTextConfirmPayload {
  draft_id: string
  version: number
  questions: QuickImportQuestion[]
  subject_id: number | null
  tag_ids: number[]
}

export function buildSmartTextConfirmRequest(
  preview: SmartParseResponse,
  selected: Array<SmartParseQuestion & { answer: string }>,
  subjectId: number | null,
  tagIds: number[],
): SmartTextConfirmPayload {
  if (!preview.draft_id || !preview.version) {
    throw new Error('智能识别草稿未保存，请重新解析')
  }
  return {
    draft_id: preview.draft_id,
    version: preview.version,
    questions: selected.map(q => {
      const content = q.content_full
      if (!content.trim()) {
        throw new Error('题干不能为空，请补全后再确认')
      }
      return {
        index: q.index,
        type: q.type,
        difficulty: q.difficulty,
        content,
        content_full: content,
        options: q.options || null,
        answer: answerForImport(q),
        explanation: q.explanation || null,
        token: q.token,
        answer_reviewed: Boolean(q.answer_reviewed),
      }
    }),
    subject_id: subjectId,
    tag_ids: tagIds,
  }
}
