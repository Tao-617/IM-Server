# agent_collab 设计与交付文档

针对《[题目：让本地 Agent 通信](./agent-collab-task.md)》的实现说明。一句话：两个独立进程里的
Claude Agent，不共享内存，仅通过 `im-server` 的 WebSocket 互发消息，完成一次"需求方委托
执行方扫描本地代码规模"的协作，并在任务交付后明确收尾。

实测证据见 [演示文档](./agent-collab-demo.md) 与 [`cache/`](../agent_collab/cache/) 下的真实运行存档
（`alice`/`bob` 双方 `done=True`）。

---

## 1. 通信通道：是什么，为什么这么选

**通道 = 一个中心化的 WebSocket 转发服务（`im-server`）+ 每端一个长连接客户端（`im-client`）。**

```
alice.brain ──tool──▶ IMTransport ──▶ IMClient ──WS──▶ im-server
                                                          │ 按 contact_id 路由转发
bob.brain   ◀──push── IMTransport ◀── IMClient ◀──WS─────┘
```

为什么选中心化 WebSocket，而不是 P2P 直连：

- **发现简单**：本地 Agent 没有固定端口/地址，两两 P2P 还要解决 NAT、端口协商。挂到一个
  已知地址的 server 上，"在线"这件事天然有了单一事实来源。
- **双向实时**：WebSocket 全双工，消息一到就推给对端，无需轮询；契合"Agent 等对方下一句"
  的阻塞式协作节奏。
- **天然为远端留口**：今天 server 在 `localhost`，明天换成一台公网机器，两端只改 URL，链路
  其余不变——满足题目"为远端 Agent 留出空间"。
- **复用而非重造**：仓库里 `im-server`/`im-client` 已经把路由、重连、消息持久化做好了，
  `agent_collab` 只在其上薄薄加一层会话协议与 Agent 大脑。

`im-server` 是**纯转发、不存离线消息**：收到 A 发给 B 的消息，B 在线就转发并给 A 回
`success` 回执，不在线就回 `target_offline`。

**送达确认**：`transport.send()` 会 `await` 这条回执再返回——发送方据此确切知道"送到了 /
对方不在线 / 超时"，并把结果告诉模型（`brain.send_to_peer`）。这就把"稳定收发"补成真：不是
盲发，而是有反馈的发。终端里每条 `→ send … «success»` 末尾的 `«…»` 就是这条回执。

---

## 2. 注册与发现机制（本地/远端兼容）

分两步，都落在 `transport.py`：

1. **注册**：Agent 启动即用自己的 `contact_id` 连上 server 的 `/ws`。server 在内存里维护
   `{(contact_id, chat_id): WebSocket}` 路由表——"连上"就等于"注册在线"。
2. **发现**：`discover()` 先调 `POST /contacts/{me}/add?contact_id={peer}` 把对方登记为
   联系人，再轮询 `GET /health`（返回当前在线表 `{contact_id: [chat_id...]}`），直到看见
   `peer` 出现或超时。

**发现来源是一个可替换的接口**，这是兼容远端的关键：当前实现把"在线表"指向**本地 server 的
`/health`**；要接入远端 Agent，只需把 `discover()` 的数据源换成远端注册中心的接口（同样是
"查一个名录看对方在不在"），其余收发链路一行不用动。换句话说，发现机制对"对方是本地进程还是
远端机器"无感——它只认 `contact_id` 和一个能查在线状态的 HTTP 端点。

---

## 3. 通信协议长什么样

分两层，职责清晰：

**传输层（`im-server/protocol.py` 的 `IMMessage`）** —— 管"一条消息怎么从 A 到 B"：

```json
{ "msg_id": "...", "sender": "alice", "receiver": "bob",
  "content": "<信封 JSON 字符串>", "msg_type": "chat",
  "sender_chat_id": "main", "receiver_chat_id": null }
```

- **身份识别**：`sender`/`receiver` 就是双方的 `contact_id`；server 据此路由。
  `receiver_chat_id=null` 表示广播给该 contact 的所有窗口（本场景每端一个窗口）。

**会话层（`agent_collab/protocol.py` 的信封 envelope）** —— 管"一次协作怎么推进/结束"，
塞在 `IMMessage.content` 里：

```json
{ "v": 1, "from": "alice", "intent": "ASK", "round": 3, "text": "……", "end": false }
```

- **协作推进**：`intent` ∈ `{HELLO, ASK, WORKING, RESULT, CONFIRM, BYE}`，让收方不必"猜"
  对方想干什么，直接按意图推进。`round` 记录轮次。
- **终止判定（三重保障，对应"不陷入无限往返"）**：
  1. **`finish` 工具（软）**：Agent 自己判断任务交付完毕，主动收尾；
  2. **`MAX_ROUNDS`（协议）**：信封轮次触顶，发送工具强制把 `end=true` 打上，要求收敛；
  3. **`max_turns` / nudge 上限（兜底）**：SDK 层和驱动循环的硬底线，模型即使"卡住"也会停。

  收到 `end=true` 即提示对端调用 `finish`。实测 2 轮（ASK → RESULT → CONFIRM/END）就干净收尾。

---

## 4. 接入了哪种本地 Agent / 如何接其他与远端

- **本地运行时 = Claude Code（`claude` CLI）**，经 `claude_agent_sdk` 的 `ClaudeSDKClient`
  接入。每个 Agent = 一个 SDK 会话，复用本机 `claude` 的 **OAuth 登录态，零 API key**
  （在 SDK 子进程里把 `ANTHROPIC_API_KEY` 等覆盖为空串强制回落到 OAuth）。
