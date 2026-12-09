# 纸张检测读数研判与复查流程 — 三次重复测量报告

生成时间（UTC）：2026-12-09T18:26:46Z

## 1. 验收结论

- 总体结论：**全部通过**
- 每次端到端回放墙钟 ≤ 15 s：**通过**，三次最大值 8.613 s
- 每次进程峰值 RSS ≤ 192 MiB：**通过**，三次最大值 80.61 MiB
- 高精度参考偏差（参考值在 0.1–0.9）≤ 1e-09：**通过**，最大偏差 1.305e-14
- 52 项语义/流程校验在三次独立回放中全部通过：**是**

## 2. 三次重复测量性能与精度

| 重复 | 子进程墙钟(s) | 回放计时(s) | 峰值RSS(MiB) | 区间内最大偏差 | 长回放前最大偏差 | 长回放后最大偏差 | 校验 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 8.613 | 8.542 | 80.61 | 1.305e-14 | 1.305e-14 | 7.216e-16 | 52/52 | PASS |
| 2 | 8.565 | 8.493 | 80.60 | 1.305e-14 | 1.305e-14 | 7.216e-16 | 52/52 | PASS |
| 3 | 8.588 | 8.520 | 80.61 | 1.305e-14 | 1.305e-14 | 7.216e-16 | 52/52 | PASS |

运行环境：3.11.2, Linux-6.8.0-100-generic-aarch64-with-glibc2.36, SQLite 3.40.1, mpmath 80 dps

## 3. 固定语料覆盖

| 项目 | 值 |
| --- | --- |
| 批次 | 64 |
| 登记读数总数 | 240000 |
| 合法读数 | 239488 |
| 单列无效读数 | 512 |
| 修订事件 | 12 |
| readings.jsonl SHA-256 | f20cddf3b61b4b7df5a1a11e… |
| readings_reordered.jsonl SHA-256 | 46efa59c9856daf949fd9285… |
| 1e-280 尺度不变批次 | B003（普通单位）/ B004（两侧同乘 1E-280） |
| 长串同向后反向抵消 | B007：1800 笔 (N=2,D=1) + 1800 笔 (N=1,D=2) |
| 跨批重复号 | DUP-001 → B010/B011；DUP-002 → B020/B021 |
| 阈值近侧参考 | B001=0.79999999（距线 1e-8）；B002=0.80000001（距线 1e-8）；B010=0.8 恰等 |

## 4. 阈值两侧与关键研判值（第 1 次回放）

| 批次 | 侧别 | 设计参考值 | 引擎 p | 高精度参考 p | 与0.8间距 | 达到线 | 回执 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B001 | below | 0.79999999 | 0.799999990000 | 0.79999999 | 1e-08 | 否 | 无回执 |
| B002 | above | 0.80000001 | 0.800000010000 | 0.80000001 | 1e-08 | 是 | RCP-repeat-1-DESK-A-R-A-1-B002 |
| B010 | equal | 0.8 | 0.800000000000 | 0.8 | 0 | 是 | RCP-repeat-1-DESK-A-R-A-1-B010 |

| 不变量 | 结果 |
| --- | --- |
| B005 完全相同支持 | p=0.5 |
| B007 反向抵消后 | p=0.5，偏差=0.000e+00 |
| B003 vs B004 单位尺度 | p=0.5 vs 0.5，差=0.000e+00 |
| B008 强受潮 | p=1.000000000000（明确分出） |
| B009 强正常 | p=0.000000000000e+00（明确分出） |
| 64 批重排最大 p 差 | 0.000e+00；处置不一致=[] |
| 修订后当前达到 0.8 的批次数 | 26 |

## 5. 复检席范围、名额、等待与回执

| 席别 | 轮次 | 容量 | 剩余名额 | 实际回执数 |
| --- | --- | --- | --- | --- |
| DESK-A | R-A-1 | 3 | 0 | 3 |
| DESK-A | R-A-2 | 1 | 0 | 1 |
| DESK-B | R-B-1 | 10 | 9 | 1 |

