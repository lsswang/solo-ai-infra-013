# 纸张检测读数：受潮研判与复检复查流程

本项目用本地确定性合成读数实现了一套可重放、可审计、可复查的纸张受潮研判流程。
核心保证是：弱证据不会因支持度下溢或到达顺序/记录单位变化而跳回 `0.5`；修订、重播、
重排、无效输入和复检名额/回执均有明确状态与证据。

## 一键复现

```bash
# 依赖仅用于高精度参考和测试；核心数据结构与 SQLite 均为 Python 标准库
python -m pip install -r requirements.txt

# 生成固定语料：64 批 × 3,750 笔 = 240,000 笔读数
python -m paper_evidence.cli generate

# 13 个单元/状态机测试
python -m pytest -q

# 三个独立子进程重复回放，并生成 reports/benchmark_report.json 与 reports/REPORT.md
python run_benchmark.py
```

也可以单独运行一次端到端回放：

```bash
python -m paper_evidence.cli replay-once --run-index 1
```

默认热状态库放在 `/tmp/paper-evidence/`。当前 `/workspace` 是 virtiofs 挂载，
SQLite 在该文件系统上做大量索引查找会明显变慢；若需要把状态库放到指定位置：

```bash
python -m paper_evidence.cli replay-once --run-index 1 --state-dir /path/to/state
```

每次回放的完整结果始终写入 `reports/replay-run-<n>.json`，其中包含全部阶段审计、
512 条无效记录、12 个修订、重排比较、复查动作、回执和历史轮次。

## 最新实测结果

最终一次 `python run_benchmark.py`（三个独立进程，同一组语料）：

| 指标 | 三次最大值 | 验收线 | 结果 |
| --- | ---: | ---: | --- |
| 子进程端到端墙钟 | 8.613 s | ≤ 15 s | 通过 |
| 进程峰值 RSS（`ru_maxrss`） | 80.61 MiB | ≤ 192 MiB | 通过 |
| 高精度参考绝对偏差（参考 p ∈ [0.1, 0.9]） | 1.305e-14 | ≤ 1e-9 | 通过 |
| 回放内语义/流程校验 | 52/52 × 3 次 | 全部通过 | 通过 |
| `pytest` | 13 passed | — | 通过 |

详见：

- `reports/REPORT.md`：面向阅读的完整报告；
- `reports/benchmark_report.json`：三次汇总指标与验收判定；
- `reports/replay-run-1.json`、`replay-run-2.json`、`replay-run-3.json`：每次回放的完整机器可读证据；
- `reports/pytest.txt`：测试输出。

## 研判数学规则

输入键为 `(batch_id, obs_no)`。每笔合法观测给出两个正支持度
`N = normal_support`、`D = damp_support`，初始正常/受潮先验等可信：

```text
prior odds(damp:normal) = 1
posterior log odds = Σ log(D_i / N_i)
P(damp) = logistic(post posterior log odds)
```

实现要点：

1. JSON 数字使用 `parse_float=Decimal` 读取，保留输入十进制值；字符串支持度也按
   `Decimal` 解析。“以实际输入可表示的数值为准”。
2. 运行引擎在对数空间计算 `log(D) - log(N)`，并用 `math.fsum` 聚合，避免
   `1e-280` 量级支持度直接相乘或显示为零。
3. 两侧同时乘以同一倍数时，`log(cD) - log(cN) = log(D) - log(N)`，因此单位换算和
   公共缩放不改变结论。语料中 `B003` 与 `B004` 使用相同比例序列，后者全部支持度
   同乘 `1E-280`，最终概率差为 `0`。
4. 两侧支持度完全相同的观测贡献 `log(1)=0`；等强反向配对的对数贡献精确/高精度
   抵消。`B007` 有 1,800 笔同向证据和 1,800 笔等强反向证据，最终 `P=0.5`。
5. `paper_evidence/reference.py` 使用 mpmath 80 位精度，从保存的十进制 token
   独立重算多个阶段和全部批次终点，与快速 float 引擎交叉核对。
6. 强证据批次明确分出胜负：`B008` 强受潮 p≈1，`B009` 强正常 p≈0；完全平衡的
   `B005` 显示 `0.5`。

## 固定语料覆盖

| 要求 | 落地批次/文件 |
| --- | --- |
| 64 批、240,000 笔读数 | `data/readings.jsonl`，每批 3,750 行 |
| `1e-280` 量级与公共倍数 | `B001/B002` 的 `1E-280` 等支持行；`B004` 的整序列 `1E-280` 单位 |
| 长串同向再反向抵消 | `B007`：1800 笔 `(N=2,D=1)` + 1800 笔 `(N=1,D=2)` |
| 阈值两侧近距离参考 | `B001 p=0.79999999`、`B002 p=0.80000001`，距 `0.8` 均为 `1e-8 > 5e-9` |
| 阈值恰等 | `B010`：`(N=1,D=4)`，p=0.8，按 `>= 0.8` 计入复检 |
| 两个重复号跨批独立 | `DUP-001` 在 `B010/B011`；`DUP-002` 在 `B020/B021` |
| 修订 | `data/revisions.jsonl` 12 个事件；目标旧值被固定，修订后旧贡献移除 |
| 重排 | `data/readings_reordered.jsonl` 为每批内确定性洗牌后的同一组读数 |
| 无效输入 | 每批 8 条，共 512 条：缺失、`0`、负值、`NaN`、`Infinity` |

