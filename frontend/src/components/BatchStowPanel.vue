<template>
  <section class="stow-panel" data-testid="stow-panel">
    <header class="stow-head">
      <div>
        <h3>批量装载拆配</h3>
        <p class="stow-desc">
          勾选多张运单后按舱容一次拆配，逐票给出各舱安排与未安排余量，并出具装载拆配回执。
        </p>
      </div>
      <div class="stow-head-actions">
        <button class="btn ghost" data-testid="stow-reload" type="button" @click="refreshAll">
          刷新舱容与回执
        </button>
      </div>
    </header>

    <p v-if="message" class="stow-note" :class="{ 'stow-note-error': messageIsError }" data-testid="stow-message">
      {{ message }}
    </p>
    <p v-if="conflictNote" class="stow-note stow-note-error" data-testid="stow-conflicts">{{ conflictNote }}</p>

    <!-- 舱容 -->
    <div class="stow-grid">
      <article class="stow-card">
        <h4>舱容</h4>
        <table class="data-table compact" data-testid="hold-table">
          <thead>
            <tr><th>舱位</th><th>舱容（吨）</th><th>已占用</th><th>剩余</th></tr>
          </thead>
          <tbody>
            <tr v-for="hold in holds" :key="hold.舱位" :data-testid="`hold-${hold.舱位}`">
              <td>{{ hold.舱位 }}</td>
              <td>{{ trim(hold.舱容) }}</td>
              <td>{{ trim(hold.已占用) }}</td>
              <td :class="{ 'stow-zero': hold.剩余 <= 0 }">{{ trim(hold.剩余) }}</td>
            </tr>
          </tbody>
        </table>
        <div class="hold-editor">
          <label v-for="hold in holds" :key="`edit-${hold.舱位}`" class="hold-field">
            <span>{{ hold.舱位 }}舱容</span>
            <input v-model="holdDraft[hold.舱位]" type="number" min="0" step="0.1" :data-testid="`hold-input-${hold.舱位}`" />
          </label>
          <button class="btn" type="button" :disabled="savingHolds" data-testid="save-holds" @click="saveHoldsCapacity">
            {{ savingHolds ? '保存中…' : '保存舱容' }}
          </button>
        </div>
      </article>

      <!-- 选择运单 -->
      <article class="stow-card">
        <h4>选择运单</h4>
        <p class="stow-hint">仅列出待确认或已确认、尚未结案的运单；海关封签票会标记为不可拆。</p>
        <table class="data-table compact" data-testid="manifest-picker">
          <thead>
            <tr><th></th><th>运单</th><th>货物品名</th><th>托运重量</th><th>可拆配</th></tr>
          </thead>
          <tbody>
            <tr v-for="row in selectableRows" :key="row.id" :data-testid="`pick-${row.id}`">
              <td>
                <input
                  type="checkbox"
                  :checked="selectedIds.has(Number(row.id))"
                  :data-testid="`select-${row.id}`"
                  @change="toggleSelect(Number(row.id))"
                />
              </td>
              <td>{{ row.id }}</td>
              <td>{{ row.货物品名 }}</td>
              <td>{{ trim(row.托运重量) }}</td>
              <td>
                <span v-if="isSealed(row)" class="tag tag-sealed">不可拆·海关封签</span>
                <span v-else-if="row.可拆配 === false || row.可拆配 === 'false'" class="tag tag-locked">不可拆</span>
                <span v-else class="tag">可拆</span>
              </td>
            </tr>
            <tr v-if="!selectableRows.length">
              <td colspan="5" class="empty-state">暂无可拆配运单</td>
            </tr>
          </tbody>
        </table>
        <div class="stow-pick-actions">
          <span>已选 {{ selectedIds.size }} 张，合计 {{ trim(selectedWeight) }} 吨</span>
          <button class="btn" type="button" :disabled="!selectedIds.size || previewing" data-testid="preview-batch" @click="preview">
            预演分舱
          </button>
          <button class="btn primary" type="button" :disabled="!selectedIds.size || submitting" data-testid="submit-batch" @click="submit">
            {{ submitting ? '提交中…' : '提交批量拆配' }}
          </button>
        </div>
      </article>
    </div>

    <!-- 预演结果 -->
    <article v-if="previewData" class="stow-card" data-testid="preview-result">
      <h4>拆配预演（未占舱容）</h4>
      <table class="data-table compact">
        <thead><tr><th>运单</th><th>货物</th><th>原重量</th><th>分舱</th><th>未安排</th></tr></thead>
        <tbody>
          <tr v-for="line in previewData.manifest_lines" :key="line.manifest_id" :data-testid="`preview-line-${line.manifest_id}`">
            <td>{{ line.manifest_id }}</td>
            <td>{{ line.货物品名 }}</td>
            <td>{{ trim(line.原重量) }}</td>
            <td>{{ describeHolds(line.舱位) }}</td>
            <td :class="{ 'stow-zero': line.未安排重量 <= 0 }">{{ trim(line.未安排重量) }}</td>
          </tr>
        </tbody>
      </table>
    </article>

    <!-- 回执列表 -->
    <article class="stow-card">
      <h4>装载拆配回执</h4>
      <table class="data-table compact" data-testid="receipt-table">
        <thead>
          <tr>
            <th>回执编号</th><th>状态</th><th>总重量</th><th>已安排</th><th>未安排</th><th>已装船</th><th>时间</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="receipt in receipts"
            :key="receipt.id"
            :class="{ 'row-active': activeReceipt?.id === receipt.id }"
            :data-testid="`receipt-${receipt.id}`"
            @click="openReceipt(receipt.id)"
          >
            <td>{{ receipt.回执编号 }}</td>
            <td>{{ receipt.status }}</td>
            <td>{{ trim(receipt.总重量) }}</td>
            <td>{{ trim(receipt.已安排重量) }}</td>
            <td>{{ trim(receipt.未安排重量) }}</td>
            <td>{{ trim(receipt.已装船重量) }}</td>
            <td>{{ receipt.created_at }}</td>
          </tr>
          <tr v-if="!receipts.length">
            <td colspan="7" class="empty-state">还没有装载拆配回执</td>
          </tr>
        </tbody>
      </table>
    </article>

    <!-- 回执详情 -->
    <article v-if="activeReceipt" class="stow-card" data-testid="receipt-detail">
      <header class="receipt-head">
        <div>
          <h4>{{ activeReceipt.回执编号 }} · {{ activeReceipt.status }}</h4>
          <p class="stow-hint">
            总重量 {{ trim(activeReceipt.总重量) }} 吨 · 已安排 {{ trim(activeReceipt.已安排重量) }} ·
            未安排 {{ trim(activeReceipt.未安排重量) }} · 已装船 {{ trim(activeReceipt.已装船重量) }} ·
            已撤回 {{ trim(activeReceipt.已撤回重量) }}
            <span class="tag" :class="activeReceipt.守恒 ? 'tag-ok' : 'tag-bad'">
              {{ activeReceipt.守恒 ? '逐票重量守恒' : '重量不守恒' }}
            </span>
          </p>
        </div>
        <div class="receipt-actions">
          <button class="btn" type="button" :disabled="busy" data-testid="reallocate-receipt" @click="reallocate">
            未安排份额续配
          </button>
          <button class="btn" type="button" :disabled="busy" data-testid="withdraw-receipt" @click="withdrawRemaining">
            撤回剩余安排
          </button>
        </div>
      </header>

      <table class="data-table compact manifest-lines" data-testid="receipt-lines">
        <thead>
          <tr>
            <th>运单</th><th>货物</th><th>原重量</th><th>各舱</th><th>未安排</th>
            <th>已装船</th><th>已撤回</th><th>可安排</th><th>守恒</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="line in activeReceipt.manifest_lines" :key="line.manifest_id" :data-testid="`line-${line.manifest_id}`">
            <td>
              {{ line.manifest_id }}
              <span v-if="!line.可拆配" class="tag tag-sealed">{{ line.海关封签 ? '封签' : '不可拆' }}</span>
            </td>
            <td>{{ line.货物品名 }}</td>
            <td>{{ trim(line.原重量) }}</td>
            <td>
              <span v-if="!line.舱位.length" class="stow-muted">—</span>
              <button
                v-for="hold in line.舱位"
                :key="hold.allocation_id"
                class="hold-chip"
                type="button"
                :data-testid="`alloc-${hold.allocation_id}`"
                :title="`${hold.舱位} ${trim(hold.weight)} 吨，已装 ${trim(hold.shipped_weight)} 吨`"
                @click="shipAllocation(line.manifest_id, hold.allocation_id, hold.舱位 ?? undefined, hold.unshipped_weight)"
              >
                {{ hold.舱位 }} {{ trim(hold.weight) }}
                <em v-if="hold.shipped_weight > 0">装{{ trim(hold.shipped_weight) }}</em>
              </button>
            </td>
            <td :class="{ 'stow-zero': line.未安排重量 <= 0 }">{{ trim(line.未安排重量) }}</td>
            <td>{{ trim(line.已装船重量) }}</td>
            <td>{{ trim(line.已撤回重量) }}</td>
            <td>{{ trim(line.可安排重量) }}</td>
            <td>{{ line.守恒 ? '✓' : '✗' }}</td>
            <td class="row-actions">
              <button
                class="link"
                type="button"
                :disabled="line.可安排重量 <= 0"
                :data-testid="`ship-${line.manifest_id}`"
                @click="shipAllocation(line.manifest_id, undefined, undefined, line.可安排重量)"
              >
                确认整票装船
              </button>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- 分段续做 -->
      <div v-if="continuation" class="continuation" data-testid="continuation">
        <h4>续做视图</h4>
        <div class="continuation-grid">
          <section>
            <h5>已在舱（{{ trim(sumOf(continuation.in_hold, 'shipped_weight')) }} 吨）</h5>
            <ul>
              <li v-for="item in continuation.in_hold" :key="`hold-${item.allocation_id}`">
                运单 {{ item.manifest_id }} · {{ item.舱位 ?? '—' }} · 已装 {{ trim(item.shipped_weight) }} 吨
              </li>
              <li v-if="!continuation.in_hold.length" class="stow-muted">暂无</li>
            </ul>
          </section>
          <section>
            <h5>待叫装（{{ trim(sumOf(continuation.awaiting_load, 'unshipped_weight')) }} 吨）</h5>
            <ul>
              <li v-for="item in continuation.awaiting_load" :key="`load-${item.allocation_id}`">
                运单 {{ item.manifest_id }} · {{ item.舱位 ?? '—' }} · 待装 {{ trim(item.unshipped_weight) }} 吨
              </li>
              <li v-if="!continuation.awaiting_load.length" class="stow-muted">暂无</li>
            </ul>
          </section>
          <section>
            <h5>未安排（{{ trim(sumOf(continuation.unallocated, 'weight')) }} 吨）</h5>
            <ul>
              <li v-for="item in continuation.unallocated" :key="`un-${item.allocation_id}`">
                运单 {{ item.manifest_id }} · {{ trim(item.weight) }} 吨
              </li>
              <li v-if="!continuation.unallocated.length" class="stow-muted">暂无</li>
            </ul>
          </section>
        </div>
      </div>

      <!-- 配载方案回执校验 -->
      <div v-if="planIds.length" class="plan-verify" data-testid="plan-verify">
        <h4>配载方案逐票校验</h4>
        <div v-for="planId in planIds" :key="planId" class="plan-verify-row">
          <button class="btn" type="button" :data-testid="`verify-plan-${planId}`" @click="verify(planId)">
            校验配载方案 {{ planId }}
          </button>
          <span v-if="verifications[planId]" :class="verifications[planId].ok ? 'tag tag-ok' : 'tag tag-bad'" :data-testid="`verify-result-${planId}`">
            {{ verifications[planId].ok ? '一致' : '有差异' }} · {{ verifications[planId].message }}
          </span>
        </div>
        <div v-if="activeVerification" class="verify-detail">
          <table class="data-table compact">
            <thead><tr><th>校验项</th><th>期望</th><th>实际</th><th>结果</th></tr></thead>
            <tbody>
              <tr v-for="check in activeVerification.checks" :key="check.name">
                <td>{{ check.name }}</td><td>{{ check.expected }}</td><td>{{ check.actual }}</td>
                <td>{{ check.ok ? '✓' : '✗' }}</td>
              </tr>
            </tbody>
          </table>
          <table class="data-table compact">
            <thead><tr><th>舱位</th><th>回执重量</th><th>配载方案重量</th><th>差额</th></tr></thead>
            <tbody>
              <tr v-for="line in activeVerification.lines" :key="line.舱位">
                <td>{{ line.舱位 }}</td><td>{{ trim(line.回执重量) }}</td>
                <td>{{ trim(line.配载方案重量) }}</td><td>{{ trim(line.差额) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'

import {
  createReceipt,
  getContinuation,
  getReceipt,
  listHolds,
  listReceipts,
  previewBatch,
  reallocateReceipt,
  saveHolds,
  shipAllocation as callShip,
  verifyPlan,
  withdrawRemaining as callWithdraw,
} from '@/api/stow-service'
import type {
  Continuation,
  HoldInfo,
  PlanVerification,
  StowReceipt,
} from '@/data/stow-types'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ rows: EntryRow[] }>()
const emit = defineEmits<{ (event: 'changed'): void }>()

const holds = ref<HoldInfo[]>([])
const holdDraft = reactive<Record<string, number>>({})
const receipts = ref<StowReceipt[]>([])
const selectedIds = ref(new Set<number>())
const activeReceipt = ref<StowReceipt | null>(null)
const continuation = ref<Continuation | null>(null)
const previewData = ref<{ manifest_lines: { manifest_id: number; 货物品名: string; 原重量: number; 舱位: { 舱位: string | null; weight: number }[]; 未安排重量: number }[] } | null>(null)
const planIds = ref<number[]>([])
const verifications = ref<Record<number, PlanVerification>>({})
const activeVerification = ref<PlanVerification | null>(null)

const message = ref('')
const messageIsError = ref(false)
const conflictNote = ref('')
const savingHolds = ref(false)
const submitting = ref(false)
const previewing = ref(false)
const busy = ref(false)

const selectableRows = computed(() =>
  props.rows.filter((row) => row.status !== '已撤回'),
)

const selectedWeight = computed(() =>
  selectableRows.value
    .filter((row) => selectedIds.value.has(Number(row.id)))
    .reduce((sum, row) => sum + Number(row.托运重量 || 0), 0),
)

function trim(value: number | string | boolean | undefined | null): string {
  if (typeof value === 'boolean') return value ? '是' : '否'
  const num = Number(value ?? 0)
  if (Number.isNaN(num)) return String(value ?? '—')
  return Number.isInteger(num) ? String(num) : num.toFixed(2).replace(/0$/, '')
}

function describeHolds(lines: { 舱位: string | null; weight: number }[]): string {
  return lines
    .map((line) => `${line.舱位 ?? '未安排'} ${trim(line.weight)}`)
    .join('，')
}

function sumOf(items: { [key: string]: unknown }[], field: string): number {
  return items.reduce((sum, item) => sum + Number(item[field] ?? 0), 0)
}

function isSealed(row: EntryRow): boolean {
  const flag = row.海关封签
  return flag === true || flag === 'true' || flag === 1 || flag === '是'
}

function setMessage(text: string, isError = false) {
  message.value = text
  messageIsError.value = isError
}

function clearConflict() {
  conflictNote.value = ''
}

function toggleSelect(id: number) {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
  previewData.value = null
}

async function refreshAll() {
  await Promise.all([loadHolds(), loadReceipts()])
}

async function loadHolds() {
  try {
    const payload = await listHolds()
    holds.value = payload.holds
    for (const hold of payload.holds) {
      if (!(hold.舱位 in holdDraft)) holdDraft[hold.舱位] = hold.舱容
    }
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '舱容读取失败', true)
  }
}

