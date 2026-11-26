"""公共文字/视觉 LLM 客户端；统一 OpenAI 兼容及 Anthropic 请求。"""
from __future__ import annotations

import base64
import asyncio
import json
from typing import Any
import httpx
from app.config import settings
from app.exceptions import AppError

# (来源标记, 媒体类型, 编码图片字节)，不接受远程图片 URL。
ImageInput = tuple[str, str, bytes]


class LLMClient:
    """默认使用文字配置；视觉调用方显式传入独立配置。"""

    def __init__(self, *, api_key: str | None = None, api_base: str | None = None,
                 model: str | None = None, provider: str | None = None) -> None:
        self._api_key = settings.AI_API_KEY if api_key is None else api_key
        self._api_base = (settings.AI_API_BASE if api_base is None else api_base).rstrip('/')
        self._model = settings.AI_MODEL if model is None else model
        self._provider = settings.AI_PROVIDER if provider is None else provider
        self._requests = 0
        self._usage_responses = 0
        self._input_tokens = 0
        self._output_tokens = 0

    @property
    def usage_summary(self) -> dict:
        """Only numeric upstream counters; absent usage is unknown, never zero cost."""
        known = self._usage_responses > 0
        return {'requests':self._requests,'responses_with_usage':self._usage_responses,
                'input_tokens':self._input_tokens if known else None,
                'output_tokens':self._output_tokens if known else None,
                'complete':self._requests>0 and self._usage_responses==self._requests}

    def _collect_usage(self, payload: dict) -> None:
        usage = payload.get('usage')
        if not isinstance(usage,dict):
            return
        incoming = usage.get('prompt_tokens') if self._provider=='openai' else usage.get('input_tokens')
        outgoing = usage.get('completion_tokens') if self._provider=='openai' else usage.get('output_tokens')
        if type(incoming) is int and type(outgoing) is int and incoming>=0 and outgoing>=0:
            self._usage_responses += 1
            self._input_tokens += incoming
            self._output_tokens += outgoing

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def _endpoint(self, path: str) -> str:
        base = self._api_base[:-3] if self._api_base.endswith('/v1') else self._api_base
        return f'{base}/v1/{path}'

    async def embeddings(self, texts: list[str], *, dimensions: int, timeout: float = 5.0) -> list[list[float]]:
        """Strict indexed vectors; bound transport size and redact all errors."""
        from app.services.embedding_vectors import valid_vector
        if (self._provider != 'openai' or not self.available or not self._model or
                not 1 <= len(texts) <= 64 or any(not isinstance(text, str) or not text.strip() or len(text) > 2000 for text in texts)
                or sum(map(len, texts)) > 16000 or type(dimensions) is not int or not 1 <= dimensions <= 4096):
            raise LLMError('嵌入请求配置或预算无效')
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate response key')
                result[key] = value
            return result
        try:
            async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream('POST', self._endpoint('embeddings'),
                        headers={'Authorization': f'Bearer {self._api_key}'},
                        json={'model': self._model, 'input': texts, 'encoding_format': 'float'}) as response:
                    self._requests += 1
                    if response.status_code != 200:
                        raise LLMError('嵌入服务请求失败')
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > 4 * 1024 * 1024:
                            raise ValueError('response budget')
                        raw.extend(chunk)
            payload = json.loads(raw, object_pairs_hook=unique_object)
            data = payload['data']
            if not isinstance(data, list) or len(data) != len(texts):
                raise ValueError('response count')
            vectors = {}
            for item in data:
                index = item['index']
                if type(index) is not int or not 0 <= index < len(texts) or index in vectors:
                    raise ValueError('response index')
                vectors[index] = valid_vector(item['embedding'], dimensions)
            return [vectors[index] for index in range(len(texts))]
        except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, ValueError, RecursionError, OverflowError, TimeoutError):
            raise LLMError('嵌入响应无效或连接失败') from None

    async def chat(self, prompt: str, system_prompt: str = '', *,
                   max_tokens: int = 4096, temperature: float = 0.0,
                   timeout: float = 60.0, images: list[ImageInput] | None = None,
                   extra_body: dict[str, Any] | None = None) -> str:
        """只返回可用文本；错误不回显响应体、密钥或用户文档。"""
        if self._provider not in ('openai', 'anthropic', 'dashscope'):
            raise LLMError('不支持的 AI 接口类型')
        images = images or []
        if (len(images) > 8 or sum(len(item[2]) for item in images) > 8*1024*1024
                or any(mime not in ('image/png', 'image/jpeg', 'image/webp', 'image/gif')
                       or not data or len(data) > 2*1024*1024 for _, mime, data in images)):
            raise LLMError('视觉图片格式或请求大小超过限制')
        content: str | list[dict[str, Any]] = prompt
        if images:
            content = []
            for label, mime, data in images:
                encoded = base64.b64encode(data).decode('ascii')
                content.append({'text':label} if self._provider=='dashscope' else {'type':'text', 'text':label})
                if self._provider == 'dashscope':
                    content.append({'image':f'data:{mime};base64,{encoded}'})
                elif self._provider == 'anthropic':
                    content.append({'type':'image', 'source':{
                        'type':'base64', 'media_type':mime, 'data':encoded}})
                else:
                    content.append({'type':'image_url', 'image_url':{
                        'url':f'data:{mime};base64,{encoded}', 'detail':'high'}})
            content.append({'text':prompt} if self._provider=='dashscope' else {'type':'text', 'text':prompt})
        body: dict[str, Any] = {
            'model':self._model, 'max_tokens':max_tokens, 'temperature':temperature,
            'messages':[{'role':'user', 'content':content}],
        }
        if extra_body:
            # 调用方显式附加的请求字段（例如 dashscope 的 enable_thinking=False）：
            # 只补缺，不覆盖本客户端已经算好的 messages/model 等关键字段。
            for key, value in extra_body.items():
                body.setdefault(key, value)
        if self._provider == 'dashscope':
            suffix = '/services/aigc/multimodal-generation/generation'
            base = self._api_base.rstrip('/')
            url = base if base.endswith(suffix) else base+suffix
            messages = [{'role':'user', 'content':content if isinstance(content,list) else [{'text':content}]}]
            if system_prompt:
                messages.insert(0, {'role':'system', 'content':[{'text':system_prompt}]})
            body = {'model':self._model, 'input':{'messages':messages},
                    'parameters':{'max_tokens':max_tokens, 'temperature':temperature, 'result_format':'message'}}
            if self._model.startswith('qwen3.8-'):
                # 千问3.8同时限制思考与最终回复，避免不受限的推理输出。
                body['parameters'].pop('max_tokens')
                body['parameters']['max_completion_tokens'] = max_tokens
                if images:
                    # 逐题转录不需要默认xhigh的长推理；文字调用保留原默认值。
                    body['parameters']['reasoning_effort'] = 'low'
            headers = {'Authorization':f'Bearer {self._api_key}'}
        elif self._provider == 'anthropic':
            url = self._endpoint('messages')
            headers = {'x-api-key':self._api_key, 'anthropic-version':'2023-06-01'}
            if system_prompt:
                body['system'] = system_prompt
        else:
            url = self._endpoint('chat/completions')
            headers = {'Authorization':f'Bearer {self._api_key}'}
            if system_prompt:
                body['messages'].insert(0, {'role':'system', 'content':system_prompt})
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                self._requests += 1
                resp = await client.post(url, headers=headers, json=body)
        except (httpx.HTTPError, httpx.InvalidURL):
            raise LLMError('AI 连接失败或请求超时') from None
        if resp.status_code != 200:
            raise LLMError(f'AI 请求失败 ({resp.status_code})')
        try:
            payload = resp.json()
            self._collect_usage(payload)
            if self._provider == 'dashscope':
                if payload.get('code'):
                    raise ValueError('upstream business error')
                choice = payload['output']['choices'][0]
                if choice.get('finish_reason') not in (None, 'stop'):
                    raise ValueError('incomplete response')
                parts = choice['message']['content']
                reply = parts if isinstance(parts,str) else '\n'.join(part['text'] for part in parts if 'text' in part)
            elif self._provider == 'anthropic':
                if payload.get('stop_reason') not in (None, 'end_turn', 'stop_sequence'):
                    raise ValueError('incomplete response')
                reply = '\n'.join(item['text'] for item in payload['content'] if item.get('type')=='text')
            else:
                choice = payload['choices'][0]
                if choice.get('finish_reason') not in (None, 'stop'):
                    raise ValueError('incomplete response')
                reply = choice['message']['content']
            if not isinstance(reply, str) or not reply.strip():
                raise ValueError('empty reply')
            return reply
        except (KeyError, IndexError, ValueError, TypeError, AttributeError, RecursionError):
            raise LLMError('AI 响应格式异常或为空') from None


class LLMError(AppError):
    status_code = 502


llm_client = LLMClient()
