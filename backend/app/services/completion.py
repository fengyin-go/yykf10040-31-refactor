"""竣工移交领域服务：交付前汇总全项目验收状态，并采用本轮有效证据办理移交。

移交不能只凭一句「确认」：真正采用的验收、浇筑和检测报告必须同属本轮仍然
有效的证据。线上还未确认的移交拿旧清册不能完成新的送审；现场迟到的清册
只能进历史核对，不能替当前证据办理。
"""
from __future__ import annotations

from typing import Any

from app.services import evidence_store as evidence
from app.services.base import BaseModuleService
from app.services.evidence import adoption_round, pinned_versions, stale_reason
from app.store import store

EXTRA_FIELDS = ("验收记录", "浇筑记录", "检测报告", "报告编号", "证据清册", "施工部位")


class CompletionService(BaseModuleService):
    MODULE = "completion"
    ENTITY = "竣工移交"
    OPERATION_TERM = "确认移交"
    LIST_FIELDS = ["移交项目", "移交日期", "接收单位", "移交状态", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["移交项目", "移交日期", "接收单位"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认移交": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is not None:
            for field in EXTRA_FIELDS:
                if field in values:
                    entry[field] = values.get(field)
        return entry, missing

    def project_summary(self) -> dict[str, Any]:
        """汇总全项目各模块状态。"""
        modules = [
            ("inspection", "工序验收"), ("test_report", "检测报告"),
            ("change_order", "变更签证"), ("rectify", "整改记录"),
            ("concrete", "砼浇筑"), ("rebar", "钢筋验收"),
        ]
        items = []
        for mod_key, mod_name in modules:
            rows = store.rows(mod_key)
            total = len(rows)
            confirmed = sum(1 for r in rows if r.get("status") == "已确认")
            abnormal = sum(1 for r in rows if r.get("abnormal"))
            items.append({
                "module": mod_name, "total": total,
                "confirmed": confirmed, "abnormal": abnormal,
                "ready": total > 0 and abnormal == 0 and confirmed == total,
            })
        all_ready = all(item["ready"] for item in items if item["total"] > 0)
        return {
            "items": items,
            "all_ready": all_ready,
            "message": "全部验收通过，可移交" if all_ready
            else "存在异常或未完成项，暂不可移交",
        }

    # ---- 采用的证据 -----------------------------------------------------
    def _ledger_id(self, entry: dict[str, Any], payload: dict[str, Any]) -> int | None:
        raw = payload.get("ledger_id") or payload.get("证据清册") or entry.get("证据清册")
        return evidence._coerce_id(raw)

    def _adoption(
        self, entry: dict[str, Any], payload: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str | None]:
        """校验本次采用的清册证据：已签收、未换版、验收与报告同属本轮。"""
        ledger_id = self._ledger_id(entry, payload)
        if ledger_id is None:
            return None, None
        ledger = evidence.find_ledger(ledger_id)
        if ledger is None:
            return None, f"证据清册 {ledger_id} 不存在或已归档"
        status = ledger.get("status")
        if status == "已失效":
            return None, "证据清册已失效，不能用于办理移交"
        if status != "已签收":
            return None, "证据清册尚未完成现场签收，不能用于办理移交"
        rejection = stale_reason(ledger)
        if rejection:
            return None, rejection

        inspection = ledger.get("inspection") or {}
        report = ledger.get("report") or {}
        if inspection and int(inspection.get("version") or 0) != evidence.current_version(
            inspection.get("module", "inspection"), int(inspection["entry_id"])
        ):
            return None, "采用的验收证据不是本轮有效版本"
        if report and int(report.get("version") or 0) != evidence.current_version(
            report.get("module", "test_report"), int(report["entry_id"])
        ):
            return None, "采用的检测报告不是本轮有效版本"
        if entry.get("验收记录") not in (None, "") and inspection:
            if int(entry["验收记录"]) != int(inspection["entry_id"]):
                return None, "采用的验收记录与清册不一致"
        if entry.get("检测报告") not in (None, "") and report:
            if int(entry["检测报告"]) != int(report["entry_id"]):
                return None, "采用的检测报告与清册不一致"

        pinned = pinned_versions(ledger)
        adopted_round = adoption_round(ledger)
        todo = evidence.find_todo("inspection", int(pinned["inspection_entry_id"])) \
            if pinned.get("inspection_entry_id") is not None else None
        if todo is not None and todo.get("round"):
            todo_round = str(todo["round"]).split(":")
            adopted = str(adopted_round).split(":")
            # 待办在工序验收确认时钉住验收与浇筑的版本；清册取出的版本必须
            # 与待办同一轮。报告版本由 stale_reason 单独核对。
            if todo_round[:2] != adopted[:2]:
                return None, "采用的验收与报告不属于同一轮有效证据"
        if todo is not None and todo.get("status") != "有效":
            return None, "采用的工序验收证据待办已失效，不能办理移交"

        return {
            "ledger_id": int(ledger["id"]),
            "ledger_version": ledger.get("ledger_version"),
            "signoff_version": ledger.get("signoff_version"),
            "round": adopted_round,
            "todo_round": (todo or {}).get("round"),
            "inspection": pinned.get("inspection_entry_id"),
            "inspection_version": pinned.get("inspection_version"),
            "concrete": pinned.get("concrete_entry_id"),
            "concrete_version": pinned.get("concrete_version"),
            "report": pinned.get("report_entry_id"),
            "report_version": pinned.get("report_version"),
        }, None

    # ---- 确认事务挂钩 ---------------------------------------------------
    def domain_veto(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> tuple[bool, str]:
        adoption, failure = self._adoption(entry, payload)
        if failure:
            return False, failure
        if action == "确认移交":
            if adoption is None:
                # 没有采用清册时沿用原来的全项目汇总门槛。
                summary = self.project_summary()
                if not summary["all_ready"]:
                    return False, summary["message"]
                return True, ""
            if ledger_status(adoption.get("ledger_id")) != "已签收":
                return False, "证据清册尚未完成现场签收，不能办理移交"
            todo = evidence.find_todo("inspection", int(adoption["inspection"]))
            if todo is None or todo.get("status") != "有效":
                return False, "采用的工序验收证据待办已失效，不能办理移交"
            if inspection_status(adoption.get("inspection")) != "已确认":
                return False, "采用的工序验收尚未确认，不能办理移交"
        elif action == "提交确认":
            if self._ledger_id(entry, payload) is not None and adoption is None:
                return False, "未取得本轮有效清册，无法完成新的送审"
        return True, ""

    def evidence_for(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        adoption, _ = self._adoption(entry, payload)
        return adoption or {}

    def receipt_extras(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        adoption, _ = self._adoption(entry, payload)
        extras: dict[str, Any] = {"completion_id": int(entry["id"])}
        if adoption:
            extras["adoption"] = adoption
        return extras

    def after_apply(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
        receipt: dict[str, Any],
    ) -> None:
        if action != "确认移交":
            return
        adoption = receipt.get("adoption") or {}
        ledger_id = adoption.get("ledger_id")
        if ledger_id is not None:
            mark_ledger_adopted(
                int(ledger_id),
                completion_id=int(entry["id"]),
                receipt_id=receipt.get("id"),
            )


def inspection_status(entry_id: Any) -> str | None:
    if entry_id in (None, ""):
        return None
    row = store.find("inspection", int(entry_id))
    return row.get("status") if row else None


def ledger_status(ledger_id: Any) -> str | None:
    ledger = evidence.find_ledger(evidence._coerce_id(ledger_id))
    return ledger.get("status") if ledger else None


def mark_ledger_adopted(
    ledger_id: int, *, completion_id: int, receipt_id: int | None
) -> None:
    """在清册历史里记录真正采用的验收与报告版本，便于对照旧签收。"""
    ledger = evidence.find_ledger(ledger_id)
    if ledger is None:
        return
    pinned = pinned_versions(ledger)
    ledger["adopted_by"] = completion_id
    ledger["adopted_receipt_id"] = receipt_id
    evidence.audit_ledgers(
        ledger_id,
        "移交采用",
        completion_id=completion_id,
        receipt_id=receipt_id,
        inspection_entry_id=pinned.get("inspection_entry_id"),
        inspection_version=pinned.get("inspection_version"),
        concrete_entry_id=pinned.get("concrete_entry_id"),
        report_entry_id=pinned.get("report_entry_id"),
        report_version=pinned.get("report_version"),
    )
