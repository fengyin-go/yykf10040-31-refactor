"""确认回执与证据清册接口：取出清册、现场签收、查询待办和回执。

证据清册不在通用资源路由里做状态流转：取出要凭确认回执，签收要带回原清册
版本，移交时要采用本轮有效的验收与报告。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.schemas import LedgerOpenPayload, LedgerSignPayload
from app.services import evidence_store as evidence
from app.services.completion import CompletionService
from app.services.confirmations import confirmation_query
from app.services.evidence import EvidenceLedgerService

router = APIRouter(prefix="/api", tags=["确认回执与证据清册"])


def require_ledger(ledger_id: int) -> dict[str, Any]:
    service = EvidenceLedgerService()
    ledger = service.get_ledger(ledger_id)
    if ledger is None:
        raise HTTPException(status_code=404, detail=f"证据清册 {ledger_id} 不存在或已归档")
    return ledger


@router.get("/confirmations")
def list_confirmations(
    module: str | None = Query(default=None),
    entry_id: int | None = Query(default=None),
    request_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """核对真实有无办理：按对象或请求号查确认回执。"""
    items = confirmation_query(module, entry_id, request_id)
    return {"items": items, "total": len(items)}


@router.get("/evidence-ledgers")
def list_ledgers() -> dict[str, Any]:
    service = EvidenceLedgerService()
    items = [service.ledger_view(row) for row in service.list_ledgers()]
    return {"items": items, "total": len(items)}


@router.get("/evidence-ledgers/{ledger_id}")
def get_ledger(ledger_id: int) -> dict[str, Any]:
    service = EvidenceLedgerService()
    return service.ledger_view(require_ledger(ledger_id))


@router.post("/evidence-ledgers")
def open_ledger(payload: LedgerOpenPayload) -> dict[str, Any]:
    """凭工序验收 / 竣工移交的确认回执取出证据清册。"""
    service = EvidenceLedgerService()
    ledger, message = service.from_receipt(
        payload.module,
        payload.entry_id,
        payload.action,
        payload.request_id or "",
        report_id=payload.report_id,
        inspection_id=payload.inspection_id,
        concrete_id=payload.concrete_id,
    )
    if ledger is None:
        return {"ok": False, "message": message, "ledger": None}
    return {"ok": True, "message": message, "ledger": service.ledger_view(ledger)}


@router.post("/evidence-ledgers/{ledger_id}/signoff")
def sign_ledger(ledger_id: int, payload: LedgerSignPayload) -> dict[str, Any]:
    """现场签收回传：迟到的旧清册不能替当前证据办理。"""
    service = EvidenceLedgerService()
    ledger, message = service.sign(ledger_id, payload.ledger_version, payload.signoff)
    if ledger is None:
        return {"ok": False, "message": message, "ledger": None}
    return {"ok": True, "message": message, "ledger": service.ledger_view(ledger)}


@router.get("/evidence-todos")
def list_todos(module: str | None = Query(default=None)) -> dict[str, Any]:
    """移交证据待办：工序验收确认结果同步到这里。"""
    items = [
        row for row in EvidenceLedgerService().list_todos()
        if module is None or row.get("module") == module
    ]
    return {"items": items, "total": len(items)}


@router.get("/evidence-todos/summary")
def evidence_summary() -> dict[str, Any]:
    """移交前的证据汇总：有效验收、有效报告与项目整体状态。"""
    todos = EvidenceLedgerService().list_todos()
    valid = [row for row in todos if row.get("status") == "有效"]
    return {
        "todos": todos,
        "valid_count": len(valid),
        "project": CompletionService().project_summary(),
    }
