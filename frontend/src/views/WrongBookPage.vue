<template>
  <div class="wrong-book-page">
    <PageHeader
      title="错题本"
      subtitle="把练习里答错的题手动收进来，集中复习。"
      breadcrumb="题库 / 错题本"
    >
      <template #actions>
        <span class="count">共 <b>{{ total }}</b> 题</span>
        <el-button type="primary" :disabled="total === 0" @click="startPractice">
          开始练习
        </el-button>
      </template>
    </PageHeader>

    <div class="manual-tip">
      <span>💡</span>
      <span>不会自动收录：练习答错后在反馈卡点击「加入错题本」，这里才会出现。</span>
    </div>

    <div v-if="loading" class="state">加载中...</div>
    <div v-else-if="error" class="state">
      <p>{{ error }}</p>
      <el-button type="primary" @click="load">重新加载</el-button>
    </div>
    <div v-else-if="items.length" class="list-card">
      <article v-for="item in items" :key="item.id" class="item">
        <div class="item-main">
          <div class="item-meta">
            <el-tag size="small" type="info">{{ typeName(item.type) }}</el-tag>
            <el-tag size="small" :type="difficultyType(item.difficulty)">
              {{ difficultyName(item.difficulty) }}
            </el-tag>
            <span class="subject">{{ item.subject_name || '未分类' }}</span>
            <span class="collected">收录于 {{ formatDateTime(item.collected_at) }}</span>
          </div>
          <div class="item-content">
            <InlineQuestionText :text="item.content" :images="item.images || []" compact />
          </div>
        </div>
        <div class="item-actions">
          <el-button text size="small" @click="openView(item)">查看</el-button>
          <el-button text size="small" type="danger" @click="removeItem(item)">移除</el-button>
        </div>
      </article>
      <div class="list-footer">
        <span>显示 {{ (page - 1) * pageSize + 1 }}–{{ Math.min(page * pageSize, total) }} 条，共 {{ total }} 条</span>
        <el-pagination
          v-model:current-page="page"
          :page-size="pageSize"
          :total="total"
          layout="prev, pager, next"
          @current-change="load"
        />
      </div>
    </div>
    <el-empty v-else>
      <template #description>
        <p>错题本还是空的</p>
        <p class="empty-hint">练习答错后，在反馈卡点击「加入错题本」手动收录。</p>
      </template>
    </el-empty>

    <el-dialog v-model="viewVisible" title="错题详情" width="680px">
      <template v-if="viewItem">
        <div class="detail-meta">
          <el-tag size="small" type="info">{{ typeName(viewItem.type) }}</el-tag>
          <el-tag size="small" :type="difficultyType(viewItem.difficulty)">
            {{ difficultyName(viewItem.difficulty) }}
          </el-tag>
          <span>{{ viewItem.subject_name || '未分类' }}</span>
        </div>
        <div class="detail-content">
          <InlineQuestionText :text="viewItem.content" :images="viewItem.images || []" />
        </div>
        <ol v-if="viewItem.options?.length" class="detail-options">
          <li v-for="(option, index) in viewItem.options" :key="index">
            <InlineQuestionText :text="option" :images="viewItem.images || []" />
          </li>
        </ol>
        <p class="detail-answer"><b>答案：</b><AnswerText :answer="viewItem.answer" :images="viewItem.images || []" /></p>
        <p v-if="viewItem.explanation"><b>解析：</b></p>
        <div v-if="viewItem.explanation" class="detail-explanation">
          <InlineQuestionText :text="viewItem.explanation" :images="viewItem.images || []" />
        </div>
      </template>
      <template #footer>
        <el-button @click="viewVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import AnswerText from '@/components/AnswerText.vue'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import PageHeader from '@/components/PageHeader.vue'
import { formatDateTime } from '@/utils/dateTime'
import {
  listWrongBook, removeWrongBookItem, type WrongBookItem,
} from '@/api/wrongBook'

const router = useRouter()
const items = ref<WrongBookItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 10
const loading = ref(false)
const error = ref('')
const viewItem = ref<WrongBookItem | null>(null)
const viewVisible = ref(false)

