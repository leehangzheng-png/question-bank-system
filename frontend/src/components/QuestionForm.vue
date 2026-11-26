<template>
  <el-dialog
    v-model="dialogVisible"
    :title="isEdit ? '编辑题目' : '新建题目'"
    width="800px"
    destroy-on-close
  >
    <el-form ref="formRef" :model="form" :rules="rules" label-width="104px" v-loading="loadingForm" :disabled="loadingForm || !formReady || saving">
      <el-alert v-if="answerWasUnknown" title="答案未知，请核对原题并补全答案后保存确认。当前题目不参与练习判分。"
        type="warning" :closable="false" style="margin-bottom: 16px" />
      <div v-if="answerWasUnknown && originalAnswer != null" style="margin-bottom: 16px">
        <p>历史原值（未确认，仅供核对）：</p>
        <pre v-if="typeof originalAnswer === 'object'" style="white-space: pre-wrap; overflow-wrap: anywhere">{{ JSON.stringify(originalAnswer, null, 2) }}</pre>
        <AnswerText v-else :answer="originalAnswer" :images="imageList" />
      </div>
      <!-- Type -->
      <el-form-item label="题型" prop="type">
        <el-radio-group v-model="form.type">
          <el-radio :value="1">单选</el-radio>
          <el-radio :value="2">多选</el-radio>
          <el-radio :value="3">判断</el-radio>
          <el-radio :value="4">填空</el-radio>
          <el-radio :value="5">简答</el-radio>
        </el-radio-group>
      </el-form-item>

      <!-- Difficulty -->
      <el-form-item label="难度" prop="difficulty">
        <el-rate v-model="form.difficulty" :max="5" show-text :texts="difficultyLabels" />
      </el-form-item>

      <!-- Subject -->
      <el-form-item label="科目" prop="subject_id">
        <el-select
          v-model="form.subject_id"
          placeholder="选择或搜索科目"
          filterable
          clearable
          style="width: 300px"
        >
          <el-option
            v-for="s in subjectList"
            :key="s.id"
            :label="s.name"
            :value="s.id"
          />
        </el-select>
        <el-input
          v-model="newSubjectName"
          :disabled="loadingForm || !formReady || creatingSubject || saving"
          placeholder="输入新科目名，回车创建"
          style="width: 200px; margin-left: 8px"
          @keyup.enter="createNewSubject"
        >
          <template #append>
            <el-button @click="createNewSubject" :loading="creatingSubject" :disabled="loadingForm || !formReady || saving">新建</el-button>
          </template>
        </el-input>
      </el-form-item>

      <!-- Tags -->
      <el-form-item label="标签">
        <el-select
          v-model="form.tag_ids"
          multiple
          filterable
          placeholder="选择已有标签"
          style="width: 500px"
        >
          <el-option
            v-for="t in tagList"
            :key="t.id"
            :label="t.name"
            :value="t.id"
          />
        </el-select>
      </el-form-item>

      <p style="margin-left: 80px; color: var(--el-text-color-secondary)">新标签请先在顶部“标签”管理中创建，重新打开题目后选择。</p>

      <!-- Content -->
      <el-form-item label="题目内容" prop="content">
        <el-input
          v-model="form.content"
          type="textarea"
          :rows="3"
          placeholder="输入题目内容。图片用 {{img:0}}、{{img:1}} 引用"
        />
        <el-alert v-if="mathWarnings.length" class="math-warning" type="warning" :closable="false" show-icon
          title="公式定界符可能没配对：保存后这几处会按原文显示">
          <div v-for="warning in mathWarnings" :key="warning">{{ warning }}</div>
        </el-alert>
      </el-form-item>

      <!-- Options (for types 1 and 2) -->
      <el-form-item v-if="showOptions" label="选项" prop="options">
        <div v-for="(opt, idx) in form.options" :key="optionIds[idx]" style="margin-bottom: 6px; display: flex; gap: 8px; align-items: center">
          <span style="font-weight: 600; width: 24px">{{ optionLabels[idx] }}.</span>
          <el-input v-model="form.options[idx]" placeholder="选项内容（图片用 {{img:N}} 引用）" style="flex: 1" />
          <el-button size="small" type="danger" :icon="Delete" @click="removeOption(idx)" :disabled="loadingForm || !formReady || saving || form.options.length <= 2">删除</el-button>
        </div>
        <el-button size="small" @click="addOption">+ 添加选项</el-button>
      </el-form-item>

      <!-- Answer -->
      <el-form-item label="答案" prop="answer">
        <el-alert v-if="answerNeedsReview" title="原答案无法完整对应当前选项，请核对后重新选择"
          :description="form.answer" type="warning" :closable="false" style="margin-bottom: 8px" />
        <!-- Single choice -->
        <el-radio-group v-if="form.type === 1" v-model="singleChoiceId">
          <el-radio v-for="(opt, idx) in form.options" :key="optionIds[idx]" :value="optionIds[idx]">
            {{ optionLabels[idx] }}. {{ opt }}
          </el-radio>
        </el-radio-group>

        <!-- Multiple choice -->
        <el-checkbox-group v-else-if="form.type === 2" v-model="choiceIds">
          <el-checkbox v-for="(opt, idx) in form.options" :key="optionIds[idx]" :value="optionIds[idx]">
            {{ optionLabels[idx] }}. {{ opt }}
          </el-checkbox>
        </el-checkbox-group>

        <!-- True/False -->
        <el-radio-group v-else-if="form.type === 3" v-model="answerBool">
          <el-radio :value="true">对</el-radio>
          <el-radio :value="false">错</el-radio>
        </el-radio-group>

        <!-- Fill-in / Short answer -->
        <el-input v-else v-model="answerStr" type="textarea" :rows="4" placeholder="输入答案" />
      </el-form-item>
      <section v-if="form.type === 4 || form.type === 5" aria-label="答案实时预览" class="answer-preview">
        <p>答案实时预览（输入框保留公式源码）</p>
        <AnswerText :answer="answerStr" :images="imageList" placeholder="输入答案后在此预览" />
      </section>

      <!-- Explanation -->
      <el-form-item label="解析">
        <el-input
          v-model="form.explanation"
          type="textarea"
          :rows="2"
          placeholder="答案解析（选填）"
        />
      </el-form-item>

      <!-- Image Upload -->
      <el-form-item label="图片">
        <ImageUploader
          :key="imageGeneration"
          :question-id="questionId"
          :draft-id="imageDraftId"
          :images="imageList"
          :disabled="loadingForm || !formReady || saving"
          @busy="imageUploading = $event"
          @update:images="imageList = $event"
          @removed="onImageRemoved"
        />
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="dialogVisible = false">取消</el-button>
      <el-button type="primary" @click="save" :loading="saving" :disabled="loadingForm || !formReady || creatingSubject || imageUploading">{{ answerWasUnknown ? '补全并确认答案' : isEdit ? '保存' : '创建' }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, reactive, computed, watch, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { Delete } from '@element-plus/icons-vue'
import { getQuestion, createQuestion, updateQuestion, type QuestionCreate } from '@/api/questions'
import { getSubjects, createSubject, type SubjectItem } from '@/api/subjects'
import { getTags, type TagItem } from '@/api/tags'
import ImageUploader from './ImageUploader.vue'
import AnswerText from './AnswerText.vue'
import { createImageDraft, renewImageDraft, cancelImageDraft } from '@/api/images'
import { createLatestRequest } from '@/utils/latestRequest'
import { scanMath } from '@/utils/mathText'

const props = defineProps<{
  visible: boolean
  questionId: number | null
}>()

const emit = defineEmits<{
  'update:visible': [value: boolean]
  saved: []
}>()

const dialogVisible = ref(props.visible)
const formReads = createLatestRequest()
let currentRead: ReturnType<typeof formReads.begin> | undefined
const loadingForm = ref(false)
const formReady = ref(false)
let disposed = false
onBeforeUnmount(() => { disposed = true; formReads.invalidate(); releaseImageDraft() })
watch(dialogVisible, (val) => {
  if (!val) closeForm()
  emit('update:visible', val)
}, { flush: 'sync' })

const imageDraftId = ref<string | null>(null)
let imageHeartbeat: ReturnType<typeof setInterval> | undefined
function releaseImageDraft() {
  if (imageHeartbeat) clearInterval(imageHeartbeat)
  imageHeartbeat = undefined
  const id = imageDraftId.value
  imageDraftId.value = null
  if (id) void cancelImageDraft(id).catch(() => {})
}
function startImageHeartbeat(id: string) {
  let renewing = false
  imageHeartbeat = setInterval(async () => {
    const isCurrent = () => !disposed && dialogVisible.value && imageDraftId.value === id
    if (!isCurrent() || renewing) return
    renewing = true
    try { await renewImageDraft(id, isCurrent) }
    catch { /* Save remains authoritative if renewal fails. */ }
    finally { renewing = false }
  }, 5 * 60 * 1000)
}
const imageUploading = ref(false)
const imageGeneration = ref(0)
const isEdit = computed(() => props.questionId !== null)
const saving = ref(false)
const creatingSubject = ref(false)
const formRef = ref()

const optionLabels = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H']
const difficultyLabels = ['极易', '较易', '中等', '较难', '极难']

const form = reactive({
  type: 1,
  difficulty: 3,
  subject_id: null as number | null,
  tag_ids: [] as number[],
  content: '',
  options: ['', ''],
  answer: '',
  explanation: '',
})

/**
 * 公式定界符配对检查：多打一个 $ 会变成 $$，旧渲染器会把后面整段当原文。
 * 这里在保存前就提示是哪一段没配对，避免"手动改完反而更乱"。
 */
const mathWarnings = computed(() => {
  const warnings: string[] = []
  const check = (label: string, text: string) => {
    const kinds = [...new Set(scanMath(text || '').unclosed)]
    if (kinds.length) warnings.push(label + '：' + kinds.join(' / ') + ' 没有配对')
  }
  check('题目内容', form.content)
  form.options.forEach((option, index) => check('选项 ' + optionLabels[index], option))
  check('解析', form.explanation)
  return warnings
})

const imageList = ref<string[]>([])
const subjectList = ref<SubjectItem[]>([])
const tagList = ref<TagItem[]>([])
const newSubjectName = ref('')
let subjectSelectionGeneration = 0
watch(() => form.subject_id, () => { subjectSelectionGeneration++ }, { flush: 'sync' })

const showOptions = computed(() => form.type === 1 || form.type === 2)

// Answer computed helpers
const answerStr = computed({
  get: () => Array.isArray(form.answer) ? form.answer.join(',') : form.answer,
  set: (val: string) => { form.answer = val },
})

// Local option IDs keep the selection attached to the option across deletions.
let nextOptionId = 0
const optionIds = ref<string[]>([])
const choiceIds = ref<string[]>([])
const answerNeedsReview = ref(false)
const answerWasUnknown = ref(false)
const originalAnswer = ref<unknown>(null)
watch(choiceIds, (ids) => { if (ids.length > 0) answerNeedsReview.value = false }, { flush: 'sync' })
const singleChoiceId = computed({
  get: () => choiceIds.value[0] || '',
  set: (id: string) => { choiceIds.value = id ? [id] : [] },
})
function resetOptionIds() {
  answerNeedsReview.value = false
  optionIds.value = form.options.map(() => `option-${++nextOptionId}`)
  choiceIds.value = []
}
function choiceAnswer() {
  const letters = optionIds.value.flatMap((id, idx) => choiceIds.value.includes(id) ? [optionLabels[idx]] : [])
  return form.type === 1 ? letters[0] || '' : letters
}

const answerBool = computed({
  get: () => form.answer === '对' || form.answer === 'true' ? true
    : form.answer === '错' || form.answer === 'false' ? false : undefined,
  set: (val: boolean) => { form.answer = val ? '对' : '错' },
})

watch(() => form.type, () => {
  if (!formReady.value) return
  answerNeedsReview.value = false
  form.answer = ''
  choiceIds.value = []
  formRef.value?.clearValidate(['answer', 'options'])
}, { flush: 'sync' })

const rules = {
  options: [{ validator: (_rule: unknown, _value: unknown, callback: (error?: Error) => void) => {
    const valid = !showOptions.value || (form.options.length >= 2 && form.options.length <= 8
      && form.options.every(option => option.trim().length > 0))
    callback(valid ? undefined : new Error('选择题需要2至8个非空选项'))
  } }],
  answer: [{ validator: (_rule: unknown, _value: unknown, callback: (error?: Error) => void) => {
    const valid = showOptions.value ? (choiceIds.value.length > 0
      && (form.type === 2 || choiceIds.value.length === 1)
      && choiceIds.value.every(id => optionIds.value.includes(id)))
      : form.type === 3 ? answerBool.value !== undefined : form.answer.trim().length > 0
    callback(valid ? undefined : new Error('请选择有效的答案'))
  } }],
  type: [{ required: true, message: '请选择题型' }],
  subject_id: [{ required: true, message: '请选择科目', trigger: 'change' }],
  content: [{ required: true, message: '请输入题目内容', trigger: 'blur' }],
}

function addOption() {
  if (form.options.length < 8) {
    form.options.push('')
    optionIds.value.push(`option-${++nextOptionId}`)
  }
}

function removeOption(idx: number) {
  const removedId = optionIds.value[idx]
  form.options.splice(idx, 1)
  optionIds.value.splice(idx, 1)
  if (choiceIds.value.includes(removedId)) {
    choiceIds.value = []
    ElMessage.info('已删除答案选项，请重新选择答案')
  }
}

async function openForm(id: number | null) {
  const request = formReads.begin()
  currentRead = request
  resetForm()
  formReady.value = false
  loadingForm.value = true
  try {
    const [subjects, tags] = await Promise.all([getSubjects(request.signal), getTags(request.signal)])
    if (!request.isCurrent() || !dialogVisible.value || props.questionId !== id) return
    subjectList.value = subjects.data.data || []
    tagList.value = tags.data.data || []
    let baseUpdatedAt: string | undefined
    let baseRevision: number | undefined
    if (id !== null) {
      const res = await getQuestion(id, request.signal)
      if (!request.isCurrent() || !dialogVisible.value || props.questionId !== id) return
      const q = res.data.data
      baseUpdatedAt = q.updated_at
      baseRevision = q.image_revision
      answerWasUnknown.value = q.answer_status === 'unknown' || q.answer == null
      originalAnswer.value = q.answer_review_original
      Object.assign(form, {
        type: q.type, difficulty: q.difficulty, subject_id: q.subject_id,
        tag_ids: q.tags?.map(t => t.id) || [], content: q.content,
        options: q.options || ['', ''],
        answer: answerWasUnknown.value ? '' : Array.isArray(q.answer) ? q.answer.join(',') : String(q.answer),
        explanation: q.explanation || '',
      })
      resetOptionIds()
      if (!answerWasUnknown.value && (q.type === 1 || q.type === 2)) {
        const letters = Array.isArray(q.answer) ? q.answer : [q.answer]
        choiceIds.value = letters.flatMap(letter => {
          const idx = typeof letter === 'string' ? optionLabels.indexOf(letter) : -1
          return idx >= 0 && idx < optionIds.value.length ? [optionIds.value[idx]] : []
        })
        if (choiceIds.value.length !== letters.length || (q.type === 1 && letters.length !== 1)) {
          choiceIds.value = []
          answerNeedsReview.value = true
        }
      }
      imageList.value = q.images || []
    }
    const draft = await createImageDraft(id, baseUpdatedAt, baseRevision, request.isCurrent)
    if (!request.isCurrent() || !dialogVisible.value || props.questionId !== id) {
      void cancelImageDraft(draft.data.data.id).catch(() => {})
      return
    }
    imageDraftId.value = draft.data.data.id
    startImageHeartbeat(imageDraftId.value)
    formReady.value = true
  } catch { /* current failures are reported by the API client */ }
  finally { if (request.isCurrent()) loadingForm.value = false }
}

function closeForm() {
  formReads.invalidate()
  formReady.value = false
  loadingForm.value = false
  resetForm()
}

function resetForm() {
  answerWasUnknown.value = false
  originalAnswer.value = null
  releaseImageDraft()
  imageGeneration.value++
  saving.value = false
  creatingSubject.value = false
  newSubjectName.value = ''
  Object.assign(form, {
    type: 1,
    difficulty: 3,
    subject_id: null,
    tag_ids: [],
    content: '',
    options: ['', ''],
    answer: '',
    explanation: '',
  })
  resetOptionIds()
  imageList.value = []
  imageUploading.value = false
}

watch([() => props.visible, () => props.questionId], ([visible, id]) => {
  dialogVisible.value = visible
  if (visible) openForm(id)
  else closeForm()
}, { immediate: true })

/**
 * 删除第 removedIdx 张图片后，自动重排正文中的 {{img:N}} 占位符：
 * - 引用被删图片的占位符（N == removedIdx）从正文中移除
 * - 其后图片的引用（N > removedIdx）依次前移一位
 * 避免删图后题干引用指向错误的图片。
 */
function onImageRemoved(removedIdx: number) {
  const renumber = (text: string | null | undefined): string => {
    if (!text) return ''
    return text.replace(/\{\{img:(\d+)\}\}/g, (_, n) => {
      const idx = parseInt(n, 10)
      if (idx === removedIdx) return ''
      if (idx > removedIdx) return `{{img:${idx - 1}}}`
      return `{{img:${idx}}}`
    })
  }
  form.content = renumber(form.content)
  form.explanation = renumber(form.explanation)
  form.answer = renumber(form.answer)
  form.options = form.options.map(o => renumber(o))
  ElMessage.info('已同步更新正文中的图片占位符')
}

async function createNewSubject() {
  const name = newSubjectName.value.trim()
  const read = currentRead
  const targetId = props.questionId
  const isCurrent = () => !disposed && dialogVisible.value && formReady.value
    && read === currentRead && read?.isCurrent() === true && props.questionId === targetId
  if (!name || !isCurrent() || loadingForm.value || creatingSubject.value || saving.value) return
  const selectionGeneration = subjectSelectionGeneration
  creatingSubject.value = true
  try {
    const res = await createSubject({ name }, isCurrent)
    if (!isCurrent()) return
    if (!subjectList.value.some(subject => subject.id === res.data.data.id)) subjectList.value.push(res.data.data)
    if (selectionGeneration === subjectSelectionGeneration) form.subject_id = res.data.data.id
    newSubjectName.value = ''
    ElMessage.success(`科目"${name}"已创建`)
  } catch { /* current errors are reported by the API client */ }
  finally { if (isCurrent()) creatingSubject.value = false }
}

async function save() {
  const read = currentRead
  const targetId = props.questionId
  const isCurrent = () => !disposed && dialogVisible.value && formReady.value
    && read === currentRead && read?.isCurrent() === true && props.questionId === targetId
  if (!isCurrent() || loadingForm.value || saving.value || creatingSubject.value || imageUploading.value) return

  saving.value = true
  try {
    const valid = await formRef.value?.validate().catch(() => false)
    if (!valid || !isCurrent()) return
    const data: QuestionCreate = {
      type: form.type,
      difficulty: form.difficulty,
      content: form.content,
      options: showOptions.value ? [...form.options] : undefined,
      answer: showOptions.value ? choiceAnswer() : form.answer,
      explanation: form.explanation,
      subject_id: form.subject_id,
      tag_ids: [...form.tag_ids],
      images: [...imageList.value],
      image_draft_id: imageDraftId.value || undefined,
    }

    if (targetId !== null) await updateQuestion(targetId, data, isCurrent)
    else await createQuestion(data, isCurrent)

    // Successful writes refresh the list even after their form has been replaced.
    if (!disposed) emit('saved')
    if (!isCurrent()) return
    ElMessage.success(targetId !== null ? '题目已更新' : '题目已创建')
    dialogVisible.value = false
  } catch { /* current errors are reported by the API client */ }
  finally {
    if (isCurrent()) saving.value = false
  }
}
</script>

<style scoped>
.answer-preview { margin: 8px 0 18px; padding: 12px; border: 1px solid var(--el-border-color); border-radius: 6px; }
.answer-preview p { margin: 0 0 8px; }
.math-warning { margin-top: 8px; }
</style>
