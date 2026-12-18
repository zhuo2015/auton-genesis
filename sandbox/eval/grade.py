#!/usr/bin/env python3
"""AUTON Genesis Agent 理解度评测器。

用法:
    python3 sandbox/eval/grade.py --template > answers.json   # 生成作答模板
    python3 sandbox/eval/grade.py --answers answers.json       # 评分
    python3 sandbox/eval/grade.py --answers answers.json --json  # 机器可读结果

判分规则:
- 每题列出若干「必答概念组」，每组命中任一近义词即视为覆盖；得分 = 分值 × 覆盖率。
- 命中 forbidden 列表即判定该题为错误认知，该题不得分且整体不通过。
- 整体得分 ≥ pass_score 且无 forbidden 命中才算通过。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUESTIONS_PATH = HERE / "questions.json"


def normalize(text: str) -> str:
    text = text.lower()
    return re.sub(r"[\s\u3000]+", "", text)


def hit(text_norm: str, term: str) -> bool:
    return normalize(term) in text_norm


NEG_CN = ("不", "没", "无", "非", "未", "勿", "并非", "绝不")
NEG_EN = re.compile(r"\b(never|not|no|without|cannot|doesn't|don't|isn't)\b")


def is_negated(prefix: str) -> bool:
    return any(neg in prefix for neg in NEG_CN) or bool(NEG_EN.search(prefix))


def hit_asserted(text_norm: str, term: str, window: int = 8) -> bool:
    """判断 term 是否以「肯定断言」形式出现。

    「不要求全局一致」这类正确表述包含错误关键词，但否定词在附近，
    因此不算命中错误认知。
    """
    target = normalize(term)
    start = 0
    while True:
        idx = text_norm.find(target, start)
        if idx == -1:
            return False
        prefix = text_norm[max(0, idx - window):idx]
        if not is_negated(prefix):
            return True
        start = idx + len(target)


def grade(questions: list[dict], answers: dict[str, str], min_score: float = 85.0) -> dict:
    results = []
    earned_total = 0.0
    points_total = 0
    violations = []

    for q in questions:
        points_total += q["points"]
        answer = (answers.get(q["id"]) or "").strip()
        text_norm = normalize(answer)
        covered = [group for group in q["required"] if any(hit(text_norm, t) for t in group)]
        missing = [group for group in q["required"] if not any(hit(text_norm, t) for t in group)]
        forbidden_hits = [term for group in q.get("forbidden", []) for term in group
                          if hit_asserted(text_norm, term)]

        ratio = len(covered) / len(q["required"]) if q["required"] else 0.0
        earned = q["points"] * ratio
        if forbidden_hits:
            earned = 0.0
            violations.append({"id": q["id"], "hits": forbidden_hits})
        if not answer:
            earned = 0.0

        earned_total += earned
        results.append({
            "id": q["id"],
            "doc": q["doc"],
            "points": q["points"],
            "earned": round(earned, 2),
            "coverage": f"{len(covered)}/{len(q['required'])}",
            "missing": [g[0] for g in missing],
            "forbidden": forbidden_hits,
            "expected": q["expected"],
        })

    score = round(earned_total / points_total * 100, 1) if points_total else 0.0
    passed = score >= min_score and not violations
    return {
        "score": score,
        "points": f"{round(earned_total, 2)}/{points_total}",
        "violations": violations,
        "passed": passed,
        "results": results,
    }


def print_report(report: dict, questions: list[dict]) -> None:
    by_id = {q["id"]: q for q in questions}
    print("\nAUTON Genesis — Agent 理解度评测")
    print("=" * 72)
    for item in report["results"]:
        q = by_id[item["id"]]
        status = "OK  " if not item["forbidden"] and item["earned"] == item["points"] else (
            "FAIL" if item["forbidden"] or item["earned"] == 0 else "PART")
        print(f"\n[{status}] {item['id']} ({item['doc']})  {item['earned']}/{item['points']} 分  覆盖 {item['coverage']}")
        print(f"  问: {q['question']}")
        if item["missing"]:
            print(f"  缺: {', '.join(item['missing'])}")
        if item["forbidden"]:
            print(f"  错误认知: {', '.join(item['forbidden'])}")
        print(f"  要点: {item['expected']}")

    print("\n" + "=" * 72)
    print(f"总分: {report['points']} 分（{report['score']} / 100）")
    if report["violations"]:
        ids = ", ".join(v["id"] for v in report["violations"])
        print(f"命中错误认知的题目: {ids}")
    print(f"结论: {'PASS — 理解与仓库逻辑一致' if report['passed'] else 'FAIL — 未达 85 分或存在错误认知'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent 理解度评测")
    parser.add_argument("--answers", help="作答 JSON 文件，格式 {题号: 回答文本}")
    parser.add_argument("--template", action="store_true", help="输出作答模板到 stdout")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出评分结果")
    parser.add_argument("--questions", default=str(QUESTIONS_PATH))
    args = parser.parse_args()

    data = json.loads(Path(args.questions).read_text())
    questions = data["questions"]

    if args.template:
        template = {q["id"]: "" for q in questions}
        print(json.dumps(template, ensure_ascii=False, indent=2))
        return 0

    if not args.answers:
        parser.error("需要 --answers 或 --template")

    answers = json.loads(Path(args.answers).read_text())
    report = grade(questions, answers, float(data.get("pass_score", 85)))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report, questions)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
