"""双向依赖场景 —— 两个 Agent 各持一半能力，谁都单独完不成，必须协作收敛。

任务：实现 `slugify(s)`（把任意字符串转成 URL slug）。两边能力刻意互补：

  · alice（验收方）：手里有【隐藏的验收测试】，能 run_acceptance 跑测试拿到通过情况，
    但【不能写代码】。她只能把目标和「失败的用例」反馈给 bob。
  · bob（开发方）：能 read_solution / write_solution 改 `sandbox_mutual/solution.py`，
    但【看不到 alice 的测试】，只能靠她的反馈判断对不对。

于是这是真正的相互依赖：bob 不靠 alice 跑测试就不知道自己对没对；alice 不靠 bob
就改不动代码。双方来回「改→测→反馈→再改」直到全部用例通过，alice 才 CONFIRM 收尾。

工作产物 `solution.py` 是两边共享的「代码库」（bob 写、alice 验），类比共享仓库 + CI。
"""

from pathlib import Path
from typing import Any, Dict, List

from . import brain, protocol
from .transport import IMTransport

# ── 沙箱工作区 ────────────────────────────────────────────────────────────
_WS_DIR = Path(__file__).resolve().parent / "sandbox_mutual"
_SOLUTION = _WS_DIR / "solution.py"

_STUB = '''"""bob 在这里实现 slugify（初始为待实现的桩）。"""


def slugify(s):
    # TODO: 待 bob 实现
    return s
'''

# alice 手里的隐藏验收用例（bob 看不到，只能从 alice 的反馈里推断规则）。
_CASES = [
    ("Hello World", "hello-world"),
    ("Python 3.12!", "python-312"),
    ("  Multiple   Spaces  ", "multiple-spaces"),
    ("Already-Slugged", "already-slugged"),
    ("Special@#$Chars", "specialchars"),
    ("Trailing--Hyphens--", "trailing-hyphens"),
]

# 交给 alice 的任务目标：刻意只给「大方向」，不点破标点/数字等边界规则——
# 这些细节由 alice 通过失败用例逐步暴露给 bob，从而真正走出「改→测→反馈→再改」的收敛过程。
GOAL = (
    "请 bob 实现 slugify(s)：把任意字符串转成干净的 URL slug（单词小写、用连字符连接）。"
    "细节规则我手上有一套隐藏验收用例，你先按理解实现，我来跑测试、把不通过的用例反馈给你。"
)


def setup_workspace(reset: bool = False) -> Path:
    """准备沙箱：reset=True 或文件不存在时，写回初始桩。"""
    _WS_DIR.mkdir(parents=True, exist_ok=True)
    if reset or not _SOLUTION.exists():
        _SOLUTION.write_text(_STUB, encoding="utf-8")
    return _SOLUTION


def _run_acceptance() -> Dict[str, Any]:
    """加载当前 solution.py，对隐藏用例跑测试，返回首个失败用例。"""
    if not _SOLUTION.exists():
        return {"ok": False, "error": "solution.py 不存在（bob 还没写）"}
    code = _SOLUTION.read_text(encoding="utf-8")
    ns: Dict[str, Any] = {}
    try:
        exec(compile(code, str(_SOLUTION), "exec"), ns)
    except Exception as e:  # noqa: BLE001  bob 可能写出语法/运行错误
        return {"ok": True, "passed": False, "total": len(_CASES), "passed_count": 0,
                "first_fail": None, "error": f"代码无法加载: {e!r}"}
    fn = ns.get("slugify")
    if not callable(fn):
        return {"ok": True, "passed": False, "total": len(_CASES), "passed_count": 0,
                "first_fail": None, "error": "未定义 slugify(s) 函数"}

    passed_count = 0
    first_fail = None
    for inp, expected in _CASES:
        try:
            got = fn(inp)
        except Exception as e:  # noqa: BLE001
            got = f"<异常 {e!r}>"
        if got == expected:
            passed_count += 1
        elif first_fail is None:
            first_fail = {"input": inp, "expected": expected, "got": got}
    return {"ok": True, "passed": first_fail is None, "total": len(_CASES),
            "passed_count": passed_count, "first_fail": first_fail, "error": None}


# ── 角色工具 ──────────────────────────────────────────────────────────────

