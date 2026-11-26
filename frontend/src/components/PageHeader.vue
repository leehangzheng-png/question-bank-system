<template>
  <div class="page-header">
    <div v-if="breadcrumb" class="page-breadcrumb">{{ breadcrumb }}</div>
    <div class="page-header-row">
      <div class="page-header-copy">
        <h1>{{ title }}</h1>
        <p v-if="subtitle" class="page-subtitle">{{ subtitle }}</p>
      </div>
      <div v-if="$slots.actions" class="page-header-actions">
        <slot name="actions" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
defineProps<{
  title: string
  subtitle?: string
  breadcrumb?: string
}>()
</script>

<style scoped>
.page-header { margin-bottom: 18px; }
.page-breadcrumb {
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
  line-height: 1.4;
  margin-bottom: 6px;
}
.page-header-row {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-lg);
}
.page-header-copy { min-width: 0; }
.page-header h1 {
  margin: 0;
  color: var(--color-text-primary);
  font-size: 22px;
  line-height: 1.35;
  font-weight: 700;
  letter-spacing: -.02em;
}
.page-subtitle {
  margin: 5px 0 0;
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
  line-height: 1.5;
}
.page-header-actions {
  display: flex;
  align-items: center;
  gap: var(--space-sm);
  flex-wrap: wrap;
  justify-content: flex-end;
}
@media (max-width: 720px) {
  .page-header-row { align-items: flex-start; flex-direction: column; }
  .page-header-actions { justify-content: flex-start; }
}
</style>
