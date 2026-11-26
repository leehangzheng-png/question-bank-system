<template>
  <div class="image-uploader">
    <div class="image-upload-grid">
      <div v-for="(img, index) in images" :key="index" class="image-item">
        <img :src="previewUrls.get(img) || getImageUrl(img)" class="image-thumb" />
        <div class="image-info">
          <span class="placeholder-tag" v-text="'{{img:' + index + '}}'"></span>
          <el-button size="small" type="danger" :icon="Delete" :disabled="disabled || uploading" @click="removeImage(index)">删除图片</el-button>
        </div>
      </div>
      <el-upload
        :http-request="handleUpload"
        :show-file-list="false"
        accept=".png,.jpg,.jpeg,.gif,.webp,.bmp"
        :disabled="!draftId || disabled || uploading"
      >
        <el-button :disabled="!draftId || disabled || uploading" type="primary" plain>
          <el-icon><Plus /></el-icon> 上传图片
        </el-button>
      </el-upload>
    </div>
    <div class="image-hint" v-if="!draftId">
      正在准备图片草稿，请稍候
    </div>
    <div class="image-hint" v-else>
      在题目内容中使用 <code v-text="'{{img:0}}'"></code>、<code v-text="'{{img:1}}'"></code> 引用图片
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onBeforeUnmount } from 'vue'
import { Delete } from '@element-plus/icons-vue'
import { uploadDraftImage, getImageUrl } from '@/api/images'
import { ElMessage } from 'element-plus'

const props = defineProps<{
  questionId: number | null
  draftId: string | null
  images: string[]
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:images': [value: string[]]
  'removed': [index: number]
  'busy': [value: boolean]
}>()

const uploading = ref(false)
const previewUrls = new Map<string, string>()
let disposed = false
onBeforeUnmount(() => {
  disposed = true
  for (const url of previewUrls.values()) URL.revokeObjectURL(url)
  previewUrls.clear()
})

async function handleUpload(options: { file: File }) {
  if (props.disabled || uploading.value) return
  if (!props.draftId) {
    ElMessage.warning('图片草稿尚未就绪')
    return
  }
  const targetId = props.questionId
  const draftId = props.draftId
  const isCurrent = () => !disposed && props.questionId === targetId && props.draftId === draftId
  uploading.value = true
  emit('busy', true)
  try {
    const seq = props.images.length
    const res = await uploadDraftImage(draftId, options.file, seq, isCurrent)
    if (!isCurrent()) return
    previewUrls.set(res.data.data.path, URL.createObjectURL(options.file))
    const newImages = [...props.images]
    newImages[seq] = res.data.data.path
    emit('update:images', newImages)
    ElMessage.success('图片上传成功')
  } catch { /* current errors are reported by the API client */ }
  finally {
    if (isCurrent()) {
      uploading.value = false
      emit('busy', false)
    }
  }
}

function removeImage(index: number) {
  if (props.disabled || uploading.value) return
  if (!props.draftId) return
  const path = props.images[index]
  if (!path) return

  // Removing a draft reference must not delete a committed file before save.
  // Unreferenced files are reclaimed through the backend lifecycle.
  // 先通知父组件重排正文中 {{img:N}} 占位符（删除被删位引用、其后位次前移），
  // 再更新图片数组，避免删图后题干引用指向错误的图片
  emit('removed', index)

  const preview = previewUrls.get(path)
  if (preview) URL.revokeObjectURL(preview)
  previewUrls.delete(path)
  const newImages = [...props.images]
  newImages.splice(index, 1)
  emit('update:images', newImages)
}
</script>

<style scoped>
.image-item {
  position: relative;
  display: inline-block;
}
.image-info {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 0;
  font-size: var(--text-sm);
}
.placeholder-tag {
  background: var(--color-primary-light);
  color: var(--color-primary);
  padding: 1px 4px;
  border-radius: 2px;
  font-family: monospace;
  font-size: var(--text-xs);
}
.image-hint {
  margin-top: 8px;
  font-size: var(--text-sm);
  color: var(--color-text-tertiary);
}
.image-hint code {
  background: var(--color-bg-hover);
  padding: 1px 4px;
  border-radius: 2px;
}
</style>
