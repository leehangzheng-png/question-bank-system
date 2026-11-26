<template>
  <div class="practice-page">
    <!-- 返回题库主体：练习页是二级页面，此前没有任何回到题目管理列表的入口。
         只在进入页显示——练习进行中已有「← 退出练习」，同屏两个返回控件会互相顶替、
         还会因两者内边距不同而错位；退出练习回到本页后即可用这个入口离开。 -->
    <div v-if="!activeSession" class="practice-topbar">
      <el-button text class="back-to-bank" @click="backToBank">← 返回题库</el-button>
    </div>

    <!-- 未开始练习：选择模式 + 历史 -->
    <div v-if="!activeSession" class="practice-entry">
      <PageHeader
        title="答题练习"
        subtitle="随机抽题、顺序刷题或错题重做，实时反馈正确率和解析。"
        breadcrumb="题库 / 练习"
      />
      <div class="entry-card">

        <!-- 练习模式 -->
        <div class="mode-selector">
          <div
            v-for="m in modes" :key="m.value"
            :class="['mode-card', { active: selectedMode === m.value }]"
            @click="selectedMode = m.value"
          >
            <span class="mode-icon">{{ m.icon }}</span>
            <span class="mode-label">{{ m.label }}</span>
            <span class="mode-hint">{{ m.hint }}</span>
          </div>
        </div>

        <!-- 筛选条件 -->
        <div class="filters">
          <el-select v-model="filters.subject_id" placeholder="科目" clearable style="width: 140px">
            <el-option v-for="s in subjects" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
          <el-select v-model="filters.chapter_ids" multiple collapse-tags collapse-tags-tooltip
            :disabled="chapterDisabled" :placeholder="chapterPlaceholder" style="width: 240px">
            <el-option-group v-for="group in chapterGroups" :key="group.label" :label="group.label">
              <el-option v-for="chapter in group.options" :key="chapter.id"
                :label="chapter.name" :value="chapter.id" />
            </el-option-group>
          </el-select>
          <el-select v-model="filters.type" placeholder="题型" clearable style="width: 110px">
            <el-option label="单选题" :value="1" />
            <el-option label="多选题" :value="2" />
            <el-option label="判断题" :value="3" />
            <el-option label="填空题" :value="4" />
            <el-option label="简答题" :value="5" />
          </el-select>
          <el-select v-model="filters.difficulty" placeholder="难度" clearable style="width: 120px">
            <el-option label="容易" :value="1" />
            <el-option label="较易" :value="2" />
            <el-option label="中等" :value="3" />
            <el-option label="较难" :value="4" />
            <el-option label="困难" :value="5" />
          </el-select>
          <el-input-number v-model="filters.count" :min="5" :max="100" :step="5" style="width: 140px" />
          <span class="filter-label">题数</span>
        </div>

        <el-button type="primary" size="large" @click="startSession" :loading="starting" class="start-btn">
          开始练习
        </el-button>

        <!-- 统计概览 -->
        <div v-if="stats" class="stats-bar">
          <div class="stat-item">
            <span class="stat-value">{{ stats.total_sessions }}</span>
            <span class="stat-label">练习次数</span>
          </div>
          <div class="stat-item">
            <span class="stat-value">{{ stats.total_answers }}</span>
            <span class="stat-label">累计答题</span>
          </div>
          <div class="stat-item">
            <span class="stat-value">{{ stats.overall_accuracy }}%</span>
            <span class="stat-label">总体正确率</span>
          </div>
          <div class="stat-item">
            <span class="stat-value highlight">{{ stats.wrong_count }}</span>
            <span class="stat-label">错题本</span>
          </div>
        </div>
      </div>

      <!-- 练习历史 -->
      <div class="history-section" v-if="history.length">
        <h3>练习记录</h3>
        <el-table :data="history" stripe size="small">
          <el-table-column prop="id" label="ID" width="60" />
          <el-table-column prop="mode" label="模式" width="80">
            <template #default="{ row }">{{ modeLabel(row.mode) }}</template>
          </el-table-column>
          <el-table-column label="进度" width="120">
            <template #default="{ row }">{{ row.answered_count }}/{{ row.total_questions }}</template>
          </el-table-column>
          <el-table-column label="正确率" width="90">
            <template #default="{ row }">
              <span :style="{ color: row.accuracy >= 80 ? 'var(--color-success)' : row.accuracy >= 60 ? 'var(--color-warning)' : 'var(--color-danger)' }">
                {{ row.accuracy }}%
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="started_at" label="开始时间" width="170">
            <template #default="{ row }">{{ formatDateTime(row.started_at) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag :type="row.is_completed ? 'success' : 'warning'" size="small">
                {{ row.is_completed ? '已完成' : '进行中' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="80">
            <template #default="{ row }">
              <el-button text size="small" type="primary" @click="resumeSession(row.id)" v-if="!row.is_completed">
                继续
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <!-- 练习进行中 -->
    <PracticeSessionView
      v-else
      :session-id="activeSession.id"
      :mode="activeSession.mode"
      @quit="quitSession"
    />
  </div>
</template>

<script setup lang="ts">
import { formatDateTime } from '@/utils/dateTime'
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  startPractice, listPracticeSessions, getPracticeSession,
  getPracticeStats, type PracticeSession, type PracticeStats,
} from '@/api/practice'
import { getSubjectTree, type SubjectItem } from '@/api/subjects'
import PracticeSessionView from '@/components/PracticeSessionView.vue'
import PageHeader from '@/components/PageHeader.vue'

const route = useRoute()

const modes = [
  { value: 'random', icon: '🎲', label: '随机抽题', hint: '从题库中随机抽取' },
  { value: 'sequential', icon: '📋', label: '顺序刷题', hint: '按题库顺序练习' },
  { value: 'wrong_book', icon: '📕', label: '错题重做', hint: '只练习错题本中的题' },
]

const router = useRouter()
const selectedMode = ref('random')
const starting = ref(false)
const activeSession = ref<PracticeSession | null>(null)
const stats = ref<PracticeStats | null>(null)
const history = ref<PracticeSession[]>([])
const subjects = ref<SubjectItem[]>([])

const filters = reactive({
  subject_id: null as number | null,
  chapter_ids: [] as number[],
  type: null as number | null,
  difficulty: null as number | null,
  count: 20,
})

type ChapterGroup = { label: string; options: { id: number; name: string }[] }

function findSubject(nodes: SubjectItem[], id: number | null): SubjectItem | null {
  if (id === null) return null
  for (const node of nodes) {
    if (node.id === id) return node
    const found = findSubject(node.children || [], id)
    if (found) return found
  }
  return null
}

const selectedSubject = computed(() => findSubject(subjects.value, filters.subject_id))
const chapterGroups = computed<ChapterGroup[]>(() => {
  const root = selectedSubject.value
  if (!root) return []
  const groups = new Map<string, { id: number; name: string }[]>()
  function collect(node: SubjectItem, parentName: string) {
    if (!node.children?.length) {
      if (node.id === root!.id) return
      const label = parentName || root!.name
      if (!groups.has(label)) groups.set(label, [])
      groups.get(label)!.push({ id: node.id, name: node.name })
      return
    }
    for (const child of node.children) collect(child, node.name)
  }
  collect(root, '')
  return [...groups.entries()].map(([label, options]) => ({ label, options }))
})
const chapterDisabled = computed(() => !selectedSubject.value || chapterGroups.value.length === 0)
const chapterPlaceholder = computed(() => {
  if (!filters.subject_id) return '先选择科目'
  return chapterGroups.value.length ? '章节（可多选）' : '该科目暂无章节'
})
watch(() => filters.subject_id, () => { filters.chapter_ids = [] })

onMounted(async () => {
  try {
    const [statsRes, histRes, subjRes] = await Promise.all([
      getPracticeStats(),
      listPracticeSessions(1, 10),
      getSubjectTree(),
    ])
    stats.value = statsRes.data.data!
    history.value = histRes.data.data?.items ?? []
    subjects.value = (subjRes.data as any)?.data ?? []
  } catch { /* ignore */ }
  await startFromFavoriteFolder()
  await startFromWrongBookQuery()
})

/** 从错题本页面点「开始练习」：按查询参数自动开一场错题重做。 */
async function startFromWrongBookQuery() {
  if (route.query.wrong_book !== '1') return
  starting.value = true
  try {
    const res = await startPractice('wrong_book', { count: 100 })
    activeSession.value = res.data.data!.session
    void router.replace({ path: route.path })
  } catch (e: any) {
    ElMessage.error(e?.message || e?.response?.data?.msg || '错题本为空或没有可练习的题目')
  } finally {
    starting.value = false
  }
}

/** 从「我的收藏」一键练习：直接按收藏夹开一场随机练习。 */
async function startFromFavoriteFolder() {
  const raw = route.query.favorite_folder_id
  const folderId = Number(Array.isArray(raw) ? raw[0] : raw)
  if (!Number.isInteger(folderId) || folderId <= 0) return
  starting.value = true
  try {
    const res = await startPractice('random', { favorite_folder_ids: [folderId], count: 20 })
    activeSession.value = res.data.data!.session
    void router.replace({ path: route.path })
  } catch (e: any) {
    ElMessage.error(e?.message || e?.response?.data?.msg || '这个收藏夹没有可练的题')
  } finally {
    starting.value = false
  }
}

function modeLabel(m: string) {
  return { random: '随机', sequential: '顺序', wrong_book: '错题' }[m] ?? m
}

function backToBank() {
  // 回到题目管理（题库主体）。练习会话本身留在服务端，回来还能从历史里继续，
  // 所以这里不需要先「退出练习」——直接离开页面不会丢进度。
  void router.push('/questions')
}

async function startSession() {
  starting.value = true
  try {
    const res = await startPractice(selectedMode.value, {
      subject_id: filters.subject_id,
      chapter_ids: filters.chapter_ids.length ? filters.chapter_ids : undefined,
      type: filters.type ?? undefined,
      difficulty: filters.difficulty ?? undefined,
      count: filters.count,
    })
    activeSession.value = res.data.data!.session
  } catch (e: any) {
    ElMessage.error(e.message || e.response?.data?.msg || '开始失败')
  } finally {
    starting.value = false
  }
}

async function resumeSession(id: number) {
  try {
    const res = await getPracticeSession(id)
    activeSession.value = res.data.data as any
  } catch {
    ElMessage.error('恢复会话失败')
  }
}

function quitSession() {
  activeSession.value = null
  // Refresh stats
  getPracticeStats().then(r => { stats.value = r.data.data! })
  listPracticeSessions(1, 10).then(r => { history.value = r.data.data?.items ?? [] })
}
</script>

<style scoped>
.practice-page {
  max-width: 1280px;
  margin: 0 auto;
  padding: 0 0 32px;
}
.practice-entry { max-width: 1080px; margin: 0 auto; }

/* 顶部返回条：与 PracticeSessionView 的「← 退出练习」同一 idiom（text 按钮 + 左箭头） */
.practice-topbar {
  display: flex;
  align-items: center;
  width: 100%;
  max-width: 1080px;
  margin: 0 auto 4px;
}
.back-to-bank {
  padding-left: 0;
  font-size: var(--text-base);
  color: var(--color-text-secondary);
}
.back-to-bank:hover { color: var(--color-primary); }

.entry-card {
  background: var(--color-bg-surface);
  border: 1px solid var(--color-border);
  border-radius: 12px;
  padding: 24px;
  box-shadow: var(--shadow-sm);
  text-align: left;
}

.mode-selector {
  display: flex;
  gap: 12px;
  justify-content: flex-start;
  margin-bottom: 20px;
}
.mode-card {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: flex-start;
  padding: 16px 18px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  cursor: pointer;
  transition: all .2s;
  min-width: 130px;
  background: var(--color-bg-surface);
}
.mode-card:hover { border-color: var(--color-primary); }
.mode-card.active { border-color: var(--color-primary); background: color-mix(in srgb, var(--color-primary) 14%, var(--color-bg-surface)); }
.mode-icon { font-size: 28px; margin-bottom: 6px; }
.mode-label { font-weight: 600; font-size: var(--text-md); }
.mode-hint { font-size: var(--text-sm); color: var(--color-text-tertiary); margin-top: 4px; }

.filters {
  display: flex;
  gap: 10px;
  justify-content: flex-start;
  align-items: center;
  margin-bottom: 20px;
  flex-wrap: wrap;
}
.filter-label { font-size: var(--text-base); color: var(--color-text-secondary); }

.start-btn { margin: 8px 0 24px; padding: 12px 48px; font-size: 16px; }

.stats-bar {
  display: flex;
  justify-content: center;
  gap: 40px;
  padding: 16px 0 0;
  border-top: 1px solid var(--color-border-light);
}
.stat-item { text-align: center; }
.stat-value { display: block; font-size: 22px; font-weight: 700; color: var(--color-text-primary); }
.stat-value.highlight { color: var(--color-primary); }
.stat-label { font-size: var(--text-sm); color: var(--color-text-tertiary); margin-top: 2px; }

.history-section {
  margin-top: 24px;
  background: var(--color-bg-surface);
  border-radius: 12px;
  padding: 24px;
  box-shadow: 0 1px 3px rgba(0,0,0,.04);
}
.history-section h3 { margin: 0 0 16px; font-size: 16px; }
</style>