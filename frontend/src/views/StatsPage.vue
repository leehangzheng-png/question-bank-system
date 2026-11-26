<template>
  <div class="stats-page">
    <PageHeader
      title="数据统计"
      subtitle="题库结构、标签热度与练习表现概览。"
      breadcrumb="题库 / 统计"
    />
    <!-- Overview Cards -->
    <div class="stats-cards">
      <div class="stat-card">
        <div class="number">{{ overview?.total_questions ?? '-' }}</div>
        <div class="label">题目总数</div>
      </div>
      <div class="stat-card">
        <div class="number">{{ overview?.total_subjects ?? '-' }}</div>
        <div class="label">科目数</div>
      </div>
      <div class="stat-card">
        <div class="number">{{ overview?.total_tags ?? '-' }}</div>
        <div class="label">标签数</div>
      </div>
      <div class="stat-card">
        <div class="number" style="font-size: 16px">{{ formatDate(overview?.last_import_time) }}</div>
        <div class="label">最近导入</div>
      </div>
    </div>

    <!-- Charts -->
    <div class="stats-charts">
      <!-- Type Distribution (Pie-like table) -->
      <div class="chart-card">
        <h3>题型分布</h3>
        <div class="type-dist-table">
          <div v-for="t in typeDistribution" :key="t.type" class="type-row">
            <span class="type-name">{{ t.type_name }}</span>
            <div class="type-bar-wrap">
              <div class="type-bar" :style="{ width: getTypePercent(t.count) + '%' }" :class="'bar-type-' + t.type"></div>
            </div>
            <span class="type-count">{{ t.count }} ({{ t.percentage?.toFixed(1) || 0 }}%)</span>
          </div>
        </div>
      </div>

      <!-- Difficulty Distribution (CSS bar chart) -->
      <div class="chart-card">
        <h3>难度分布</h3>
        <div class="diff-chart">
          <div v-for="d in difficultyDistribution" :key="d.difficulty" class="diff-bar-group">
            <div class="diff-bar-wrap">
              <div
                class="diff-bar"
                :style="{ height: getDiffHeight(d.count) + 'px' }"
                :class="'diff-' + d.difficulty"
              ></div>
            </div>
            <span class="diff-label">{{ d.label }}</span>
            <span class="diff-count">{{ d.count }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 知识点 / 章节 Top 10 -->
    <div class="stats-charts" style="margin-bottom: 20px">
      <div class="chart-card">
        <div class="card-head">
          <h3>知识点 Top 10</h3>
          <el-radio-group :model-value="tagPrefix" size="small" data-testid="tag-prefix"
            @change="value => switchTagPrefix(value as string)">
            <el-radio-button value="知识点">知识点</el-radio-button>
            <el-radio-button value="">全部标签</el-radio-button>
          </el-radio-group>
        </div>
        <el-table :data="tagRank" max-height="360" empty-text="还没有打标签的题目" data-testid="tag-rank">
          <el-table-column type="index" label="#" width="46" />
          <el-table-column prop="tag_name" label="标签" min-width="150" show-overflow-tooltip />
          <el-table-column prop="count" label="题目数" width="190">
            <template #default="{ row }">
              <div class="count-cell">
                <el-progress :percentage="getRankPercent(row.count, tagRank)" :stroke-width="14" :show-text="false" />
                <span class="count-num">{{ row.count }}</span>
              </div>
            </template>
          </el-table-column>
        </el-table>
        <p class="rank-hint">一道题有多个标签时各计一次，这是「考点热度」而不是互斥分布。</p>
      </div>
      <div class="chart-card">
        <h3>章节 Top 10</h3>
        <el-table :data="chapterRank" max-height="360" empty-text="还没有落章节的题目" data-testid="chapter-rank">
          <el-table-column type="index" label="#" width="46" />
          <el-table-column label="章节" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">
              <span v-if="row.parent_name" class="parent-name">{{ row.parent_name }} / </span>{{ row.subject_name }}
            </template>
          </el-table-column>
          <el-table-column prop="count" label="题目数" width="170">
            <template #default="{ row }">
              <div class="count-cell">
                <el-progress :percentage="getRankPercent(row.count, chapterRank)" :stroke-width="14" :show-text="false" />
                <span class="count-num">{{ row.count }}</span>
              </div>
            </template>
          </el-table-column>
        </el-table>
        <p class="rank-hint">只统计叶子科目（有下级的节点不重复计数）。</p>
      </div>
    </div>

    <!-- Subject Top 10 -->
    <div class="chart-card" style="margin-bottom: 20px">
      <h3>科目 Top 10</h3>
      <el-table :data="subjectRank" max-height="400">
        <el-table-column type="index" label="#" width="50" />
        <el-table-column prop="subject_name" label="科目" />
        <el-table-column prop="count" label="题目数" width="250">
          <template #default="{ row }">
            <el-progress
              :percentage="getPercentage(row.count)"
              :text-inside="true"
              :stroke-width="20"
            />
          </template>
        </el-table-column>
      </el-table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import PageHeader from '@/components/PageHeader.vue'
import { getOverview, getTypeDistribution, getDifficultyDistribution, getSubjectTop, getTagTop, getChapterTop,
  type OverviewStats, type TypeDistribution, type DifficultyDistribution, type SubjectRanking,
  type TagRanking, type ChapterRanking } from '@/api/stats'

const overview = ref<OverviewStats | null>(null)
const typeDistribution = ref<TypeDistribution[]>([])
const difficultyDistribution = ref<DifficultyDistribution[]>([])
const subjectRank = ref<SubjectRanking[]>([])
const tagRank = ref<TagRanking[]>([])
const chapterRank = ref<ChapterRanking[]>([])
// 默认只看「知识点:…」：库里还有「章:…」标签，混在一起会和下面的章节榜重复
const tagPrefix = ref('知识点')

onMounted(async () => {
  await Promise.all([
    loadOverview(),
    loadTypeData(),
    loadDifficultyData(),
    loadSubjectRank(),
    loadTagRank(),
    loadChapterRank(),
  ])
})

/** 进度条用「相对榜首」的百分比：绝对百分比在 Top10 里会挤成一条线。 */
function getRankPercent(count: number, rows: { count: number }[]) {
  const top = rows.reduce((max, row) => Math.max(max, row.count), 0)
  return top > 0 ? Math.round((count / top) * 100) : 0
}

async function loadTagRank() {
  try {
    const res = await getTagTop(10, tagPrefix.value || null)
    tagRank.value = res.data.data || []
  } catch { /* handled */ }
}

function switchTagPrefix(value: string) {
  tagPrefix.value = value
  void loadTagRank()
}

async function loadChapterRank() {
  try {
    const res = await getChapterTop(10)
    chapterRank.value = res.data.data || []
  } catch { /* handled */ }
}

async function loadOverview() {
  try {
    const res = await getOverview()
    overview.value = res.data.data
  } catch { /* handled */ }
}

async function loadTypeData() {
  try {
    const res = await getTypeDistribution()
    typeDistribution.value = res.data.data || []
  } catch { /* handled */ }
}

async function loadDifficultyData() {
  try {
    const res = await getDifficultyDistribution()
    difficultyDistribution.value = res.data.data || []
  } catch { /* handled */ }
}

async function loadSubjectRank() {
  try {
    const res = await getSubjectTop(10)
    subjectRank.value = res.data.data || []
  } catch { /* handled */ }
}

function getTypePercent(count: number): number {
  const total = typeDistribution.value.reduce((sum, t) => sum + t.count, 0)
  return total > 0 ? (count / total) * 100 : 0
}

function getDiffHeight(count: number): number {
  const max = Math.max(...difficultyDistribution.value.map(d => d.count), 1)
  return (count / max) * 200
}

function getPercentage(count: number): number {
  const max = Math.max(...subjectRank.value.map(s => s.count), 1)
  return Math.round((count / max) * 100)
}

function formatDate(dateStr: string | null | undefined): string {
  if (!dateStr) return '暂无'
  const d = new Date(dateStr)
  return `${d.getMonth() + 1}/${d.getDate()}`
}
</script>

<style scoped>
.type-dist-table {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.type-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.type-name {
  width: 56px;
  white-space: nowrap;
  font-size: var(--text-base);
  color: var(--color-text-secondary);
}
.type-bar-wrap {
  flex: 1;
  height: 20px;
  background: var(--color-bg-hover);
  border-radius: 10px;
  overflow: hidden;
}
.type-bar {
  height: 100%;
  border-radius: 10px;
  transition: width 0.5s;
}
.bar-type-1 { background: var(--color-primary); }
.bar-type-2 { background: var(--color-success); }
.bar-type-3 { background: var(--color-warning); }
.bar-type-4 { background: var(--color-text-tertiary); }
.bar-type-5 { background: var(--color-danger); }
.type-count {
  width: 104px;
  white-space: nowrap;
  font-size: var(--text-base);
  color: var(--color-text-tertiary);
  text-align: right;
}

.diff-chart {
  display: flex;
  align-items: flex-end;
  justify-content: space-around;
  height: 260px;
  padding: 0 20px;
}
.diff-bar-group {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}
.diff-bar-wrap {
  height: 220px;
  display: flex;
  align-items: flex-end;
}
.diff-bar {
  width: 48px;
  border-radius: 6px 6px 0 0;
  transition: height 0.5s;
  min-height: 4px;
}
.diff-1 { background: var(--color-success); }
.diff-2 { background: color-mix(in srgb, var(--color-success) 70%, var(--color-bg-surface)); }
.diff-3 { background: var(--color-warning); }
.diff-4 { background: var(--color-danger); }
.diff-5 { background: color-mix(in srgb, var(--color-danger) 80%, #000); }

.diff-label {
  font-size: var(--text-base);
  color: var(--color-text-secondary);
}
.diff-count {
  font-size: var(--text-md);
  font-weight: 600;
  color: var(--color-text-primary);
}

.card-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.card-head h3 { margin: 0; }
.rank-hint { margin: 8px 0 0; color: var(--color-text-tertiary); font-size: var(--text-xs); }
.count-cell { display: flex; align-items: center; gap: 8px; }
.count-cell .el-progress { flex: 1 1 auto; min-width: 0; }
.count-num { flex: 0 0 auto; min-width: 46px; text-align: right; color: var(--color-text-secondary); font-size: var(--text-xs); }
.parent-name { color: var(--color-text-tertiary); }
</style>
<style scoped>
.stats-page { max-width: 1600px; margin: 0 auto; }
</style>
