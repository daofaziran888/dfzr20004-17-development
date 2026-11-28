"""装载拆配路由：舱容配置、批量拆配回执、装船、撤回、续做、配载校验。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.services import stow

router = APIRouter(prefix="/api/stow", tags=["装载拆配"])


class HoldItem(BaseModel):
    舱位: str
    舱容: Any


class HoldConfigPayload(BaseModel):
    holds: list[HoldItem] = Field(default_factory=list)
    voyage_id: int | None = None
    operator: str | None = None


class BatchPayload(BaseModel):
    manifest_ids: list[int] = Field(default_factory=list)
    allocations: list[dict[str, Any]] | None = None
    voyage_id: int | None = None
    operator: str | None = None
    remark: str | None = None


class ShipPayload(BaseModel):
    allocation_id: int | None = None
    manifest_id: int | None = None
    hold: str | None = None
    weight: Any | None = None


class WithdrawPayload(BaseModel):
    allocation_id: int | None = None
    manifest_id: int | None = None
    hold: str | None = None


class ReallocatePayload(BaseModel):
    manifest_id: int | None = None


def _error(exc: stow.StowError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content={"ok": False, "message": exc.message, **exc.payload},
    )


@router.get("/holds")
def get_holds(voyage_id: int | None = Query(default=None)) -> dict[str, Any]:
    """当前舱容与占用情况。"""
    return {"holds": stow.hold_snapshot(voyage_id)}


@router.put("/holds")
def put_holds(payload: HoldConfigPayload) -> Any:
    """配置舱容；同一 voyage_id（或全局）下的旧配置整体替换。"""
    try:
        holds = stow.configure_holds(
            [item.model_dump() for item in payload.holds],
            voyage_id=payload.voyage_id,
            operator=payload.operator,
        )
    except stow.StowError as exc:
        return _error(exc)
    return {"ok": True, "message": "舱容已配置", "holds": holds}


@router.post("/preview")
def preview_batch(payload: BatchPayload) -> Any:
    """提交前预演分舱结果，不占舱容、不出回执。"""
    try:
        return stow.preview_batch(
            payload.manifest_ids,
            allocations=payload.allocations,
            voyage_id=payload.voyage_id,
        )
    except stow.StowError as exc:
        return _error(exc)


@router.get("/receipts")
def get_receipts() -> dict[str, Any]:
    """所有装载拆配回执，新的在前。"""
    return {"items": stow.list_receipts()}


@router.post("/receipts")
def create_receipt(payload: BatchPayload) -> Any:
    """多选运单后批量拆配，出具装载拆配回执。"""
    try:
        receipt = stow.create_batch(
            payload.manifest_ids,
            allocations=payload.allocations,
            voyage_id=payload.voyage_id,
            operator=payload.operator,
            remark=payload.remark,
        )
    except stow.StowError as exc:
        return _error(exc)
    return {"ok": True, "message": f"已出具装载拆配回执 {receipt['回执编号']}", **receipt}


@router.get("/receipts/{receipt_id}")
def get_receipt(receipt_id: int) -> Any:
    try:
        return stow.receipt_payload(receipt_id)
    except stow.StowError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)


@router.post("/receipts/{receipt_id}/ship")
def ship_receipt(receipt_id: int, payload: ShipPayload) -> Any:
    """确认某一份装船；带 weight 时只装指定吨数。"""
    try:
        result = stow.ship(
            receipt_id,
            allocation_id=payload.allocation_id,
            manifest_id=payload.manifest_id,
            hold=payload.hold,
            weight=payload.weight,
        )
    except stow.StowError as exc:
        return _error(exc)
    return {"ok": True, "message": "已确认装船", **result}


@router.post("/receipts/{receipt_id}/withdraw")
def withdraw_receipt(receipt_id: int, payload: WithdrawPayload) -> Any:
    """撤回剩余安排；已装船份额不退回舱容。"""
    try:
        result = stow.withdraw(
            receipt_id,
            allocation_id=payload.allocation_id,
            manifest_id=payload.manifest_id,
            hold=payload.hold,
        )
    except stow.StowError as exc:
        return _error(exc)
    return {"ok": True, "message": "已撤回剩余安排", **result}


@router.get("/receipts/{receipt_id}/continuation")
def receipt_continuation(receipt_id: int) -> Any:
    """把回执拆成已在舱 / 待叫装 / 未安排三段，分别续做。"""
    try:
        return {"ok": True, **stow.continuation(receipt_id)}
    except stow.StowError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)


@router.post("/receipts/{receipt_id}/reallocate")
def reallocate_receipt(receipt_id: int, payload: ReallocatePayload) -> Any:
    """未安排或已撤回的份额按当前舱容重新拆配。"""
    try:
        result = stow.reallocate(receipt_id, manifest_id=payload.manifest_id)
    except stow.StowError as exc:
        return _error(exc)
    return {"ok": True, "message": "已完成续配", **result}


@router.get("/load-plan/{plan_id}/verify")
def verify_plan(plan_id: int) -> Any:
    """配载方案按关联回执逐票逐舱校验重量。"""
    return stow.verify_load_plan(plan_id)


@router.get("/manifest/{manifest_id}")
def manifest_stow(manifest_id: int) -> Any:
    """某张运单的分舱、已装船和可再安排重量。"""
    try:
        return stow.manifest_allocations(manifest_id)
    except stow.StowError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
