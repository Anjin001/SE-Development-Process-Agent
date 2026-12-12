"""模型供应商适配。

凭证、模型名和本地路径留在执行端，不进入 WorkerResult。
真实链路走 OpenAI 兼容接口；离线场景由 Worker 的模拟链路完成，不经过这里。
"""
from .limits import MODEL_TIMEOUT_SECONDS
from .request_metrics import open_observed

import json
import os
import socket
import ssl
from ipaddress import ip_address
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException
from urllib.parse import urlsplit


def open_model_request(request, *, timeout, default_open):
    host = urlsplit(request.full_url).hostname
    try:
        loopback = bool(host and ip_address(host).is_loopback)
    except ValueError:
        loopback = host == "localhost"
    if loopback:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return open_observed(opener.open, request, timeout)
    return open_observed(default_open, request, timeout)


def model_connection_issue(error):
    reason = getattr(error, "reason", error)
    if isinstance(reason, PermissionError):
        return "本机阻止了工作台访问外网（连接权限受限）。请检查当前进程的联网权限。"
    if isinstance(reason, socket.gaierror):
        return "无法解析 API 地址的域名。请检查域名、DNS 或代理设置。"
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "API 服务的 TLS 证书无法验证。请检查系统时间或代理证书。"
    return None


class ProviderError(RuntimeError):
    """供应商调用失败。Worker 转成 EXECUTION_FAILED。"""


class ProviderConnectionError(ProviderError):
    """连接中断，可在当前文件调用内重试。"""


class ProviderConfigurationError(ProviderError):
    """Credentials, endpoint or model must change before generation can proceed."""


class ProviderOutputError(ProviderError):
    """A completed request had missing or truncated file content."""

    def __init__(self, message, finish_reason, max_tokens, usage):
        super().__init__(message)
        self.finish_reason = finish_reason if finish_reason in ("length","stop","content_filter","tool_calls") else None
        self.max_tokens = max_tokens
        self.usage = usage


class ProviderTimeout(ProviderError):
    """调用超时。Worker 转成 WORKER_TIMEOUT。"""


@dataclass
class LLMResult:
    """一次模型调用的结果与用量。"""

    text: str
    input_tokens: int
    output_tokens: int

    @property
    def usage(self):
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


