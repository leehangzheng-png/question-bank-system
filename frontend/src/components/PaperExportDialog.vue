<template>
  <el-dialog v-model="visible" title="导出试卷" width="420px">
    <div style="padding: 12px 0">
      <div style="margin-bottom: 16px">
        <span style="color: var(--color-text-secondary); font-size: var(--text-md)">格式：</span>
        <el-radio-group v-model="format">
          <el-radio value="pdf">PDF</el-radio>
          <el-radio value="docx">Word</el-radio>
        </el-radio-group>
      </div>
      <div style="margin-bottom: 12px">
        <span style="color: var(--color-text-secondary); font-size: var(--text-md)">图片大小：</span>
        <el-radio-group v-model="imageScale" data-testid="export-image-scale">
          <el-radio v-for="option in IMAGE_SCALES" :key="option.value" :value="option.value">{{ option.label }}</el-radio>
        </el-radio-group>
      </div>
      <div style="margin-bottom: 12px">
        <el-checkbox v-model="includeAnswers">包含参考答案</el-checkbox>
      </div>
      <div v-if="format === 'pdf'">
        <el-checkbox v-model="watermark">添加水印（用户名+时间）</el-checkbox>
      </div>
    </div>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="exporting" @click="doExport">导出</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { exportPaper } from '@/api/papers'
import { IMAGE_SCALES, readImageScale, writeImageScale, type PaperImageScale } from '@/utils/paperImageScale'
import { ElMessage } from 'element-plus'

const props = defineProps<{ modelValue: boolean; paperId: number | null; paperTitle: string }>()
const emit = defineEmits<{ 'update:modelValue': [v: boolean] }>()

const visible = ref(props.modelValue)
watch(() => props.modelValue, v => { visible.value = v; if (v) reset() })
watch(visible, v => emit('update:modelValue', v))

const format = ref<'pdf' | 'docx'>('pdf')
const includeAnswers = ref(false)
const watermark = ref(true)
const imageScale = ref<PaperImageScale>(readImageScale())
const exporting = ref(false)

function reset() {
  format.value = 'pdf'
  includeAnswers.value = false
  watermark.value = true
  imageScale.value = readImageScale()
}

async function doExport() {
  if (!props.paperId) return
  exporting.value = true
  try {
    writeImageScale(imageScale.value)
    const res = await exportPaper(props.paperId, format.value, includeAnswers.value, watermark.value,
      imageScale.value) as any
    const blob = res.data
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${props.paperTitle || 'paper'}.${format.value}`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('导出成功')
    visible.value = false
  } catch (e: any) {
    ElMessage.error(e.message || '导出失败')
  } finally {
    exporting.value = false
  }
}
</script>