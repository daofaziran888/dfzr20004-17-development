<template>
  <section class="plan-panel" data-testid="plan-verify-panel">
    <header class="plan-head">
      <div>
        <h3>配载方案回执校验</h3>
        <p class="plan-desc">
          按配载方案关联的装载拆配回执，逐票逐舱核对已安排、未安排、已装船和原重量是否一致。
        </p>
      </div>
    </header>

    <p v-if="message" class="plan-note" :class="{ 'plan-note-error': isError }" data-testid="plan-message">
      {{ message }}
    </p>

    <table class="data-table compact" data-testid="plan-table">
      <thead>
        <tr><th>方案</th><th>运单</th><th>装载顺序</th><th>舱位分配</th><th>关联回执</th><th>校验</th></tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id" :data-testid="`plan-row-${row.id}`">
          <td>{{ row.id }}</td>
          <td>{{ row.cargo_manifest_id ?? '—' }}</td>
          <td>{{ row.装载顺序 }}</td>
          <td>{{ row.舱位分配 }}</td>
          <td>{{ row.stow_receipt_id ? `回执 ${row.stow_receipt_id}` : '未关联' }}</td>
          <td class="row-actions">
            <button
              class="link"
              type="button"
              :data-testid="`verify-${row.id}`"
              @click="runVerify(Number(row.id))"
            >
              逐票校验
            </button>
            <span
              v-if="results[Number(row.id)]"
              class="tag"
              :class="results[Number(row.id)].ok ? 'tag-ok' : 'tag-bad'"
              :data-testid="`verify-status-${row.id}`"
            >
              {{ results[Number(row.id)].ok ? '一致' : '有差异' }}
            </span>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="6" class="empty-state">暂无配载方案</td>
        </tr>
      </tbody>
    </table>

    <div v-if="active" class="verify-detail" data-testid="verify-detail">
      <h4>
        方案 {{ active.plan_id }} · {{ active.货物品名 ?? '—' }}
        <span v-if="active.回执编号">· 回执 {{ active.回执编号 }}</span>
      </h4>
      <p class="plan-desc">{{ active.message }}</p>
      <table class="data-table compact">
        <thead><tr><th>校验项</th><th>期望</th><th>实际</th><th>结果</th></tr></thead>
        <tbody>
          <tr v-for="check in active.checks" :key="check.name" :data-testid="`check-${check.name}`">
            <td>{{ check.name }}</td>
            <td>{{ check.expected }}</td>
            <td>{{ check.actual }}</td>
            <td>{{ check.ok ? '✓' : '✗' }}</td>
          </tr>
        </tbody>
      </table>
      <table v-if="active.lines.length" class="data-table compact">
        <thead><tr><th>舱位</th><th>回执重量</th><th>配载方案重量</th><th>差额</th><th>结果</th></tr></thead>
        <tbody>
          <tr v-for="line in active.lines" :key="line.舱位">
            <td>{{ line.舱位 }}</td>
            <td>{{ trim(line.回执重量) }}</td>
            <td>{{ trim(line.配载方案重量) }}</td>
            <td>{{ trim(line.差额) }}</td>
            <td>{{ line.ok ? '✓' : '✗' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup lang="ts">
import { ref } from 'vue'

import { verifyPlan } from '@/api/stow-service'
import type { PlanVerification } from '@/data/stow-types'
import type { EntryRow } from '@/data/types'

defineProps<{ rows: EntryRow[] }>()

const results = ref<Record<number, PlanVerification>>({})
const active = ref<PlanVerification | null>(null)
const message = ref('')
const isError = ref(false)

function trim(value: number | string | undefined | null): string {
  const num = Number(value ?? 0)
  if (Number.isNaN(num)) return String(value ?? '—')
  return Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/0$/, '')
}

async function runVerify(planId: number) {
  message.value = ''
  isError.value = false
  try {
    const result = await verifyPlan(planId)
    results.value = { ...results.value, [planId]: result }
    active.value = result
    if (!result.found) {
      message.value = `配载方案 ${planId} 不存在`
      isError.value = true
    }
  } catch (error) {
    message.value = error instanceof Error ? error.message : '校验失败'
    isError.value = true
  }
}
</script>

<style scoped>
.plan-panel { margin: 18px 0; }
.plan-head { display: flex; justify-content: space-between; align-items: flex-start; }
.plan-head h3 { margin: 0; }
.plan-desc { color: var(--muted); font-size: 13px; margin: 4px 0 0; }
.plan-note { margin: 8px 0; padding: 8px 10px; border-radius: 6px; background: #eff6ff; color: #1d4ed8; font-size: 13px; }
.plan-note-error { background: #fef3f2; color: #b42318; }
.data-table.compact th, .data-table.compact td { padding: 5px 8px; font-size: 12px; }
.tag { display: inline-block; padding: 1px 6px; border-radius: 999px; font-size: 11px; background: #eef2f7; color: #475569; }
.tag-ok { background: #dcfce7; color: #166534; }
.tag-bad { background: #fde2e1; color: #b42318; }
.verify-detail { margin-top: 14px; border-top: 1px dashed var(--border); padding-top: 10px; }
.verify-detail h4 { margin: 0 0 8px; font-size: 14px; }
.verify-detail table { margin-bottom: 10px; }
</style>
