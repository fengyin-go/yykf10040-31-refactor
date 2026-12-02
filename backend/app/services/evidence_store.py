"""确认回执、证据版本、证据清册和移交待办的内部存储。

这些存储不对应业务导航里的一级模块，只服务于确认事务与证据清册：

* ``_confirmations`` 确认回执，保留「原办理」的入参、前后状态和证据快照；
* ``_versions`` 证据版本，记录状态每变化一次就推进，用于判断清册是否过期；
* ``_ledgers`` 证据清册（含现场签收与历史核对）；
* ``_evidence_todos`` 移交证据待办，工序验收确认后同步到这里。

版本号按 (module, entry_id) 维护，只有状态真正变化时才推进；重复提交同一个
请求号不会把版本号推高。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.store import store

RECEIPTS = "_confirmations"
VERSIONS = "_versions"
LEDGERS = "_ledgers"
TODOS = "_evidence_todos"

INTERNAL_MODULES = (RECEIPTS, VERSIONS, LEDGERS, TODOS)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _coerce_id(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---- 确认回执 ---------------------------------------------------------------
def find_receipt(
    module: str, entry_id: int, action: str, request_id: str
) -> dict[str, Any] | None:
    """按键定位历史回执。

    幂等键包含业务对象本身，所以同一个请求号被复用到另一条无关联记录时
    不会命中旧回执，而是按一次新的办理处理。
    """
    for row in store.rows(RECEIPTS):
        if (
            row.get("module") == module
            and int(row.get("entry_id", 0)) == int(entry_id)
            and row.get("action") == action
            and (row.get("request_id") or "") == (request_id or "")
        ):
            return row
    return None


def latest_receipt(
    module: str, entry_id: int, action: str | None = None
) -> dict[str, Any] | None:
    """取某条记录最近一次有效的确认回执（未带请求号时用它取清册）。"""
    matches = [
        row
        for row in store.rows(RECEIPTS)
        if row.get("module") == module
        and int(row.get("entry_id", 0)) == int(entry_id)
        and (action is None or row.get("action") == action)
    ]
    return matches[-1] if matches else None


def receipts_for(
    module: str | None = None,
    entry_id: int | None = None,
    request_id: str | None = None,
) -> list[dict[str, Any]]:
    """按对象或请求号查询确认回执，供「核对真实有无办理」使用。"""
    result = []
    for row in store.rows(RECEIPTS):
        if module and row.get("module") != module:
            continue
        if entry_id is not None and int(row.get("entry_id", 0)) != int(entry_id):
            continue
        if request_id and row.get("request_id") != request_id:
            continue
        result.append(row)
    return result


# ---- 证据版本 ---------------------------------------------------------------
def version_row(module: str, entry_id: int) -> dict[str, Any] | None:
    return next(
        (
            row
            for row in store.rows(VERSIONS)
            if row.get("module") == module and int(row.get("entry_id", 0)) == int(entry_id)
        ),
        None,
    )


def current_version(module: str, entry_id: int | None) -> int:
    """取某条记录当前的证据版本号；从未变化过就是 0。"""
    if entry_id in (None, ""):
        return 0
    row = version_row(module, int(entry_id))
    return int(row.get("version", 0)) if row else 0


def bump_version(module: str, entry_id: int) -> int:
    """记录状态真正变化时推进版本号。"""
    rows = store.rows(VERSIONS)
    row = version_row(module, entry_id)
    if row is None:
        row = {
            "id": next_id(rows),
            "module": module,
            "entry_id": int(entry_id),
            "version": 0,
            "updated_at": utcnow(),
        }
        rows.append(row)
    row["version"] = int(row.get("version", 0)) + 1
    row["updated_at"] = utcnow()
    return row["version"]


# ---- 证据清册 ---------------------------------------------------------------
def ledger_rows() -> list[dict[str, Any]]:
    return store.rows(LEDGERS)


def find_ledger(ledger_id: int | None) -> dict[str, Any] | None:
    if ledger_id in (None, ""):
        return None
    return next(
        (row for row in ledger_rows() if int(row["id"]) == int(ledger_id)), None
    )


def audit_ledgers(ledger_id: int, action: str, **fields: Any) -> None:
    """追加一条清册历史；核对与追回都以这里为准。"""
    ledger = find_ledger(ledger_id)
    if ledger is None:
        return
    ledger.setdefault("history", []).append(
        {"at": utcnow(), "action": action, **fields}
    )


# ---- 移交证据待办 -----------------------------------------------------------
def todo_rows() -> list[dict[str, Any]]:
    return store.rows(TODOS)


def find_todo(module: str, entry_id: int) -> dict[str, Any] | None:
    return next(
        (
            row
            for row in todo_rows()
            if row.get("module") == module and int(row.get("entry_id", 0)) == int(entry_id)
        ),
        None,
    )


def upsert_todo(module: str, entry_id: int, **fields: Any) -> dict[str, Any]:
    rows = todo_rows()
    row = find_todo(module, entry_id)
    if row is None:
        row = {
            "id": next_id(rows),
            "module": module,
            "entry_id": int(entry_id),
            "created_at": utcnow(),
        }
        rows.append(row)
    row.update(fields)
    row["updated_at"] = utcnow()
    return row
