"""AutoGen AgentChat model/tool loop for workbench roles."""
import asyncio
from importlib.util import find_spec
from ipaddress import ip_address
from urllib.parse import urlsplit

from .providers import (
    OpenAICompatibleProvider, ProviderConfigurationError, ProviderConnectionError,
    ProviderError, ProviderTimeout,
)


def agentchat_available(provider):
    return (isinstance(provider, OpenAICompatibleProvider)
            and find_spec("autogen_agentchat") is not None
            and find_spec("autogen_ext") is not None)


async def _run(client, role, instructions, task, tool, max_steps):
    from autogen_agentchat.agents import AssistantAgent

    assistant = AssistantAgent(
        role, model_client=client, tools=[tool], system_message=instructions,
        reflect_on_tool_use=True, max_tool_iterations=max_steps,
    )
    try:
        return await assistant.run(task=task)
    finally:
        await client.close()


def run_agentchat(provider, model, role, instructions, task, tool, max_steps, *, client=None):
    from openai import APIConnectionError, APIStatusError, APITimeoutError
    from autogen_ext.models.openai import OpenAIChatCompletionClient

    if client is None:
        import httpx
        host = urlsplit(provider.base_url).hostname
        try:
            local = bool(host and ip_address(host).is_loopback)
        except ValueError:
            local = host == "localhost"
        client = OpenAIChatCompletionClient(
            model=model, base_url=provider.base_url, api_key=provider.api_key or "local",
            model_info={"vision": False, "function_calling": True, "json_output": False,
                        "structured_output": False, "family": "unknown"},
            timeout=provider.timeout, max_retries=1, parallel_tool_calls=False,
            **({"http_client": httpx.AsyncClient(trust_env=False)} if local else {}),
        )
    try:
        result = asyncio.run(_run(client, role, instructions, task, tool, max_steps))
    except APITimeoutError as error:
        raise ProviderTimeout(f"{model} 的 AutoGen 调用超时") from error
    except APIConnectionError as error:
        raise ProviderConnectionError(f"{model} 的 AutoGen 连接中断") from error
    except APIStatusError as error:
        failure = (ProviderConnectionError if error.status_code in (408, 429) or error.status_code >= 500
                   else ProviderConfigurationError if error.status_code in (401, 403, 404)
                   else ProviderError)
        raise failure(f"{model} 的 AutoGen 接口返回 HTTP {error.status_code}") from error
    return result

def run_codebuddy_review(review):
    """AutoGen exchanges the CLI review with a deterministic format reviewer."""
    from autogen_agentchat.agents import BaseChatAgent
    from autogen_agentchat.base import Response
    from autogen_agentchat.messages import TextMessage
    from autogen_agentchat.teams import RoundRobinGroupChat
    from .agent_client import AgentError

    # AutoGen can replace callback exceptions with RuntimeError/envelopes.
    # Keep the original typed failure outside the messages; this status text
    # can finish the handoff but can never be read as a scorecard.
    failures = []
    stopped = "评审未完成。"

    class ReviewAgent(BaseChatAgent):
        def __init__(self, name, description, handler):
            super().__init__(name, description)
            self.handler = handler

        @property
        def produced_message_types(self):
            return (TextMessage,)

        async def on_messages(self, messages, cancellation_token):
            if failures:
                return Response(chat_message=TextMessage(source=self.name, content=stopped))
            try:
                answer = await asyncio.to_thread(self.handler, messages[-1].content)
            except (AgentError, ValueError) as error:
                failures.append(error)
                answer = stopped
            return Response(chat_message=TextMessage(source=self.name, content=answer))

        async def on_reset(self, cancellation_token):
            pass

    import json

    def validate(text):
        evaluation = json.loads(text)
        if not isinstance(evaluation, dict) or not isinstance(evaluation.get("criteria"), list):
            raise ValueError("AutoGen 评审交接缺少评分列表。")
        return text

    reviewers = [
        ReviewAgent("codebuddy_reviewer", "独立评审草案", lambda _: json.dumps(review(), ensure_ascii=False)),
        ReviewAgent("review_validator", "核验评分结构并交回编排器", validate),
    ]
    result = asyncio.run(RoundRobinGroupChat(reviewers, max_turns=2).run(task="评审当前草案并核对评分格式。"))
    if failures:
        raise failures[0]
    return json.loads(result.messages[-1].content)
