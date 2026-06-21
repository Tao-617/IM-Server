"""单个 Agent 的入口 —— 在一台机器/一个进程里跑一个 Agent。

用法（需先启动 im-server，见 README）：

    # 终端 A：执行方 Bob 先就位，等需求方来找
    python -m agent_collab.run_agent --role bob

    # 终端 B：需求方 Alice 带着目标开场
    python -m agent_collab.run_agent --role alice \
        --goal "帮我统计 im-server 目录的 Python 代码规模"

两个进程通过 im-server 的 WebSocket 互发消息，完全不共享内存——这正是
"用 im-server 互相通信"的最小可运行证明。
"""

import argparse
import asyncio
import sys

# Windows 控制台默认 cp1252，打印中文会崩；统一切到 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

# 允许 `python agent_collab/run_agent.py` 直接跑（把仓库根加入 sys.path）。
if __package__ in (None, ""):
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent_collab import brain, protocol  # noqa: E402
    from agent_collab.transport import IMTransport  # noqa: E402
else:
    from . import brain, protocol
    from .transport import IMTransport

# 角色 -> (默认身份, 默认对手)
_DEFAULT_PEER = {"alice": "bob", "bob": "alice"}
_DEFAULT_GOAL = "帮我统计 im-server 目录下的 Python 代码规模（文件数、总行数、最大的几个文件）。"


async def run_one(
    role: str,
    me: str,
    peer: str,
    goal: str,
    server_ws: str,
    server_http: str,
    model: str,
    discover_timeout: float,
    recorder: list | None = None,
    token: str | None = None,
    scenario: str = "scan",
) -> dict:
    transport = IMTransport(
        me=me, peer=peer, server_ws=server_ws, server_http=server_http,
        recorder=recorder, token=token,
    )
    print(f"[{me}] 连接 im-server {server_ws} ...", flush=True)
    await transport.connect()

    print(f"[{me}] 已上线，等待发现对方「{peer}」(≤{int(discover_timeout)}s) ...", flush=True)
    found = await transport.discover(timeout=discover_timeout)
    if not found:
        print(f"[{me}] 超时：未发现「{peer}」上线，退出。", flush=True)
        await transport.close()
        return {"done": False, "summary": None, "error": "peer_not_found"}

    print(f"[{me}] 发现「{peer}」在线，开始协作（scenario={scenario}）。", flush=True)
    try:
        if scenario == "mutual":
            from . import scenario_mutual
            state = await scenario_mutual.run(role, transport, goal, model=model)
        else:
            state = await brain.run_brain(role, transport, goal, model=model)
    finally:
        await transport.close()

    print(f"\n[{me}] 协作结束 | rounds={state.get('round')} | summary={state.get('summary')}", flush=True)
    return state


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="跑一个通过 im-server 通信的协作 Agent")
    parser.add_argument("--role", required=True, choices=["alice", "bob"], help="角色：alice=需求方, bob=执行方")
    parser.add_argument("--me", default=None, help="本 Agent 的 contact_id（默认等于 role）")
    parser.add_argument("--peer", default=None, help="对方的 contact_id（默认按角色取另一方）")
    parser.add_argument("--goal", default=_DEFAULT_GOAL, help="任务目标（仅 alice 需要）")
    parser.add_argument("--server-ws", default="ws://localhost:8000", help="im-server WebSocket 地址")
    parser.add_argument("--server-http", default="http://localhost:8000", help="im-server HTTP 地址")
    parser.add_argument("--model", default="sonnet", help="claude_agent_sdk 使用的模型")
    parser.add_argument("--discover-timeout", type=float, default=60.0, help="等待对方上线的秒数")
    parser.add_argument("--token", default=None, help="连接鉴权密钥（server 启用 IM_AUTH_TOKENS 时必填）")
    parser.add_argument("--scenario", default="scan", choices=["scan", "mutual"],
                        help="协作场景：scan=委托扫码；mutual=双向依赖实现 slugify")
    args = parser.parse_args(argv)

    me = args.me or args.role
    peer = args.peer or _DEFAULT_PEER[args.role]

    goal = args.goal
    if args.scenario == "mutual" and goal == _DEFAULT_GOAL:
        from .scenario_mutual import GOAL as MUTUAL_GOAL  # 未显式指定时用场景默认目标
        goal = MUTUAL_GOAL

    state = asyncio.run(
        run_one(
            role=args.role,
            me=me,
            peer=peer,
            goal=goal,
            server_ws=args.server_ws,
            server_http=args.server_http,
            model=args.model,
            discover_timeout=args.discover_timeout,
            token=args.token,
            scenario=args.scenario,
        )
    )
    return 0 if state.get("done") else 1


if __name__ == "__main__":
    raise SystemExit(main())
