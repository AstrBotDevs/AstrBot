from astrbot.core.star import Context, Star, StarTools
from astrbot.core.star.config import *
from astrbot.core.star.plugin_service import ServiceUnavailableError
from astrbot.core.star.register import (
    register_star as register,  # 注册插件（Star）
)
from astrbot.core.star.service_contract import (
    ServiceRequirement,
    requires_services,
    service_contract,
)

__all__ = [
    "Context",
    "ServiceRequirement",
    "ServiceUnavailableError",
    "Star",
    "StarTools",
    "register",
    "requires_services",
    "service_contract",
]