- 给模型的不是聊天框，而是**进程内 MCP 工具**：`send_to_peer`、`wait_for_peer`、`finish`、
  （bob 独有）`scan_python_project`。模型自己决定何时发、何时等、何时收尾。
- **接其他 Agent 运行时**（如 Codex）：只要它也能把消息收发包装成"发一条信封 / 等一条信封"
  两个动作，就能复用同一条 `IMTransport` + 协议，`brain.py` 换成对应 SDK 即可。
- **接远端 Agent**：见 §2，把发现源换成远端名录、server 换成公网地址即可，协议与工具不变。

---

## 5. 协作场景

提供两个场景（`run_demo --scenario {scan,mutual}`），共用同一套传输/协议/驱动循环
（`brain.run_session`），只是各自的提示词与工具不同。

**场景一 · 代码规模问询（`scan`，默认）**：`alice`（需求方）想知道 `im-server` 目录的 Python
代码规模，但她**没有访问文件系统的能力**；`bob`（执行方）**独有** `scan_python_project` 能读本机
磁盘。于是这件事**必须靠协作**——满足题目"调用至少一种工具/外部能力真正推进任务"，且结果真实可复现。
流程：`ASK` → `bob` 调工具 `RESULT` 回报 → `alice` 核对后 `CONFIRM(end=true)` → 双方 `finish`。

**场景二 · 双向依赖实现 slugify（`mutual`）**：能力刻意**互补**——`bob` 能 `read/write_solution`
改 `sandbox_mutual/solution.py`（写代码）但**看不到测试**；`alice` 能 `run_acceptance` 跑**隐藏验收
用例**（验收）但**不能写代码**。谁都单独完不成，必须来回"改→测→反馈→再改"收敛。`alice` 刻意不剧透
标点/数字等边界规则，靠**失败用例反馈**逐步暴露，`bob` 据此迭代到 6/6 通过。实测约 3 轮收敛
（4/6 → 5/6 → 6/6），是更能体现"协商收敛"的复杂场景。共享的 `solution.py` 类比共享仓库 + CI。

---

## 6. 调研 / 遇到的问题 / 怎么解决

| 问题 | 现象 | 解决 |
|---|---|---|
| `IMClient` 只有**轮询**通知（`notify_interval`），没有实时推送 | Agent 想 `await` 拿下一条消息，但轮询有延迟、且 demo 把间隔设成了 3600s | 给 `IMClient` 加 `on_message(callback, chat_id)` **push 回调**，在 `_ws_listener` 里消息一到就触发，喂进 `asyncio.Queue` |
| 本地回环 HTTP 被**系统代理**拦截 | `httpx` 请求 `127.0.0.1` 返回 `502 Bad Gateway`（`curl` 却正常） | `httpx` 默认 `trust_env=True` 会读系统代理；所有访问 server 的客户端改为 `trust_env=False` |
| Windows 控制台 **cp1252** 编码 | 打印中文 `UnicodeEncodeError` 崩溃 | 入口脚本 `reconfigure(encoding="utf-8")`；server 子进程传 `PYTHONIOENCODING=utf-8` |

---

## 7. 要支撑真实多 Agent 协作网络，还会补什么

> 其中"送达确认"和"最小身份验证"已在本仓库落地（见下方✅），其余仍是后续项。

- **可靠投递**：✅ 已有送达确认（`success`/`target_offline` 回执回传给发送方）；仍缺
  离线消息存储 + 自动重传（现在 server 不存离线消息，重试由 Agent 决定）。
- **身份与鉴权**：✅ 已加最小连接鉴权——server 配置 `IM_AUTH_TOKENS` 后按 `contact_id`
  校验 token，错误 token 被拒（防冒名，见 `test_auth.py`）；生产级还需签名信封 + 证书/mTLS、
  按会话授权。
- **发现服务**：把 `/health` 升级为独立注册中心（带 TTL 心跳、按能力/标签检索 Agent），
  支持跨机房、多 server 联邦。
- **多方与寻址**：群组会话、广播/组播、消息路由表持久化与水平扩展（多 server + 共享状态）。
- **会话编排**：超时/取消/补偿、任务态机持久化（断点续跑）、防活锁的更细仲裁。
- **可观测性**：结构化日志、链路追踪（一次协作的全链路 trace）、配额与限流。
- **协议演进**：信封已带 `v` 版本位，需配套兼容协商与 schema 校验。

---

## 8. 完成任务用到的工具

- **框架/库**：`im-server`（FastAPI + WebSocket 转发）、`im-client`（`websockets` 长连接 +
  文件持久化）、`claude_agent_sdk`（接 Claude Code 运行时 + 进程内 MCP 工具）、`httpx`
  （发现用 HTTP）、`uvicorn`（跑 server）、`pydantic`（消息模型）、`filelock`（消息文件锁）。
- **Agent 能力工具**：`scan_python_project`（本地代码规模扫描，bob 独有的"外部能力"）、
  以及协作原语 `send_to_peer` / `wait_for_peer` / `finish`。
- **底层 Agent 运行时**：Claude Code（`claude` CLI，OAuth 登录态）。

---

## 运行方式（复现）

```bash
pip install -r agent_collab/requirements.txt          # 需本机 claude CLI 已登录
python -m agent_collab.run_demo                        # 一键：起 server + alice + bob（scan 场景）
python -m agent_collab.run_demo --scenario mutual      # 双向依赖场景
python -m agent_collab.test_transport                  # 仅验证传输层（不需要 SDK/模型）
```

详见 [agent_collab/README.md](../agent_collab/README.md) 与 [演示文档](./agent-collab-demo.md)。
