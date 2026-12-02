"""模块服务基类：共享查询、登记、动作和统计骨架，业务差异留在各模块文件。

确认类动作统一交给 ``ConfirmationTransaction``：记录定位、领域否决、状态归并
和答复生成分步执行。模块只需按需覆盖挂钩方法。

``ACTION_HOLD`` 保留给通用的「同名记录已存在则拒绝」场景；工序验收和竣工移交
的确认各有自己的领域否决，不再使用它。
"""
from __future__ import annotations

from typing import Any

from app.services import evidence_store as evidence
from app.services.confirmations import ConfirmationTransaction
from app.store import store


class BaseModuleService:
    MODULE = ""
    ENTITY = ""
    LIST_FIELDS: list[str] = []
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
    # 领域内部动作（不经过通用资源路由，例如清册签收）。
    DOMAIN_ACTIONS: dict[str, str] = {}
    ACTION_HOLD = None

    # ---- 确认事务挂钩（默认实现保持原行为） ------------------------------
    def domain_veto(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> tuple[bool, str]:
        """领域否决：默认放行。需要前置检查的模块覆盖这里。"""
        hold = self.ACTION_HOLD
        if hold and action == hold["action"]:
            field = hold["match_field"]
            if not entry.get(field):
                return False, f"缺少{field}，无法核验"
            if any(
                row.get(field) == entry[field] and row["status"] == hold["source_status"]
                for row in store.rows(hold["source"])
            ):
                return False, hold["message"]
        return True, ""

    def evidence_for(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """回执里的证据快照。"""
        return {}

    def receipt_extras(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """回执里的业务附加字段。"""
        return {}

    def after_apply(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
        receipt: dict[str, Any],
    ) -> None:
        """确认落库后的联动（例如同步移交证据待办）。"""
        return None

    def on_status_changed(
        self, entry: dict[str, Any], before: str, after: str
    ) -> None:
        """状态真正变化时推进证据版本：旧清册从此不再代表当前证据。"""
        evidence.bump_version(self.MODULE, int(entry["id"]))

    def reply_for(self, action: str, entry: dict[str, Any]) -> str:
        """沿用原业务回执文案。"""
        return f"{self.ENTITY}已{action}"

    def transaction_modules(self) -> tuple[str, ...]:
        return evidence.INTERNAL_MODULES

    # ---- 动作 -----------------------------------------------------------
    def run_action(
        self, entry_id: int, action: str, payload: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """确认类动作走统一确认事务；其余模块保留各自的办理逻辑。"""
        action = (action or "").strip()
        if type(self)._run_action is not BaseModuleService._run_action:
            with store.edit(self.MODULE):
                return self._run_action(entry_id, action)
        return ConfirmationTransaction(self).execute(entry_id, action, payload)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """默认办理入口；被覆盖时表示该模块有独立的领域流程。"""
        raise NotImplementedError

    # ---- 查询、登记、统计 ------------------------------------------------
    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return store.find(self.MODULE, entry_id)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def domain_snapshot(self) -> dict[str, Any]:
        """返回本模块的状态统计与业务对象，供其他模块读取。"""
        rows = store.rows(self.MODULE)
        by_status = {
            status: sum(1 for row in rows if row.get("status") == status)
            for status in self.STATUS_ORDER
        }
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": f"{self.ENTITY}状态记录",
            "count": len(rows),
            "by_status": by_status,
            "abnormal": sum(1 for row in rows if row.get("abnormal")),
        }
