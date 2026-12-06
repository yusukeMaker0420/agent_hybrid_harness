"""価格・割引・消費税計算モジュール（UIなし Python CLI サンプル）。

@file examples/cli-calculator-py/src/pricing.py
@description 汎用ハーネスの動作確認用に作成した独立合成サンプル。
    仕様（SPEC-001 / CHK-001〜CHK-003）に基づき金額・割引率・税額を計算する。
"""

from __future__ import annotations

import argparse
import json
import sys


def calculate_total(amount: int, discount_percent: int = 0, tax_rate_percent: int = 10) -> dict[str, int]:
    """税抜金額・割引率・消費税率から最終支払額を計算する。"""
    if amount < 0:
        raise ValueError("CHK-001: amount must be >= 0")
    if not (0 <= discount_percent <= 50):
        raise ValueError("CHK-002: discount_percent must be between 0 and 50")
    if tax_rate_percent not in (0, 8, 10):
        raise ValueError("CHK-003: tax_rate_percent must be 0, 8, or 10")

    discounted = amount - (amount * discount_percent // 100)
    tax = discounted * tax_rate_percent // 100
    return {
        "subtotal": amount,
        "discounted": discounted,
        "tax": tax,
        "total": discounted + tax,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sample pricing calculator CLI")
    parser.add_argument("--amount", type=int, required=True)
    parser.add_argument("--discount", type=int, default=0)
    parser.add_argument("--tax-rate", type=int, default=10)
    args = parser.parse_args(argv)
    try:
        result = calculate_total(args.amount, args.discount, args.tax_rate)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
