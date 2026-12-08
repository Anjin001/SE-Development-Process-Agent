"""模型供应商适配。

凭证、模型名和本地路径留在执行端，不进入 WorkerResult。
真实链路走 OpenAI 兼容接口；离线场景由 Worker 的模拟链路完成，不经过这里。
"""
from .limits import MODEL_TIMEOUT_SECONDS
from .request_metrics import open_observed

import base64
import json
import os
import ssl
import threading
from ipaddress import ip_address
from pathlib import Path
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

    def complete(self, model, prompt, system=None, max_output_tokens=None, *, file_output=False):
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
            timeout = self.timeout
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
            if isinstance(exc.reason, TimeoutError):
                raise ProviderTimeout(f"{model} 调用超时") from exc
            if isinstance(exc.reason, (ConnectionError, ssl.SSLError, HTTPException)):
                raise ProviderConnectionError(f"{model} 接收响应时连接中断") from exc
            raise ProviderError(f"{model} 调用失败：{exc.reason}") from exc
        except (ssl.SSLError, ConnectionError, HTTPException) as exc:
            raise ProviderConnectionError(f"{model} 接收响应时连接中断") from exc
        except ValueError as exc:
            # 200 但正文不是 JSON：多半是地址指到了非兼容端点或代理插了个登录页。
            raise ProviderError(f"{model} 的接口未返回 JSON（HTTP 200）") from exc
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


def is_opencode(base_url):
    """判断基础地址是否指向 OpenCode 桌面版的本地服务。

    这个服务没有 /chat/completions，只有会话语义接口，所以调用方要换一条通道。
    """
    target = urlsplit(base_url or "")
    if (target.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        return target.port in OpencodeProvider.OPENCODE_PORTS
    except ValueError:
        return False


# OpenCode 的会话接口默认带工具，模型看到「写一个模块」这类任务会先去调工具，
# 而会话接口的响应体只有最后一条文本，工具轮次之后 text 往往是空串：实测
# 「请写一个 Python 模块 …」直接问是 out=104 / 正文 0 字；补上这句之后
# out=3002 / 正文 10981 字，reasoning 也从 46 涨到 13831，说明思考真的发生了。
# 工作台自己负责写文件和跑测试，模型这边只要纯文本，所以统一按「不要调工具」提问。
TOOL_FREE_HINT = ("\n\n请直接以纯文本回答，不要调用任何工具、不要请求读写文件或执行命令；"
                  "需要给出文件内容时，把完整内容写进正文。")


class OpencodeProvider(Provider):
    """经 OpenCode 桌面版的本地服务调用它的免费模型。

    免费模型只在 OpenCode 客户端身份下可用：直接向 opencode.ai 的 OpenAI 兼容
    端点发请求会立刻得到 429 FreeUsageLimitError。本地服务（opencode-cli serve
    --service）用 HTTP Basic 鉴权，暴露的是会话语义接口，没有 /chat/completions，
    所以这里单独适配，并把一轮提问当作无状态单轮调用。
    """

    name = "opencode"
    DEFAULT_BASE_URL = "http://127.0.0.1:28894"
    OPENCODE_PORTS = (28894,)
    _SERVICE_JSON = Path.home() / ".config" / "opencode" / "service.json"

    def __init__(self, base_url=None, *, password=None, timeout=MODEL_TIMEOUT_SECONDS):
        self.base_url = (base_url or os.environ.get("SE_AGENT_OPENCODE_URL")
                         or self.DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._password = password
        self._session_id = None
        self._session_lock = threading.Lock()

    @classmethod
    def service_password(cls):
        """读取本地服务的口令；OpenCode 首次启动时生成的随机串。"""
        overridden = os.environ.get("SE_AGENT_OPENCODE_PASSWORD", "").strip()
        if overridden:
            return overridden
        try:
            data = json.loads(cls._SERVICE_JSON.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        value = data.get("password") if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""

    @property
    def password(self):
        return self._password if self._password is not None else self.service_password()

    def _request(self, method, path, payload=None):
        url = f"{self.base_url}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        credential = base64.b64encode(f"opencode:{self.password}".encode()).decode()
        request.add_unredirected_header("Authorization", f"Basic {credential}")
        try:
            with open_model_request(request, timeout=self.timeout,
                                    default_open=urllib.request.urlopen) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status in (401, 403):
                raise ProviderConfigurationError(
                    f"OpenCode 本地服务拒绝了当前口令，请确认 {self._SERVICE_JSON} 中的 password") from None
            if status == 404:
                raise LookupError("会话不存在") from None
            if status == 429:
                raise ProviderConnectionError("OpenCode 免费额度已用尽，请稍后重试或在 OpenCode 中订阅") from None
            if status >= 500:
                raise ProviderConnectionError(f"OpenCode 本地服务暂时不可用（HTTP {status}）") from None
            raise ProviderError(f"OpenCode 本地服务拒绝了请求（HTTP {status}）") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise ProviderTimeout("OpenCode 调用超时") from error
            raise ProviderConnectionError(
                f"无法连接 OpenCode 本地服务（{self.base_url}），请先启动 OpenCode 桌面端") from error
        except (ssl.SSLError, ConnectionError, HTTPException) as error:
            raise ProviderConnectionError("OpenCode 本地服务连接中断") from error
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as error:
            raise ProviderError("OpenCode 本地服务未返回 JSON") from error

    def _session(self, refresh=False):
        with self._session_lock:
            if self._session_id and not refresh:
                return self._session_id
            payload = self._request("POST", "/api/session", {})
            data = payload.get("data") if isinstance(payload, dict) else None
            session_id = data.get("id") if isinstance(data, dict) else None
            if not isinstance(session_id, str) or not session_id:
                raise ProviderError("OpenCode 本地服务未返回会话编号")
            self._session_id = session_id
            return session_id

    def complete(self, model, prompt, system=None, max_output_tokens=None, *, file_output=False):
        # 会话接口只接受一个 prompt 字段，系统提示与正文按顺序拼在一起。
        text = f"{system}\n\n{prompt}" if system else prompt
        text += TOOL_FREE_HINT
        for attempt in (0, 1):
            session_id = self._session(refresh=attempt > 0)
            try:
                payload = self._request("POST", f"/api/session/{session_id}/generate", {"prompt": text})
                break
            except LookupError:
                # 服务重启后旧会话作废，重建一次再试。
                if attempt:
                    raise ProviderError("OpenCode 会话不可用，请重启工作台后重试") from None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ProviderError(f"{model} 的接口未返回可识别的正文")
        body = data.get("text")
        tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
        has_text = isinstance(body, str) and bool(body.strip())
        if not has_text:
            raise ProviderOutputError(
                f"{model} 没有返回正文（免费额度或思考占满了输出预算）", None, max_output_tokens,
                {"input_tokens": tokens.get("input"), "output_tokens": tokens.get("output")})
        return LLMResult(body,
                         tokens.get("input") if type(tokens.get("input")) is int else estimate_tokens(prompt),
                         tokens.get("output") if type(tokens.get("output")) is int else estimate_tokens(body))


def build_provider(spec):
    """按档位配置组装供应商。"""
    spec = spec or {}
    name = spec.get("provider", OpenAICompatibleProvider.name)
    if name == OpencodeProvider.name:
        return OpencodeProvider(spec.get("base_url"))
    if name != OpenAICompatibleProvider.name:
        raise ProviderError(f"未接入的供应商：{spec.get('provider')}")
    return OpenAICompatibleProvider(spec.get("base_url"),
                                    spec.get("api_key_env", "SE_AGENT_API_KEY"))
