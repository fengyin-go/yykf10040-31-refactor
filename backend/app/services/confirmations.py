"""确认事务：一次确认请求的记录定位、领域否决、状态归并和答复生成。

工序验收和竣工移交原先各写了一遍确认流程，这里把四件事拆成可替换的步骤：

* 记录定位 ``locate``：确认对象是否仍然存在；
* 领域否决 ``domain_veto``：由各业务服务判断本次能否确认，并可补写关联数据；
* 状态归并 ``merge``：统一写入目标状态、待办和异常标记，并推进证据版本；
* 答复生成 ``reply``：沿用原有「{业务对象}已{动作}」业务回执。

事务本身还负责两件横切的事：

* 幂等回执：同一对象、同一动作、同一请求号只办理一次。提交后丢回包时重进
  原请求会直接重放回执；请求号被复用到另一条无关联记录时按新办理处理。
* 多模块原子提交：状态、回执、证据版本和移交待办要么全部生效，要么全部
  回滚，不会留下半办理的记录。
"""
from __future__ import annotations

import copy
from typing import Any

from app.services import evidence_store as evidence
from app.store import store


class ConfirmationTransaction:
    """把一次确认动作放进同一个事务里办理。"""

    def __init__(self, service):
        self.service = service

    # ---- 四步确认流程 ---------------------------------------------------
    def locate(self, entry_id: int) -> tuple[dict[str, Any] | None, str | None]:
        """记录定位：确认对象必须仍然存在。"""
        entry = store.find(self.service.MODULE, entry_id)
        if entry is None:
            return None, f"{self.service.ENTITY} {entry_id} 不存在或已归档"
        return entry, None

    def resolve(self, action: str) -> tuple[str | None, str | None]:
        """动作解析：原按钮动作映射到目标状态；领域动作不直接改状态。"""
        if action in self.service.ACTION_RULES:
            return self.service.ACTION_RULES[action], None
        if action in self.service.DOMAIN_ACTIONS:
            return None, None
        return None, f"动作「{action}」不属于{self.service.MODULE}可执行范围"

    def domain_veto(
        self, entry: dict[str, Any], action: str, payload: dict[str, Any]
    ) -> tuple[bool, str]:
        """领域否决：由业务服务决定是否放行。"""
        return self.service.domain_veto(entry, action, payload)

    def merge(self, entry: dict[str, Any], action: str, target: str) -> None:
        """状态归并：状态、待办、异常一起落，状态变化时推进证据版本。"""
        before = entry.get("status")
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.service.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.service.NEGATIVE_ACTIONS
        if before != target:
            self.service.on_status_changed(entry, before, target)

    def reply(self, action: str, entry: dict[str, Any]) -> str:
        """答复生成：默认沿用原业务回执。"""
        return self.service.reply_for(action, entry)

    # ---- 事务编排 -------------------------------------------------------
    def execute(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        payload = dict(payload or {})
        request_id = str(payload.get("request_id") or "").strip() or None
        modules = (self.service.MODULE, *evidence.INTERNAL_MODULES)

        with store.transaction(*modules) as tx:
            if request_id:
                replayed = self._replay(entry_id, action, request_id)
                if replayed is not None:
                    return replayed

            entry, failure = self.locate(entry_id)
            if failure:
                return None, failure

            target, failure = self.resolve(action)
            if failure:
                return None, failure

            allowed, message = self.domain_veto(entry, action, payload)
            if not allowed:
                return None, message

            before = entry.get("status")
            if target is not None:
                self.merge(entry, action, target)

            message = self.reply(action, entry)
            receipt: dict[str, Any] = {
                "module": self.service.MODULE,
                "entry_id": int(entry_id),
                "action": action,
                "status_before": before,
                "status_after": entry.get("status"),
                "message": message,
                "evidence": copy.deepcopy(
                    self.service.evidence_for(entry, action, payload)
                ),
                "created_at": evidence.utcnow(),
            }
            receipt.update(self.service.receipt_extras(entry, action, payload))
            self.service.after_apply(entry, action, payload, receipt)

            receipt["status_after"] = entry.get("status")
            receipt["entry_after"] = copy.deepcopy(entry)
            receipt["request_id"] = request_id
            self._store_receipt(receipt)
            tx.commit()
            return entry, message

    # ---- 回执与重放 -----------------------------------------------------
    def _replay(
        self, entry_id: int, action: str, request_id: str
    ) -> tuple[dict[str, Any], str] | None:
        receipt = evidence.find_receipt(
            self.service.MODULE, entry_id, action, request_id
        )
        if receipt is None:
            return None
        return (
            copy.deepcopy(receipt.get("entry_after") or {}),
            str(receipt.get("message", "")),
        )

    @staticmethod
    def _store_receipt(receipt: dict[str, Any]) -> None:
        rows = store.rows(evidence.RECEIPTS)
        stored = copy.deepcopy(receipt)
        stored["id"] = evidence.next_id(rows)
        rows.append(stored)


def confirmation_query(
    module: str | None = None,
    entry_id: int | None = None,
    request_id: str | None = None,
) -> list[dict[str, Any]]:
    """按对象或请求号查询确认回执，供「核对真实有无办理」使用。"""
    return [
        copy.deepcopy(row)
        for row in evidence.receipts_for(module, entry_id, request_id)
    ]
