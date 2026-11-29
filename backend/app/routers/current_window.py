"""海流时段取样与模型验证窗口接口：时段取样回执的签发、回查与模型验证。

注：本路由必须在 resource 通用路由之前注册，否则 /api/current_measure/window
会被 /api/{module}/{entry_id} 动态路由抢先匹配导致 422。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.schemas import ValidateWindowPayload
from app.services.current_window import CurrentWindowService, WindowError

router = APIRouter(prefix="/api", tags=["海流时段取样"])

service = CurrentWindowService()


@router.get("/current_measure/window")
def sample_window(
    station: str = Query(..., description="站点名称或站点编号"),
    start: str = Query(..., description="窗口起点（含），如 2026-06-01 23:00"),
    end: str = Query(..., description="窗口终点（不含），如 2026-06-02 01:00"),
    size: int = Query(default=20, ge=1, le=200),
    cursor: str | None = Query(default=None, description="上一页返回的键集游标"),
) -> dict[str, Any]:
    """时段窗口取样：含起点不含终点，按测量时刻排序，键集翻页不漏午夜记录。"""
    try:
        return service.sample_window(
            station_query=station, start_text=start, end_text=end, size=size, cursor=cursor
        )
    except WindowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get("/current_measure/receipts/{receipt_id}")
def receipt_detail(receipt_id: str) -> dict[str, Any]:
    """凭时段取样回执关联测量详情，并说明可否继续验证或需重查窗口。"""
    try:
        return service.receipt_detail(receipt_id)
    except WindowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/model_simulation/{entry_id}/validate")
def validate_model(entry_id: int, payload: ValidateWindowPayload) -> dict[str, Any]:
    """凭时段取样回执提交模型验证：集合已变则暂扣响应，手选记录非法则拒绝计算。"""
    try:
        return service.validate_model(entry_id, payload.receipt_id, payload.selected_ids)
    except WindowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get("/model_simulation/{entry_id}/validation-window")
def validation_window(entry_id: int) -> dict[str, Any]:
    """回查已确认验证窗口：完整列出本次纳入的合法观测身份及其原始时刻。"""
    try:
        return service.confirmed_window(entry_id)
    except WindowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
