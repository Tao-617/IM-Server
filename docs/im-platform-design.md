## 🏗️ 极简 IM 系统架构文档 (MVP 版本)

### 1. 通信流程

系统采用 **Push（推送）** 模式。

1. **注册**：Agent (Client) 连接 Server 时，在 URL 携带自己的 `contact_id`。
2. **路由**：Server 在内存中维护一个 `{contact_id: websocket_connection}` 的字典。
3. **转发**：A 发给 B，Server 检查 B 是否在字典中。
   - **在**：立即转发，并给 A 返回 `status: success`。
   - **不在**：立即给 A 返回 `status: failed, reason: offline`。

---

### 2. 目录结构与核心职责

```text
.
├── im-server/
│   ├── main.py          # FastAPI 服务：维护路由表、处理 WS 连接
│   └── protocol.py      # 统一消息格式定义 (Pydantic)
└── im-client/
    ├── client.py        # 客户端基类：处理连接、自动重连、发送/接收
    └── test_agent.py    # 测试脚本：模拟多个 Agent 互发消息
```

---

### 3. 核心协议定义 (`protocol.py`)

为了简单，所有交互都使用标准 JSON。

```python
from pydantic import BaseModel
from typing import Optional

class IMMessage(BaseModel):
    sender: str          # 发送者 contact_id
    receiver: str        # 接收者 contact_id
    content: str         # 消息内容
    msg_type: str = "chat" # chat 或 system

class IMResponse(BaseModel):
    status: str          # "success" 或 "failed"
    msg_id: str
    error: Optional[str] = None
```

---

### 4. Server 设计要点 (`im-server/main.py`)

使用 `FastAPI` 的 `WebSocket` 模块。

- **Registry (注册表)**: `Map<string, WebSocket>`
- **Connection Handling**:
  - `On Connect`: 将 `contact_id` 与映射绑定。
  - `On Message`:
    1. 解析 `receiver`。
    2. 检查 `registry.get(receiver)`。
    3. 如果存在，`ws.send_json()`。
    4. 给发送方回执。
  - `On Disconnect`: 从注册表中移除，防止内存泄漏。

---

### 5. Client 设计要点 (`im-client/client.py`)

使用 `websockets` 异步库。

- **Lifecycle**:
  - `connect(contact_id)`: 建立连接。
  - `listen()`: 开启一个后台协程，专门负责接收并触发回调函数 `on_message`。
  - `send(to, content)`: 发送格式化后的 JSON。

---

### 6. 开发优先级 (Roadmap)

| 阶段        | 目标           | 关键点                                                 |
| :---------- | :------------- | :----------------------------------------------------- |
| **Phase 1** | **连通性测试** | 实现 Server 能识别 `contact_id` 并打印“某某已上线”。   |
| **Phase 2** | **点对点转发** | 实现 Agent A 发消息给 Agent B，B 终端能实时打印出来。  |
| **Phase 3** | **状态回执**   | A 发送后，Server 必须告知 A “发送成功”或“对方不在线”。 |

---

## 💡 开发提示：如何处理“不在线”？

在最简模式下，我们**不存储离线消息**。

- **Server 逻辑**：如果 `receiver_id` 不在 `active_connections` 字典里，直接给发送者回一个 JSON：`{"status": "failed", "reason": "target_offline"}`。
- **Agent 逻辑**：Agent 收到这个回执后，可以自行决定是“稍后重试”还是“报错给用户”。
