import { request } from './client'
import type {
  Continuation,
  HoldInfo,
  PlanVerification,
  StowReceipt,
} from '@/data/stow-types'

async function send<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) {
    // 冲突类响应带 conflicts，抛出的错误对象保留明细供页面展示
    const error = new Error(payload.message ?? `接口返回 ${response.status}`) as Error & {
      conflicts?: unknown
    }
    error.conflicts = payload.conflicts
    throw error
  }
  return payload as T
}

export function listHolds(): Promise<{ holds: HoldInfo[] }> {
  return send('/api/stow/holds')
}

export function saveHolds(holds: HoldInfo[]): Promise<{ ok: boolean; holds: HoldInfo[]; message?: string }> {
  return send('/api/stow/holds', {
    method: 'PUT',
    body: JSON.stringify({ holds: holds.map((h) => ({ 舱位: h.舱位, 舱容: h.舱容 })) }),
  })
}

export function listReceipts(): Promise<{ items: StowReceipt[] }> {
  return send('/api/stow/receipts')
}

export type StowPreview = {
  ok: boolean
  preview: boolean
  holds: HoldInfo[]
  manifest_lines: {
    manifest_id: number
    货物品名: string
    原重量: number
    已安排重量: number
    未安排重量: number
    舱位: { 舱位: string | null; weight: number }[]
  }[]
  总重量: number
  已安排重量: number
  未安排重量: number
}

export function previewBatch(manifestIds: number[]): Promise<StowPreview> {
  return send('/api/stow/preview', {
    method: 'POST',
    body: JSON.stringify({ manifest_ids: manifestIds }),
  })
}

export function createReceipt(manifestIds: number[], allocations?: unknown): Promise<StowReceipt> {
  return send('/api/stow/receipts', {
    method: 'POST',
    body: JSON.stringify({ manifest_ids: manifestIds, allocations }),
  })
}

export function getReceipt(receiptId: number): Promise<StowReceipt> {
  return send(`/api/stow/receipts/${receiptId}`)
}

export function shipAllocation(receiptId: number, body: Record<string, unknown>): Promise<StowReceipt> {
  return send(`/api/stow/receipts/${receiptId}/ship`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function withdrawRemaining(receiptId: number, body: Record<string, unknown>): Promise<StowReceipt> {
  return send(`/api/stow/receipts/${receiptId}/withdraw`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function getContinuation(receiptId: number): Promise<Continuation> {
  return send(`/api/stow/receipts/${receiptId}/continuation`)
}

export function reallocateReceipt(receiptId: number): Promise<StowReceipt> {
  return send(`/api/stow/receipts/${receiptId}/reallocate`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
}

export function verifyPlan(planId: number): Promise<PlanVerification> {
  return send(`/api/stow/load-plan/${planId}/verify`)
}
