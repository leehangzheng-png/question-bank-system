<template>
  <div class="settings-page">
    <header class="page-head">
      <div>
        <h2>设置</h2>
        <p class="sub">只影响当前浏览器与当前账号，不会同步到其他设备。</p>
      </div>
      <el-button @click="reset">恢复默认</el-button>
    </header>

    <section class="card setting-card">
      <h3>主题</h3>
      <div class="row">
        <span class="label">外观</span>
        <el-radio-group :model-value="prefs.theme" @change="setTheme">
          <el-radio-button value="light">浅色</el-radio-button>
          <el-radio-button value="dark">深色</el-radio-button>
          <el-radio-button value="system">跟随系统</el-radio-button>
        </el-radio-group>
      </div>
      <div class="row">
        <span class="label">主色</span>
        <div class="swatches">
          <button v-for="(palette, key) in PRIMARY_PALETTES" :key="key" type="button"
            :class="['swatch', { active: prefs.primary === key }]" :title="palette.label"
            :aria-label="'主色：' + palette.label" :style="{ background: palette.primary }"
            @click="set({ primary: key })">
            <span v-if="prefs.primary === key" class="tick">✓</span>
          </button>
        </div>
      </div>
      <p class="hint">深色模式下 A4 卷面仍按白纸打印预览，不会跟着变暗。</p>
    </section>

    <section class="card setting-card">
      <h3>字号与密度</h3>
      <div class="row">
        <span class="label">字号</span>
        <el-radio-group :model-value="prefs.fontScale" @change="setFontScale">
          <el-radio-button value="a">小</el-radio-button>
          <el-radio-button value="b">标准</el-radio-button>
          <el-radio-button value="c">大</el-radio-button>
        </el-radio-group>
      </div>
      <p class="preview">预览：如图，在 Rt△ABC 中，∠C=90°，AC=6，BC=8，求 △CDE 面积的最大值。</p>
      <div class="row">
        <span class="label">密度</span>
        <el-radio-group :model-value="prefs.density" @change="setDensity">
          <el-radio-button value="comfortable">标准</el-radio-button>
          <el-radio-button value="compact">紧凑</el-radio-button>
        </el-radio-group>
      </div>
      <p class="hint">紧凑模式压缩表格行距，一屏能多看几道题。</p>
    </section>

    <section class="card setting-card">
      <h3>界面</h3>
      <div class="row">
        <span class="label">分类面板</span>
        <el-switch :model-value="prefs.sidebarCollapsed" active-text="默认收起"
          inactive-text="默认展开" @change="value => set({ sidebarCollapsed: Boolean(value) })" />
      </div>
      <div class="row top">
        <span class="label">表格列</span>
        <div class="columns">
          <el-checkbox v-for="column in HIDEABLE_COLUMNS" :key="column.key"
            :model-value="!prefs.hiddenColumns.includes(column.key)"
            @change="checked => toggleColumn(column.key, Boolean(checked))">{{ column.label }}</el-checkbox>
        </div>
      </div>
      <p class="hint">取消勾选会在题库列表隐藏该列（只影响显示，不影响数据）。</p>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { usePreferencesStore } from '@/stores/preferences'
import {
  HIDEABLE_COLUMNS,
  PRIMARY_PALETTES,
  type Density,
  type FontScale,
  type Preferences,
  type ThemeMode,
} from '@/utils/preferences'

const store = usePreferencesStore()
const prefs = computed(() => store.prefs)

type RadioValue = string | number | boolean | undefined

function set(patch: Partial<Preferences>) {
  store.update(patch)
}

function setTheme(value: RadioValue) { set({ theme: value as ThemeMode }) }
function setFontScale(value: RadioValue) { set({ fontScale: value as FontScale }) }
function setDensity(value: RadioValue) { set({ density: value as Density }) }

function toggleColumn(key: string, visible: boolean) {
  const current = new Set(prefs.value.hiddenColumns)
  if (visible) current.delete(key)
  else current.add(key)
  set({ hiddenColumns: [...current] })
}

function reset() {
  store.reset()
}
</script>

<style scoped>
.settings-page { max-width: 860px; padding: 4px 0 40px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; margin-bottom: 14px; }
.page-head h2 { margin: 0 0 4px; font-size: var(--text-xl); }
.page-head .sub { margin: 0; color: var(--color-text-tertiary); font-size: var(--text-sm); }
.setting-card { padding: 16px 18px; margin-bottom: 14px; }
.setting-card h3 { margin: 0 0 12px; font-size: var(--text-md); }
.row { display: flex; align-items: center; gap: 14px; margin-bottom: 10px; }
.row.top { align-items: flex-start; }
.row .label { width: 72px; flex: 0 0 auto; color: var(--color-text-secondary); font-size: var(--text-sm); }
.swatches { display: flex; gap: 10px; }
.swatch { width: 28px; height: 28px; border-radius: 50%; border: 2px solid transparent; cursor: pointer;
  display: grid; place-items: center; padding: 0; transition: transform var(--transition-fast); }
.swatch:hover { transform: scale(1.08); }
.swatch.active { border-color: var(--color-text-primary); }
.swatch .tick { color: #fff; font-size: 14px; line-height: 1; }
.preview { margin: 4px 0 12px; padding: 10px 12px; border-radius: var(--radius-sm);
  background: var(--color-bg-base); color: var(--color-text-primary); font-size: var(--text-md); line-height: 1.7; }
.columns { display: flex; flex-wrap: wrap; gap: 4px 16px; }
.hint { margin: 4px 0 0; color: var(--color-text-tertiary); font-size: var(--text-xs); }
.card { background: var(--color-bg-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-sm); }
</style>
