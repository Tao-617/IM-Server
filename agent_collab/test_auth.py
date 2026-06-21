"""最小身份验证冒烟测试 —— 验证 im-server 的连接 token 校验。

启用 IM_AUTH_TOKENS 后：
  - 用正确 token 的 alice 能上线；
  - 用错误 token 冒名 alice 的连接被拒，不会出现在在线表里。

    python -m agent_collab.test_auth
退出码 0 = 通过。
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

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


async def _online(http_url: str) -> dict:
    async with httpx.AsyncClient(timeout=2.0, trust_env=False) as http:
        return (await http.get(f"{http_url}/health")).json().get("online", {})


async def _run(port: int) -> bool:
    ws, http = f"ws://127.0.0.1:{port}", f"http://127.0.0.1:{port}"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "IM_AUTH_TOKENS": "alice:secretA,bob:secretB"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(_IM_SERVER_DIR), env=env,
    )
    good = IMTransport(me="alice", peer="bob", server_ws=ws, server_http=http, token="secretA")
    bad = IMTransport(me="alice", peer="bob", server_ws=ws, server_http=http, token="WRONG")
    try:
        assert await _wait_ready(http), "im-server 未就绪"
        print("[auth] im-server 就绪（已启用 IM_AUTH_TOKENS）")

        await good.connect()
        await asyncio.sleep(1.0)
        online = await _online(http)
        assert "alice" in online, f"正确 token 的 alice 应在线: {online}"
        print(f"[auth] 正确 token：alice 成功上线 ✓  (online={list(online)})")

        await bad.connect()
        await asyncio.sleep(2.0)
        online = await _online(http)
        # 唯一在线的 alice 应来自 good 连接；bad 被拒后不会新增窗口。
        alice_windows = online.get("alice", [])
        assert len(alice_windows) == 1, f"错误 token 的连接不应上线，alice 窗口数: {alice_windows}"
        print(f"[auth] 错误 token：冒名 alice 被拒 ✓  (alice 仍只有 {len(alice_windows)} 个合法窗口)")

        print("\n[auth] ✓ 身份验证通过：正确 token 放行、错误 token 拒绝。")
        return True
    finally:
        await good.close()
        await bad.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> int:
    return 0 if asyncio.run(_run(port=8124)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
