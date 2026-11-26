import type { getQuestions, getQuestion } from '../../src/api/questions'
import type { QuickImportQuestion, getImportHistory } from '../../src/api/imports'
import type { uploadImage } from '../../src/api/images'

type ListRow = Awaited<ReturnType<typeof getQuestions>>['data']['data']['items'][number]
type Detail = Awaited<ReturnType<typeof getQuestion>>['data']['data']
type HistoryRow = Awaited<ReturnType<typeof getImportHistory>>['data']['data'][number]
type UploadedImage = Awaited<ReturnType<typeof uploadImage>>['data']['data']

declare const row: ListRow
const names: string[] = row.tag_names
// 列表默认仍是轻量行：options 只有在请求带 with_detail=true 时才会被后端填充。
// 类型上它是可选的，所以这里断言「可能为 null/undefined」，而不是断言字段不存在——
// 字段存在但默认不填，这才是当前契约（见后端 test_questions 的截断/选项用例）。
const listOptions: string[] | null | undefined = row.options
// 列表行仍然拿不到详情端点才有的字段
// @ts-expect-error explanation is only available on the detail endpoint
row.explanation
const nullableDetails: Pick<Detail, 'options' | 'images' | 'explanation' | 'subject_name'> = {
  options: null, images: null, explanation: null, subject_name: null,
}
const booleanAnswer: QuickImportQuestion['answer'] = false
const multipleAnswer: QuickImportQuestion['answer'] = ['A', 'B']
// @ts-expect-error structured objects are not valid import answers
const invalidAnswer: QuickImportQuestion['answer'] = { value: 'A' }
const legacy: Pick<HistoryRow, 'errors' | 'owner_id' | 'backup_id'> = {
  errors: null, owner_id: null, backup_id: null,
}
const uploaded: UploadedImage = { path: '1/image.png', url: '/uploads/1/image.png', seq: 0 }
// @ts-expect-error image uploads are wrapped metadata, not plain URLs
const invalidImage: UploadedImage = '/uploads/1/image.png'
void [names, listOptions, nullableDetails, booleanAnswer, multipleAnswer, invalidAnswer, legacy, uploaded, invalidImage]
