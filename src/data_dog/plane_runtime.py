"""Process-wide resolver and gateway shared by the API and collectors."""
from __future__ import annotations

from typing import Any

from . import settings
from .alerting.saas import SaaSTestAdapter
from .data_plane.candidate_shared import SharedCandidateBuilder
from .data_plane.gateway import TelemetryGateway
from .data_plane.p2_demo import _detector_config
from .data_plane.pipeline import DataPlane, build_demo_resolver
from .state import get_state_store


class ServiceState:
    """进程内状态：构建一次解析器/绑定/网关，复用到每个请求。

    - resolver/绑定是无状态只读的，构建一次即可。
    - **gateway 必须跨请求共享**：它的令牌桶是限流状态的载体（§16.3）。若每个
      请求新建 gateway，桶会随请求生灭、永远满桶，跨请求限流形同虚设。
    - 每个请求仍新建一个 DataPlane：候选合并器(CandidateBuilder)与窗口缓冲都是
      有状态累积器，跨请求复用会导致候选无限增长且把不同时间的命中错误合并，
      因此按请求隔离（见 docs/delivery.md 的说明）。DataPlane 通过注入共享
      gateway 获得跨请求限流，同时保持自身的窗口/合并器隔离。
    """

    def __init__(self) -> None:
        self.resolver = None
        self.build_error: str | None = None
        self.request_count = 0
        self.rejected_requests = 0
        # 跨请求共享的接入网关（限流状态所在）
        self.gateway = TelemetryGateway(
            rate_per_sec=settings.rate_per_sec(),
            burst=settings.rate_burst(),
        )
        # P3 上报的投递目标（本地测试 SaaS）。进程级共享：其幂等去重表
        # (`_seen`) 跨请求有效，重复投递同一 (key, revision) 只产生一次外部
        # 效果。事件/outbox 的**持久真相**在 DB，这里只是投递端。
        self.saas_adapter = SaaSTestAdapter()
        # 水位线（G2）：开启时**进程级共享**——流式长驻 plane 让所有消息推进同一条
        # 水位线，而不是每请求/每 flush 重置。关闭时为 None（旧行为，零回归）。
        self.watermark: Any = None
        if settings.watermark_enabled():
            from .data_plane.watermark import Watermark
            self.watermark = Watermark(
                allowed_lateness_s=settings.allowed_lateness_s())
        try:
            self.resolver = build_demo_resolver(_detector_config())
        except Exception as e:            # 缺厂商文档/依赖时不致命，降级为不可用
            self.build_error = f"{type(e).__name__}: {e}"

    def new_plane(self) -> DataPlane | None:
        if self.resolver is None:
            return None
        # 候选构建器走**共享后端**：跨副本/跨请求一致地归并同一设备的命中。
        # 单副本（memory 后端）行为等价；多副本（PG/Redis）才真正共享。
        # 每次请求新建实例，但分组状态在共享存储里，故跨请求仍能正确合并。
        builder = SharedCandidateBuilder(state_store=get_state_store(),
                                         watermark=self.watermark)
        return DataPlane(self.resolver, gateway=self.gateway, builder=builder,
                         watermark=self.watermark)


_state = ServiceState()
