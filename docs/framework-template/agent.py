"""LangGraph ReAct task agent."""
from __future__ import annotations

import os

from dotenv import load_dotenv

from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent

from tools import TOOLS

load_dotenv()

SYSTEM_PROMPT = """你是一个拥有本地工具权限的软件开发 Agent。
你必须真实读写工作区、运行测试并修复，直到任务契约中的产物存在且验收命令通过。
不要伪造测试结果；不要修改与当前任务无关的文件。
完成后用一段简短中文总结：改了哪些文件、运行了哪些命令、结果如何。
"""


def build_task_agent():
    base_url = os.environ.get("SE_AGENT_BASE_URL", "https://api.deepseek.com")
    model = os.environ.get("SE_AGENT_MODEL", "deepseek-chat")
    api_key = os.environ.get("SE_AGENT_API_KEY", "")
    if not api_key:
        raise RuntimeError("SE_AGENT_API_KEY is required")
    llm = ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=0,
        timeout=180,
        max_retries=2,
    )
    return create_react_agent(llm, TOOLS, prompt=SYSTEM_PROMPT)
