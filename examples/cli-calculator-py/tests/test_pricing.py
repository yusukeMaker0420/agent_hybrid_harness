"""価格計算 CLI サンプルの単体テスト。

@file examples/cli-calculator-py/tests/test_pricing.py
@description SPEC-001 および CHK-001〜CHK-003 の境界値・正常系・異常系を検証する。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pricing import calculate_total


def test_calculate_total_normal() -> None:
    """SPEC-001 正常計算を確認する。"""
    res = calculate_total(1000, discount_percent=10, tax_rate_percent=10)
    assert res == {"subtotal": 1000, "discounted": 900, "tax": 90, "total": 990}


def test_negative_amount_rejected() -> None:
    """CHK-001 負の金額が拒否されることを確認する。"""
    with pytest.raises(ValueError, match="CHK-001"):
        calculate_total(-1)


def test_discount_bounds() -> None:
    """CHK-002 割引率の上限境界（50%許可、51%拒否）を確認する。"""
    assert calculate_total(1000, discount_percent=50, tax_rate_percent=0)["total"] == 500
    with pytest.raises(ValueError, match="CHK-002"):
        calculate_total(1000, discount_percent=51)


def test_tax_rate_allowed_values() -> None:
    """CHK-003 許容税率（0/8/10）以外が拒否されることを確認する。"""
    assert calculate_total(1000, discount_percent=0, tax_rate_percent=8)["tax"] == 80
    with pytest.raises(ValueError, match="CHK-003"):
        calculate_total(1000, tax_rate_percent=5)
