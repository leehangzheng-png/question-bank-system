<template>
  <el-dialog v-model="visible" title="分享题目" width="440px" @close="reset">
    <div v-if="shareUrl" class="share-result">
      <div style="margin-bottom: 12px; font-size: var(--text-md); color: var(--color-text-secondary)">分享链接：</div>
      <div class="share-url-box">
        <code>{{ shareUrl }}</code>
        <el-button size="small" type="primary" @click="copyLink">复制</el-button>
      </div>
      <div v-if="password" style="margin-top: 8px; font-size: var(--text-base); color: var(--color-text-secondary)">
        访问密码：<b>{{ password }}</b>
      </div>
    </div>

    <div v-else>
      <el-form label-width="80px" size="small">
        <el-form-item label="访问密码">
          <el-input v-model="password" placeholder="留空则无需密码" maxlength="50" show-password />
        </el-form-item>
        <el-form-item label="有效期">
          <el-select v-model="expireHours" placeholder="永不过期" clearable>
            <el-option label="1 小时" :value="1" />
            <el-option label="6 小时" :value="6" />
            <el-option label="24 小时" :value="24" />
            <el-option label="7 天" :value="168" />
            <el-option label="30 天" :value="720" />
          </el-select>
        </el-form-item>
      </el-form>
    </div>

    <template #footer>
      <el-button v-if="shareUrl" @click="reset">创建新链接</el-button>
      <el-button @click="visible = false">关闭</el-button>
      <el-button v-if="!shareUrl" type="primary" :loading="creating" @click="doCreate">生成链接</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { createShare } from '@/api/share'

const props = defineProps<{ modelValue: boolean; questionId: number | null }>()
const emit = defineEmits<{ 'update:modelValue': [v: boolean] }>()

const visible = ref(props.modelValue)
watch(() => props.modelValue, v => visible.value = v)
watch(visible, v => emit('update:modelValue', v))

const shareUrl = ref('')
const password = ref('')
const expireHours = ref<number | undefined>(undefined)
const creating = ref(false)

async function doCreate() {
  if (!props.questionId) return
  creating.value = true
  try {
    const res = await createShare(props.questionId, password.value || undefined, expireHours.value) as any
    const data = res.data.data
    shareUrl.value = window.location.origin + data.url
    ElMessage.success('分享链接已生成')
  } catch (e: any) {
    ElMessage.error(e?.message || e?.response?.data?.msg || '创建失败')
  } finally {
    creating.value = false
  }
}

function copyLink() {
  let text = shareUrl.value
  if (password.value) text += `\n密码: ${password.value}`
  navigator.clipboard.writeText(text).then(() => ElMessage.success('已复制'))
}

function reset() {
  shareUrl.value = ''
  password.value = ''
  expireHours.value = undefined
}
</script>

<style scoped>
.share-url-box {
  display: flex; gap: 8px; align-items: center;
  background: var(--color-bg-base); padding: 8px 12px; border-radius: var(--radius-sm);
  border: 1px solid var(--color-border);
}
.share-url-box code { flex: 1; font-size: var(--text-sm); word-break: break-all; color: var(--color-primary); }
</style>