async function loadReceipts() {
  try {
    const payload = await listReceipts()
    receipts.value = payload.items
    if (activeReceipt.value) {
      const refreshed = payload.items.find((item) => item.id === activeReceipt.value?.id)
      if (refreshed) await openReceipt(refreshed.id, true)
      else activeReceipt.value = null
    }
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '回执读取失败', true)
  }
}

async function saveHoldsCapacity() {
  savingHolds.value = true
  clearConflict()
  try {
    const payload = await saveHolds(
      holds.value.map((hold) => ({ ...hold, 舱容: Number(holdDraft[hold.舱位] ?? hold.舱容) })),
    )
    holds.value = payload.holds
    setMessage('舱容已保存')
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '舱容保存失败', true)
  } finally {
    savingHolds.value = false
  }
}

function captureConflicts(error: unknown) {
  const detail = (error as { conflicts?: { 舱位: string; 需求重量: number; 可用余量: number; 超出重量: number }[] }).conflicts
  if (!detail?.length) return
  conflictNote.value = detail
    .map((item) => `${item.舱位}：需求 ${trim(item.需求重量)} 吨，余量 ${trim(item.可用余量)} 吨，超出 ${trim(item.超出重量)} 吨`)
    .join('；')
}

async function preview() {
  previewing.value = true
  clearConflict()
  setMessage('')
  try {
    previewData.value = await previewBatch([...selectedIds.value])
    setMessage('预演完成，提交时会按最新余量重新核算')
  } catch (error) {
    previewData.value = null
    captureConflicts(error)
    setMessage(error instanceof Error ? error.message : '预演失败', true)
  } finally {
    previewing.value = false
  }
}