def estimate_tokens(text):
    """粗略估算 token 数，中英混排按 4 个字符 1 个 token。"""
    return max(1, len(text) // 4)


class Provider:
    name = "base"

    def complete(self, model, prompt, system=None, max_output_tokens=None):
        raise NotImplementedError


class OpenAICompatibleProvider(Provider):
    """/chat/completions 接口，兼容 OpenAI 与自建网关。"""

    name = "openai_compatible"

    def __init__(self, base_url=None, api_key_env="SE_AGENT_API_KEY", timeout=MODEL_TIMEOUT_SECONDS, *, api_key=None):
        self.base_url = (base_url or os.environ.get("SE_AGENT_BASE_URL")
                         or "https://api.openai.com/v1").rstrip("/")
        self.api_key_env = api_key_env
        self.timeout = timeout
        self._api_key = api_key

    @property
    def api_key(self):
        return self._api_key if self._api_key is not None else os.environ.get(self.api_key_env, "")

    # 官方 DeepSeek 接口与阿里云百炼的 DeepSeek 模型都能关闭思考、按流式长文生成，
    # 只是两边的模型 ID 不同（deepseek-flash / deepseek-v4.1-flash）。模型名以
    # deepseek 开头就按这套规则处理，避免每接一个平台都要改一处判定。
    _DEEPSEEK_HOSTS = ("api.deepseek.com", "dashscope.aliyuncs.com")

    def direct_deepseek(self, model):
        endpoint = urlsplit(self.base_url)
        return (endpoint.scheme == "https" and endpoint.hostname == "api.deepseek.com"
                and model in ("deepseek-flash", "deepseek-v4-pro"))

    def deepseek_family(self, model):
        """True 表示这次调用可以关闭思考、并为文件正文预留更大的输出预算。"""
        endpoint = urlsplit(self.base_url)
        if endpoint.scheme != "https":
            return False
        host = (endpoint.hostname or "").lower()
        if host not in self._DEEPSEEK_HOSTS and not host.endswith(".maas.aliyuncs.com"):
            return False
        return (model or "").strip().lower().startswith("deepseek")

    @staticmethod
    def _read_stream(response):
        parts, finish, usage = [], None, {}
        try:
            for line in response:
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]" and finish is not None:
                    return {"choices": [{"finish_reason": finish, "message": {
                        "content": "".join(parts)}}], "usage": usage}
                chunk = json.loads(data)
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices", []):
                    finish = choice.get("finish_reason") or finish
                    content = (choice.get("delta") or {}).get("content")
                    if isinstance(content, str):
                        parts.append(content)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderError("模型流式响应格式不完整") from exc
        raise ProviderConnectionError("模型流式响应在完成前中断")

    def complete(self, model, prompt, system=None, max_output_tokens=None, *, file_output=False, timeout=None):
        if self._api_key is None and not self.api_key:
            raise ProviderConfigurationError(f"缺少凭证：请设置环境变量 {self.api_key_env}")
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}]
        body = {"model": model, "messages": messages}
        long_file = file_output and self.deepseek_family(model)
        stream = file_output and (self.direct_deepseek(model) or
                                  long_file and (max_output_tokens or 0) > 8192)
        if stream:
            body["stream"] = True
            # 流式默认不回用量；报销预算和截断诊断都要靠它。
            body["stream_options"] = {"include_usage": True}
        if long_file:
            # Use the file's completion budget for content, not reasoning.
            body["thinking"] = {"type":"disabled"}
        if max_output_tokens:
            body["max_tokens"] = max_output_tokens
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        if self.api_key:
            request.add_unredirected_header("Authorization", f"Bearer {self.api_key}")
        try:
            timeout = timeout or self.timeout
            if stream and (max_output_tokens or 0) > 8192:
                timeout = max(timeout, 240)
            with open_model_request(request, timeout=timeout, default_open=urllib.request.urlopen) as response:
                payload = self._read_stream(response) if stream else json.loads(response.read().decode("utf-8"))
        except TimeoutError as exc:
            raise ProviderTimeout(f"{model} 调用超时") from exc
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            failure = (ProviderConfigurationError if status in (401, 403, 404)
                       else ProviderConnectionError if status in (408, 429) or status >= 500
                       else ProviderError)
            raise failure(f"{model} 的执行接口返回 HTTP {status}") from None
        except urllib.error.URLError as exc:
            issue = model_connection_issue(exc)
            if issue:
                raise ProviderConfigurationError(f"{model} 调用失败：{issue}") from None
            if isinstance(exc.reason, TimeoutError):
                raise ProviderTimeout(f"{model} 调用超时") from exc
            if isinstance(exc.reason, (ConnectionError, ssl.SSLError, HTTPException)):
                raise ProviderConnectionError(f"{model} 接收响应时连接中断") from exc
            raise ProviderConnectionError(f"{model} 无法连接模型服务，请检查网络和 API 基础地址") from None
        except (ssl.SSLError, PermissionError, ConnectionError, HTTPException) as exc:
            issue = model_connection_issue(exc)
            if issue:
                raise ProviderConfigurationError(f"{model} 调用失败：{issue}") from None
            raise ProviderConnectionError(f"{model} 接收响应时连接中断") from exc
        try:
            choice = payload["choices"][0]
            message = choice["message"]
            finish = choice.get("finish_reason")
            text = message.get("content")
            usage = payload.get("usage") or {}
            if not isinstance(usage,dict):
                usage = {}
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"{model} 的接口未返回可识别的正文") from None
        has_text = isinstance(text,str) and bool(text.strip())
        counts = {local: usage[remote] for local,remote in
                  (("input_tokens","prompt_tokens"),("output_tokens","completion_tokens"))
                  if type(usage.get(remote)) is int and usage[remote]>=0}
        if not has_text or finish == "length" or (stream and finish != "stop"):
            if finish == "length":
                detail = "达到生成上限，正文未返回或不完整"
                if "output_tokens" in counts and max_output_tokens:
                    detail += f"（本次生成 {counts['output_tokens']} / 上限 {max_output_tokens} token）"
                elif max_output_tokens:
                    detail += f"（请求上限 {max_output_tokens} token）"
            elif stream and finish != "stop":
                detail = "响应提前结束，文件未保存"
            else:
                detail = "没有返回可写入文件的正文"
            raise ProviderOutputError(f"{model} {detail}",finish,max_output_tokens,counts)
        return LLMResult(text, counts.get("input_tokens",estimate_tokens(prompt)),
                         counts.get("output_tokens",estimate_tokens(text)))


def build_provider(spec):
    """按档位配置组装供应商。"""
    spec = spec or {}
    if spec.get("provider", OpenAICompatibleProvider.name) != OpenAICompatibleProvider.name:
        raise ProviderError(f"未接入的供应商：{spec.get('provider')}")
    return OpenAICompatibleProvider(spec.get("base_url"),
                                    spec.get("api_key_env", "SE_AGENT_API_KEY"))
