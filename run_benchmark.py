#!/usr/bin/env python3
"""Run the fixed corpus through three isolated end-to-end replays.

Each replay is a separate ``python -m paper_evidence.cli replay-once`` process,
so the measured peak RSS is per end-to-end replay rather than an aggregate of
three in-process runs.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "reports"
DATA = ROOT / "data"
RUN_COUNT = 3
DURATION_LIMIT = 15.0
RSS_LIMIT_MIB = 192.0
ERROR_LIMIT = 1e-9


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |",
             "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def run_one(index: int) -> dict[str, Any]:
    command = [
        sys.executable, "-m", "paper_evidence.cli", "replay-once",
        "--run-index", str(index),
        "--data-dir", str(DATA),
        "--reports-dir", str(REPORTS),
    ]
    started = time.perf_counter()
    proc = subprocess.run(
        command, cwd=ROOT, capture_output=True, text=True, timeout=45.0, check=False
    )
    wall = time.perf_counter() - started
    report_path = REPORTS / f"replay-run-{index}.json"
    if proc.returncode != 0 or not report_path.exists():
        raise RuntimeError(
            f"replay {index} failed (rc={proc.returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    metrics = json.loads(report_path.read_text(encoding="utf-8"))
    return {
        "run_index": index,
        "returncode": proc.returncode,
        "subprocess_wall_seconds": wall,
        "report_path": str(report_path),
        "metrics": metrics,
    }


def summarize_run(entry: dict[str, Any]) -> dict[str, Any]:
    m = entry["metrics"]
    audit = m["reference_audit"]
    checks = m["invariants"]
    return {
        "run_index": entry["run_index"],
        "subprocess_wall_seconds": entry["subprocess_wall_seconds"],
        "internal_duration_seconds": m["duration_seconds"],
        "peak_rss_mib": m["peak_rss_mib"],
        "passed": m["passed"],
        "invariant_checks_passed": sum(1 for c in checks if c["passed"]),
        "invariant_checks_total": len(checks),
        "reference_checks_total": audit["total_checks"],
        "reference_in_range_checks": audit["in_range_checks"],
        "max_abs_error_in_range": audit["max_abs_error_in_range"],
        "max_abs_error_before_long_replay": audit["max_abs_error_before_long_replay"],
        "max_abs_error_after_long_replay": audit["max_abs_error_after_long_replay"],
        "phase_times_seconds": m.get("phase_times_seconds", {}),
        "state_db": m["input"].get("state_db"),
    }


def build_markdown(aggregate: dict[str, Any], run1: dict[str, Any]) -> str:
    m = run1["metrics"]
    summary = aggregate["runs_summary"]
    criteria = aggregate["criteria"]
    lines: list[str] = []
    lines.append("# 纸张检测读数研判与复查流程 — 三次重复测量报告\n")
    lines.append(f"生成时间（UTC）：{aggregate['generated_at_utc']}\n")
    lines.append("## 1. 验收结论\n")
    lines.append(
        f"- 总体结论：**{'全部通过' if aggregate['overall_pass'] else '存在未通过项'}**\n"
        f"- 每次端到端回放墙钟 ≤ {DURATION_LIMIT:.0f} s："
        f"**{'通过' if criteria['wall_duration_within_limit'] else '未通过'}**，"
        f"三次最大值 {aggregate['worst_wall_seconds']:.3f} s\n"
        f"- 每次进程峰值 RSS ≤ {RSS_LIMIT_MIB:.0f} MiB："
        f"**{'通过' if criteria['rss_within_limit'] else '未通过'}**，"
        f"三次最大值 {aggregate['worst_peak_rss_mib']:.2f} MiB\n"
        f"- 高精度参考偏差（参考值在 0.1–0.9）≤ {ERROR_LIMIT:.0e}："
        f"**{'通过' if criteria['reference_error_within_limit'] else '未通过'}**，"
        f"最大偏差 {aggregate['worst_reference_error']:.3e}\n"
        f"- {len(m['invariants'])} 项语义/流程校验在三次独立回放中全部通过："
        f"**{'是' if criteria['all_replays_passed'] else '否'}**\n"
    )

    lines.append("## 2. 三次重复测量性能与精度\n")
    rows = []
    for s in summary:
        rows.append([
            s["run_index"],
            f"{s['subprocess_wall_seconds']:.3f}",
            f"{s['internal_duration_seconds']:.3f}",
            f"{s['peak_rss_mib']:.2f}",
            f"{s['max_abs_error_in_range']:.3e}",
            f"{s['max_abs_error_before_long_replay']:.3e}",
            f"{s['max_abs_error_after_long_replay']:.3e}",
            f"{s['invariant_checks_passed']}/{s['invariant_checks_total']}",
            "PASS" if s["passed"] else "FAIL",
        ])
    lines.append(md_table(
        ["重复", "子进程墙钟(s)", "回放计时(s)", "峰值RSS(MiB)", "区间内最大偏差",
         "长回放前最大偏差", "长回放后最大偏差", "校验", "结果"],
        rows,
    ))
    lines.append("")
    lines.append("运行环境：" + ", ".join([
        platform.python_version(), platform.platform(),
        f"SQLite {__import__('sqlite3').sqlite_version}", "mpmath 80 dps",
    ]) + "\n")

    inp = m["input"]
    lines.append("## 3. 固定语料覆盖\n")
    lines.append(md_table(["项目", "值"], [
        ["批次", 64],
        ["登记读数总数", inp["total"]],
        ["合法读数", inp["legal"]],
        ["单列无效读数", inp["invalid"]],
        ["修订事件", inp["revision_count"]],
        ["readings.jsonl SHA-256", inp["readings_sha256"][:24] + "…"],
        ["readings_reordered.jsonl SHA-256", inp["reordered_sha256"][:24] + "…"],
        ["1e-280 尺度不变批次", "B003（普通单位）/ B004（两侧同乘 1E-280）"],
        ["长串同向后反向抵消", "B007：1800 笔 (N=2,D=1) + 1800 笔 (N=1,D=2)"],
        ["跨批重复号", "DUP-001 → B010/B011；DUP-002 → B020/B021"],
        ["阈值近侧参考", "B001=0.79999999（距线 1e-8）；B002=0.80000001（距线 1e-8）；B010=0.8 恰等"],
    ]))
    lines.append("")

    lines.append("## 4. 阈值两侧与关键研判值（第 1 次回放）\n")
    rows = []
    for case in m["threshold_receipts"]:
        rows.append([
            case["batch_id"], case["side"], case["expected_probability"],
            f"{case['engine_probability']:.12f}", case["reference_probability"],
            f"{float(case['distance_from_0.8']):.0e}" if case["distance_from_0.8"] != "0" else "0",
            "是" if case["meets_threshold"] else "否",
            case["receipt_id"] or "无回执",
        ])
    lines.append(md_table(
        ["批次", "侧别", "设计参考值", "引擎 p", "高精度参考 p", "与0.8间距", "达到线", "回执"],
        rows,
    ))
    sv = m["scenario_values"]
    lines.append("")
    lines.append(md_table(["不变量", "结果"], [
        ["B005 完全相同支持", f"p={sv['B005']['probability']:.17g}"],
        ["B007 反向抵消后", f"p={sv['B007']['probability']:.17g}，偏差={sv['cancellation_abs_error']:.3e}"],
        ["B003 vs B004 单位尺度", f"p={sv['B003']['probability']:.17g} vs {sv['B004']['probability']:.17g}，差={sv['scale_abs_diff']:.3e}"],
        ["B008 强受潮", f"p={sv['B008']['probability']:.12f}（明确分出）"],
        ["B009 强正常", f"p={sv['B009']['probability']:.12e}（明确分出）"],
        ["64 批重排最大 p 差", f"{m['order_invariance']['max_abs_probability_diff']:.3e}；处置不一致={m['order_invariance']['disposition_mismatches']}"],
        ["修订后当前达到 0.8 的批次数", sv["eligible_batch_count"]],
    ]))
    lines.append("")

    lines.append("## 5. 复检席范围、名额、等待与回执\n")
    rounds = m["review_history"]["rounds"]
    lines.append(md_table(
        ["席别", "轮次", "容量", "剩余名额", "实际回执数"],
        [[r["desk_id"], r["round_id"], r["capacity"], r["remaining"], r["receipt_count"]] for r in rounds],
    ))
    lines.append("")
    receipts = m["review_history"]["receipts"]
    lines.append(md_table(
        ["回执 ID", "批次", "席别", "轮次", "受理时高精度 p"],
        [[r["receipt_id"], r["batch_id"], r["desk_id"], r["round_id"], r["probability"]] for r in receipts],
    ))
    lines.append("")
    notable = {"B001", "B002", "B010", "B012", "B014", "B040"}
    attempt_rows = []
    for a in m["review_history"]["attempts"]:
        if a["batch_id"] in notable:
            attempt_rows.append([
                a["batch_id"], a.get("round_id") or "", a.get("desk_id") or "",
                a["result"], a.get("reason") or "", a.get("probability") or "",
            ])
    lines.append(md_table(
        ["批次", "轮次", "席别", "结果", "原因", "当时 p"],
        attempt_rows,
    ))
    lines.append("")
    lines.append("B012 在 R-A-1 因 `quota_full` 等待；R-A-2 名额恢复后由同一批再次受理，"
                 "全流程仅生成一张回执、名额只扣一次。B040 先尝试 DESK-A 得到 `out_of_scope`，"
                 "再由独立范围的 DESK-B 实际受理。B001 位于阈值线下方，不生成回执。\n")

    lines.append("## 6. 无效读数与修订\n")
    lines.append("无效原因计数：`" + json.dumps(m["invalid"]["count_by_reason"], ensure_ascii=False) + "`。"
                 f"全部 {len(m['invalid'].get('records', m['invalid'].get('sample', [])))} 条无效记录保存在本回放 JSON 的 `invalid.records`，"
                 "也可用 `invalid-list --db <state_db>` 查询。\n")
    revised_count = sum(
        1 for item in m["revisions"] if item["applied"].get("action") == "revised"
    )
    lines.append(
        f"{len(m['revisions'])} 个修订事件中 {revised_count} 个产生新版本；"
        "修订流重放全部为 `no_change`。旧贡献移除重算误差如下：\n"
    )
    rev_rows = []
    for item in m["revisions"]:
        applied = item["applied"]
        if applied.get("action") == "revised":
            rev_rows.append([
                applied["revision_id"], item["revision"]["batch_id"], item["revision"]["obs_no"],
                applied["old_version"], applied["new_version"],
                f"{item.get('recompute_error', 0.0):.3e}",
            ])
    lines.append(md_table(["修订", "批次", "观测号", "旧版本", "新版本", "旧贡献移除重算误差"], rev_rows))
    lines.append("")

    lines.append("## 7. 可查回的历史阶段\n")
    lines.append("第 1 次回放的 86 个阶段/终态审计记录保存在 `reports/replay-run-1.json` 的 "
                 "`reference_audit.checks` 与 SQLite `stage_snapshots`；热状态库位于：\n")
    lines.append(f"- `{summary[0]['state_db']}`\n")
    lines.append("查询示例：\n")
    lines.append("```bash")
    lines.append("python -m paper_evidence.cli query-stage \\")
    lines.append(f"  --db {summary[0]['state_db']} --stage-id cp-cancel-reverse-B007")
    lines.append("python -m paper_evidence.cli query-batch \\")
    lines.append(f"  --db {summary[0]['state_db']} --batch-id B002")
    lines.append("python -m paper_evidence.cli review-history \\")
    lines.append(f"  --db {summary[0]['state_db']}")
    lines.append("python -m paper_evidence.cli query-report \\")
    lines.append("  --report reports/replay-run-1.json --stage-id cp-cancel-reverse-B007")
    lines.append("python -m paper_evidence.cli query-report \\")
    lines.append("  --report reports/replay-run-1.json --review-history --batch-id B012")
    lines.append("python -m pytest -q")
    lines.append("python run_benchmark.py")
    lines.append("```\n")

    lines.append("## 8. 自动校验清单（第 1 次回放）\n")
    for check in m["invariants"]:
        mark = "x" if check["passed"] else " "
        lines.append(f"- [{mark}] {check['name']}")
    lines.append("")
    if not criteria["all_replays_passed"]:
        lines.append("## 失败详情\n")
        for s in summary:
            if not s["passed"]:
                lines.append(f"- run {s['run_index']} failed")
    return "\n".join(lines)


def main() -> int:
    REPORTS.mkdir(parents=True, exist_ok=True)
    if not (DATA / "manifest.json").exists():
        from paper_evidence.generate import generate_all

        generate_all(DATA)

    entries = [run_one(i) for i in range(1, RUN_COUNT + 1)]
    summaries = [summarize_run(entry) for entry in entries]
    worst_wall = max(s["subprocess_wall_seconds"] for s in summaries)
    worst_internal = max(s["internal_duration_seconds"] for s in summaries)
    worst_rss = max(s["peak_rss_mib"] for s in summaries)
    worst_error = max(s["max_abs_error_in_range"] for s in summaries)
    all_passed = all(s["passed"] and s["invariant_checks_passed"] == s["invariant_checks_total"] for s in summaries)

    criteria = {
        "wall_duration_within_limit": worst_wall <= DURATION_LIMIT,
        "internal_duration_within_limit": worst_internal <= DURATION_LIMIT,
        "rss_within_limit": worst_rss <= RSS_LIMIT_MIB,
        "reference_error_within_limit": worst_error <= ERROR_LIMIT,
        "all_replays_passed": all_passed,
    }
    aggregate = {
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "run_count": RUN_COUNT,
        "limits": {
            "wall_duration_seconds": DURATION_LIMIT,
            "peak_rss_mib": RSS_LIMIT_MIB,
            "reference_abs_error": ERROR_LIMIT,
        },
        "worst_wall_seconds": worst_wall,
        "worst_internal_duration_seconds": worst_internal,
        "worst_peak_rss_mib": worst_rss,
        "worst_reference_error": worst_error,
        "criteria": criteria,
        "overall_pass": all(criteria.values()),
        "runs_summary": summaries,
        "run_reports": [s["report_path"] for s in entries],
    }
    (REPORTS / "benchmark_report.json").write_text(
        json.dumps(aggregate, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    markdown = build_markdown(aggregate, entries[0])
    (REPORTS / "REPORT.md").write_text(markdown, encoding="utf-8")

    print(json.dumps({
        "overall_pass": aggregate["overall_pass"],
        "worst_wall_seconds": round(worst_wall, 3),
        "worst_internal_duration_seconds": round(worst_internal, 3),
        "worst_peak_rss_mib": round(worst_rss, 2),
        "worst_reference_error": f"{worst_error:.3e}",
        "criteria": criteria,
        "report": str(REPORTS / "REPORT.md"),
    }, ensure_ascii=False, indent=2))
    return 0 if aggregate["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
