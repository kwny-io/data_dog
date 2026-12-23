"""HTTP 端点按域拆分（原先全部内联在 create_app 里）。"""
from __future__ import annotations

from .audit import router as audit_router
from .changes import router as changes_router
from .feedback import router as feedback_router
from .fleet import router as fleet_router
from .fleet_benchmarks import router as fleet_benchmarks_router
from .fleet_cases import router as fleet_cases_router
from .fleet_evaluation import router as fleet_evaluation_router
from .fleet_lifecycle import router as fleet_lifecycle_router
from .fleet_monitor import router as fleet_monitor_router
from .fleet_operations import router as fleet_operations_router
from .fleet_planning import router as fleet_planning_router
from .fleet_prognostics import router as fleet_prognostics_router
from .fleet_response import router as fleet_response_router
from .fleet_setup import router as fleet_setup_router
from .forecast import router as forecast_router
from .health import router as health_router
from .investigations import router as investigations_router
from .keys import router as keys_router
from .knowledge import router as knowledge_router
from .notify import router as notify_router
from .operators import router as operators_router
from .queries import router as queries_router
from .state import router as state_router
from .telemetry import router as telemetry_router
from .tenant import router as tenant_router


def all_routers() -> list:
    """按域聚合的路由表；路径互不重叠，故创建顺序不影响匹配。"""
    return [health_router, state_router, telemetry_router, queries_router, investigations_router,
            feedback_router, fleet_router, fleet_setup_router, fleet_monitor_router,
            fleet_lifecycle_router, fleet_evaluation_router, fleet_prognostics_router,
            fleet_response_router, fleet_benchmarks_router, fleet_operations_router,
            fleet_planning_router, fleet_cases_router,
            knowledge_router, changes_router, operators_router,
            forecast_router, notify_router, audit_router, keys_router, tenant_router]
