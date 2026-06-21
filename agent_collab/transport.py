"""传输层 —— 直接复用现成的 im-client / im-server WebSocket 链路。

这层刻意"薄"：im-server 已经是个能用的转发中枢，im-client 已经管好了连接、
重连、文件持久化。我们只在它之上做三件 im-client 没做的事：
  1. 把"收到的消息"从 im-client 的轮询/文件模型，转成一个 asyncio.Queue，
     让上层 Agent 能用 `await recv()` 实时拿消息（而不是轮询 in_pending）。
  2. 实现"注册与发现"：连上即在 server 在线表登记自己，轮询 /health 发现对方。
  3. 收发的 payload 统一走 protocol.py 的信封。

发现来源的设计：本 demo 走"本地 server 的在线表"（/health）。要兼容远端 Agent，
只需把 discover() 的数据源换成远端注册中心的接口，其余链路不变——见 README。
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

# im-client 是扁平模块（from client import ...），把它挂到 sys.path 直接复用。
_IM_CLIENT_DIR = Path(__file__).resolve().parent.parent / "im-client"
if str(_IM_CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(_IM_CLIENT_DIR))

from client import IMClient  # noqa: E402  (依赖上面的 sys.path 注入)

from . import protocol


class IMTransport:
    """一个 Agent 的传输端点：身份 = me，对手 = peer。"""

    def __init__(
        self,
        me: str,
        peer: str,
        server_ws: str = "ws://localhost:8000",
        server_http: str = "http://localhost:8000",
        recorder: Optional[List[Dict[str, Any]]] = None,
        token: Optional[str] = None,
    ):
        self.me = me
        self.peer = peer
        self.server_http = server_http
        # 可选：把每条发出的信封追加到这个共享列表，供上层落盘成运行记录。
        self._recorder = recorder

        self._client = IMClient(
            contact_id=me, server_url=server_ws, notify_interval=3600.0, token=token
        )
        self._chat_id: Optional[str] = None
        self._task: Optional[asyncio.Task] = None
        # 收件箱：im-client 的 on_message 回调把对方信封塞进来，上层 await 取走。
        self._inbox: asyncio.Queue = asyncio.Queue()

    async def connect(self) -> None:
        """启动后台 IMClient，开一个窗口，挂上实时收信回调。"""
        self._task = asyncio.create_task(self._client.run())
        self._chat_id = self._client.open_window(chat_id="main")

        async def _on_message(data: Dict[str, Any]) -> None:
            env = protocol.loads(data.get("content", ""))
            await self._inbox.put(env)

        self._client.on_message(_on_message, chat_id="*")
        # 等 WebSocket 真正建连（IMClient.run 里是异步连接）。
        for _ in range(50):
            if self._client.ws is not None:
                return
            await asyncio.sleep(0.1)

    async def discover(self, timeout: float = 30.0) -> bool:
        """注册与发现：把对方加为联系人，并轮询 /health 等对方上线。

        返回 True 表示在 timeout 内发现对方在线；False 表示超时。
        """
        # trust_env=False：绕开系统代理，避免本地回环请求被代理拦成 502。
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as http:
            # 双向登记联系人（单向 API，两边各调一次即可互见）。
            try:
                await http.post(f"{self.server_http}/contacts/{self.me}/add", params={"contact_id": self.peer})
            except httpx.HTTPError:
                pass

            waited = 0.0
            while waited < timeout:
                try:
                    r = await http.get(f"{self.server_http}/health")
                    online = r.json().get("online", {})
                    if self.peer in online:
                        return True
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1.0)
                waited += 1.0
        return False

    async def send(
        self, envelope: Dict[str, Any], wait_ack: bool = True, ack_timeout: float = 10.0
    ) -> Optional[Dict[str, Any]]:
        """发一个协议信封给对方（不指定对方窗口 => server 广播到其唯一窗口）。

        wait_ack=True 时等 server 回执并返回 {"status","error"}：
          - {"status": "success"}           对方在线、已转发到对方窗口
          - {"status": "failed", "error": "target_offline"}  对方不在线
          - None                            超时没拿到回执
        这把"稳定收发"补成真：发送方能确切知道这条到底送没送到。
        """
        assert self._chat_id is not None, "must connect() first"
        if self._recorder is not None:
            # 只记"发送"事件——每条信封只被发一次，足以无重复地还原整段对话。
            self._recorder.append({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "from": self.me,
                "to": self.peer,
                "intent": envelope.get("intent"),
                "round": envelope.get("round"),
                "end": bool(envelope.get("end")),
                "text": envelope.get("text", ""),
            })
        msg_id = self._client.send_message(
            chat_id=self._chat_id,
            receiver=self.peer,
            content=protocol.dumps(envelope),
            msg_type="chat",
            receiver_chat_id=None,
            expect_ack=wait_ack,
        )
        if wait_ack:
            return await self._client.wait_ack(msg_id, ack_timeout)
        return None

    async def recv(self, timeout: float) -> Optional[Dict[str, Any]]:
        """等对方的下一个信封；超时返回 None。"""
        try:
            return await asyncio.wait_for(self._inbox.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
