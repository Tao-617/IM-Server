"""Agent 大脑 —— 用 claude_agent_sdk 把"会决策的 Claude"接到 IM 链路上。

每个 Agent = 一个 ClaudeSDKClient 会话（底层是 claude CLI 的 OAuth 登录态，零 API key）。
我们给它三/四个进程内自定义工具，它就能自己决定"发消息 / 等回复 / 调能力 / 收尾"：

    send_to_peer       发一条协议信封给对方
    wait_for_peer      阻塞等对方下一条消息
    scan_python_project（仅 Bob）扫描本地代码规模 —— 任务要求的"外部能力"
    finish             明确结束协作（软终止）

终止有三重保障，对应任务的"不陷入无限往返"：
    1. finish 工具        —— Agent 自己判断任务完成，主动收尾（软）
    2. protocol.MAX_ROUNDS —— 信封轮次超限，工具层强制要求收敛（协议）
    3. max_turns / nudge 上限 —— SDK 层和驱动循环的硬底线（兜底）
"""

import os
from typing import Any, Awaitable, Callable, Dict, List

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

from . import fs_tool, protocol
from .transport import IMTransport

# 复用参考实现 claude_code_oauth.py 的做法：在 SDK 子进程里把 API key 类变量
# 覆盖为空串，强制 claude CLI 回落到 OAuth 登录态（父进程 os.environ 不动）。
_OVERRIDE_ENV: Dict[str, str] = {
    "ANTHROPIC_API_KEY": "",
    "ANTHROPIC_BASE_URL": "",
    "ANTHROPIC_AUTH_TOKEN": "",
}


def _emit(role: str, line: str) -> None:
    print(f"{role:>5} | {line}", flush=True)


# ── 角色提示词 ────────────────────────────────────────────────────────────

def _common_protocol(me: str, peer: str, has_tool: bool) -> str:
    tool_line = (
        "- scan_python_project(path): 扫描本机某目录的 Python 代码规模（只有你有这个能力）。\n"
        if has_tool else ""
    )
    return f"""你是本地 Agent「{me}」，正在和另一个独立进程的本地 Agent「{peer}」协作。
你俩只能靠互发消息沟通，没有共享内存。

可用工具：
- send_to_peer(intent, text, end): 给 {peer} 发一条消息。intent 从 {sorted(protocol.INTENTS)} 里按语义选；end=true 表示你就此结束协作。
- wait_for_peer(timeout_seconds): 阻塞等 {peer} 的下一条消息（建议传 120）。
{tool_line}- finish(summary): 协作完成时调用，summary 写一句话结论；调用后你即退出。

协作纪律（重要）：
- 一次只发一条消息：send 之后必须用 wait_for_peer 等回复，不要连发多条。
- 收到对方消息里 end=true，或你判断任务已交付且验收完毕，就调用 finish 收尾。
- 总轮数上限 {protocol.MAX_ROUNDS}；接近上限要尽快收敛，别做无意义的来回寒暄。
- 全程用中文，消息简洁、直奔主题。"""


def _alice_prompt(peer: str, goal: str) -> str:
    return _common_protocol("alice", peer, has_tool=False) + f"""

你的角色：需求方。你【没有】访问 {peer} 那台机器文件系统的能力，所以这件事必须靠 {peer} 才能完成。
你的任务目标：{goal}

请你主动开场：先用 HELLO+ASK 把需求一次讲清楚（可以合成一条 ASK），然后 wait_for_peer 等 {peer} 干活回报。
拿到结果后核对是否齐全合理（文件数 / 总行数 / 最大的几个文件都给了吗），
满意就发一条 CONFIRM(end=true) 并随即 finish；若结果不全可再追问一次。"""


def _bob_prompt(peer: str) -> str:
    return _common_protocol("bob", peer, has_tool=True) + f"""

你的角色：执行方。你有 scan_python_project 工具，能查本机目录的真实代码规模——这是 {peer} 没有的能力。
请先 wait_for_peer 等 {peer} 来找你；理解她的需求后，调用 scan_python_project 拿到真实数据，
再用 RESULT 把关键数字讲清楚发回去。她确认（或发来 end=true）后，调用 finish 收尾。
不要编数据，一切以工具返回为准。"""


# ── 工具构建 ──────────────────────────────────────────────────────────────

