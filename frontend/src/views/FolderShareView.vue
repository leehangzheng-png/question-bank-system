<template>
  <div class="folder-share">
    <header class="share-head">
      <span class="badge">📚 题库管理系统</span>
      <h1>{{ meta?.name || '收藏夹分享' }}</h1>
      <p v-if="meta?.note" class="note">{{ meta.note }}</p>
      <p v-if="meta" class="count">
        {{ meta.count }} 道题
        <span v-if="meta.expires_at"> · 有效期至 {{ formatTime(meta.expires_at) }}</span>
      </p>
    </header>

    <div v-if="error" class="card state">{{ error }}</div>

    <div v-else-if="loadingMeta" class="card state">加载中…</div>

    <div v-else-if="needPassword && !access" class="card gate">
      <h2>🔒 需要访问密码</h2>
      <el-input v-model="password" type="password" show-password placeholder="请输入访问密码"
        @keyup.enter="verify" />
      <el-button type="primary" :loading="verifying" @click="verify">进入</el-button>
      <p v-if="passwordError" class="error" role="alert">{{ passwordError }}</p>
    </div>

    <template v-else>
      <div class="toolbar">
        <span class="hint">答案默认隐藏，打开开关查看答案与解析</span>
        <el-switch v-model="reveal" active-text="显示答案与解析" @change="value => loadItems(1, Boolean(value))" />
      </div>

      <div class="list">
        <article v-for="item in items" :key="item.id" class="item card">
          <div class="meta">
            <el-tag size="small">{{ item.type_name }}</el-tag>
            <span>难度 {{ item.difficulty }}</span>
          </div>
          <div class="stem"><InlineQuestionText :text="item.content" :images="item.images || []" lazy /></div>
          <div v-if="item.options && item.options.length" class="options">
            <div v-for="(opt, index) in item.options" :key="index">
              <span class="olabel">{{ String.fromCharCode(65 + index) }}.</span>
              <InlineQuestionText :text="stripOptionLabel(opt)" :images="item.images || []" lazy />
            </div>
          </div>
          <div v-if="reveal" class="answer">
            <p><b>答案：</b><AnswerText :answer="item.answer || ''" :images="item.images || []" /></p>
            <p v-if="item.explanation"><b>解析：</b><InlineQuestionText :text="item.explanation" :images="item.images || []" /></p>
          </div>
          <p v-else class="hidden-tip">答案已隐藏</p>
        </article>
        <p v-if="!items.length && !loadingItems" class="card state">这个收藏夹还没有题目</p>
      </div>

      <el-pagination v-if="total > pageSize" class="pager" layout="prev, pager, next"
        :current-page="page" :page-size="pageSize" :total="total" @current-change="loadItems" />
    </template>
  </div>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import AnswerText from '@/components/AnswerText.vue'
import { stripOptionLabel } from '@/utils/optionText'
import { formatDateTime } from '@/utils/dateTime'
import {
  getFolderShareItems,
  getFolderShareMeta,
  verifyFolderShare,
  type FolderShareMeta,
  type SharedFolderItem,
} from '@/api/folderShare'

const route = useRoute()
const token = String(route.params.token || '')
const meta = ref<FolderShareMeta | null>(null)
const items = ref<SharedFolderItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const reveal = ref(false)
const loadingMeta = ref(true)
const loadingItems = ref(false)
const error = ref('')
const needPassword = ref(false)
const access = ref<string | null>(null)
const password = ref('')
const passwordError = ref('')
const verifying = ref(false)
let itemsRequest = 0
let mounted = true

function formatTime(value: string) {
  return formatDateTime(value)
}

async function loadMeta() {
  loadingMeta.value = true
  error.value = ''
  try {
    const res = await getFolderShareMeta(token)
    meta.value = res.data.data
    needPassword.value = res.data.data.need_password
    if (!needPassword.value) await loadItems(1)
  } catch (cause: any) {
    error.value = cause?.response?.data?.detail || cause?.response?.data?.msg || '分享链接不存在或已失效'
  } finally {
    loadingMeta.value = false
  }
}

async function verify() {
  if (verifying.value) return
  verifying.value = true
  passwordError.value = ''
  try {
    const res = await verifyFolderShare(token, password.value || null)
    if (!mounted) return
    access.value = res.data.data!.access_token
    await loadItems(1)
  } catch (cause: any) {
    passwordError.value = cause?.response?.data?.detail || '密码错误'
  } finally {
    verifying.value = false
  }
}

async function loadItems(targetPage: number | Event = 1, revealOverride?: boolean) {
  const request = ++itemsRequest
  const current = () => mounted && request === itemsRequest
  const next = typeof targetPage === 'number' ? targetPage : 1
  page.value = next
  loadingItems.value = true
  try {
    const res = await getFolderShareItems(token, {
      page: next, page_size: pageSize.value, reveal: revealOverride ?? reveal.value, access: access.value,
    })
    if (!current()) return
    items.value = res.data.data.items
    total.value = res.data.data.total
  } catch (cause: any) {
    if (!current()) return
    if (cause?.response?.status === 401) {
      needPassword.value = true
      access.value = null
      items.value = []
      total.value = 0
      reveal.value = false
      password.value = ''
      passwordError.value = '需要重新验证访问密码'
    } else {
      error.value = cause?.response?.data?.detail || '题目加载失败'
    }
  } finally {
    if (current()) loadingItems.value = false
  }
}

onMounted(loadMeta)
onBeforeUnmount(() => { mounted = false; ++itemsRequest })
</script>

<style scoped>
.folder-share { max-width: 880px; margin: 0 auto; padding: 28px 20px 48px; }
.share-head { text-align: center; margin-bottom: 18px; }
.badge { font-size: var(--text-xs); color: var(--color-text-tertiary); }
.share-head h1 { margin: 6px 0 4px; font-size: var(--text-2xl, 22px); }
.share-head .note { margin: 0 0 4px; color: var(--color-text-secondary); }
.share-head .count { margin: 0; color: var(--color-text-tertiary); font-size: var(--text-sm); }
.card { background: var(--color-bg-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-sm); }
.state { padding: 28px; text-align: center; color: var(--color-text-tertiary); }
.gate { padding: 28px; display: flex; flex-direction: column; gap: 12px; max-width: 360px; margin: 0 auto; }
.gate h2 { margin: 0; font-size: var(--text-lg); text-align: center; }
.gate .error { color: var(--color-danger); margin: 0; font-size: var(--text-sm); }
.toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.toolbar .hint { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.list { display: flex; flex-direction: column; gap: 12px; }
.item { padding: 14px 16px; }
.item .meta { display: flex; gap: 8px; align-items: center; color: var(--color-text-tertiary); font-size: var(--text-xs); margin-bottom: 6px; }
.stem { line-height: 1.8; }
.options { margin: 6px 0 0 4px; color: var(--color-text-secondary); }
.options .olabel { color: var(--color-text-tertiary); margin-right: 4px; }
.answer { margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--color-border); }
.answer p { margin: 0 0 6px; line-height: 1.8; }
.hidden-tip { margin: 8px 0 0; color: var(--color-text-tertiary); font-size: var(--text-xs); }
.pager { margin-top: 16px; justify-content: center; }
</style>
