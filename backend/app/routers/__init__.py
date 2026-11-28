"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import reschedule, resource

# 固定路径的路由（如 /voyage/{ref}/reschedule-status）必须排在
# /api/{module}/{entry_id} 动态路由之前，否则会被数字路径抢先匹配。
ROUTERS = [reschedule, resource]
