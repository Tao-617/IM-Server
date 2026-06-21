"""一键演示 —— 起 im-server，再在同一进程里跑 alice 与 bob 两个 Agent。

    python -m agent_collab.run_demo

它做了三件事：
  1. 用子进程拉起 im-server（uvicorn），轮询 /health 等它就绪；
  2. 在本进程的事件循环里并发跑两个 Agent，各自持有独立的 IMTransport，
     彼此【只能】通过 im-server 的 WebSocket 通信（不共享内存）；
  3. 协作结束后回收 Agent，关掉 im-server 子进程。

这就是"agent_collab 借 im-server 互相通信"的端到端可运行证明。
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import httpx

# Windows 控制台默认 cp1252，打印中文会崩；统一切到 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agent_collab.run_agent import run_one  # noqa: E402

_IM_SERVER_DIR = _REPO_ROOT / "im-server"
_CACHE_DIR = Path(__file__).resolve().parent / "cache"
_DEFAULT_GOAL = "帮我统计 im-server 目录下的 Python 代码规模（文件数、总行数、最大的几个文件）。"


async def _wait_server_ready(http_url: str, timeout: float = 20.0) -> bool:
    """轮询 /health 直到 im-server 起来。"""
    deadline = timeout
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as http:
        while deadline > 0:
            try:
                r = await http.get(f"{http_url}/health")
                if r.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
            deadline -= 0.5
    return False


def _start_server(port: int) -> subprocess.Popen:
    """子进程拉起 uvicorn（cwd=im-server，因其用扁平 import: `from protocol import ...`）。"""
    cmd = [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)]
    # 让子进程的日志也用 UTF-8，否则 Windows 下中文日志会被转义成 \uXXXX。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.Popen(cmd, cwd=str(_IM_SERVER_DIR), env=env)


def _save_run(records: list, goal: str, alice_state: dict, bob_state: dict) -> Path:
    """把本次协作存成 cache/run_<时间戳>/ 下的 run.json + transcript.md。"""
    records = sorted(records, key=lambda r: r["ts"])
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = _CACHE_DIR / f"run_{stamp}"
    run_dir.mkdir(parents=True, exist_ok=True)

    ok = bool(alice_state.get("done") and bob_state.get("done"))
    payload = {
        "started_via": "run_demo",
        "goal": goal,
        "ok": ok,
        "rounds": (records[-1]["round"] if records else 0),
        "alice": {"done": alice_state.get("done"), "summary": alice_state.get("summary")},
        "bob": {"done": bob_state.get("done"), "summary": bob_state.get("summary")},
        "messages": records,
    }
    (run_dir / "run.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        f"# 协作运行记录 — {stamp}",
        "",
        f"- 目标：{goal}",
        f"- 结果：{'✅ 双方 done' if ok else '⚠️ 未完成'}（经 im-server 转发，{len(records)} 条消息）",
        "",
        "## 消息往返（仅发送事件，按时间排序）",
        "",
        "| 时间 | 发送方 → 接收方 | intent | round | end | 内容 |",
        "|---|---|---|---|---|---|",
    ]
    for r in records:
        text = r["text"].replace("\n", " ").replace("|", "\\|")
        if len(text) > 80:
            text = text[:80] + "…"
        lines.append(
            f"| {r['ts'][11:]} | {r['from']} → {r['to']} | {r['intent']} | "
            f"{r['round']} | {'是' if r['end'] else ''} | {text} |"
        )
    lines += [
        "",
        "## 收尾结论",
        "",
        f"- **alice**：{alice_state.get('summary')}",
        f"- **bob**：{bob_state.get('summary')}",
        "",
    ]
    (run_dir / "transcript.md").write_text("\n".join(lines), encoding="utf-8")
    return run_dir


async def _run_demo(port: int, goal: str, model: str, scenario: str) -> int:
    server_ws = f"ws://127.0.0.1:{port}"
    server_http = f"http://127.0.0.1:{port}"

    if scenario == "mutual":
        from . import scenario_mutual
        scenario_mutual.setup_workspace(reset=True)  # 每次演示从干净的桩开始
        print("[demo] 已重置双向依赖沙箱 sandbox_mutual/solution.py（初始为待实现桩）。", flush=True)

    proc = _start_server(port)
    records: list = []  # 两端共享的录制器：每条发出的信封都会追加进来
    try:
        print(f"[demo] 启动 im-server (pid={proc.pid}) ...", flush=True)
        if not await _wait_server_ready(server_http):
            print("[demo] im-server 未能就绪，放弃。", flush=True)
            return 1
        print(f"[demo] im-server 就绪，启动两个 Agent（scenario={scenario}）。\n", flush=True)

        common = dict(
            server_ws=server_ws, server_http=server_http, model=model,
            discover_timeout=30.0, recorder=records, scenario=scenario,
        )
        alice = run_one(role="alice", me="alice", peer="bob", goal=goal, **common)
        # mutual 场景下 bob 也需要场景上下文（提示词在 scenario_mutual 里按 role 取），goal 留空即可。
        bob = run_one(role="bob", me="bob", peer="alice", goal="", **common)

        alice_state, bob_state = await asyncio.gather(alice, bob)

        print("\n" + "=" * 60, flush=True)
        print(f"[demo] alice: done={alice_state.get('done')} summary={alice_state.get('summary')}", flush=True)
        print(f"[demo] bob  : done={bob_state.get('done')} summary={bob_state.get('summary')}", flush=True)
        run_dir = _save_run(records, goal, alice_state, bob_state)
        print(f"[demo] 运行记录已保存到 {run_dir}", flush=True)
        print("=" * 60, flush=True)

        ok = bool(alice_state.get("done") and bob_state.get("done"))
        return 0 if ok else 1
    finally:
        print("[demo] 关闭 im-server ...", flush=True)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="一键演示：im-server + alice + bob")
    parser.add_argument("--port", type=int, default=8000, help="im-server 端口")
    parser.add_argument("--goal", default=_DEFAULT_GOAL, help="交给 alice 的任务目标")
    parser.add_argument("--model", default="sonnet", help="claude_agent_sdk 使用的模型")
    parser.add_argument("--scenario", default="scan", choices=["scan", "mutual"],
                        help="协作场景：scan=委托扫码；mutual=双向依赖实现 slugify")
    args = parser.parse_args(argv)

    goal = args.goal
    if args.scenario == "mutual" and goal == _DEFAULT_GOAL:
        from .scenario_mutual import GOAL as MUTUAL_GOAL
        goal = MUTUAL_GOAL

    try:
        return asyncio.run(_run_demo(args.port, goal, args.model, args.scenario))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