async function submit() {
  submitting.value = true
  clearConflict()
  setMessage('')
  try {
    const receipt = await createReceipt([...selectedIds.value])
    selectedIds.value = new Set()
    previewData.value = null
    await loadHolds()
    await loadReceipts()
    await openReceipt(receipt.id)
    setMessage(`已出具装载拆配回执 ${receipt.回执编号}`)
    emit('changed')
  } catch (error) {
    captureConflicts(error)
    setMessage(error instanceof Error ? error.message : '批量拆配失败', true)
  } finally {
    submitting.value = false
  }
}

async function openReceipt(receiptId: number, silent = false) {
  try {
    activeReceipt.value = await getReceipt(receiptId)
    continuation.value = await getContinuation(receiptId)
    if (!silent) {
      planIds.value = []
      verifications.value = {}
      activeVerification.value = null
    }
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '回执读取失败', true)
  }
}

async function shipAllocation(
  manifestId: number,
  allocationId: number | undefined,
  _hold: string | undefined,
  unshipped: number,
) {
  if (!activeReceipt.value || unshipped <= 0) return
  busy.value = true
  clearConflict()
  setMessage('')
  try {
    const body: Record<string, unknown> = { manifest_id: manifestId }
    if (allocationId !== undefined) body.allocation_id = allocationId
    const result = await callShip(activeReceipt.value.id, body)
    if (result.load_plan_ids?.length) {
      planIds.value = Array.from(new Set([...planIds.value, ...result.load_plan_ids]))
    }
    await loadHolds()
    const keepPlans = planIds.value
    await openReceipt(activeReceipt.value.id, true)
    planIds.value = keepPlans
    setMessage(`已确认装船 ${trim(result.本次装船重量)} 吨`)
    emit('changed')
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '确认装船失败', true)
  } finally {
    busy.value = false
  }
}

