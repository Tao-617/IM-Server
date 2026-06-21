"""任务能力 —— Bob 独有的"看本地文件系统"的外部能力。

这是任务要求里的"调用至少一种工具/外部能力"。设计上刻意满足两点：
  - 真实：确实读 Bob 这台机器上的磁盘，Alice 那边没有这个能力，所以协作是"必需"的。
  - 可复现：纯函数式扫描，同一目录同一份代码每次结果一致，便于演示稳定复现。
"""

from pathlib import Path
from typing import Any, Dict


def scan_python(root: str, top_n: int = 3) -> Dict[str, Any]:
    """统计某目录下 Python 代码规模。

    返回:
        {
          "root": "agent",
          "ok": true,
          "file_count": 42,
          "total_lines": 9123,
          "largest": [{"path": "agent/core/runner.py", "lines": 612}, ...]
        }
    出错（路径不存在等）时返回 {"ok": false, "error": "..."}。
    """
    base = Path(root)
    if not base.exists():
        return {"root": root, "ok": False, "error": f"路径不存在: {root}"}
    if not base.is_dir():
        return {"root": root, "ok": False, "error": f"不是目录: {root}"}

    per_file = []
    total_lines = 0
    for py in base.rglob("*.py"):
        if "__pycache__" in py.parts:
            continue
        try:
            lines = sum(1 for _ in py.open("r", encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        total_lines += lines
        per_file.append({"path": str(py).replace("\\", "/"), "lines": lines})

    per_file.sort(key=lambda d: d["lines"], reverse=True)
    return {
        "root": root,
        "ok": True,
        "file_count": len(per_file),
        "total_lines": total_lines,
        "largest": per_file[:top_n],
    }