数据由 `paper_evidence/generate.py` 以固定种子生成；`data/manifest.json` 记录所有
场景、检查点和复查脚本。

## 登记、重播与修订语义

- `EvidenceStore.ingest_parsed()` 以 `(batch_id, obs_no)` 为主键。
- 完全相同的输入重播返回 `replayed`，不新增贡献、不改变指纹；端到端回放中会把
  240,000 笔原文件完整再放一遍并比较前后状态指纹。
- 无效行写入 `observations.valid=0` 和原因，不进入对数和；同一批次的
  `legal_count + invalid_count = registered_count` 在校验中逐批核对。
- 修订通过 `apply_revision()` 生成新版本，更新当前贡献，并在
  `revision_events`/`observation_versions` 中保留旧值和旧对数贡献。重放同一修订流
  返回 `no_change`。
- 重排文件使用同一套修订后，64 批的最终概率最大差为 `0`，`>=0.8` 的处置集合完全
  一致。
- 检查点保存在 `stage_snapshots`，包含阶段 ID、输入序号、引擎/参考概率和误差；
  报告 JSON 的 `reference_audit.checks` 也保存同样内容。

## 复检席与名额流程

阈值为 `0.8`，等号计入。阈值穿越只创建 `review_requests` 需求，不扣名额；只有
`ReviewWorkflow.request_acceptance()` 通过以下检查后才原子扣减名额并写回执：

1. 用原批当前数据和 80 位参考重新计算 p，确认仍达到阈值；
2. 批次在该复检席的独立可收范围；
3. 该批尚无回执（每 run/batch 唯一）；
4. 当前轮次仍有剩余名额。

场景中的流程为：

- `DESK-A` 范围 `B001–B032`，`R-A-1` 容量 3：实际受理 `B002`、`B008`、`B010`；
- `B012`、`B014` 达到阈值但因 `quota_full` 等待，可查询等待原因；
- `B040` 属于 `DESK-B` 范围，先尝试 `DESK-A` 得到 `out_of_scope`，再由
  `DESK-B/R-B-1` 受理；
- 开启 `DESK-A/R-A-2`（容量 1）后，同一 `B012` 被接收，只生成一张回执、只扣一次；
  再次受理同一批返回 `already_accepted`；
- `B001` 的高精度 p=0.79999999，低于线，返回 `below_threshold`，无回执；
- 所有轮次、请求、尝试和回执均保留在 SQLite 与报告 `review_history` 中。

## 历史查询

```bash
# 从本次热状态 SQLite 查询（基准运行后仍位于 /tmp/paper-evidence）
python -m paper_evidence.cli query-stage \
  --db /tmp/paper-evidence/replay-run-1.sqlite \
  --stage-id cp-cancel-reverse-B007

python -m paper_evidence.cli query-batch \
  --db /tmp/paper-evidence/replay-run-1.sqlite --batch-id B002

python -m paper_evidence.cli review-history \
  --db /tmp/paper-evidence/replay-run-1.sqlite --batch-id B012

python -m paper_evidence.cli invalid-list \
  --db /tmp/paper-evidence/replay-run-1.sqlite --limit 50

# 即使临时 SQLite 被清理，也可从 workspace 中的 JSON 报告查回
python -m paper_evidence.cli query-report \
  --report reports/replay-run-1.json \
  --stage-id cp-cancel-reverse-B007

python -m paper_evidence.cli query-report \
  --report reports/replay-run-1.json \
  --batch-id B001

python -m paper_evidence.cli query-report \
  --report reports/replay-run-1.json \
  --review-history --batch-id B012
```

## 代码结构

```text
paper_evidence/
  core.py       # Decimal 输入、稳定对数融合、logistic、阈值
  reference.py  # mpmath 80 dps 独立高精度参考
  store.py      # SQLite 登记、幂等重播、修订版本、阶段快照
  review.py     # 复检席范围、轮次名额、等待原因、回执
  generate.py   # 固定 64×3750 合成语料与场景/修订生成
  replay.py     # 单次端到端回放、交叉核对、不变量与指标
  cli.py        # generate/replay/query 命令
tests/
  test_paper_evidence.py
data/
  readings.jsonl
  readings_reordered.jsonl
  revisions.jsonl
  manifest.json
reports/
  REPORT.md
  benchmark_report.json
  replay-run-1.json ... replay-run-3.json
  pytest.txt
run_benchmark.py
requirements.txt
```

## 验证边界

- 高精度偏差断言只对参考概率位于 `[0.1, 0.9]` 的阶段启用 `1e-9` 阈值；强证据端点
  概率可能在高精度下四舍五入为 0/1，此时校验明确胜负和对数优势，而不是误用概率绝对
  误差。
- 性能数字来自当前容器/文件系统和三次独立子进程；`run_benchmark.py` 会重新测量，
  不使用硬编码结果。
