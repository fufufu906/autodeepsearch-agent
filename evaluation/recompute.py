"""Recompute the six-case summary from published counts. No network or model calls."""

import csv
from pathlib import Path
from statistics import mean


def load_rows(path):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        for entry in csv.DictReader(source):
            case = entry.pop("case")
            if not case or case in rows:
                raise ValueError(f"Missing or repeated case: {case!r}")
            row = {key: int(value) for key, value in entry.items()}
            counts = [row[k] for k in ("legacy_full", "prefix_full", "structured_full")]
            if not (0 <= row["plan_pct"] <= 100
                    and row["evidence_required"] > 0
                    and 0 <= row["delivered"] <= row["selected"] <= row["retrieved"] <= row["evidence_required"]
                    and row["required_items"] > 0
                    and all(0 <= n <= row["required_items"] for n in counts)):
                raise ValueError(f"Invalid counts in {case}")
            rows[case] = row
    if len(rows) != 6:
        raise ValueError("Expected one row for each of the six development cases")
    return list(rows.values())


def summarize(rows, field, total):
    per_case = mean(r[field] / r[total] for r in rows)
    successes = sum(r[field] for r in rows)
    denominator = sum(r[total] for r in rows)
    return f"{per_case:.2%} | {successes}/{denominator} ({successes / denominator:.2%})"


def main():
    rows = load_rows(Path(__file__).with_name("research.csv"))
    print("需求规划覆盖率（题均）", f"{mean(r['plan_pct'] for r in rows):.2f}%")
    print("指标 | 题均 | 合并计数")
    for field, label in [("retrieved", "检索返回"), ("selected", "筛选后"), ("delivered", "交付摘要")]:
        print(label, "|", summarize(rows, field, "evidence_required"))
    for field, label in [("legacy_full", "原压缩"), ("prefix_full", "等长前缀"), ("structured_full", "结构化压缩")]:
        print(label, "|", summarize(rows, field, "required_items"))


if __name__ == "__main__":
    main()
