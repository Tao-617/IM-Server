"""传输层冒烟测试 —— 不依赖 claude_agent_sdk，只验证"两个 Agent 借 im-server 互通"。

它替身掉"大脑"，直接驱动两端的 IMTransport 互发协议信封，证明这条链路本身是通的：
    连接 → 发现 → alice→bob 发信 → bob→alice 回信 → 信封内容核对一致。

    python -m agent_collab.test_transport
退出码 0 = 全通。
"""

import asyncio
import os
import subprocess
import sys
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

from agent_collab import protocol  # noqa: E402
from agent_collab.transport import IMTransport  # noqa: E402

_IM_SERVER_DIR = _REPO_ROOT / "im-server"


async def _wait_ready(http_url: str, timeout: float = 20.0) -> bool:
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as http:
        while timeout > 0:
            try:
                if (await http.get(f"{http_url}/health")).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
            timeout -= 0.5
    return False


async def _run(port: int) -> bool:
    ws, http = f"ws://127.0.0.1:{port}", f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(_IM_SERVER_DIR),
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
    )
    alice = IMTransport(me="alice", peer="bob", server_ws=ws, server_http=http)
    bob = IMTransport(me="bob", peer="alice", server_ws=ws, server_http=http)
    try:
        assert await _wait_ready(http), "im-server 未就绪"
        print("[test] im-server 就绪")

        await asyncio.gather(alice.connect(), bob.connect())
        print("[test] 两端已连接")

        found = await asyncio.gather(alice.discover(timeout=15), bob.discover(timeout=15))
        assert all(found), f"互相发现失败: {found}"
        print("[test] 互相发现成功")

        # alice -> bob（并校验送达回执 = success）
        sent = protocol.make_envelope("alice", "ASK", "请扫描 im-server 目录", round_no=1)
        ack = await alice.send(sent)
        assert ack and ack.get("status") == "success", f"未拿到 success 回执: {ack}"
        got = await bob.recv(timeout=10)
        assert got is not None, "bob 没收到 alice 的消息"
        assert got["text"] == sent["text"] and got["intent"] == "ASK", f"信封不一致: {got}"
        print(f"[test] alice -> bob OK（回执={ack['status']}）: [{got['intent']}] {got['text']}")

        # bob -> alice
        reply = protocol.make_envelope("bob", "RESULT", "扫描完成：42 个文件", round_no=2, end=True)
        await bob.send(reply)
        got2 = await alice.recv(timeout=10)
        assert got2 is not None, "alice 没收到 bob 的回信"
        assert got2["text"] == reply["text"] and got2["end"] is True, f"回信不一致: {got2}"
        print(f"[test] bob -> alice OK: [{got2['intent']}] {got2['text']} end={got2['end']}")

        # 离线目标：发给一个不在线的 contact，应拿到 failed/target_offline 回执（验证"稳定收发"的失败路径）
        carol = IMTransport(me="carol", peer="ghost", server_ws=ws, server_http=http)
        await carol.connect()
        off_ack = await carol.send(protocol.make_envelope("carol", "ASK", "在吗", round_no=1))
        await carol.close()
        assert off_ack and off_ack.get("status") == "failed", f"离线应回 failed: {off_ack}"
        assert off_ack.get("error") == "target_offline", f"离线 error 应为 target_offline: {off_ack}"
        print(f"[test] carol -> ghost OK（离线被正确告知）: {off_ack['status']}/{off_ack['error']}")

        print("\n[test] ✓ 传输层全通：连接/发现/双向收发/送达回执/离线告知 全部通过。")
        return True
    finally:
        await alice.close()
        await bob.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> int:
    ok = asyncio.run(_run(port=8123))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
