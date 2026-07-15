"""
Canonical 5-field enum for partial field separation.

The user said "the whole field is required but we can apply partial now."
These 5 fields cover the most relevant A-share sectors for the current
coverage (3 real broker reports on 600353 旭光电子, plus planned coverage).

Field is a grouping property on topic, NOT a routing dimension.
Field-grouping activates when coverage ≥ 1 ticker per field.
"""

FIELD_VALUES = frozenset({
    "food_beverage",
    "power_equipment",
    "electronics",
    "banking",
    "pharma",
})

FIELD_LABELS = {
    "food_beverage": "食品饮料",
    "power_equipment": "电力设备",
    "electronics": "电子",
    "banking": "银行",
    "pharma": "医药生物",
}

FIELD_TICKERS = {
    "food_beverage": "600519",      # 贵州茅台
    "power_equipment": "300750",    # 宁德时代
    "electronics": "600353",        # 旭光电子 (already has 3 broker reports)
    "banking": "601398",            # 工商银行
    "pharma": "600276",             # 恒瑞医药
}


def is_valid_field(field: str) -> bool:
    return field in FIELD_VALUES


def get_label(field: str) -> str:
    return FIELD_LABELS.get(field, field)


def get_ticker(field: str) -> str:
    return FIELD_TICKERS.get(field, "")


def all_fields() -> list:
    return sorted(FIELD_VALUES)