async function withdrawRemaining() {
  if (!activeReceipt.value) return
  busy.value = true
  clearConflict()
  setMessage('')
  try {
    const result = await callWithdraw(activeReceipt.value.id, {})
    await loadHolds()
    const keepPlans = planIds.value
    await openReceipt(activeReceipt.value.id, true)
    planIds.value = keepPlans
    setMessage(`已撤回剩余 ${trim(result.本次撤回重量)} 吨，已装船 ${trim(result.已装船重量)} 吨保留在舱`)
    emit('changed')
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '撤回失败', true)
  } finally {
    busy.value = false
  }
}

async function reallocate() {
  if (!activeReceipt.value) return
  busy.value = true
  clearConflict()
  setMessage('')
  try {
    const result = await reallocateReceipt(activeReceipt.value.id)
    await loadHolds()
    await openReceipt(activeReceipt.value.id, true)
    setMessage(`续配完成，仍有 ${trim(result.未安排重量)} 吨未安排`)
    emit('changed')
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '续配失败', true)
  } finally {
    busy.value = false
  }
}

async function verify(planId: number) {
  try {
    const result = await verifyPlan(planId)
    verifications.value = { ...verifications.value, [planId]: result }
    activeVerification.value = result
  } catch (error) {
    setMessage(error instanceof Error ? error.message : '校验失败', true)
  }
}

