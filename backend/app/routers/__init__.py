"""业务路由汇总：通用资源路由按模块分派，确认回执与证据清册单独成组。

固定路径必须先注册：/api/{module} 会吞掉 /api/evidence-ledgers 之类的路径。
"""
from __future__ import annotations

from app.routers import evidence, resource

ROUTERS = [evidence, resource]
