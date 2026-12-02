"""Durable module records; a write transaction holds its snapshots through validation.

A transaction may span several modules (for example a confirmation that also
records a receipt and updates the handover evidence todo).  ``rows`` always
serves the staged copy for every module inside the transaction, so the domain
code never observes a half-applied write.
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

# 事务内部使用的存储模块，不出现在业务导航和运营概览里。
INTERNAL_MODULES = ("_confirmations", "_versions", "_ledgers", "_evidence_todos")


class _Draft:
    """事务草稿：只有显式 ``commit()`` 才把改动落库。"""

    __slots__ = ("records", "committed")

    def __init__(self, records):
        self.records = records
        self.committed = False

    def commit(self):
        self.committed = True

    def __getitem__(self, module):
        return self.records[module]


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def transaction(self, *modules):
        """A single write transaction over one or more modules.

        Yields an object whose ``commit()`` marks the staged writes as final.
        Only a committed transaction is persisted; any exception, or a block
        that returns without committing, rolls all modules back together.
        That keeps multi-module confirmations atomic even when the caller
        bails out early (for example a domain veto after partial staging)
        and makes a request that is interrupted before submit leave no trace.
        """
        staged = list(dict.fromkeys(module for module in modules if module))
        if not staged:
            yield _Draft({})
            return
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            records = {module: self.read(db, module) for module in staged}
            draft = _Draft(records)
            token = self.active.set((db, records))
            try:
                yield draft
                if draft.committed:
                    for module in staged:
                        db.execute(
                            "INSERT INTO modules(name, records) VALUES (?,?) "
                            "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                            (module, json.dumps(records[module], ensure_ascii=False)),
                        )
                    db.execute("COMMIT")
                else:
                    db.execute("ROLLBACK")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            finally:
                self.active.reset(token)

    @contextmanager
    def edit(self, module):
        """单模块写事务：块正常结束即提交。"""
        with self.transaction(module) as draft:
            yield draft.records[module]
            draft.commit()

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(
            name for name in SEED_ROWS if name not in INTERNAL_MODULES
        )

    def rows(self, module):
        active = self.active.get()
        if active:
            db, records = active
            if module in records:
                return records[module]
            return self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                if key in INTERNAL_MODULES:
                    continue
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