def _alice_tools(role: str, transport: IMTransport, state: Dict[str, Any]) -> List[Any]:
    from claude_agent_sdk import tool

    @tool("run_acceptance", "对 bob 的 solution.py 跑隐藏验收测试", {})
    async def run_acceptance(args: Dict[str, Any]) -> Dict[str, Any]:
        r = _run_acceptance()
        brain._emit(role, f"⚙ run_acceptance -> passed={r.get('passed')} "
                          f"{r.get('passed_count')}/{r.get('total')} fail={r.get('first_fail')}")
        return {"content": [{"type": "text", "text": protocol.dumps(r)}]}

    return [run_acceptance]


def _bob_tools(role: str, transport: IMTransport, state: Dict[str, Any]) -> List[Any]:
    from claude_agent_sdk import tool

    @tool("read_solution", "读取当前 solution.py 的内容", {})
    async def read_solution(args: Dict[str, Any]) -> Dict[str, Any]:
        text = _SOLUTION.read_text(encoding="utf-8") if _SOLUTION.exists() else "(文件不存在)"
        brain._emit(role, f"⚙ read_solution ({len(text)} 字符)")
        return {"content": [{"type": "text", "text": text}]}

    @tool("write_solution", "用新内容覆盖 solution.py", {"code": str})
    async def write_solution(args: Dict[str, Any]) -> Dict[str, Any]:
        code = args.get("code", "")
        setup_workspace(reset=False)  # 确保目录在
        _SOLUTION.write_text(code, encoding="utf-8")
        brain._emit(role, f"⚙ write_solution ({len(code)} 字符已写入)")
        return {"content": [{"type": "text", "text": f"已写入 solution.py（{len(code)} 字符）。"}]}

    return [read_solution, write_solution]


# ── 角色提示词 ────────────────────────────────────────────────────────────

def _alice_prompt(peer: str, goal: str) -> str:
    return brain._common_protocol("alice", peer, has_tool=False) + f"""
- run_acceptance(): 对 {peer} 写的 solution.py 跑你手里的【隐藏验收测试】，返回通过数与首个失败用例。

你的角色：验收方 / 需求方。你【能跑测试但不能写代码】，{peer}【能写代码但看不到你的测试】——
所以这件事必须靠你俩协作。

任务目标：{goal}

请你主动开场：用 HELLO+ASK 把【大方向】讲清楚（先别剧透标点、数字等细节规则，让 {peer}
按自己理解先实现一版），请 {peer} 实现 slugify 并写进 solution.py。
之后每当 {peer} 说"写好了"，你就调用 run_acceptance 跑测试：
  - 没全过：把【首个失败用例】（输入/期望/实际）原样、精确地用 RESULT/ASK 反馈给 {peer}，让他改；
  - 全过了：发一条 CONFIRM(end=true) 并随即 finish，summary 写最终通过情况。
不要自己写代码、不要编造测试结果，一切以 run_acceptance 返回为准。"""


def _bob_prompt(peer: str) -> str:
    return brain._common_protocol("bob", peer, has_tool=False) + f"""
- read_solution(): 读当前 solution.py。
- write_solution(code): 用完整新内容覆盖 solution.py。

你的角色：开发方。你【能改代码但跑不了 {peer} 的验收测试】，只能靠 {peer} 的反馈判断对错——
所以你必须和 {peer} 来回协作。

请先 wait_for_peer 等 {peer} 把需求讲清楚；理解后用 write_solution 实现 slugify，
然后用 RESULT 告诉 {peer}"写好了，请帮我跑测试"。{peer} 会把失败用例反馈给你，
你据此用 write_solution 修正，再请她复测。如此迭代，直到她确认全部通过（或发来 end=true），
再调用 finish 收尾。每次都写【完整】函数，不要只贴片段。"""


# ── 入口 ──────────────────────────────────────────────────────────────────

async def run(role: str, transport: IMTransport, goal: str, model: str = "sonnet") -> Dict[str, Any]:
    """跑双向依赖场景的一个 Agent。"""
    setup_workspace(reset=False)
    state = brain.new_state()
    core = brain._build_core_tools(role, transport, state)
    extra = _alice_tools(role, transport, state) if role == "alice" else _bob_tools(role, transport, state)
    system_prompt = _alice_prompt(transport.peer, goal) if role == "alice" else _bob_prompt(transport.peer)
    kickoff = "请开始你的协作。" if role == "alice" else "请就位，等待对方联系。"
    return await brain.run_session(role, transport, state, system_prompt, core + extra, model, kickoff)