const typeNames: Record<number, string> = {
  1: '单选', 2: '多选', 3: '判断', 4: '填空', 5: '简答',
}
const difficultyNames: Record<number, string> = {
  1: '容易', 2: '较易', 3: '中等', 4: '较难', 5: '困难',
}
const typeName = (value: number) => typeNames[value] || '未知'
const difficultyName = (value: number) => difficultyNames[value] || '未知'
const difficultyType = (value: number): 'success' | 'warning' | 'danger' | 'info' => {
  if (value <= 1) return 'success'
  if (value === 2) return 'info'
  if (value === 3) return 'warning'
  return 'danger'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const response = await listWrongBook(page.value, pageSize)
    const data = response.data.data
    items.value = data.items
    total.value = data.total
  } catch (e: any) {
    error.value = e?.message || '错题本加载失败'
  } finally {
    loading.value = false
  }
}

function openView(item: WrongBookItem) {
  viewItem.value = item
  viewVisible.value = true
}

async function removeItem(item: WrongBookItem) {
  try {
    await ElMessageBox.confirm('确定从错题本移除这道题吗？', '移除错题', {
      type: 'warning',
      confirmButtonText: '移除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await removeWrongBookItem(item.question_id)
    if (items.value.length === 1 && page.value > 1) page.value -= 1
    ElMessage.success('已从错题本移除')
    await load()
  } catch (e: any) {
    ElMessage.error(e?.message || '移除失败')
  }
}

function startPractice() {
  if (total.value === 0) {
    ElMessage.info('错题本还是空的')
    return
  }
  void router.push({ path: '/practice', query: { wrong_book: '1' } })
}

onMounted(load)
</script>

<style scoped>
.wrong-book-page { max-width: 1400px; margin: 0 auto; padding: 0 0 40px; }
.page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 24px; margin-bottom: 18px; }
.page-head h1 { margin: 0; font-size: 26px; color: var(--color-text-primary); letter-spacing: -.02em; }
.page-head p { margin: 6px 0 0; color: var(--color-text-secondary); font-size: var(--text-base); }
.head-actions { display: flex; align-items: center; gap: 16px; padding-bottom: 2px; }
.count { color: var(--color-text-secondary); font-size: var(--text-base); white-space: nowrap; }
.count b { color: var(--color-text-primary); font-size: 20px; }
.manual-tip { display: flex; gap: 8px; align-items: center; padding: 10px 14px; margin-bottom: 14px; border: 1px solid var(--color-border-light); border-radius: 8px; background: var(--color-bg-base); color: var(--color-text-secondary); font-size: var(--text-sm); }
.list-card { background: var(--color-bg-surface); border-radius: 12px; box-shadow: 0 1px 3px rgba(0,0,0,.05); overflow: hidden; }
.item { display: flex; gap: 20px; padding: 20px 24px; border-bottom: 1px solid var(--color-border-light); }
.item-main { flex: 1; min-width: 0; }
.item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px; }
.subject { color: var(--color-text-secondary); font-size: var(--text-sm); }
.collected { color: var(--color-text-tertiary); font-size: var(--text-xs); margin-left: 4px; }
.item-content { color: var(--color-text-primary); font-size: 15px; line-height: 1.7; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.item-actions { display: flex; align-items: flex-start; gap: 4px; flex-shrink: 0; }
.list-footer { display: flex; align-items: center; justify-content: space-between; padding: 14px 24px; color: var(--color-text-secondary); font-size: var(--text-sm); }
.state { padding: 60px 0; text-align: center; color: var(--color-text-secondary); }
.empty-hint { margin-top: 6px; font-size: var(--text-sm); color: var(--color-text-tertiary); }
.detail-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 14px; color: var(--color-text-secondary); }
.detail-content { color: var(--color-text-primary); font-size: 15px; line-height: 1.8; margin-bottom: 14px; }
.detail-options { margin: 0 0 16px; padding-left: 24px; color: var(--color-text-primary); line-height: 1.8; }
.detail-answer { margin: 12px 0; color: var(--color-text-primary); }
.detail-explanation { color: var(--color-text-primary); line-height: 1.8; }
@media (max-width: 720px) {
  .page-head { align-items: flex-start; flex-direction: column; }
  .item { flex-direction: column; }
  .item-actions { align-self: flex-end; }
}
</style>
