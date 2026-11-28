"""装载拆配领域服务：按舱容把多张运单一次拆配，并出具装载拆配回执。

业务规则（与配载员的操作口径一致）：

* 多张运单可以一次提交，按舱容自动分舱；每张票分别给出各舱重量和未安排余量。
* 每张票「各舱重量 + 未安排重量 + 已撤回重量」必须等于原托运重量，逐票守恒。
* 标记不可拆（含海关封签）的运单只能整票落在同一个舱，不能跨舱拆分。
* 舱容按船共享；同一批或多批同时提交时，舱容扣减在进程内锁里完成，
  显式分舱超出余量直接返回 409 冲突，自动分舱则把装不下的部分列为「未安排」。
* 已经确认装船的份额被锁定，撤回剩余安排时只退回未装船部分，不会重复退回。
* 回执可以分头续做：已在舱的份额继续装船，未安排/已撤回的份额重新拆配。
* 配载方案通过 ``stow_receipt_id`` 关联回执，可逐票逐舱校验重量。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime
from typing import Any

from app.store import store

# 同一进程内串行化舱容扣减，避免多份安排同时提交时读到同一份余量。
_LOCK = threading.RLock()
EPS = 0.001

ALLOC_PENDING = "待装船"
ALLOC_PARTIAL = "部分装船"
ALLOC_SHIPPED = "已装船"
ALLOC_WITHDRAWN = "已撤回"
ALLOC_UNALLOCATED = "未安排"

RECEIPT_OPEN = "已拆配"
RECEIPT_PARTIAL = "部分装船"
RECEIPT_SHIPPED = "已装船"
RECEIPT_WITHDRAWN = "已撤回"

DEFAULT_HOLDS = ["前舱", "后舱"]


class StowError(Exception):
    """业务校验失败；status 决定接口返回码，payload 可带冲突明细。"""

    def __init__(self, message: str, *, status: int = 400, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.payload = payload or {}


def to_number(value: Any) -> float:
    """把 "25吨"、"12.5" 之类的字段统一成吨数。"""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return round(float(value), 3)
    if value is None:
        return 0.0
    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return round(float(match.group()), 3) if match else 0.0


def _next_id(module: str) -> int:
    rows = store.rows(module)
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def _same_int(left: Any, right: Any) -> bool:
    try:
        return int(left) == int(right)
    except (TypeError, ValueError):
        return False


def _norm_voyage(value: Any) -> int | None:
    if value in (None, "", "null", "None"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _voyage_matches(left: Any, right: Any) -> bool:
    left_v, right_v = _norm_voyage(left), _norm_voyage(right)
    return left_v == right_v


def manifest_weight(manifest: dict[str, Any] | None) -> float:
    return to_number(manifest.get("托运重量")) if manifest else 0.0


def is_splittable(manifest: dict[str, Any] | None) -> bool:
    """海关封签、显式标记不可拆或可拆配为否的运单必须整票落在同一个舱。"""
    if not manifest:
        return False
    if manifest.get("海关封签") in (True, 1, "true", "True", "是", "有", "Y", "y"):
        return False
    if manifest.get("可拆配") in (False, 0, "false", "False", "否", "N", "n"):
        return False
    if manifest.get("不可拆") in (True, 1, "true", "True", "是", "Y", "y"):
        return False
    return True


def _allocation_weight(row: dict[str, Any]) -> float:
    return to_number(row.get("weight"))


def _active(row: dict[str, Any]) -> bool:
    return row.get("status") not in (ALLOC_WITHDRAWN, ALLOC_UNALLOCATED)


# ── 舱容 ──────────────────────────────────────────────────────────────

def _hold_rows(voyage_id: int | None = None) -> list[dict[str, Any]]:
    rows = sorted(store.rows("hold_capacity"), key=lambda row: int(row.get("id", 0)))
    if voyage_id is None:
        return [row for row in rows if _norm_voyage(row.get("voyage_id")) is None]
    exact = [row for row in rows if _voyage_matches(row.get("voyage_id"), voyage_id)]
    return exact or [row for row in rows if _norm_voyage(row.get("voyage_id")) is None]


def _occupancy(hold: str, voyage_id: int | None = None) -> float:
    """某舱已被占用的重量：待装船、部分装船、已装船都占舱容，已撤回和未安排不占。"""
    total = 0.0
    for row in store.rows("stow_allocation"):
        if row.get("舱位") != hold or not _active(row):
            continue
        if voyage_id is not None:
            receipt = store.find("stow_receipt", int(row.get("receipt_id", 0)))
            if receipt is not None and not _voyage_matches(receipt.get("voyage_id"), voyage_id):
                continue
        weight = _allocation_weight(row)
        if weight > 0:
            total += weight
    return round(total, 3)


def hold_snapshot(voyage_id: int | None = None) -> list[dict[str, Any]]:
    """返回舱位、舱容、已占用、剩余；没有配置时按默认前后舱给出 0 舱容。"""
    rows = _hold_rows(voyage_id)
    if not rows:
        return [
            {"舱位": name, "舱容": 0.0, "已占用": 0.0, "剩余": 0.0}
            for name in DEFAULT_HOLDS
        ]
    snapshot = []
    for row in rows:
        capacity = to_number(row.get("舱容"))
        occupied = _occupancy(str(row.get("舱位")), voyage_id)
        snapshot.append({
            "舱位": str(row.get("舱位")),
            "舱容": capacity,
            "已占用": occupied,
            "剩余": round(capacity - occupied, 3),
            "voyage_id": row.get("voyage_id"),
        })
    return snapshot


def configure_holds(
    holds: list[dict[str, Any]],
    *,
    voyage_id: int | None = None,
    operator: str | None = None,
) -> list[dict[str, Any]]:
    """设置舱容：同一 voyage_id（或全局）下的旧配置整体替换，有占用的舱不能改小或删除。"""
    if not holds:
        raise StowError("至少需要配置一个舱位")
    with _LOCK:
        seen: set[str] = set()
        cleaned: list[dict[str, Any]] = []
        for item in holds:
            name = str(item.get("舱位") or item.get("hold") or "").strip()
            if not name:
                raise StowError("舱位名称不能为空")
            if name in seen:
                raise StowError(f"舱位「{name}」重复")
            seen.add(name)
            capacity = to_number(item.get("舱容", item.get("capacity")))
            if capacity <= 0:
                raise StowError(f"舱位「{name}」的舱容必须大于 0")
            cleaned.append({"舱位": name, "舱容": round(capacity, 3)})

        voyage_v = _norm_voyage(voyage_id)
        existing = [
            row for row in store.rows("hold_capacity")
            if _norm_voyage(row.get("voyage_id")) == voyage_v
        ]
        new_names = {item["舱位"] for item in cleaned}

        for row in existing:
            if str(row.get("舱位")) in new_names:
                continue
            occupied = _occupancy(str(row.get("舱位")), voyage_v)
            if occupied > EPS:
                raise StowError(
                    f"舱位「{row.get('舱位')}」仍有 {occupied:g} 吨已安排货物，不能直接移除")
            store.rows("hold_capacity").remove(row)

        existing_by_name = {
            str(row.get("舱位")): row
            for row in store.rows("hold_capacity")
            if _norm_voyage(row.get("voyage_id")) == voyage_v
        }
        for item in cleaned:
            target = existing_by_name.get(item["舱位"])
            if target is None:
                new_id = _next_id("hold_capacity")
                target = {
                    "id": new_id,
                    "status": "已确认",
                    "pending": False,
                    "abnormal": False,
                    "voyage_id": voyage_v,
                    "舱位": item["舱位"],
                    "舱容": item["舱容"],
                    "登记编号": f"HOLD-{new_id:04d}",
                    "负责人": operator or "配载员",
                    "生效版本": "v1.0",
                    "备注说明": "装载拆配舱容配置",
                }
                store.rows("hold_capacity").append(target)
            else:
                occupied = _occupancy(item["舱位"], voyage_v)
                if item["舱容"] + EPS < occupied:
                    raise StowError(
                        f"舱位「{item['舱位']}」已占用 {occupied:g} 吨，舱容不能改小到 {item['舱容']:g} 吨")
                target["舱容"] = item["舱容"]
            if operator:
                target["负责人"] = operator
        return hold_snapshot(voyage_v)


# ── 运单校验 ──────────────────────────────────────────────────────────

def _load_manifest(manifest_id: int) -> dict[str, Any]:
    manifest = store.find("cargo_manifest", manifest_id)
    if manifest is None:
        raise StowError(f"运单 {manifest_id} 不存在或已归档", status=404)
    if manifest.get("status") == "已撤回":
        raise StowError(f"运单 {manifest_id} 已撤回，不能参与拆配")
    if manifest_weight(manifest) <= 0:
        raise StowError(f"运单 {manifest_id} 的托运重量必须大于 0")
    return manifest


# ── 分舱算法 ──────────────────────────────────────────────────────────

def _place(
    need: float,
    splittable: bool,
    remaining: dict[str, float],
    order: list[str],
) -> list[tuple[str, float]]:
    """把一定重量放进舱位。

    * 能整票放进一个舱时优先整票落舱，并选「刚好装得下」的舱，把大余量留给后续票。
    * 不可拆票只尝试整票落舱，绝不跨舱。
    * 可拆票整票放不下时，按剩余舱容从大到小切分。
    """
    need = round(need, 3)
    if need <= EPS:
        return []
    candidates = [name for name in order if remaining[name] + EPS >= need]
    if candidates:
        target = min(candidates, key=lambda name: (remaining[name], order.index(name)))
        remaining[target] = round(remaining[target] - need, 3)
        return [(target, need)]
    if not splittable:
        return []
    placed: list[tuple[str, float]] = []
    left = need
    for name in sorted(order, key=lambda item: (-remaining[item], order.index(item))):
        if left <= EPS:
            break
        take = min(left, remaining[name])
        if take <= EPS:
            continue
        placed.append((name, round(take, 3)))
        remaining[name] = round(remaining[name] - take, 3)
        left = round(left - take, 3)
    return placed


def _auto_place(
    manifests: list[dict[str, Any]],
    remaining: dict[str, float],
    order: list[str],
) -> dict[int, list[tuple[str, float]]]:
    """按票自动分舱。不可拆票排前面，避免被可拆票切碎后无处安放。"""
    result: dict[int, list[tuple[str, float]]] = {}
    ordered = sorted(
        enumerate(manifests),
        key=lambda pair: (0 if not is_splittable(pair[1]) else 1, pair[0]),
    )
    for _, manifest in ordered:
        mid = int(manifest["id"])
        result[mid] = _place(
            manifest_weight(manifest), is_splittable(manifest), remaining, order)
    return result


def _explicit_place(
    manifests: list[dict[str, Any]],
    allocations: list[dict[str, Any]],
    remaining: dict[str, float],
    order: list[str],
) -> dict[int, list[tuple[str, float]]]:
    """配载员手工指定分舱时：逐票守恒、不可拆不跨舱、舱容不超限。"""
    by_id = {int(manifest["id"]): manifest for manifest in manifests}
    result: dict[int, list[tuple[str, float]]] = {mid: [] for mid in by_id}
    for item in allocations:
        try:
            mid = int(item.get("manifest_id"))
        except (TypeError, ValueError):
            raise StowError("分舱明细缺少有效的 manifest_id")
        if mid not in by_id:
            raise StowError(f"运单 {mid} 不在本批拆配范围内")
        hold = str(item.get("舱位") or "").strip()
        if hold not in order:
            raise StowError(f"舱位「{hold}」未配置舱容")
        weight = to_number(item.get("weight", item.get("重量")))
        if weight <= 0:
            raise StowError(f"运单 {mid} 在「{hold}」的分舱重量必须大于 0")
        result[mid].append((hold, weight))

    for mid, manifest in by_id.items():
        lines = result[mid]
        total = round(sum(weight for _, weight in lines), 3)
        if total > manifest_weight(manifest) + EPS:
            raise StowError(
                f"运单 {mid} 分舱重量 {total:g} 吨超过原重量 {manifest_weight(manifest):g} 吨")
        holds = {hold for hold, _ in lines}
        if not is_splittable(manifest) and len(holds) > 1:
            raise StowError(
                f"运单 {mid} 已标记不可拆（含海关封签），不能分派到 {len(holds)} 个舱")

    conflicts = []
    for hold in order:
        requested = round(sum(
            weight for lines in result.values() for h, weight in lines if h == hold
        ), 3)
        if requested > remaining[hold] + EPS:
            conflicts.append({
                "舱位": hold,
                "需求重量": requested,
                "可用余量": remaining[hold],
                "超出重量": round(requested - remaining[hold], 3),
            })
    if conflicts:
        raise StowError(
            "分舱重量超出舱容余量，存在冲突：" + "；".join(
                f"{item['舱位']}需求 {item['需求重量']:g} 吨 / 余量 {item['可用余量']:g} 吨"
                for item in conflicts
            ),
            status=409,
            payload={"conflicts": conflicts},
        )
    for hold in order:
        remaining[hold] = round(
            remaining[hold] - sum(
                weight for lines in result.values() for h, weight in lines if h == hold
            ), 3)
    return result


# ── 拆配主流程 ────────────────────────────────────────────────────────

def create_batch(
    manifest_ids: list[int],
    *,
    allocations: list[dict[str, Any]] | None = None,
    voyage_id: int | None = None,
    operator: str | None = None,
    remark: str | None = None,
) -> dict[str, Any]:
    """创建一批装载拆配并出具回执。"""
    if not manifest_ids:
        raise StowError("请至少选择一张运单")
    ids: list[int] = []
    for raw in manifest_ids:
        try:
            mid = int(raw)
        except (TypeError, ValueError):
            raise StowError(f"运单编号「{raw}」无效")
        if mid not in ids:
            ids.append(mid)

    with _LOCK:
        manifests = [_load_manifest(mid) for mid in ids]
        holds = hold_snapshot(voyage_id)
        order = [item["舱位"] for item in holds]
        remaining = {item["舱位"]: round(float(item["剩余"]), 3) for item in holds}
        if not any(value > EPS for value in remaining.values()):
            raise StowError("当前没有可用舱容，请先配置舱容或撤回已占用安排")

        if allocations:
            placed = _explicit_place(manifests, allocations, remaining, order)
        else:
            placed = _auto_place(manifests, remaining, order)

        receipt_id = _next_id("stow_receipt")
        receipt = {
            "id": receipt_id,
            "status": RECEIPT_OPEN,
            "pending": True,
            "abnormal": False,
            "回执编号": f"STOW-{receipt_id:04d}",
            "voyage_id": _norm_voyage(voyage_id),
            "manifest_ids": ids,
            "operator": operator or "配载员",
            "created_at": _now(),
            "撤回重量": 0.0,
            "备注说明": remark or "批量装载拆配回执",
            "holds_snapshot": [
                {"舱位": item["舱位"], "舱容": item["舱容"], "拆配前剩余": item["剩余"]}
                for item in holds
            ],
        }
        store.rows("stow_receipt").append(receipt)

        for manifest in manifests:
            mid = int(manifest["id"])
            original = manifest_weight(manifest)
            allocated = 0.0
            for hold, weight in placed.get(mid, []):
                allocated += weight
                store.rows("stow_allocation").append({
                    "id": _next_id("stow_allocation"),
                    "receipt_id": receipt_id,
                    "manifest_id": mid,
                    "voyage_id": receipt["voyage_id"],
                    "舱位": hold,
                    "weight": round(weight, 3),
                    "shipped_weight": 0.0,
                    "withdrawn_weight": 0.0,
                    "status": ALLOC_PENDING,
                })
            remainder = round(original - allocated, 3)
            if remainder > EPS:
                store.rows("stow_allocation").append({
                    "id": _next_id("stow_allocation"),
                    "receipt_id": receipt_id,
                    "manifest_id": mid,
                    "voyage_id": receipt["voyage_id"],
                    "舱位": None,
                    "weight": remainder,
                    "shipped_weight": 0.0,
                    "withdrawn_weight": 0.0,
                    "status": ALLOC_UNALLOCATED,
                })
            # 批量拆配同时完成多张运单签收，省去逐张点签收。
            if manifest.get("status") != "已确认":
                manifest["status"] = "已确认"
                manifest["pending"] = False

        _refresh_receipt_status(receipt)
        return receipt_payload(receipt_id)


def preview_batch(
    manifest_ids: list[int],
    *,
    allocations: list[dict[str, Any]] | None = None,
    voyage_id: int | None = None,
) -> dict[str, Any]:
    """拆配预演：按当前舱容算一遍分舱结果，不写回执、不占舱容。

    配载员提交前可以先逐票看到会落到哪些舱、还剩多少没安排；
    真正提交时再在锁内按最新余量重算一次，预演结果不作为占用依据。
    """
    if not manifest_ids:
        raise StowError("请至少选择一张运单")
    ids: list[int] = []
    for raw in manifest_ids:
        try:
            mid = int(raw)
        except (TypeError, ValueError):
            raise StowError(f"运单编号「{raw}」无效")
        if mid not in ids:
            ids.append(mid)

    with _LOCK:
        manifests = [_load_manifest(mid) for mid in ids]
        holds = hold_snapshot(voyage_id)
        order = [item["舱位"] for item in holds]
        remaining = {item["舱位"]: round(float(item["剩余"]), 3) for item in holds}
        if not any(value > EPS for value in remaining.values()):
            raise StowError("当前没有可用舱容，请先配置舱容或撤回已占用安排")

        if allocations:
            placed = _explicit_place(manifests, allocations, remaining, order)
        else:
            placed = _auto_place(manifests, remaining, order)

        lines = []
        total_original = total_allocated = total_unallocated = 0.0
        for manifest in manifests:
            mid = int(manifest["id"])
            original = manifest_weight(manifest)
            hold_lines = [
                {"舱位": hold, "weight": round(weight, 3)}
                for hold, weight in placed.get(mid, [])
            ]
            allocated = round(sum(item["weight"] for item in hold_lines), 3)
            remainder = round(original - allocated, 3)
            if remainder > EPS:
                hold_lines.append({"舱位": None, "weight": remainder})
            lines.append({
                "manifest_id": mid,
                "货物品名": manifest.get("货物品名"),
                "原重量": original,
                "可拆配": is_splittable(manifest),
                "海关封签": bool(manifest.get("海关封签")),
                "舱位": hold_lines,
                "已安排重量": allocated,
                "未安排重量": max(remainder, 0.0),
            })
            total_original += original
            total_allocated += allocated
            total_unallocated += max(remainder, 0.0)
        return {
            "ok": True,
            "preview": True,
            "holds": hold_snapshot(voyage_id),
            "manifest_lines": lines,
            "总重量": round(total_original, 3),
            "已安排重量": round(total_allocated, 3),
            "未安排重量": round(total_unallocated, 3),
        }


# ── 回执读取与汇总 ────────────────────────────────────────────────────

def get_receipt(receipt_id: int) -> dict[str, Any]:
    receipt = store.find("stow_receipt", receipt_id)
    if receipt is None:
        raise StowError(f"装载拆配回执 {receipt_id} 不存在", status=404)
    return receipt


def list_receipts() -> list[dict[str, Any]]:
    rows = sorted(store.rows("stow_receipt"), key=lambda row: int(row.get("id", 0)), reverse=True)
    return [receipt_payload(int(row["id"])) for row in rows]


def _allocations(receipt_id: int) -> list[dict[str, Any]]:
    return [
        row for row in store.rows("stow_allocation")
        if _same_int(row.get("receipt_id"), receipt_id)
    ]


def _refresh_receipt_status(receipt: dict[str, Any]) -> None:
    rows = _allocations(int(receipt["id"]))
    shipped = round(sum(to_number(row.get("shipped_weight")) for row in rows), 3)
    active = [row for row in rows if _active(row)]
    withdrawn = round(sum(to_number(row.get("withdrawn_weight")) for row in rows), 3)
    receipt["已装船重量"] = shipped
    if shipped <= EPS and not active:
        # 全部份额都撤回或未安排，回执结案为「已撤回」
        receipt["status"] = RECEIPT_WITHDRAWN if withdrawn > EPS or not any(
            row.get("status") == ALLOC_UNALLOCATED for row in rows
        ) else RECEIPT_OPEN
        receipt["pending"] = False
        return
    if shipped <= EPS:
        receipt["status"] = RECEIPT_OPEN
        receipt["pending"] = True
        return
    if any(
        _allocation_weight(row) - to_number(row.get("shipped_weight")) > EPS
        for row in active
    ):
        receipt["status"] = RECEIPT_PARTIAL
        receipt["pending"] = True
    elif any(row.get("status") == ALLOC_UNALLOCATED for row in rows):
        # 已装船的都已装完，但仍有装不下的余量，回执不能算完全结案
        receipt["status"] = RECEIPT_PARTIAL
        receipt["pending"] = True
    else:
        receipt["status"] = RECEIPT_SHIPPED
        receipt["pending"] = False


def receipt_payload(receipt_id: int) -> dict[str, Any]:
    receipt = get_receipt(receipt_id)
    _refresh_receipt_status(receipt)
    rows = _allocations(receipt_id)
    lines: list[dict[str, Any]] = []
    totals = {"original": 0.0, "allocated": 0.0, "unallocated": 0.0,
              "shipped": 0.0, "withdrawn": 0.0}

    for mid in receipt.get("manifest_ids", []):
        mid = int(mid)
        manifest = store.find("cargo_manifest", mid)
        original = manifest_weight(manifest)
        # 先汇总该票的已装船重量，已装部分也算「可安排」之外的锁定份额，
        # 重新拆配只补未装船部分，不能把原重量再安排一遍。
        shipped = round(sum(
            to_number(row.get("shipped_weight")) for row in rows
            if _same_int(row.get("manifest_id"), mid)
        ), 3)
        holds: list[dict[str, Any]] = []
        allocated = unallocated = 0.0
        for row in rows:
            if not _same_int(row.get("manifest_id"), mid):
                continue
            weight = _allocation_weight(row)
            if row.get("status") == ALLOC_UNALLOCATED:
                unallocated += weight
                continue
            if not _active(row):
                continue
            allocated += weight
            holds.append({
                "allocation_id": row.get("id"),
                "舱位": row.get("舱位"),
                "weight": round(weight, 3),
                "shipped_weight": to_number(row.get("shipped_weight")),
                "unshipped_weight": round(
                    max(weight - to_number(row.get("shipped_weight")), 0.0), 3),
                "status": row.get("status"),
            })

        # 已撤回重量由守恒反推：原重量 − 当前已安排 − 未安排。
        # 重新拆配把撤回的份额放回舱里时，这个数会自然减小，不会重复计入。
        withdrawn = round(original - allocated - unallocated, 3)
        line = {
            "manifest_id": mid,
            "货物品名": manifest.get("货物品名") if manifest else "—",
            "原重量": original,
            "已安排重量": round(allocated, 3),
            "未安排重量": round(unallocated, 3),
            "已装船重量": round(shipped, 3),
            "已撤回重量": max(withdrawn, 0.0),
            "可安排重量": round(max(original - shipped, 0.0), 3),
            "可拆配": is_splittable(manifest),
            "海关封签": bool(manifest.get("海关封签")) if manifest else False,
            "舱位": holds,
            "守恒": abs(allocated + unallocated + withdrawn - original) < 0.01,
        }
        lines.append(line)
        totals["original"] += original
        totals["allocated"] += allocated
        totals["unallocated"] += unallocated
        totals["shipped"] += shipped
        totals["withdrawn"] += max(withdrawn, 0.0)

    return {
        "id": receipt["id"],
        "回执编号": receipt.get("回执编号"),
        "status": receipt.get("status"),
        "voyage_id": receipt.get("voyage_id"),
        "operator": receipt.get("operator"),
        "created_at": receipt.get("created_at"),
        "备注说明": receipt.get("备注说明"),
        "manifest_ids": receipt.get("manifest_ids", []),
        "holds": hold_snapshot(receipt.get("voyage_id")),
        "holds_snapshot": receipt.get("holds_snapshot", []),
        "manifest_lines": lines,
        "总重量": round(totals["original"], 3),
        "已安排重量": round(totals["allocated"], 3),
        "未安排重量": round(totals["unallocated"], 3),
        "已装船重量": round(totals["shipped"], 3),
        "已撤回重量": round(totals["withdrawn"], 3),
        "守恒": all(line["守恒"] for line in lines),
    }


# ── 配载方案同步 ──────────────────────────────────────────────────────

def _sync_load_plan(receipt: dict[str, Any], manifest_id: int) -> int | None:
    """把回执的分舱结果同步到配载方案，供配载员逐票逐舱校验重量。"""
    manifest = store.find("cargo_manifest", manifest_id)
    if manifest is None:
        return None
    rows = [
        row for row in _allocations(int(receipt["id"]))
        if _same_int(row.get("manifest_id"), manifest_id)
        and _active(row) and _allocation_weight(row) > EPS
    ]
    voyage_id = receipt.get("voyage_id") or manifest.get("voyage_id")
    plan = next(
        (
            row for row in store.rows("load_plan")
            if _same_int(row.get("cargo_manifest_id"), manifest_id)
            and _same_int(row.get("stow_receipt_id"), receipt["id"])
        ),
        None,
    )
    if not rows:
        # 全部份额撤回后，方案里不再保留过期舱位文本。
        if plan is not None:
            plan["舱位分配"] = "—"
        return int(plan["id"]) if plan is not None else None
    parts = [
        f"{row.get('舱位')}{_allocation_weight(row):g}吨"
        for row in sorted(rows, key=lambda item: int(item.get("id", 0)))
    ]
    if plan is None:
        new_id = _next_id("load_plan")
        plan = {
            "id": new_id,
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            "voyage_id": voyage_id,
            "cargo_manifest_id": manifest_id,
            "stow_receipt_id": receipt["id"],
            "登记编号": f"LOAD-{new_id:04d}",
            "负责人": receipt.get("operator") or "配载员",
            "生效版本": "v1.0",
            "积载因数": "1.00",
            "备注说明": f"由装载拆配回执 {receipt.get('回执编号')} 生成",
        }
        store.rows("load_plan").append(plan)
    plan["装载顺序"] = str(manifest.get("货物品名") or "按回执装船")
    plan["舱位分配"] = ",".join(parts)
    plan["稳性校验"] = "待校验"
    return int(plan["id"])


# ── 装船 ──────────────────────────────────────────────────────────────

def _select(
    rows: list[dict[str, Any]],
    *,
    allocation_id: int | None = None,
    manifest_id: int | None = None,
    hold: str | None = None,
    need_unshipped: bool = True,
) -> list[dict[str, Any]]:
    selected = []
    for row in rows:
        if not _active(row):
            continue
        if need_unshipped and _allocation_weight(row) - to_number(row.get("shipped_weight")) <= EPS:
            continue
        if allocation_id is not None and not _same_int(row.get("id"), allocation_id):
            continue
        if manifest_id is not None and not _same_int(row.get("manifest_id"), manifest_id):
            continue
        if hold is not None and row.get("舱位") != hold:
            continue
        selected.append(row)
    return selected


def ship(
    receipt_id: int,
    *,
    allocation_id: int | None = None,
    manifest_id: int | None = None,
    hold: str | None = None,
    weight: float | None = None,
) -> dict[str, Any]:
    """确认某一份（某舱或某票）装船。已装部分锁定，不参与后续撤回。"""
    with _LOCK:
        receipt = get_receipt(receipt_id)
        candidates = _select(
            _allocations(receipt_id),
            allocation_id=allocation_id, manifest_id=manifest_id, hold=hold)
        if not candidates:
            raise StowError("没有可确认装船的待装份额", status=404)

        left = None if weight is None else round(to_number(weight), 3)
        if left is not None and left <= 0:
            raise StowError("确认装船重量必须大于 0")
        shipped_now = 0.0
        touched: set[int] = set()
        for row in candidates:
            unshipped = round(_allocation_weight(row) - to_number(row.get("shipped_weight")), 3)
            take = unshipped if left is None else min(unshipped, left)
            if take <= EPS:
                continue
            row["shipped_weight"] = round(to_number(row.get("shipped_weight")) + take, 3)
            row["status"] = (
                ALLOC_SHIPPED
                if row["shipped_weight"] + EPS >= _allocation_weight(row)
                else ALLOC_PARTIAL
            )
            shipped_now = round(shipped_now + take, 3)
            touched.add(int(row.get("manifest_id")))
            if left is not None:
                left = round(left - take, 3)
                if left <= EPS:
                    break
        if shipped_now <= EPS:
            raise StowError("没有可确认装船的待装份额", status=404)

        _refresh_receipt_status(receipt)
        plan_ids = [
            plan_id for plan_id in
            (_sync_load_plan(receipt, mid) for mid in sorted(touched))
            if plan_id is not None
        ]
        payload = receipt_payload(receipt_id)
        payload["本次装船重量"] = round(shipped_now, 3)
        payload["load_plan_ids"] = plan_ids
        return payload


# ── 撤回 ──────────────────────────────────────────────────────────────

def withdraw(
    receipt_id: int,
    *,
    allocation_id: int | None = None,
    manifest_id: int | None = None,
    hold: str | None = None,
) -> dict[str, Any]:
    """撤回剩余安排：只退未装船部分，已确认装船的份额原样保留且不会再次退回。"""
    with _LOCK:
        receipt = get_receipt(receipt_id)
        candidates = _select(
            _allocations(receipt_id),
            allocation_id=allocation_id, manifest_id=manifest_id, hold=hold)
        if not candidates:
            raise StowError("没有可撤回的剩余安排", status=404)

        withdrawn_now = 0.0
        touched: set[int] = set()
        for row in candidates:
            shipped = to_number(row.get("shipped_weight"))
            reclaimable = round(_allocation_weight(row) - shipped, 3)
            if reclaimable <= EPS:
                continue
            row["weight"] = shipped
            row["withdrawn_weight"] = round(
                to_number(row.get("withdrawn_weight")) + reclaimable, 3)
            row["status"] = ALLOC_SHIPPED if shipped > EPS else ALLOC_WITHDRAWN
            withdrawn_now = round(withdrawn_now + reclaimable, 3)
            touched.add(int(row.get("manifest_id")))

        receipt["撤回重量"] = round(
            to_number(receipt.get("撤回重量")) + withdrawn_now, 3)
        _refresh_receipt_status(receipt)
        # 已生成的配载方案同步到撤回后的在舱份额，避免后续校验看到过期舱位文本。
        for mid in sorted(touched):
            _sync_load_plan(receipt, mid)
        payload = receipt_payload(receipt_id)
        payload["本次撤回重量"] = withdrawn_now
        payload["已装船重量"] = round(
            sum(to_number(row.get("shipped_weight")) for row in _allocations(receipt_id)), 3)
        return payload


# ── 续做 ──────────────────────────────────────────────────────────────

def continuation(receipt_id: int) -> dict[str, Any]:
    """把回执拆成三块可分别续做的部分：已在舱、待叫装、未安排。"""
    receipt = get_receipt(receipt_id)
    rows = _allocations(receipt_id)
    in_hold: list[dict[str, Any]] = []
    awaiting_load: list[dict[str, Any]] = []
    unallocated: list[dict[str, Any]] = []
    summary: dict[int, dict[str, Any]] = {}
    for mid in receipt.get("manifest_ids", []):
        mid = int(mid)
        manifest = store.find("cargo_manifest", mid)
        summary[mid] = {
            "manifest_id": mid,
            "货物品名": manifest.get("货物品名") if manifest else "—",
            "原重量": manifest_weight(manifest),
            "已在舱": 0.0,
            "待叫装": 0.0,
            "未安排": 0.0,
            "已撤回": 0.0,
            "可安排重量": round(
                max(manifest_weight(manifest) - sum(
                    to_number(row.get("shipped_weight")) for row in rows
                    if _same_int(row.get("manifest_id"), mid)
                ), 0.0), 3),
        }

    for row in rows:
        mid = int(row.get("manifest_id"))
        if mid not in summary:
            continue
        weight = _allocation_weight(row)
        shipped = to_number(row.get("shipped_weight"))
        status = row.get("status")
        item = {
            "allocation_id": row.get("id"),
            "manifest_id": mid,
            "舱位": row.get("舱位"),
            "weight": weight,
            "shipped_weight": shipped,
            "unshipped_weight": round(max(weight - shipped, 0.0), 3),
            "status": status,
        }
        if status == ALLOC_UNALLOCATED:
            unallocated.append(item)
            summary[mid]["未安排"] += weight
        elif status == ALLOC_WITHDRAWN:
            summary[mid]["已撤回"] += to_number(row.get("withdrawn_weight"))
        elif shipped > EPS:
            in_hold.append(item)
            summary[mid]["已在舱"] += shipped
            if weight - shipped > EPS:
                awaiting_load.append(item)
                summary[mid]["待叫装"] += weight - shipped
        else:
            awaiting_load.append(item)
            summary[mid]["待叫装"] += weight

    for item in summary.values():
        for key in ("已在舱", "待叫装", "未安排", "已撤回"):
            item[key] = round(item[key], 3)

    return {
        "receipt_id": int(receipt["id"]),
        "回执编号": receipt.get("回执编号"),
        "status": receipt.get("status"),
        "in_hold": in_hold,
        "awaiting_load": awaiting_load,
        "unallocated": unallocated,
        "manifests": list(summary.values()),
    }


def reallocate(receipt_id: int, *, manifest_id: int | None = None) -> dict[str, Any]:
    """把未安排和已撤回的份额重新按当前舱容拆配，已在舱的份额不动。"""
    with _LOCK:
        receipt = get_receipt(receipt_id)
        rows = _allocations(receipt_id)
        target_ids = [manifest_id] if manifest_id is not None else [
            int(mid) for mid in receipt.get("manifest_ids", [])
        ]

        holds = hold_snapshot(receipt.get("voyage_id"))
        order = [item["舱位"] for item in holds]
        remaining = {item["舱位"]: round(float(item["剩余"]), 3) for item in holds}
        report: list[dict[str, Any]] = []

        for mid in target_ids:
            manifest = _load_manifest(int(mid))
            original = manifest_weight(manifest)
            manifest_rows = [row for row in rows if _same_int(row.get("manifest_id"), mid)]
            # 在舱行（待装船/部分装船/已装船）整行占着舱容，续配只重排
            # 未安排和已撤回腾出来的那一部分，避免把在舱份额再安排一遍。
            active_weight = round(sum(
                _allocation_weight(row) for row in manifest_rows if _active(row)), 3)
            reclaimable = round(original - active_weight, 3)
            if reclaimable <= EPS:
                report.append({"manifest_id": int(mid), "重新分舱": [], "仍未安排": 0.0,
                               "可安排重量": round(reclaimable, 3)})
                continue

            # 清掉旧的未安排/已撤回记录，已装船行的撤回额度重新参与分配。
            for row in list(manifest_rows):
                if row.get("status") == ALLOC_UNALLOCATED:
                    store.rows("stow_allocation").remove(row)
                    rows.remove(row)
                elif row.get("status") == ALLOC_WITHDRAWN:
                    store.rows("stow_allocation").remove(row)
                    rows.remove(row)
                else:
                    row["withdrawn_weight"] = 0.0

            placed = _place(reclaimable, is_splittable(manifest), remaining, order)
            for hold, weight in placed:
                new_row = {
                    "id": _next_id("stow_allocation"),
                    "receipt_id": receipt_id,
                    "manifest_id": int(mid),
                    "voyage_id": receipt.get("voyage_id"),
                    "舱位": hold,
                    "weight": round(weight, 3),
                    "shipped_weight": 0.0,
                    "withdrawn_weight": 0.0,
                    "status": ALLOC_PENDING,
                }
                store.rows("stow_allocation").append(new_row)
                rows.append(new_row)
            leftover = round(reclaimable - sum(weight for _, weight in placed), 3)
            if leftover > EPS:
                new_row = {
                    "id": _next_id("stow_allocation"),
                    "receipt_id": receipt_id,
                    "manifest_id": int(mid),
                    "voyage_id": receipt.get("voyage_id"),
                    "舱位": None,
                    "weight": leftover,
                    "shipped_weight": 0.0,
                    "withdrawn_weight": 0.0,
                    "status": ALLOC_UNALLOCATED,
                }
                store.rows("stow_allocation").append(new_row)
                rows.append(new_row)
            _sync_load_plan(receipt, int(mid))
            report.append({
                "manifest_id": int(mid),
                "重新分舱": [{"舱位": hold, "weight": round(weight, 3)} for hold, weight in placed],
                "仍未安排": max(leftover, 0.0),
                "可安排重量": reclaimable,
            })

        _refresh_receipt_status(receipt)
        payload = receipt_payload(receipt_id)
        payload["本次续配"] = report
        return payload


# ── 配载方案校验 ──────────────────────────────────────────────────────

def _parse_hold_text(text: str) -> list[dict[str, Any]]:
    """解析 "前舱25吨,后舱2吨" 这样的舱位分配文本。"""
    lines: list[dict[str, Any]] = []
    for part in re.split(r"[,，;；]", str(text or "")):
        part = part.strip()
        if not part:
            continue
        match = re.match(r"^(.*?)(\d+(?:\.\d+)?)\s*(?:吨|t|T)?$", part)
        if not match:
            continue
        hold = match.group(1).strip() or "—"
        lines.append({"舱位": hold, "weight": round(float(match.group(2)), 3)})
    return lines


def verify_load_plan(plan_id: int) -> dict[str, Any]:
    """按关联的装载拆配回执逐票逐舱校验配载方案的重量。"""
    plan = store.find("load_plan", plan_id)
    if plan is None:
        return {"found": False, "plan_id": plan_id, "ok": False}
    receipt_id = plan.get("stow_receipt_id")
    if not receipt_id:
        return {
            "found": True, "plan_id": plan_id, "ok": False,
            "message": "该配载方案未关联装载拆配回执，无法逐舱校验",
            "checks": [], "lines": [],
        }
    receipt = get_receipt(int(receipt_id))
    manifest_id = plan.get("cargo_manifest_id")
    manifest = store.find("cargo_manifest", int(manifest_id)) if manifest_id else None
    if manifest is None:
        return {
            "found": True, "plan_id": plan_id, "ok": False,
            "message": "配载方案关联的运单不存在", "checks": [], "lines": [],
        }

    expected_by_hold: dict[str, float] = {}
    allocated = unallocated = shipped = withdrawn = 0.0
    for row in _allocations(int(receipt_id)):
        if not _same_int(row.get("manifest_id"), manifest_id):
            continue
        weight = _allocation_weight(row)
        shipped += to_number(row.get("shipped_weight"))
        withdrawn += to_number(row.get("withdrawn_weight"))
        if row.get("status") == ALLOC_UNALLOCATED:
            unallocated += weight
            continue
        if not _active(row):
            continue
        hold = str(row.get("舱位"))
        expected_by_hold[hold] = round(expected_by_hold.get(hold, 0.0) + weight, 3)
        allocated += weight

    plan_lines = _parse_hold_text(str(plan.get("舱位分配") or ""))
    actual_by_hold: dict[str, float] = {}
    for line in plan_lines:
        actual_by_hold[line["舱位"]] = round(
            actual_by_hold.get(line["舱位"], 0.0) + line["weight"], 3)

    lines = []
    for hold in sorted(set(expected_by_hold) | set(actual_by_hold)):
        expected = expected_by_hold.get(hold, 0.0)
        actual = actual_by_hold.get(hold, 0.0)
        lines.append({
            "舱位": hold,
            "回执重量": expected,
            "配载方案重量": actual,
            "差额": round(actual - expected, 3),
            "ok": abs(actual - expected) < 0.01,
        })

    original = manifest_weight(manifest)
    checks = [
        {
            "name": "各舱重量与回执一致",
            "ok": all(line["ok"] for line in lines) and bool(lines or allocated == 0),
            "expected": round(allocated, 3),
            "actual": round(sum(actual_by_hold.values()), 3),
        },
        {
            "name": "已安排 + 未安排 + 已撤回 = 原重量",
            "ok": abs(allocated + unallocated + withdrawn - original) < 0.01,
            "expected": original,
            "actual": round(allocated + unallocated + withdrawn, 3),
        },
        {
            "name": "已装船重量不超过已安排重量",
            "ok": shipped <= allocated + 0.01,
            "expected": round(allocated, 3),
            "actual": round(shipped, 3),
        },
    ]
    ok = all(check["ok"] for check in checks)
    return {
        "found": True,
        "plan_id": plan_id,
        "receipt_id": int(receipt_id),
        "回执编号": receipt.get("回执编号"),
        "manifest_id": int(manifest_id),
        "货物品名": manifest.get("货物品名"),
        "原重量": original,
        "已安排重量": round(allocated, 3),
        "未安排重量": round(unallocated, 3),
        "已装船重量": round(shipped, 3),
        "已撤回重量": round(withdrawn, 3),
        "ok": ok,
        "checks": checks,
        "lines": lines,
        "message": "各票各舱重量与回执一致" if ok else "配载方案与回执存在重量差异",
    }


def manifest_allocations(manifest_id: int) -> dict[str, Any]:
    """某张运单在各回执中的分舱、已装船和可再安排重量。"""
    manifest = store.find("cargo_manifest", manifest_id)
    if manifest is None:
        raise StowError(f"运单 {manifest_id} 不存在或已归档", status=404)
    original = manifest_weight(manifest)
    rows = [
        row for row in store.rows("stow_allocation")
        if _same_int(row.get("manifest_id"), manifest_id)
        and row.get("status") not in (ALLOC_WITHDRAWN,)
    ]
    shipped = round(sum(to_number(row.get("shipped_weight")) for row in rows), 3)
    return {
        "manifest_id": manifest_id,
        "货物品名": manifest.get("货物品名"),
        "原重量": original,
        "可拆配": is_splittable(manifest),
        "海关封签": bool(manifest.get("海关封签")),
        "已装船重量": shipped,
        "可安排重量": round(max(original - shipped, 0.0), 3),
        "分配": [
            {
                "receipt_id": row.get("receipt_id"),
                "舱位": row.get("舱位"),
                "weight": _allocation_weight(row),
                "shipped_weight": to_number(row.get("shipped_weight")),
                "status": row.get("status"),
            }
            for row in rows
            if _allocation_weight(row) > EPS
        ],
    }
