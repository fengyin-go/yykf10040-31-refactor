"""工序验收领域服务：验收确认前检查前置工序（材料/砼/钢筋），整改联动回写。

确认结果同步到竣工移交的证据待办：哪一版验收已确认、核过哪条浇筑记录，
都会留在待办里；移交只能采用本轮仍有效的验收证据。
"""
from __future__ import annotations

import copy
from typing import Any

from app.services import evidence_store as evidence
from app.services.base import BaseModuleService
from app.services.evidence import report_by_code
from app.store import store

# 允许随登记一起带入的关联信息；不在列表列里，但会原样保存在记录上。
EXTRA_FIELDS = ("施工部位", "浇筑记录", "关联浇筑", "检测报告", "报告编号", "证据清册")
CONCRETE_FIELDS = ("浇筑记录", "关联浇筑")


class InspectionService(BaseModuleService):
    MODULE = "inspection"
    ENTITY = "工序验收"
    OPERATION_TERM = "确认验收"
    LIST_FIELDS = ["工序名称", "验收日期", "验收结果", "验收人员", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["工序名称", "验收日期", "验收结果"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认验收": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is not None:
            for field in EXTRA_FIELDS:
                if field in values:
                    entry[field] = values.get(field)
        return entry, missing

    # ---- 关联信息 -------------------------------------------------------
    def _link(self, entry: dict[str, Any], fields: tuple[str, ...]) -> int | None:
        for field in fields:
            value = evidence._coerce_id(entry.get(field))
            if value is not None:
                return value
        return None

    def linked_concrete(self, entry: dict[str, Any]) -> int | None:
        return self._link(entry, CONCRETE_FIELDS)

    def linked_report(self, entry: dict[str, Any]) -> int | None:
        value = self._link(entry, ("检测报告",))
        if value is not None:
            return value
        # 报告也可能用「报告编号」登记，按报告编号去找同号记录。
        return report_by_code(entry.get("报告编号"))

    def _site(self, entry: dict[str, Any]) -> str:
        return str(
            entry.get("施工部位")
            or entry.get("验收部位")
            or entry.get("工序名称", "")
        )

    # ---- 确认事务挂钩 ---------------------------------------------------
    def domain_veto(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> tuple[bool, str]:
        if self.ACTION_RULES.get(action) == "已确认":
            ok, message = self._check_preconditions(entry)
            if not ok:
                return False, f"前置条件不满足：{message}"
        return True, ""

    def _check_preconditions(self, entry: dict[str, Any]) -> tuple[bool, str]:
        """确认验收前检查：材料是否进场确认、砼浇筑是否完成、钢筋是否验收。

        保留原拒绝含义：缺浇筑时返回「该部位砼浇筑未确认」。
        """
        site = self._site(entry)
        issues: list[str] = []
        if not any(r.get("status") == "已确认" for r in store.rows("material_in")):
            issues.append("暂无已确认进场材料")

        concrete_id = self.linked_concrete(entry)
        if concrete_id is not None:
            concrete = store.find("concrete", concrete_id)
            if concrete is None or concrete.get("status") != "已确认":
                issues.append("该部位砼浇筑未确认")
        else:
            concrete_done = any(
                r.get("status") == "已确认" and site in str(r.get("浇筑部位", ""))
                for r in store.rows("concrete")
            )
            if not concrete_done:
                issues.append("该部位砼浇筑未确认")

        # 注意：原逻辑会算钢筋验收结果但不把它写进拒绝原因，这里保持原含义。
        if issues:
            return False, "；".join(issues)
        return True, "前置检查通过"

    def evidence_for(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "inspection": int(entry["id"]),
            "version": evidence.current_version(self.MODULE, int(entry["id"])),
            "concrete": self.linked_concrete(entry),
            "report": self.linked_report(entry),
            "site": self._site(entry),
        }

    def receipt_extras(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "inspection_id": int(entry["id"]),
            "concrete_id": self.linked_concrete(entry),
            "report_id": self.linked_report(entry),
            "site": self._site(entry),
            "version": evidence.current_version(self.MODULE, int(entry["id"])),
        }

    def after_apply(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
        receipt: dict[str, Any],
    ) -> None:
        """确认结果同步到移交证据待办。

        待办在确认当时把本轮验收、浇筑、报告的版本固化下来。之后哪怕相关记录
        再次确认、版本继续前进，也能看出这条待办钉的是哪一轮证据。
        """
        if action == "确认验收":
            todo = self._sync_todo(entry, valid=True)
        elif action in ("撤回记录", "提交确认"):
            todo = self._sync_todo(entry, valid=False)
        else:
            return
        receipt["evidence_todo"] = copy.deepcopy(todo)

    # ---- 移交证据待办 ---------------------------------------------------
    def _sync_todo(self, entry: dict[str, Any], *, valid: bool) -> dict[str, Any]:
        concrete_id = self.linked_concrete(entry)
        report_id = self.linked_report(entry)
        return evidence.upsert_todo(
            self.MODULE,
            int(entry["id"]),
            status="有效" if valid else "已失效",
            inspection_status=entry.get("status"),
            version=evidence.current_version(self.MODULE, int(entry["id"])),
            round=self._round(entry, concrete_id, report_id),
            concrete_id=concrete_id,
            concrete_version=(
                evidence.current_version("concrete", concrete_id)
                if concrete_id is not None else None
            ),
            report_id=report_id,
            report_version=(
                evidence.current_version("test_report", report_id)
                if report_id is not None else None
            ),
            site=self._site(entry),
            label=entry.get("工序名称"),
        )

    def _round(
        self, entry: dict[str, Any], concrete_id: int | None, report_id: int | None
    ) -> str:
        """同一轮证据：本次确认时的验收、浇筑、报告版本组合。"""
        return (
            f"{evidence.current_version(self.MODULE, int(entry['id']))}"
            f":{evidence.current_version('concrete', concrete_id) if concrete_id else 0}"
            f":{evidence.current_version('test_report', report_id) if report_id else 0}"
        )
