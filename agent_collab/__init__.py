"""agent_collab — 两个本地 Agent 端到端协作的最小原型。

四层结构：
  protocol.py   会话层协议（消息信封、意图、轮次上限）
  transport.py  传输层（复用 im-client 的 WebSocket 链路 + 发现）
  fs_tool.py    任务能力（本地 Python 代码规模扫描）
  brain.py      Agent 大脑（claude_agent_sdk 会话 + 进程内工具 + 终止）

入口见 run_agent.py（单个 Agent）和 run_demo.py（一键起 Server + 两个 Agent）。
"""
