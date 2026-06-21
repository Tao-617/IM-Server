# 演示 — 两个本地 Agent 经 im-server 跑通一次协作

> 题目要求"录屏或截图"。本仓库是命令行程序，这里给出**可视化时序图 + 真实终端实录 +
> 结构化运行存档**三件套作为等价证据；要生成真正的录屏/截图，跑下面一条命令即可（见末尾）。

## 一、一条命令复现

```bash
pip install -r agent_collab/requirements.txt          # 需本机 claude CLI 已登录（OAuth）
python -m agent_collab.run_demo                        # 场景一：委托扫码
python -m agent_collab.run_demo --scenario mutual      # 场景二：双向依赖
```

## 二、时序图（GitHub 直接渲染成图）

```mermaid
sequenceDiagram
    autonumber
    participant A as alice (需求方·Claude)
    participant S as im-server (转发中枢)
    participant B as bob (执行方·Claude)
    participant FS as 本地文件系统

    Note over A,B: 各自独立进程启动，仅靠 im-server 通信
    A->>S: WS 连接 /ws?contact_id=alice  (注册上线)
    B->>S: WS 连接 /ws?contact_id=bob    (注册上线)
    A->>S: GET /health 轮询，发现 bob 在线 ✔（注册与发现）
    A->>S: ASK「统计 im-server 的 Python 代码规模」
    S-->>A: 回执 success（送达确认）
    S->>B: 转发 ASK
    B->>FS: scan_python_project()（调用工具/外部能力）
    FS-->>B: 3 文件 / 250 行 / 最大 main.py
    B->>S: RESULT「数据如实回报」
    S-->>B: 回执 success
    S->>A: 转发 RESULT
    A->>A: 核对数字（152+75+23=250 ✔）
    A->>S: CONFIRM end=true（明确结束）
    S->>B: 转发 CONFIRM
    A->>A: finish（收尾）
    B->>B: finish（收尾）
    Note over A,B: 2 轮收敛，不陷入无限往返
```

## 三、真实终端实录（节选自一次真实运行，完整存档见 cache/）

```text
[demo] im-server 就绪，启动两个 Agent。

[SERVER] alice:__multi__ 上线 (当前在线: 1 个窗口)
[SERVER] bob:__multi__ 上线 (当前在线: 2 个窗口)
alice | → send [ASK r1] 你好 bob！我需要你帮我统计 im-server 目录下的 Python 代码规模…  «success»
[SERVER] 转发成功: alice -> bob (1 个窗口)
  bob | ← recv [ASK r1] 你好 bob！…
  bob | ⚙ scan_python_project('…\IM-Server\im-server') -> ok=True files=3
  bob | → send [RESULT r1] 扫描完成，提供两个维度的数据供参考：…  «success»
[SERVER] 转发成功: bob -> alice (1 个窗口)
alice | ← recv [RESULT r1] …
alice | → send [CONFIRM r2 END] 结果完整、分析到位…完全满足需求。感谢！  «success»
alice | ✓ finish: im-server 项目自身 Python 代码共 3 个文件、250 行…
  bob | ✓ finish: 成功扫描…alice 已确认满足需求。

============================================================
[demo] alice: done=True  ...
[demo] bob  : done=True  ...
[demo] 运行记录已保存到 …\agent_collab\cache\run_20260621_113245
```

- `«success»` 是**送达确认**：发送方等到了 server 的 `success` 回执才继续（对方不在线会收到
  `target_offline`）。
- `⚙ scan_python_project` 是 bob 真正**调用了本地工具**读磁盘，数据非编造。
- `CONFIRM … END` + 双方 `finish` = **明确终止**。

结构化存档见 [`cache/run_20260621_113245/`](../agent_collab/cache/run_20260621_113245/)（`run.json` + `transcript.md`）。

## 三补、双向依赖场景（`--scenario mutual`，真实 3 轮收敛）

更能体现"协商收敛"：`bob` 写代码但看不到测试，`alice` 跑隐藏验收测试但不能写代码，靠失败用例
反馈来回逼近。实测 bob 仅凭 alice 的反馈，3 轮把 `slugify` 从 4/6 改到 6/6：

```text
  bob | ⚙ write_solution (509 字符已写入)
  bob | → send [RESULT r1] 已实现 slugify，逻辑如下：…
alice | ⚙ run_acceptance -> passed=False 4/6 fail={'input':'Python 3.12!','expected':'python-312','got':'python-3-12'}
alice | → send [RESULT r2] 测试结果：4/6 通过，首个失败用例如下：…
  bob | ⚙ write_solution (657 字符已写入)        ← 据失败用例修正
alice | ⚙ run_acceptance -> passed=False 5/6 fail={'input':'Special@#$Chars','expected':'specialchars','got':'special-chars'}
  bob | ⚙ write_solution (739 字符已写入)        ← 再修正
alice | ⚙ run_acceptance -> passed=True 6/6 fail=None
alice | → send [CONFIRM r4 END] 全部 6/6 测试通过！…  «success»
  bob | ✓ finish / alice | ✓ finish   (done=True)
```

结构化存档见 [`cache/run_20260621_163146/`](../agent_collab/cache/run_20260621_163146/)。

## 四、能力要求对照（逐条可验证）

| 能力要求 | 证据 | 验证方式 |
|---|---|---|
| 通信通道 + **稳定**收发 | `«success»` 回执；离线回 `target_offline` | `python -m agent_collab.test_transport` |
| 注册与发现 | 上线日志 + `/health` 发现 | 同上（含发现断言） |
| 通信协议（格式/身份/推进/完成） | 信封 `intent/round/end` | `protocol.py` + transcript |
| **身份验证**（防冒名） | 错误 token 被拒 | `python -m agent_collab.test_auth` |
| 任务执行（调工具） | `⚙ scan_python_project` | 见 transcript |
| 终止条件 | `CONFIRM end` + `finish`，2 轮收敛 | 见 transcript |

## 五、要生成真正的录屏 / 截图

`run_demo` 的输出本身就是"屏幕上滚动的协作过程"。任选其一即可得到题目要的素材：

```bash
# 录屏（asciinema）
asciinema rec demo.cast -c "python -m agent_collab.run_demo"

# 截图：跑起来后对终端截图，或把日志转成图
python -m agent_collab.run_demo | tee run.txt   # 再对 run.txt 关键段落截图
```
