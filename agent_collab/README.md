# agent_collab — 两个本地 Agent 借 im-server 互相通信

两个独立进程里的 Claude Agent，**不共享内存**，只能通过 `im-server` 的
WebSocket 互发消息来完成一次协作：需求方 **alice** 委托执行方 **bob** 去扫描
本机的 Python 代码规模，bob 调用本地工具拿到真实数据回报，alice 验收收尾。

## 分层

| 文件 | 职责 |
|---|---|
| `protocol.py` | 会话层协议：消息信封、意图标签、轮次上限（防无限往返） |
| `transport.py` | 传输层：**复用 `im-client` 的 WebSocket 链路** + 在线发现 |
| `fs_tool.py` | 任务能力：本地 Python 代码规模扫描（bob 独有，alice 没有 → 协作是"必需"的） |
| `brain.py` | Agent 大脑：`claude_agent_sdk` 会话 + 进程内工具 + 三重终止保障 |
| `run_agent.py` | 入口：跑单个 Agent |
| `run_demo.py` | 入口：一键起 server + alice + bob |

通信链路：

```
alice 的 brain ──tool──▶ IMTransport ──▶ IMClient ──WebSocket──▶ im-server
                                                                     │ 路由转发
bob   的 brain ◀──push── IMTransport ◀── IMClient ◀──WebSocket──────┘
```

`transport.py` 在 `im-client` 之上只补了三件事：把"收到的消息"经 `IMClient.on_message`
推到一个 `asyncio.Queue`（让大脑能 `await recv()` 实时取信）、连上即在 server 登记并轮询
`/health` 发现对方、收发统一走 `protocol.py` 的信封。

## 准备

```bash
pip install -r agent_collab/requirements.txt
```

`brain.py` 通过 `claude_agent_sdk` 复用本机 `claude` CLI 的 OAuth 登录态，**不需要
API key**。请先确保 `claude` CLI 已登录（`claude` 能正常跑起来）。

## 运行

### 协作场景（`--scenario`）

| 场景 | 说明 | 能力分布 |
|---|---|---|
| `scan`（默认） | alice 委托 bob 扫描本地 Python 代码规模 | 仅 bob 有 `scan_python_project` |
| `mutual` | **双向依赖**：协作实现 `slugify(s)`，bob 写代码、alice 跑隐藏验收测试，靠失败用例反馈来回收敛 | bob 有 `read/write_solution`，alice 有 `run_acceptance`——谁都单独完不成 |

### 方式 A：一键演示（推荐）

自动拉起 `im-server`，并发跑 alice 和 bob：

```bash
python -m agent_collab.run_demo                  # scan 场景
python -m agent_collab.run_demo --scenario mutual  # 双向依赖场景
```

### 方式 B：手动分进程（更贴近"两台机器"）

```bash
# 1) 先起 im-server
cd im-server && uvicorn main:app --port 8000

# 2) 执行方 bob 就位
python -m agent_collab.run_agent --role bob

# 3) 需求方 alice 带目标开场
python -m agent_collab.run_agent --role alice \
    --goal "帮我统计 im-server 目录的 Python 代码规模"
```

跑双向依赖场景就两边都加 `--scenario mutual`（alice 不传 `--goal` 则用场景默认目标）：

```bash
python -m agent_collab.run_agent --role bob   --scenario mutual
python -m agent_collab.run_agent --role alice --scenario mutual
```

### 验证（不需要模型/SDK，确定性跑通）

```bash
python -m agent_collab.test_transport   # 连接/发现/双向收发/送达回执/离线告知
python -m agent_collab.test_auth        # 身份验证：正确 token 放行、错误 token 拒绝
```

演示物料（时序图 + 终端实录）见 [演示文档](../docs/agent-collab-demo.md)；每次运行存档见 [cache/](./cache/)。

## 稳定收发与身份验证

- **送达确认**：`transport.send()` 等 server 回执——`success`（已送达）/ `target_offline`
  （对方不在线）/ 超时，并告知模型。终端里 `→ send … «success»` 末尾即回执。
- **连接鉴权（opt-in）**：给 server 配 `IM_AUTH_TOKENS="alice:secretA,bob:secretB"` 即开启，
  各 Agent 用 `--token` 提供密钥，错误/冒名 token 会被拒。不配则默认不鉴权（本地零负担）。

## 三重终止（不陷入无限往返）

1. **finish 工具**（软）：Agent 自己判断任务交付完毕，主动收尾；
2. **`protocol.MAX_ROUNDS`**（协议）：信封轮次触顶，工具层强制 `end=true`；
3. **`max_turns` / nudge 上限**（兜底）：SDK 层与驱动循环的硬底线。

## 接远端 Agent

当前发现走"本地 server 在线表"（`/health`）。要让 alice/bob 跑在不同机器上，
只需把两端的 `--server-ws` / `--server-http` 指向同一台公网 `im-server`，链路其余不变。
