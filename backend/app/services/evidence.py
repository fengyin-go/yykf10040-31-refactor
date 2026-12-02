"""证据清册：把确认回执固化成可追回的原办理，并承载现场签收。

档案员凭工序验收、竣工移交的确认回执取出「证据清册」，带到现场做签收。
清册要回答三件事：

* 当时用的是哪一版验收、哪一版检测报告（取出时把版本号固化下来）；
* 现场带回来的是不是当时那本清册（签收的清册版本必须与取出时一致）；
* 当前采用的验收与报告是不是同一轮有效证据（版本都还在，且未换版）。

清册本身不在通用资源路由里做状态流转，所有办理都走确认事务，保证回执、
清册与移交待办原子落库。
"""
from __future__ import annotations

import copy
from typing import Any

from app.services import evidence_store as evidence
from app.store import store

SOURCE_LABEL = {"inspection": "工序名称", "completion": "移交项目"}
REPORT_MODULE = "test_report"
REPORT_LABEL = "报告编号"
LEDGER_SOURCES = ("inspection", "completion")


def evidence_snapshot(module: str, entry_id: int) -> dict[str, Any] | None:
    """把一条来源记录固化成清册里的一份证据（版本号、状态、内容快照）。"""
    row = store.find(module, entry_id)
    if row is None:
        return None
    label_field = SOURCE_LABEL.get(module, REPORT_LABEL)
    return {
        "module": module,
        "entry_id": int(entry_id),
        "version": evidence.current_version(module, entry_id),
        "status": row.get("status"),
        "label": str(row.get(label_field) or row.get("登记编号") or entry_id),
        "snapshot": copy.deepcopy(row),
    }


def infer_concrete(inspection: dict[str, Any]) -> int | None:
    """按工序验收的施工部位找当时那条已确认的浇筑记录。"""
    site = str(
        inspection.get("施工部位")
        or inspection.get("验收部位")
        or inspection.get("工序名称", "")
    )
    if not site:
        return None
    matches = [
        row for row in store.rows("concrete")
        if site in str(row.get("浇筑部位", ""))
    ]
    if not matches:
        return None
    confirmed = [row for row in matches if row.get("status") == "已确认"]
    chosen = (confirmed or matches)[-1]
    return int(chosen["id"])


def report_by_code(code: Any) -> int | None:
    code = str(code or "").strip()
    if not code:
        return None
    row = next(
        (
            item for item in store.rows(REPORT_MODULE)
            if str(item.get("报告编号") or "") == code
            or str(item.get("登记编号") or "") == code
        ),
        None,
    )
    return int(row["id"]) if row else None


def pinned_versions(ledger: dict[str, Any]) -> dict[str, Any]:
    inspection = ledger.get("inspection") or {}
    concrete = ledger.get("concrete") or {}
    report = ledger.get("report") or {}
    return {
        "inspection_entry_id": inspection.get("entry_id"),
        "inspection_version": inspection.get("version"),
        "concrete_entry_id": concrete.get("entry_id"),
        "concrete_version": concrete.get("version"),
        "report_entry_id": report.get("entry_id"),
        "report_version": report.get("version"),
    }


def stale_reason(ledger: dict[str, Any]) -> str | None:
    """迟到的现场清册不能替当前证据办理。"""
    inspection = ledger.get("inspection") or {}
    if inspection:
        current = evidence.current_version(
            inspection.get("module", "inspection"), int(inspection["entry_id"])
        )
        if int(inspection.get("version") or 0) != current:
            return (
                "清册所依据的工序验收已换版（清册版本 "
                f"{inspection.get('version')}，当前版本 {current}），"
                "请按当前证据重新取出清册"
            )
    concrete = ledger.get("concrete") or {}
    if concrete:
        current = evidence.current_version(
            concrete.get("module", "concrete"), int(concrete["entry_id"])
        )
        if int(concrete.get("version") or 0) != current:
            return (
                "清册所依据的砼浇筑记录已换版（清册版本 "
                f"{concrete.get('version')}，当前版本 {current}），"
                "请按当前证据重新取出清册"
            )
    report = ledger.get("report") or {}
    if report:
        current = evidence.current_version(
            report.get("module", REPORT_MODULE), int(report["entry_id"])
        )
        if int(report.get("version") or 0) != current:
            return (
                "清册所依据的检测报告已换版（清册版本 "
                f"{report.get('version')}，当前版本 {current}），"
                "请按当前证据重新取出清册"
            )
    return None


