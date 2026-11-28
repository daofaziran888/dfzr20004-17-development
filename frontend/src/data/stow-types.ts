/** 装载拆配：舱容、批量拆配回执、装船/撤回/续做、配载校验。 */

export type HoldInfo = {
  舱位: string
  舱容: number
  已占用: number
  剩余: number
  voyage_id?: number | null
}

export type AllocationLine = {
  allocation_id: number
  舱位: string | null
  weight: number
  shipped_weight: number
  unshipped_weight: number
  status: string
}

export type ManifestStowLine = {
  manifest_id: number
  货物品名: string
  原重量: number
  已安排重量: number
  未安排重量: number
  已装船重量: number
  已撤回重量: number
  可安排重量: number
  可拆配: boolean
  海关封签: boolean
  舱位: AllocationLine[]
  守恒: boolean
}

export type StowReceipt = {
  ok?: boolean
  message?: string
  id: number
  回执编号: string
  status: string
  voyage_id: number | null
  operator: string
  created_at: string
  备注说明: string
  manifest_ids: number[]
  holds: HoldInfo[]
  holds_snapshot: { 舱位: string; 舱容: number; 拆配前剩余: number }[]
  manifest_lines: ManifestStowLine[]
  总重量: number
  已安排重量: number
  未安排重量: number
  已装船重量: number
  已撤回重量: number
  守恒: boolean
  本次装船重量?: number
  本次撤回重量?: number
  load_plan_ids?: number[]
}

export type Continuation = {
  receipt_id: number
  回执编号: string
  status: string
  in_hold: { allocation_id: number; manifest_id: number; 舱位: string | null; weight: number; shipped_weight: number; unshipped_weight: number; status: string }[]
  awaiting_load: { allocation_id: number; manifest_id: number; 舱位: string | null; weight: number; shipped_weight: number; unshipped_weight: number; status: string }[]
  unallocated: { allocation_id: number; manifest_id: number; 舱位: string | null; weight: number; shipped_weight: number; unshipped_weight: number; status: string }[]
  manifests: {
    manifest_id: number
    货物品名: string
    原重量: number
    已在舱: number
    待叫装: number
    未安排: number
    已撤回: number
    可安排重量: number
  }[]
}

export type PlanVerification = {
  found: boolean
  ok: boolean
  message?: string
  plan_id: number
  receipt_id?: number
  回执编号?: string
  manifest_id?: number
  货物品名?: string
  原重量?: number
  已安排重量?: number
  未安排重量?: number
  已装船重量?: number
  已撤回重量?: number
  checks: { name: string; ok: boolean; expected: number | string; actual: number | string }[]
  lines: { 舱位: string; 回执重量: number; 配载方案重量: number; 差额: number; ok: boolean }[]
}

export type StowError = { message: string; conflicts?: { 舱位: string; 需求重量: number; 可用余量: number; 超出重量: number }[] }
