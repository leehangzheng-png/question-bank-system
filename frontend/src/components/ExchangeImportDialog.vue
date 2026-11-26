<template>
  <el-dialog :model-value="visible" title="导入题库包" width="min(640px, calc(100vw - 32px))"
    :show-close="false" :close-on-click-modal="false" :close-on-press-escape="false" @update:model-value="close">
    <p>导入从本系统导出的 .qbank 文件，保留题目、图片、科目层级和标签。最多 30 MiB、10000 道题目。</p>
    <div class="package-file">
      <input ref="fileInput" type="file" accept=".qbank" aria-label="选择题库包" hidden :disabled="importing" @change="selectFile" />
      <el-button :disabled="importing" @click="fileInput?.click()">选择题库包</el-button>
    </div>
    <p v-if="file">已选择：{{ file.name }}</p>
    <p v-if="loading" role="status">正在校验题库包及图片…</p>
    <el-alert v-if="message" :title="message" type="error" :closable="false" class="package-message" />
    <section v-if="preview" aria-label="题库包预览" class="package-preview">
      <strong>{{ preview.question_count }} 道题目 · {{ preview.image_count }} 张图片</strong>
      <p>{{ preview.subject_count }} 个科目 · {{ preview.tag_count }} 个标签 · {{ preview.unknown_count }} 道答案未知</p>
      <el-alert title="按包内层级新增科目，复用同名标签；已有题目保持不变。未知答案继续等待补全。" type="info" :closable="false" />
      <p class="package-note">确认前会自动备份。同一账号重试同一文件会返回已有结果，避免重复导入。</p>
    </section>
    <el-alert v-if="successCount !== null" :title="`已导入 ${successCount} 道题目`" type="success" :closable="false" />
    <template #footer>
      <el-button :disabled="importing" @click="close(false)">关闭</el-button>
      <el-button v-if="file && !preview && successCount === null" :loading="loading" @click="loadPreview">重新预览</el-button>
      <el-button type="primary" :disabled="!preview || loading || successCount !== null" :loading="importing" @click="confirm">确认导入</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import { ElMessage } from 'element-plus'
import { confirmPackage, previewPackage, type ExchangePreview } from '@/api/exchange'
import { isCurrentAuthIdentity, readAuthIdentity } from '@/utils/authSession'
import { isBankAdmin } from '@/utils/bankPermissions'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ 'update:visible': [value: boolean]; imported: [] }>()
const fileInput = ref<HTMLInputElement | null>(null)
const file = ref<File | null>(null)
const preview = ref<ExchangePreview | null>(null)
const message = ref('')
const loading = ref(false)
const importing = ref(false)
const successCount = ref<number | null>(null)
let generation = 0
let controller: AbortController | null = null

function errorText(error: unknown): string {
  if (isAxiosError<{ msg?: string }>(error)) return error.message || error.response?.data?.msg || '请求未完成，请使用原文件重试'
  return error instanceof Error ? error.message : '请求未完成，请重试'
}

function invalidate() {
  generation++
  controller?.abort()
  controller = null
  file.value = null
  preview.value = null
  message.value = ''
  successCount.value = null
  loading.value = false
  importing.value = false
  if (fileInput.value) fileInput.value.value = ''
}

watch(() => props.visible, invalidate)
function close(value: boolean) {
  if (!value && !importing.value) emit('update:visible', false)
}

function selectFile(event: Event) {
  const selected = (event.target as HTMLInputElement).files?.[0] ?? null
  if (importing.value) return
  invalidate()
  file.value = selected
  if (selected) void loadPreview()
}

async function loadPreview() {
  if (!file.value || importing.value || !isBankAdmin()) return
  controller?.abort()
  const ticket = ++generation
  const identity = readAuthIdentity()
  const selected = file.value
  preview.value = null
  message.value = ''
  successCount.value = null
  if (!selected.name.toLowerCase().endsWith('.qbank') || selected.size > 30 * 1024 * 1024) {
    message.value = '请选择不超过 30 MiB 的 .qbank 文件'
    return
  }
  controller = new AbortController()
  loading.value = true
  const current = () => ticket === generation && props.visible && isCurrentAuthIdentity(identity) && isBankAdmin()
  try {
    const result = await previewPackage(selected, controller.signal, current)
    if (current()) preview.value = result.data.data
  } catch (error) {
    if (current()) message.value = errorText(error)
  } finally {
    if (current()) loading.value = false
  }
}

async function confirm() {
  if (!file.value || !preview.value || importing.value || !isBankAdmin()) return
  const ticket = generation
  const identity = readAuthIdentity()
  const selected = file.value
  const fingerprint = preview.value.source_fingerprint
  const current = () => ticket === generation && props.visible && isCurrentAuthIdentity(identity) && isBankAdmin()
  importing.value = true
  message.value = ''
  try {
    const result = await confirmPackage(selected, fingerprint, current)
    if (!current()) return
    successCount.value = result.data.data.success
    ElMessage.success(`已导入 ${successCount.value} 道题目`)
    emit('imported')
  } catch (error) {
    if (current()) message.value = errorText(error)
  } finally {
    if (current()) importing.value = false
  }
}

function storageChanged(event: StorageEvent) {
  if (!event.key || ['auth_token', 'auth_user', 'auth_session'].includes(event.key)) invalidate()
}
window.addEventListener('auth-session-changed', invalidate)
window.addEventListener('storage', storageChanged)
onBeforeUnmount(() => {
  invalidate()
  window.removeEventListener('auth-session-changed', invalidate)
  window.removeEventListener('storage', storageChanged)
})
</script>

<style scoped>
.package-file { margin: 18px 0; }
.package-preview { margin: 20px 0; line-height: 1.8; }
.package-note { color: var(--color-text-secondary); font-size: var(--text-sm); }
.package-message { margin: 12px 0; }
</style>
