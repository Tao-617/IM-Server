"""会话层协议 —— 架在 IMMessage 之上的"一次协作怎么推进/结束"。

IMMessage 只规定了"一条消息怎么从 A 到 B"（sender/receiver/content）。
但"一次协作如何开场、如何推进、如何判定完成、如何防止无限往返"它不管。
这一层就补这个：把一个结构化信封 (envelope) 塞进 IMMessage.content 里。

信封格式（content 字段里是这段 JSON 的字符串）：
    {
      "v": 1,                 # 协议版本，便于将来兼容远端 Agent
      "from": "alice",        # 冗余的发送者身份（IMMessage 也有，但信封自带便于离线核对）
      "intent": "ASK",        # 见 INTENTS，下游据此决定怎么推进
      "round": 3,             # 第几轮，超过 MAX_ROUNDS 强制收尾，防死循环
      "text": "……",          # 给对方 Agent 读的自然语言内容
      "end": false            # true = 发送方就此结束协作，收方应随即 finish
    }
"""

import json
from typing import Any, Dict

PROTOCOL_VERSION = 1

# 一次协作允许的最大往返轮数。超过即强制收尾——这是"不陷入无限往返"的硬底线，
# 与 Agent 自己调用 finish（软终止）双保险。
MAX_ROUNDS = 10

# 意图标签：让收方 Agent 不必"猜"对方想干什么，直接按 intent 推进协作。
INTENTS = {
    "HELLO",    # 打招呼 / 自我介绍，建立链路后的第一句
    "ASK",      # 提出需求 / 委托一件事
    "WORKING",  # 告知"我在做了"，避免对方以为失联
    "RESULT",   # 交付一次结果
    "CONFIRM",  # 确认收到 / 验收通过
    "BYE",      # 收尾告别（通常配合 end=true）
}


def make_envelope(sender: str, intent: str, text: str, round_no: int, end: bool = False) -> Dict[str, Any]:
    """构造一个协议信封。intent 不在 INTENTS 内会被放行但打标记，便于排查。"""
    return {
        "v": PROTOCOL_VERSION,
        "from": sender,
        "intent": intent if intent in INTENTS else f"?{intent}",
        "round": round_no,
        "text": text,
        "end": bool(end),
    }


def dumps(envelope: Dict[str, Any]) -> str:
    return json.dumps(envelope, ensure_ascii=False)


def loads(raw: str) -> Dict[str, Any]:
    """把 IMMessage.content 解析回信封；非协议消息降级成一个 text 信封。"""
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "intent" in data:
            return data
    except (json.JSONDecodeError, TypeError):
        pass
    return {"v": PROTOCOL_VERSION, "from": "?", "intent": "?", "round": -1, "text": str(raw), "end": False}
