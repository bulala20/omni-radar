"""离线回归评测脚本（Evals Gate）：验证规则评分/LLM 评级对高价值信号与低质噪音的区分精度。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from omni_radar.collectors import RawItem
from omni_radar.ranking import score_and_fuse

GRADE_ORDER = {"S": 3, "A": 2, "B": 1, "C": 0}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    golden = json.loads((ROOT / "evals" / "golden_set.json").read_text(encoding="utf-8"))
    raw_items = [
        RawItem(
            source=row["source"],
            external_id=f"eval:{idx}",
            title=row["title"],
            url=f"https://example.com/eval/{idx}",
            summary=row["summary"],
            metrics=row.get("metrics", {}),
        )
        for idx, row in enumerate(golden)
    ]
    seen_map = {(it.source, it.external_id): (True, 1) for it in raw_items}
    scored, _ = score_and_fuse(raw_items, seen_map)
    by_id = {s.item.external_id: s for s in scored}

    passed = 0
    for idx, row in enumerate(golden):
        sc = by_id[f"eval:{idx}"]
        ok = True
        if "expected_min_grade" in row:
            ok = GRADE_ORDER[sc.grade] >= GRADE_ORDER[row["expected_min_grade"]]
        if "expected_max_grade" in row:
            ok = ok and GRADE_ORDER[sc.grade] <= GRADE_ORDER[row["expected_max_grade"]]
        status = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        print(f"[{status}] grade={sc.grade} score={sc.pre_score:5.2f} | {row['title'][:46]}")

    acc = passed / len(golden) * 100.0
    print(f"\nEval Result: {passed}/{len(golden)} ({acc:.1f}%)")
    return 0 if passed == len(golden) else 1


if __name__ == "__main__":
    sys.exit(main())
