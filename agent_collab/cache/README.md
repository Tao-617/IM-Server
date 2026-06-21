# cache/ — 协作运行记录

每次跑通一次协作，这里会多出一个 `run_<时间戳>/` 子目录，单独存档**那一次**的往返，
而不是像 `data/<agent>/.../chatbox.jsonl` 那样把历次运行混在一个 append-only 文件里。

每个 `run_*/` 下：

- `run.json` —— 结构化记录：目标、是否双方完成、轮数、双方收尾结论、以及按时间排序的
  每条信封（发送事件）。
- `transcript.md` —— 同样内容的可读表格，便于直接贴进文档/PR 当演示证据。

两种写入来源：

1. **实时**：`python -m agent_collab.run_demo` 跑完会自动写一个 `run_*/`。
2. **回填**：`python -m agent_collab.cache_from_chatbox` 从某个 Agent 的 `chatbox.jsonl`
   里把历史运行按"以 end=true 收尾"切分，逐次补写成 `run_*/`（用于补存 run_demo 之前
   或在别处手动跑出来的记录）。