watch(
  () => props.rows,
  () => {
    const valid = new Set(selectableRows.value.map((row) => Number(row.id)))
    const next = new Set([...selectedIds.value].filter((id) => valid.has(id)))
    if (next.size !== selectedIds.value.size) selectedIds.value = next
  },
)

onMounted(refreshAll)

// 让模板里的类型推断可用
defineExpose({ refreshAll })
</script>

<style scoped>
.stow-panel { margin: 18px 0; }
.stow-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.stow-head h3 { margin: 0; }
.stow-desc { color: var(--muted); font-size: 13px; margin: 4px 0 0; }
.stow-grid { display: grid; grid-template-columns: minmax(280px, 1fr) minmax(320px, 1.4fr); gap: 12px; margin-bottom: 12px; }
.stow-card { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; margin-bottom: 12px; }
.stow-card h4 { margin: 0 0 8px; font-size: 14px; }
.stow-note { margin: 8px 0; padding: 8px 10px; border-radius: 6px; background: #eff6ff; color: #1d4ed8; font-size: 13px; }
.stow-note-error { background: #fef3f2; color: #b42318; }
.stow-hint { color: var(--muted); font-size: 12px; margin: 0 0 8px; }
.stow-muted { color: var(--muted); }
.stow-zero { color: #b42318; font-weight: 600; }
.data-table.compact th, .data-table.compact td { padding: 5px 8px; font-size: 12px; }
.hold-editor { display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; margin-top: 10px; }
.hold-field { display: flex; flex-direction: column; gap: 2px; font-size: 12px; color: var(--muted); }
.hold-field input { width: 96px; padding: 5px 8px; border: 1px solid var(--border); border-radius: 6px; }
.stow-pick-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 10px; font-size: 13px; }
.stow-pick-actions span { color: var(--muted); }
.tag { display: inline-block; padding: 1px 6px; border-radius: 999px; font-size: 11px; background: #eef2f7; color: #475569; }
.tag-sealed { background: #fef3c7; color: #92400e; }
.tag-locked { background: #fde2e1; color: #9f1239; }
.tag-ok { background: #dcfce7; color: #166534; }
.tag-bad { background: #fde2e1; color: #b42318; }
.row-active { background: #f0f7ff; }
.receipt-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.receipt-actions { display: flex; gap: 8px; }
.hold-chip { border: 1px solid var(--border); background: #f8fafc; border-radius: 6px; padding: 2px 8px; margin: 0 4px 4px 0; cursor: pointer; font-size: 12px; }
.hold-chip em { font-style: normal; color: #166534; margin-left: 4px; }
.hold-chip:hover { border-color: var(--brand); color: var(--brand); }
.continuation { margin-top: 14px; border-top: 1px dashed var(--border); padding-top: 10px; }
.continuation h4 { margin: 0 0 8px; font-size: 14px; }
.continuation-grid { display: grid; grid-template-columns: repeat(3, minmax(180px, 1fr)); gap: 12px; }
.continuation h5 { margin: 0 0 6px; font-size: 12px; color: var(--muted); }
.continuation ul { list-style: none; margin: 0; padding: 0; font-size: 12px; }
.continuation li { padding: 3px 0; border-bottom: 1px solid #f1f5f9; }
.plan-verify { margin-top: 14px; border-top: 1px dashed var(--border); padding-top: 10px; }
.plan-verify h4 { margin: 0 0 8px; font-size: 14px; }
.plan-verify-row { display: flex; gap: 10px; align-items: center; margin-bottom: 8px; }
.verify-detail { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
</style>
