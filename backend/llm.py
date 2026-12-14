"""Timed DeepSeek calls with contextual closure and bounded retry."""

import logging

import httpx
from openai import APIConnectionError, APIStatusError, OpenAI

from api_common import ApiError
from prompts import make

logger = logging.getLogger(__name__)
JOB_BUDGET = 920_000


class Budget:
    def __init__(self, quota):
        self.used = 0
        self.quota = quota

    def allocate(self, count):
        if self.used + count > JOB_BUDGET:
            raise ApiError(413, "JOB_TOKEN_LIMIT", "任务超过单次 AI 分析预算")
        self.quota.charge("llm_tokens", count)
        self.used += count


class LLM:
    def __init__(self, settings, proxy):
        self.settings, self.proxy = settings, proxy

    def chunks(self, ctx, budget, kind, data, language, *, question=None, max_tokens=1800, streaming=False):
        try:
            messages, estimate = make(kind, data, language, question)
        except ValueError:
            raise ApiError(413, "PROMPT_LIMIT", "此段视频资料超过模型输入上限") from None
        sent = False
        for attempt in range(2):
            ctx.check()
            budget.allocate(estimate + max_tokens)
            timeout = min(ctx.remaining(), 22)
            transport = httpx.Client(proxy=self.proxy, trust_env=False, timeout=httpx.Timeout(timeout, connect=5))
            try:
                with OpenAI(api_key=self.settings.deepseek_key, base_url="https://api.deepseek.com",
                            max_retries=0, timeout=timeout, http_client=transport) as client:
                    kwargs = {"model": self.settings.deepseek_model, "messages": messages, "temperature": 0.2,
                              "max_tokens": max_tokens, "stream": streaming}
                    if streaming:
                        kwargs["stream_options"] = {"include_usage": True}
                    response = client.chat.completions.create(**kwargs)
                    if not streaming:
                        ctx.check()
                        self._usage(kind, response.usage, estimate, max_tokens)
                        if not response.choices or not response.choices[0].message.content:
                            raise ApiError(502, "MODEL_EMPTY", "AI 未返回有效内容")
                        yield response.choices[0].message.content
                        return
                    with response as stream:
                        finish = False
                        for chunk in stream:
                            ctx.check()
                            if chunk.usage:
                                self._usage(kind, chunk.usage, estimate, max_tokens)
                            if not chunk.choices:
                                continue
                            choice = chunk.choices[0]
                            if choice.delta.content:
                                sent = True
                                yield choice.delta.content
                            if choice.finish_reason:
                                finish = choice.finish_reason in {"stop", "length"}
                        if not sent or not finish:
                            raise ApiError(502, "MODEL_INTERRUPTED", "AI 响应未正常结束")
                        if choice.finish_reason == "length":
                            ctx.emit("notice", {"code": "MODEL_LENGTH", "message": "已达模型输出上限，结果可能不完整"})
                        return
            except APIStatusError as exc:
                if not sent and attempt == 0 and exc.status_code in (429, 502, 503, 504):
                    retry = exc.response.headers.get("Retry-After", "")
                    ctx.sleep(min(5, int(retry)) if retry.isdigit() and len(retry) <= 3 else 1)
                    continue
                raise ApiError(502, "MODEL_UNAVAILABLE", "AI 服务暂不可用") from None
            except APIConnectionError as exc:
                # A new connection can retry; don't retry ambiguous read/stream interruptions.
                if not sent and attempt == 0 and isinstance(exc.__cause__, (httpx.ConnectTimeout, httpx.ConnectError)):
                    ctx.sleep(0.5)
                    continue
                raise ApiError(502, "MODEL_INTERRUPTED", "AI 请求超时或已中断") from None
            except httpx.TransportError:
                raise ApiError(502, "MODEL_INTERRUPTED", "AI 流已中断") from None
            finally:
                transport.close()

    @staticmethod
    def _usage(kind, usage, incoming, output):
        logger.info("AI 用量 kind=%s estimated_input=%s output_budget=%s input=%s output=%s",
                    kind, incoming, output, getattr(usage, "prompt_tokens", None),
                    getattr(usage, "completion_tokens", None))

    def complete(self, ctx, budget, kind, data, language, *, max_tokens=900):
        return "".join(self.chunks(ctx, budget, kind, data, language, max_tokens=max_tokens))