def is_current(ledger: dict[str, Any]) -> bool:
    """清册是否仍代表当前证据（验收、浇筑、报告都没有换版）。"""
    return stale_reason(ledger) is None


def round_key(
    inspection_id: int | None, concrete_id: int | None, report_id: int | None
) -> str:
    """同一轮证据的三元组：验收、浇筑、报告各自的版本号。"""
    return (
        f"{evidence.current_version('inspection', inspection_id) if inspection_id else 0}"
        f":{evidence.current_version('concrete', concrete_id) if concrete_id else 0}"
        f":{evidence.current_version('test_report', report_id) if report_id else 0}"
    )


def adoption_round(ledger: dict[str, Any]) -> str:
    pinned = pinned_versions(ledger)
    return (
        f"{pinned.get('inspection_version') or 0}"
        f":{pinned.get('concrete_version') or 0}"
        f":{pinned.get('report_version') or 0}"
    )


class EvidenceLedgerService:
    """证据清册的查询与办理。"""

    MODULE = "evidence_ledger"

    # ---- 查询 -----------------------------------------------------------
    def list_ledgers(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(row) for row in evidence.ledger_rows()]

    def get_ledger(self, ledger_id: int) -> dict[str, Any] | None:
        row = evidence.find_ledger(ledger_id)
        return copy.deepcopy(row) if row else None

    def list_todos(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(row) for row in evidence.todo_rows()]

    def ledger_view(self, ledger: dict[str, Any]) -> dict[str, Any]:
        """给核对端口用的视图：附带当前是否仍代表有效证据、采用情况。"""
        view = copy.deepcopy(ledger)
        view["current"] = is_current(ledger)
        view["stale_reason"] = stale_reason(ledger)
        view["adopted"] = ledger.get("adopted_by") is not None
        return view

    # ---- 取出清册 -------------------------------------------------------
    def from_receipt(
        self,
        module: str,
        entry_id: int,
        action: str,
        request_id: str,
        *,
        report_id: int | None = None,
        inspection_id: int | None = None,
        concrete_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """凭确认回执取出证据清册，原办理（回执）随清册一起留存。"""
        if module not in LEDGER_SOURCES:
            return None, f"模块「{module}」不支持取出证据清册"
        receipt = evidence.find_receipt(module, entry_id, action, request_id)
        if receipt is None:
            # 取清册时请求号可以留空，也可以给确认时的请求号；两者都没有命中
            # 时退回该对象最近一次确认回执，原回执编号仍随清册留存。
            receipt = evidence.latest_receipt(module, entry_id, action)
        if receipt is None:
            return None, "未找到对应的确认回执，无法取出证据清册"
        if receipt.get("status_after") != "已确认":
            return None, "确认回执未生效，无法取出证据清册"

        with store.transaction(evidence.LEDGERS) as tx:
            entry_after = receipt.get("entry_after") or {}
            adoption = receipt.get("adoption") or {}
            inspection_id = (
                inspection_id
                or evidence._coerce_id(adoption.get("inspection"))
                or evidence._coerce_id(entry_after.get("验收记录"))
                or (int(entry_id) if module == "inspection" else None)
            )
            inspection = (
                evidence_snapshot("inspection", int(inspection_id))
                if inspection_id is not None
                else None
            )
            if inspection_id is not None and inspection is None:
                return None, f"工序验收 {inspection_id} 不存在或已归档"

            concrete_id = (
                concrete_id
                or evidence._coerce_id(adoption.get("concrete"))
                or evidence._coerce_id(receipt.get("concrete_id"))
                or evidence._coerce_id(entry_after.get("浇筑记录"))
                or evidence._coerce_id(entry_after.get("关联浇筑"))
            )
            if concrete_id is None and inspection is not None:
                # 没显式关联时，按施工部位找当时那条已确认的浇筑记录。
                concrete_id = infer_concrete(inspection["snapshot"])
            concrete = (
                evidence_snapshot("concrete", int(concrete_id))
                if concrete_id is not None
                else None
            )

            report_id = (
                report_id
                or evidence._coerce_id(adoption.get("report"))
                or evidence._coerce_id(receipt.get("report_id"))
                or evidence._coerce_id(entry_after.get("检测报告"))
                or report_by_code(entry_after.get("报告编号"))
            )
            report = (
                evidence_snapshot(REPORT_MODULE, int(report_id))
                if report_id is not None
                else None
            )
            if report_id is not None and report is None:
                return None, f"检测报告 {report_id} 不存在或已归档"

            if inspection is None and report is None:
                return None, "清册至少需要一份验收或检测报告证据"

            for existing in evidence.ledger_rows():
                if (
                    int(existing.get("receipt_id", 0)) == int(receipt["id"])
                    and existing.get("status") != "已失效"
                ):
                    return copy.deepcopy(existing), "证据清册已取出"

            rows = evidence.ledger_rows()
            ledger = {
                "id": evidence.next_id(rows),
                "kind": module,
                "source_module": module,
                "source_entry_id": int(entry_id),
                "receipt_id": int(receipt["id"]),
                "request_id": request_id,
                "status": "已取出",
                "signature_state": "未签收",
                "ledger_version": 1,
                "signoff_version": None,
                "signoff": None,
                "inspection": inspection,
                "concrete": concrete,
                "report": report,
                "origin_receipt": copy.deepcopy(receipt),
                "history": [
                    {
                        "at": evidence.utcnow(),
                        "action": "取出清册",
                        "receipt_id": int(receipt["id"]),
                        "inspection_entry_id": (inspection or {}).get("entry_id"),
                        "inspection_version": (inspection or {}).get("version"),
                        "concrete_entry_id": (concrete or {}).get("entry_id"),
                        "report_entry_id": (report or {}).get("entry_id"),
                        "report_version": (report or {}).get("version"),
                    }
                ],
            }
            rows.append(ledger)
            tx.commit()
            return copy.deepcopy(ledger), "证据清册已取出"

    # ---- 现场签收 -------------------------------------------------------
    def sign(
        self, ledger_id: int, ledger_version: int, signoff: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        """现场签收回传。

        带回来的必须是当时那本清册；清册版本对不上，或本轮证据已换版
        （例如 C15 被撤回、复验另办），迟到的清册不能替当前证据办理。

        迟到的清册不会被丢弃：能证明现场真实签到的内容会写进这本清册的历史
        核对，但清册保持「已失效」，不能作为当前证据使用。
        """
        if not (signoff or {}).get("signatures"):
            return None, "现场签收缺少实际签到内容，无法登记"

        with store.transaction(evidence.LEDGERS) as tx:
            ledger = evidence.find_ledger(ledger_id)
            if ledger is None:
                return None, f"证据清册 {ledger_id} 不存在或已归档"
            if ledger.get("status") == "已签收":
                return None, "该清册已完成现场签收"
            if int(ledger_version) != int(ledger.get("ledger_version") or 0):
                return None, "签收对应的清册版本不一致，现场清册不能替代原办理"

            pinned = pinned_versions(ledger)
            rejection = stale_reason(ledger)
            if rejection:
                ledger["status"] = "已失效"
                ledger["signature_state"] = "迟到签收"
                ledger["signoff_version"] = int(ledger_version)
                ledger["signoff"] = copy.deepcopy(signoff)
                ledger["history"].append(
                    {
                        "at": evidence.utcnow(),
                        "action": "历史核对",
                        "ledger_version": int(ledger_version),
                        "signoff": copy.deepcopy(signoff),
                        "note": "迟到的现场清册只写入历史核对，不作为当前证据",
                        **{key: value for key, value in pinned.items() if value is not None},
                    }
                )
                tx.commit()
                return copy.deepcopy(ledger), "现场签收已记入历史核对（清册已失效）"

            ledger["status"] = "已签收"
            ledger["signature_state"] = "已签收"
            ledger["signoff_version"] = int(ledger_version)
            ledger["signoff"] = copy.deepcopy(signoff)
            ledger["history"].append(
                {
                    "at": evidence.utcnow(),
                    "action": "现场签收",
                    "ledger_version": int(ledger_version),
                    "signoff": copy.deepcopy(signoff),
                    **{key: value for key, value in pinned.items() if value is not None},
                }
            )
            tx.commit()
            return copy.deepcopy(ledger), "现场签收已登记"
