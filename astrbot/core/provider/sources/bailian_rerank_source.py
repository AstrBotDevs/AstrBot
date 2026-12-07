import os
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from astrbot import logger
from astrbot.core.utils.http_ssl import build_tls_connector

from ..entities import ProviderType, RerankResult
from ..provider import RerankProvider
from ..register import register_provider_adapter


class BailianRerankError(Exception):
    """百炼重排序服务异常基类"""

    pass


class BailianAPIError(BailianRerankError):
    """百炼API返回错误"""

    pass


class BailianNetworkError(BailianRerankError):
    """百炼网络请求错误"""

    pass


@register_provider_adapter(
    "bailian_rerank", "阿里云百炼文本排序适配器", provider_type=ProviderType.RERANK
)
class BailianRerankProvider(RerankProvider):
    """阿里云百炼文本重排序适配器."""

    QWEN3_RERANK_MODEL = "qwen3-rerank"
    COMPATIBLE_API_PATH_SUFFIXES = (
        "/compatible-api/v1/reranks",
        "/compatible-mode/v1/reranks",
    )

    def __init__(self, provider_config: dict, provider_settings: dict) -> None:
        super().__init__(provider_config, provider_settings)
        self.provider_config = provider_config
        self.provider_settings = provider_settings

        # API配置
        self.api_key = provider_config.get("rerank_api_key") or os.getenv(
            "DASHSCOPE_API_KEY", ""
        )
        if not self.api_key:
            raise ValueError("阿里云百炼 API Key 不能为空。")

        self.model = provider_config.get("rerank_model", "qwen3-rerank")
        self.timeout = provider_config.get("timeout", 30)
        self.return_documents = provider_config.get("return_documents", False)
        self.instruct = provider_config.get("instruct", "")

        self.base_url = provider_config.get(
            "rerank_api_base",
            "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
        )

        # HTTP client headers (session is created lazily inside an event loop)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        self._client_headers = {**self.request_headers, **headers}
        self._terminated = False
        self.client: aiohttp.ClientSession | None = None

        # 设置模型名称
        self.set_model(self.model)

        logger.info(f"AstrBot 百炼 Rerank 初始化完成。模型: {self.model}")

    async def _get_client(self) -> aiohttp.ClientSession | None:
        if getattr(self, "_terminated", False) or not hasattr(self, "_client_headers"):
            return None
        if self.client is None or self.client.closed:
            self.client = aiohttp.ClientSession(
                headers=self._client_headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                connector=build_tls_connector(),
                trust_env=True,
            )
        return self.client

    def _uses_compatible_api(self) -> bool:
        base_url_path = urlsplit(self.base_url).path.rstrip("/")
        return base_url_path.endswith(self.COMPATIBLE_API_PATH_SUFFIXES)

    def _build_payload(
        self, query: str, documents: list[str], top_n: int | None
    ) -> dict:
        """构建请求载荷

        Args:
            query: 查询文本
            documents: 文档列表
            top_n: 返回前N个结果，如果为None则返回所有结果

        Returns:
            请求载荷字典
        """
        normalized_model = self.model.strip().lower()
        normalized_top_n = top_n if top_n is not None and top_n > 0 else None
        is_compatible_api = self._uses_compatible_api()

        if normalized_model == self.QWEN3_RERANK_MODEL and is_compatible_api:
            payload = {
                "model": self.model,
                "query": query,
                "documents": documents,
            }
            if normalized_top_n is not None:
                payload["top_n"] = normalized_top_n
            if self.instruct:
                payload["instruct"] = self.instruct
            if self.return_documents:
                logger.warning(
                    "qwen3-rerank does not support return_documents; "
                    "this option will be ignored."
                )
            return payload

        payload_input = {"query": query, "documents": documents}
        params = {
            k: v
            for k, v in [
                ("top_n", normalized_top_n),
                ("return_documents", True if self.return_documents else None),
                (
                    "instruct",
                    self.instruct
                    if self.instruct and normalized_model == self.QWEN3_RERANK_MODEL
                    else None,
                ),
            ]
            if v is not None
        }

        base: dict[str, Any] = {"model": self.model, "input": payload_input}
        if params:
            base["parameters"] = params

        return base

    def _parse_results(self, data: dict) -> list[RerankResult]:
        """解析API响应结果

        Args:
            data: API响应数据

        Returns:
            重排序结果列表

        Raises:
            BailianAPIError: API返回错误
            KeyError: 结果缺少必要字段
        """
        is_compatible_api = self._uses_compatible_api()

        if is_compatible_api:
            code = data.get("code")
            if code:
                raise BailianAPIError(
                    f"百炼 API 错误: {code} – {data.get('message', '')}"
                )
            results = data.get("results", [])
        else:
            code = data.get("code", "200")
            if code != "200":
                raise BailianAPIError(
                    f"百炼 API 错误: {code} – {data.get('message', '')}"
                )
            results = data.get("output", {}).get("results", [])

        if not results:
            logger.warning(f"百炼 Rerank 返回空结果: {data}")
            return []

        # 转换为RerankResult对象，使用.get()避免KeyError
        rerank_results = []
        for idx, result in enumerate(results):
            try:
                index = result.get("index", idx)
                relevance_score = result.get("relevance_score", 0.0)

                if relevance_score is None:
                    logger.warning(f"结果 {idx} 缺少 relevance_score，使用默认值 0.0")
                    relevance_score = 0.0

                rerank_result = RerankResult(
                    index=index, relevance_score=relevance_score
                )
                rerank_results.append(rerank_result)
            except Exception as e:
                logger.warning(f"解析结果 {idx} 时出错: {e}, result={result}")
                continue

        return rerank_results

    def _log_usage(self, data: dict) -> None:
        """记录使用量信息

        Args:
            data: API响应数据
        """
        tokens = data.get("usage", {}).get("total_tokens", 0)
        if tokens > 0:
            logger.debug(f"百炼 Rerank 消耗 Token: {tokens}")

    async def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int | None = None,
    ) -> list[RerankResult]:
        """
        对文档进行重排序

        Args:
            query: 查询文本
            documents: 待排序的文档列表
            top_n: 返回前N个结果，如果为None则使用配置中的默认值

        Returns:
            重排序结果列表
        """
        if getattr(self, "_terminated", False):
            logger.error("百炼 Rerank 客户端会话已关闭，返回空结果")
            return []

        client = self.client or await self._get_client()
        if not client or client.closed:
            logger.error("百炼 Rerank 客户端会话已关闭，返回空结果")
            return []

        if not documents:
            logger.warning("文档列表为空，返回空结果")
            return []

        if not query.strip():
            logger.warning("查询文本为空，返回空结果")
            return []

        # 检查限制
        if len(documents) > 500:
            logger.warning(
                f"文档数量({len(documents)})超过限制(500)，将截断前500个文档"
            )
            documents = documents[:500]

        try:
            # 构建请求载荷，如果top_n为None则返回所有重排序结果
            payload = self._build_payload(query, documents, top_n)

            logger.debug(
                f"百炼 Rerank 请求: query='{query[:50]}...', 文档数量={len(documents)}"
            )

            # 发送请求
            async with client.post(self.base_url, json=payload) as response:
                response.raise_for_status()
                response_data = await response.json()

                # 解析结果并记录使用量
                results = self._parse_results(response_data)
                self._log_usage(response_data)

                logger.debug(f"百炼 Rerank 成功返回 {len(results)} 个结果")

                return results

        except aiohttp.ClientError as e:
            error_msg = f"网络请求失败: {e}"
            logger.error(f"百炼 Rerank 网络请求失败: {e}")
            raise BailianNetworkError(error_msg) from e
        except BailianRerankError:
            raise
        except Exception as e:
            error_msg = f"重排序失败: {e}"
            logger.error(f"百炼 Rerank 处理失败: {e}")
            raise BailianRerankError(error_msg) from e

    async def terminate(self) -> None:
        """Close the HTTP client session."""
        self._terminated = True
        if self.client:
            logger.info("关闭 百炼 Rerank 客户端会话")
            try:
                if not self.client.closed:
                    await self.client.close()
            except Exception as e:
                logger.error(f"关闭 百炼 Rerank 客户端时出错: {e}")
            finally:
                self.client = None
