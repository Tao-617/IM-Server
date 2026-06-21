"""从某个 Agent 的 chatbox.jsonl 回填运行记录到 cache/。

chatbox.jsonl 是 im-client 的持久化日志，append-only、历次运行混在一起、且没有运行边界。
本工具按"每次协作都以 end=true 收尾"这一约定把它切成一段段，逐段写成
cache/run_<时间戳>_chatbox/ 下的 run.json + transcript.md。

    python -m agent_collab.cache_from_chatbox              # 默认读 data/alice 的 main 窗口
    python -m agent_collab.cache_from_chatbox --agent bob  # 读 bob 的
    python -m agent_collab.cache_from_chatbox --last       # 只回填最近一次运行

注意：chatbox 不存每条消息的时间戳，故记录里用 seq（顺序号）代替 ts。
"""

import argparse
import json
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent
_CACHE_DIR = _HERE / "cache"


def _load_envelopes(chatbox: Path) -> list:
    """读 chatbox.jsonl，把每行的 content 解析成信封，按文件顺序返回。"""
    out = []
    for line in chatbox.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            env = json.loads(msg.get("content", ""))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(env, dict) or "intent" not in env:
            continue
        out.append({
            "from": env.get("from", msg.get("sender", "?")),
            "to": msg.get("receiver", "?"),
            "intent": env.get("intent"),
            "round": env.get("round"),
            "end": bool(env.get("end")),
            "text": env.get("text", ""),
        })
    return out


def _split_runs(envelopes: list) -> list:
    """以 end=true 作为一次运行的收尾，切分成多段。"""
    runs, cur = [], []
    for env in envelopes:
        cur.append(env)
        if env["end"]:
            runs.append(cur)
            cur = []
    if cur:  # 末尾未正常收尾的残段也算一次
        runs.append(cur)
    return runs


def _write_run(run: list, stamp: str) -> Path:
    run_dir = _CACHE_DIR / f"run_{stamp}_chatbox"
    run_dir.mkdir(parents=True, exist_ok=True)

    ended = any(e["end"] for e in run)
    messages = [{"seq": i + 1, **e} for i, e in enumerate(run)]
    payload = {
        "source": "chatbox.jsonl (回填，无精确时间戳)",
        "ok": ended,
        "messages": messages,
    }
    (run_dir / "run.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# 协作运行记录（回填自 chatbox）— {stamp}",
        "",
        f"- 结果：{'✅ 以 end=true 正常收尾' if ended else '⚠️ 残缺段（未见收尾）'}"
        f"（经 im-server 转发，{len(run)} 条消息）",
        "- 来源：chatbox.jsonl，无逐条时间戳，用 seq 顺序号代替。",
        "",
        "| seq | 发送方 → 接收方 | intent | round | end | 内容 |",
        "|---|---|---|---|---|---|",
    ]
    for m in messages:
        text = m["text"].replace("\n", " ").replace("|", "\\|")
        if len(text) > 90:
            text = text[:90] + "…"
        lines.append(
            f"| {m['seq']} | {m['from']} → {m['to']} | {m['intent']} | "
            f"{m['round']} | {'是' if m['end'] else ''} | {text} |"
        )
    lines.append("")
    (run_dir / "transcript.md").write_text("\n".join(lines), encoding="utf-8")
    return run_dir


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="从 chatbox.jsonl 回填运行记录到 cache/")
    parser.add_argument("--agent", default="alice", help="读哪个 Agent 的 chatbox（contact_id）")
    parser.add_argument("--window", default="main", help="窗口 chat_id")
    parser.add_argument("--data-dir", default=None, help="data 根目录（默认 仓库根/data）")
    parser.add_argument("--last", action="store_true", help="只回填最近一次运行")
    args = parser.parse_args(argv)

    data_root = Path(args.data_dir) if args.data_dir else _REPO_ROOT / "data"
    chatbox = data_root / args.agent / "windows" / args.window / "chatbox.jsonl"
    if not chatbox.exists():
        print(f"找不到 chatbox: {chatbox}")
        return 1

    runs = _split_runs(_load_envelopes(chatbox))
    if not runs:
        print("chatbox 里没有可解析的协作信封。")
        return 1
    if args.last:
        runs = runs[-1:]

    for i, run in enumerate(runs, 1):
        run_dir = _write_run(run, stamp=f"{args.agent}_{i:02d}")
        print(f"已写入 {run_dir}  （{len(run)} 条消息）")
    print(f"共回填 {len(runs)} 次运行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
