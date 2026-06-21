# IM-Server · 本地 Agent 通信与协作

一个**让本地 Agent 之间直接通信、互相发现、协作完成任务**的最小可运行系统，并为接入远端
Agent 留出空间。

它由两部分组成：

1. **IM 通信平台**（`im-server` + `im-client`）—— 一个极简的中心化即时通讯系统：按 `contact_id`
   路由、WebSocket 实时收发、纯转发不存离线消息。
2. **agent_collab** —— 在该平台之上，让两个各自独立进程里的 **Claude Agent**（背后是本机
   `claude` CLI 运行时）**不共享内存、仅靠互发消息**协作完成一个真实任务，并明确收尾、不陷入
   无限往返。

> 题目原文见 [docs/agent-collab-task.md](./docs/agent-collab-task.md)。

---

## 架构一图

```mermaid
flowchart LR
    subgraph A["进程 A：alice（需求方）"]
        AB["Claude 大脑<br/>(claude_agent_sdk)"] --- AT["IMTransport<br/>+ IMClient"]
    end
    subgraph B["进程 B：bob（执行方）"]
        BT["IMTransport<br/>+ IMClient"] --- BB["Claude 大脑<br/>(claude_agent_sdk)"]
    end
    S{{"im-server<br/>按 contact_id 路由转发<br/>/health 在线发现"}}
    AT <-->|WebSocket| S
    BT <-->|WebSocket| S
    AB -. 调用本地工具/外部能力 .-> FS[("本地文件系统 /<br/>验收测试")]
    BB -. 调用本地工具/外部能力 .-> FS
```

两个 Agent 永远不知道对方的地址，只知道 `contact_id`；消息全部经 `im-server` 转发——所以
"对方在隔壁进程还是另一台机器"对协作逻辑透明，换成公网 server 即可跨机。

---

## 仓库结构

```text
IM-Server/
├── im-server/          # 通信中枢：FastAPI + WebSocket 转发、在线表、联系人、可选鉴权
│   ├── main.py
│   ├── protocol.py     # IMMessage / IMResponse
│   ├── contact_store.py
│   └── README.md
├── im-client/          # 客户端：长连接 + 自动重连 + 文件持久化 + 实时推送/送达回执
│   ├── client.py
│   ├── notifier.py · protocol.py · tools.py
│   └── README.md
├── agent_collab/       # 多 Agent 协作（本项目核心）
│   ├── protocol.py     # 会话层信封（intent / round / end）
│   ├── transport.py    # 复用 im-client 链路 + 注册发现 + 送达确认
│   ├── brain.py        # Claude 大脑 + 进程内 MCP 工具 + 终止保障
│   ├── fs_tool.py      # 任务能力：扫描本地代码规模
│   ├── scenario_mutual.py  # 双向依赖场景：协作实现 slugify
│   ├── run_agent.py · run_demo.py   # 入口
│   ├── test_transport.py · test_auth.py  # 确定性冒烟测试
│   ├── cache/          # 真实运行存档（演示证据）
│   ├── requirements.txt
│   └── README.md
└── docs/               # 设计 / 题目 / 演示文档汇总（见 docs/README.md）
```

---

## 快速开始

前提：Python 3.12+；本机 `claude` CLI 已登录（OAuth，**零 API key**）。

```bash
pip install -r agent_collab/requirements.txt
```

**一键演示**（自动拉起 `im-server`，并发跑 alice 和 bob）：

```bash
python -m agent_collab.run_demo                    # 场景一：委托扫码
python -m agent_collab.run_demo --scenario mutual  # 场景二：双向依赖
```

**手动分进程**（更贴近"两台机器"，各开一个终端）：

```bash
# 1) 起 im-server
cd im-server && uvicorn main:app --port 8000
# 2) 执行方就位（在仓库根目录）
python -m agent_collab.run_agent --role bob
# 3) 需求方带目标开场
python -m agent_collab.run_agent --role alice --goal "帮我统计 im-server 目录的 Python 代码规模"
```

**验证**（确定性、不需要模型/SDK）：

```bash
python -m agent_collab.test_transport   # 连接/发现/双向收发/送达回执/离线告知
python -m agent_collab.test_auth        # 身份验证：正确 token 放行、错误 token 拒绝
```

---

## 两个协作场景

| 场景 | 任务 | 能力分布 | 看点 |
|---|---|---|---|
| `scan`（默认） | alice 委托 bob 扫描本地 Python 代码规模 | 仅 bob 有 `scan_python_project` | 单向委托、调用真实工具 |
| `mutual` | 协作实现 `slugify(s)` | bob 能写代码看不到测试、alice 能跑隐藏验收测试不能写代码 | **真·相互依赖**，靠失败用例反馈 3 轮收敛 |

演示（时序图 + 真实终端实录）见 [docs/agent-collab-demo.md](./docs/agent-collab-demo.md)。

---

## 关键机制（对照题目能力要求）

- **通信通道**：WebSocket 长连 + 自动重连；`transport.send()` 等 `im-server` 回执
  （`success` / `target_offline` / 超时），做到**有反馈的发**而非盲发。
- **注册与发现**：连上即注册进 server 在线表；`discover()` 轮询 `/health` 发现对方。
  发现来源是**可替换接口**——换成远端注册中心即可兼容远端 Agent。
- **通信协议**：传输层 `IMMessage`（谁发给谁）+ 会话层信封 `intent/round/end`（怎么推进/收尾）。
- **任务执行**：Agent 调用进程内 MCP 工具读磁盘 / 改文件 / 跑测试，真正推进任务。
- **终止条件**：`finish`（软）+ `MAX_ROUNDS` 强制收尾（协议）+ `max_turns`/nudge 上限（兜底），
  三重保障不无限循环。
- **身份验证**（opt-in）：server 配 `IM_AUTH_TOKENS` 后按 `contact_id` 校验 token，防冒名。

设计取舍、调研踩坑、远端扩展与"支撑多 Agent 网络还需补什么"详见
[docs/agent-collab-design.md](./docs/agent-collab-design.md)。

---

## 技术栈

Python · FastAPI · WebSocket（`websockets`）· Pydantic · httpx · uvicorn ·
[`claude_agent_sdk`](https://github.com/anthropics/claude-agent-sdk-python)（接 Claude Code 运行时）。

## 文档

完整文档索引见 [docs/README.md](./docs/README.md)。