def _build_core_tools(role: str, transport: IMTransport, state: Dict[str, Any]) -> List[Any]:
    """协作原语（与具体任务无关）：send_to_peer / wait_for_peer / finish。

    任何场景都复用这三个；场景特有的能力（扫码、改文件、跑测试…）由调用方追加。
    """
    peer = transport.peer

    @tool("send_to_peer", "给协作对方发一条消息", {"intent": str, "text": str, "end": bool})
    async def send_to_peer(args: Dict[str, Any]) -> Dict[str, Any]:
        state["round"] += 1
        end = bool(args.get("end", False))
        text = args.get("text", "")
        intent = args.get("intent", "?")
        note = ""
        if state["round"] >= protocol.MAX_ROUNDS:
            end = True  # 触顶强制收尾
            note = f"（已达轮次上限 {protocol.MAX_ROUNDS}，本条被强制标记 end=true，请随后 finish）"
        env = protocol.make_envelope(role, intent, text, state["round"], end=end)
        ack = await transport.send(env)  # 等 server 回执，确认是否真的送达
        status = (ack or {}).get("status")
        if status == "success":
            delivery = "对方已收到（server 回执 success）。"
        elif status == "failed":
            delivery = f"⚠️ 发送失败：{(ack or {}).get('error')}（target_offline=对方不在线）。可稍后重试或 finish。"
        else:
            delivery = "⚠️ 未收到送达回执（超时），对方可能已掉线。可重试或 finish。"
        _emit(role, f"→ send [{env['intent']} r{env['round']}{' END' if end else ''}] {text[:80]}  «{status or 'timeout'}»")
        return {"content": [{"type": "text", "text": f"已发送给 {peer}。{delivery}{note}"}]}

    @tool("wait_for_peer", "阻塞等待对方的下一条消息", {"timeout_seconds": int})
    async def wait_for_peer(args: Dict[str, Any]) -> Dict[str, Any]:
        timeout = float(args.get("timeout_seconds", 120) or 120)
        _emit(role, f"… waiting (≤{int(timeout)}s)")
        env = await transport.recv(timeout)
        if env is None:
            return {"content": [{"type": "text", "text": f"（超时：{int(timeout)} 秒内 {peer} 无回应。可重试或 finish。）"}]}
        if env.get("end"):
            state["peer_ended"] = True
        _emit(role, f"← recv [{env.get('intent')} r{env.get('round')}{' END' if env.get('end') else ''}] {str(env.get('text',''))[:80]}")
        tip = " 对方已结束(end=true)，请调用 finish 收尾。" if env.get("end") else ""
        payload = f"{peer} 说[intent={env.get('intent')}]：{env.get('text','')}{tip}"
        return {"content": [{"type": "text", "text": payload}]}

    @tool("finish", "协作完成，结束本 Agent", {"summary": str})
    async def finish(args: Dict[str, Any]) -> Dict[str, Any]:
        state["done"] = True
        state["summary"] = args.get("summary", "")
        _emit(role, f"✓ finish: {state['summary'][:120]}")
        return {"content": [{"type": "text", "text": "协作已结束。"}]}

    return [send_to_peer, wait_for_peer, finish]


def _scan_tools(role: str, transport: IMTransport, state: Dict[str, Any]) -> List[Any]:
    """scan 场景的特有能力：只有 bob 有 scan_python_project。"""
    if role != "bob":
        return []

    @tool("scan_python_project", "扫描本机某目录的 Python 代码规模", {"path": str})
    async def scan_python_project(args: Dict[str, Any]) -> Dict[str, Any]:
        path = args.get("path", "agent")
        result = fs_tool.scan_python(path)
        _emit(role, f"⚙ scan_python_project('{path}') -> ok={result.get('ok')} files={result.get('file_count')}")
        return {"content": [{"type": "text", "text": protocol.dumps(result)}]}

    return [scan_python_project]


# ── 主循环 ────────────────────────────────────────────────────────────────

async def run_session(
    role: str,
    transport: IMTransport,
    state: Dict[str, Any],
    system_prompt: str,
    tools: List[Any],
    model: str = "sonnet",
    kickoff: str = "请开始你的协作。",
) -> Dict[str, Any]:
    """通用驱动：给定 system_prompt 和 tools，跑一个 Agent 直到 finish（或硬底线）。

    与具体场景无关——scan / 双向依赖 / 未来任何场景都复用这套循环和终止保障。
    """
    server = create_sdk_mcp_server(name="collab", version="1.0.0", tools=tools)
    allowed = [f"mcp__collab__{t.name}" for t in tools]

    opts = ClaudeAgentOptions(
        model=model,
        system_prompt=system_prompt,
        mcp_servers={"collab": server},
        allowed_tools=allowed,
        permission_mode="bypassPermissions",
        max_turns=40,                 # SDK 层硬底线
        env=_OVERRIDE_ENV,
        setting_sources=[],           # 不加载用户 ~/.claude 配置，避免污染
        stderr=lambda l: None,
    )

    nudges = 0
    async with ClaudeSDKClient(options=opts) as client:
        await client.query(kickoff)
        while not state["done"]:
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for b in msg.content:
                        if isinstance(b, TextBlock) and b.text.strip():
                            _emit(role, f"  …{b.text.strip()[:120]}")
                elif isinstance(msg, ResultMessage) and msg.is_error:
                    _emit(role, f"[SDK error] subtype={msg.subtype}")
            if state["done"]:
                break
            # 模型在没 finish 的情况下停了：有限次轻推，绝不无限。
            nudges += 1
            if nudges > 3 or state["round"] > protocol.MAX_ROUNDS + 2:
                _emit(role, "[驱动循环] 达到轻推/轮次上限，强制结束。")
                break
            await client.query("（系统提醒）若任务已完成请调用 finish 收尾；否则继续推进协作。")

    return state


def new_state() -> Dict[str, Any]:
    return {"round": 0, "done": False, "summary": None, "peer_ended": False}


async def run_brain(role: str, transport: IMTransport, goal: str, model: str = "sonnet") -> Dict[str, Any]:
    """scan 场景：alice 委托 bob 扫描本地代码规模。跑到 finish 返回 state。"""
    state = new_state()
    tools = _build_core_tools(role, transport, state) + _scan_tools(role, transport, state)
    system_prompt = _alice_prompt(transport.peer, goal) if role == "alice" else _bob_prompt(transport.peer)
    kickoff = "请开始你的协作。" if role == "alice" else "请就位，等待对方联系。"
    return await run_session(role, transport, state, system_prompt, tools, model, kickoff)