| 回执 ID | 批次 | 席别 | 轮次 | 受理时高精度 p |
| --- | --- | --- | --- | --- |
| RCP-repeat-1-DESK-A-R-A-1-B002 | B002 | DESK-A | R-A-1 | 0.80000001 |
| RCP-repeat-1-DESK-A-R-A-1-B008 | B008 | DESK-A | R-A-1 | 1.0 |
| RCP-repeat-1-DESK-A-R-A-1-B010 | B010 | DESK-A | R-A-1 | 0.8 |
| RCP-repeat-1-DESK-B-R-B-1-B040 | B040 | DESK-B | R-B-1 | 0.869565217391304347826086956522 |
| RCP-repeat-1-DESK-A-R-A-2-B012 | B012 | DESK-A | R-A-2 | 0.818181818181818181818181818182 |

| 批次 | 轮次 | 席别 | 结果 | 原因 | 当时 p |
| --- | --- | --- | --- | --- | --- |
| B002 | R-A-1 | DESK-A | accepted |  | 0.80000001 |
| B010 | R-A-1 | DESK-A | accepted |  | 0.8 |
| B012 | R-A-1 | DESK-A | waiting_quota_full | quota_full | 0.818181818181818181818181818182 |
| B014 | R-A-1 | DESK-A | waiting_quota_full | quota_full | 0.833333333333333333333333333333 |
| B040 | R-A-1 | DESK-A | waiting_out_of_scope | out_of_scope | 0.869565217391304347826086956522 |
| B040 | R-B-1 | DESK-B | accepted |  | 0.869565217391304347826086956522 |
| B012 | R-A-2 | DESK-A | accepted |  | 0.818181818181818181818181818182 |
| B012 | R-A-2 | DESK-A | already_receipted | one_receipt_per_batch | 0.818181818181818181818181818182 |
| B014 | R-A-2 | DESK-A | waiting_quota_full | quota_full | 0.833333333333333333333333333333 |
| B001 | R-A-1 | DESK-A | rejected_below_threshold | probability_below_0.8 | 0.79999999 |

B012 在 R-A-1 因 `quota_full` 等待；R-A-2 名额恢复后由同一批再次受理，全流程仅生成一张回执、名额只扣一次。B040 先尝试 DESK-A 得到 `out_of_scope`，再由独立范围的 DESK-B 实际受理。B001 位于阈值线下方，不生成回执。

## 6. 无效读数与修订

无效原因计数：`{"normal:missing": 64, "damp:missing": 64, "normal:non_positive": 128, "damp:non_positive": 128, "normal:non_finite": 64, "damp:non_finite": 64}`。全部 512 条无效记录保存在本回放 JSON 的 `invalid.records`，也可用 `invalid-list --db <state_db>` 查询。

12 个修订事件中 12 个产生新版本；修订流重放全部为 `no_change`。旧贡献移除重算误差如下：

| 修订 | 批次 | 观测号 | 旧版本 | 新版本 | 旧贡献移除重算误差 |
| --- | --- | --- | --- | --- | --- |
| REV-0001 | B015 | 100 | 1 | 2 | 0.000e+00 |
| REV-0002 | B016 | 200 | 1 | 2 | 1.110e-16 |
| REV-0003 | B017 | 300 | 1 | 2 | 0.000e+00 |
| REV-0004 | B018 | 400 | 1 | 2 | 3.553e-15 |
| REV-0005 | B019 | 500 | 1 | 2 | 0.000e+00 |
| REV-0006 | B022 | 600 | 1 | 2 | 1.776e-15 |
| REV-0007 | B023 | 700 | 1 | 2 | 0.000e+00 |
| REV-0008 | B024 | 800 | 1 | 2 | 3.553e-15 |
| REV-0009 | B030 | 900 | 1 | 2 | 0.000e+00 |
| REV-0010 | B040 | 1000 | 1 | 2 | 0.000e+00 |
| REV-DUP1-B011 | B011 | DUP-001 | 1 | 2 | 0.000e+00 |
| REV-DUP2-B021 | B021 | DUP-002 | 1 | 2 | 0.000e+00 |

## 7. 可查回的历史阶段

第 1 次回放的 86 个阶段/终态审计记录保存在 `reports/replay-run-1.json` 的 `reference_audit.checks` 与 SQLite `stage_snapshots`；热状态库位于：

- `/tmp/paper-evidence/replay-run-1.sqlite`

查询示例：

```bash
python -m paper_evidence.cli query-stage \
  --db /tmp/paper-evidence/replay-run-1.sqlite --stage-id cp-cancel-reverse-B007
python -m paper_evidence.cli query-batch \
  --db /tmp/paper-evidence/replay-run-1.sqlite --batch-id B002
python -m paper_evidence.cli review-history \
  --db /tmp/paper-evidence/replay-run-1.sqlite
python -m paper_evidence.cli query-report \
  --report reports/replay-run-1.json --stage-id cp-cancel-reverse-B007
python -m paper_evidence.cli query-report \
  --report reports/replay-run-1.json --review-history --batch-id B012
python -m pytest -q
python run_benchmark.py
```

## 8. 自动校验清单（第 1 次回放）

- [x] corpus_row_count_240000
- [x] corpus_batch_count_64
- [x] registered_counts_exact
- [x] same_observation_replay_idempotent
- [x] revision_old_contribution_removed_REV-0001
- [x] revision_old_contribution_removed_REV-0002
- [x] revision_old_contribution_removed_REV-0003
- [x] revision_old_contribution_removed_REV-0004
- [x] revision_old_contribution_removed_REV-0005
- [x] revision_old_contribution_removed_REV-0006
- [x] revision_old_contribution_removed_REV-0007
- [x] revision_old_contribution_removed_REV-0008
- [x] revision_old_contribution_removed_REV-0009
- [x] revision_old_contribution_removed_REV-0010
- [x] revision_old_contribution_removed_REV-DUP1-B011
- [x] revision_old_contribution_removed_REV-DUP2-B021
- [x] revision_stream_replay_idempotent
- [x] reordered_row_count_240000
- [x] order_invariant_probability
- [x] order_invariant_disposition
- [x] exact_equal_supports_show_half
- [x] opposite_pair_cancellation_returns_half
- [x] common_scale_1e-280_preserves_conclusion
- [x] strong_damp_wins
- [x] strong_normal_wins
- [x] threshold_low_side_below_line
- [x] threshold_high_side_above_line
- [x] threshold_equal_included
- [x] duplicate_obs_numbers_are_batch_independent
- [x] invalid_rows_listed_and_isolated
- [x] confirmed_stage_history_retrievable
- [x] demand_registration_does_not_consume_quota
- [x] review_accept_B002_R-A-1
- [x] review_accept_B008_R-A-1
- [x] review_accept_B010_R-A-1
- [x] review_waiting_B012_quota_full
- [x] review_waiting_B014_quota_full
- [x] review_waiting_B040_out_of_scope
- [x] review_accept_B040_R-B-1
- [x] review_accept_B012_R-A-2
- [x] review_replay_duplicate_receipt_B012
- [x] review_waiting_B014_quota_full
- [x] review_below_B001
- [x] receipts_only_for_actually_accepted_batches
- [x] round_A1_receipts
- [x] round_A2_retry_same_B012_once
- [x] round_B1_scope_receipt_B040
- [x] B012_quota_deducted_exactly_once
- [x] quota_remaining_after_script
- [x] waiting_reason_queryable
- [x] threshold_side_receipt_records
- [x] high_precision_reference_error_within_1e-9
