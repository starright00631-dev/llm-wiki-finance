"""No personal data, network or model needed for the analytical invariants."""

from unittest import TestCase
from research.evidence import facts
from research.analysis import ask, research
from research.brief import brief


def paper(text, date, broker="甲证券", kind="broker"):
    return dict(
        id=date + broker,
        title=broker,
        body=text,
        path="raw/papers/input.md",
        broker=broker,
        date=date,
        kind=kind,
        facts=list(facts(text, kind)),
    )


def by_key(report, key, year):
    return next(r for r in report["rows"] if r["key"] == key and r["year"] == year)


class ResearchTest(TestCase):
    def setUp(self):
        self.docs = [
            paper("2025E 归母净利润 1200 百万元。", "2025-02-01"),
            paper("预计2025年归母净利润 10 亿元。", "2025-10-01"),
            paper("2025E 归母净利润 140000 万元。", "2025-11-01", "乙证券"),
            paper("2025E 归母净利润 90 亿元。", "2026-03-01", "丙证券"),
            paper("2025年归母净利润 900000000 元。", "2026-03-01", "公司", "filing"),
            paper("2025E 归母净利润 8 亿元。", "2026-03-02"),
        ]

    def test_cutoff_and_revision(self):
        row = by_key(research(self.docs, "2026-03-03"), "profit", "2025")
        self.assertEqual(row["median"], 12)
        self.assertEqual(row["surprise"], -25)
        self.assertEqual(row["n"], 2)
        a = next(e for e in row["entries"] if e["broker"] == "甲证券")
        self.assertAlmostEqual(a["revision"], -16.667)
        self.assertEqual(a["previous"]["value"], 12)

    def test_asof(self):
        rep = research(self.docs, "2025-10-31")
        self.assertEqual(rep["future"], 4)
        row = by_key(rep, "profit", "2025")
        self.assertIsNone(row["actual"])
        self.assertEqual(row["median"], 10)
        self.assertFalse(any("9.00" in item["detail"] for item in brief(rep)))
        self.assertFalse(ask(self.docs, "销售费用", "2025-10-31")["citations"])

    def test_duplicate_date_conflict(self):
        docs = self.docs + [paper("预计2025年归母净利润 5 亿元。", "2025-10-01")]
        row = by_key(research(docs, "2026-03-04"), "profit", "2025")
        self.assertEqual(row["n"], 1)
        self.assertTrue(row["issues"])

    def test_do_not_invent_units_or_periods(self):
        for text in [
            "预计2025年归母净利润同比增长15%。",
            "预计2025年归母净利润15%。",
            "2025年上半年预计归母净利润 15 亿元。",
            "2025E 扣非归母净利润 15 亿元。",
            "2025E 归母净利润 15 亿美元。",
            "预计2025年净利润 15 亿元。",
            "预计归母净利润 15 亿元。",
            "预计2025-2027年归母净利润 12 亿元。",
        ]:
            with self.subTest(text=text):
                self.assertFalse(
                    any(f["key"] == "profit" for f in facts(text, "broker"))
                )
        self.assertFalse(list(facts("预计2025年归母净利润 12 亿元。", "filing")))

    def test_table_page_and_annual_status(self):
        body = "前言\f财年  2023A  2024E  2025E\n归母净利润(百万元)  100  200  350"
        result = list(facts(body, "broker"))
        self.assertEqual(
            [(f["year"], f["value"], f["page"]) for f in result],
            [("2024", 2, 2), ("2025", 3.5, 2)],
        )
        self.assertIn(result[1]["quote"], body)
        self.assertEqual(len(list(facts(body, "filing"))), 1)

    def test_only_disclosures_trigger(self):
        rule = dict(
            year="2025",
            key="profit",
            op="<",
            limit=10,
            created="2025-01-01",
            due="2026-02-01",
        )
        self.assertEqual(
            research(self.docs, "2026-02-02", [rule])["checks"][0]["state"], "到期待核"
        )
        self.assertEqual(
            research(self.docs, "2026-03-02", [rule])["checks"][0]["state"], "触发反证"
        )

    def test_bridge_and_zero_denominator(self):
        docs = [
            paper(
                "2023年营业收入100亿元。2023年归母净利润10亿元。",
                "2024-03-02",
                "公司",
                "filing",
            ),
            paper(
                "2024年营业收入120亿元。2024年归母净利润9亿元。",
                "2025-03-02",
                "公司",
                "filing",
            ),
            paper("2024E 归母净利润0亿元。", "2024-01-04"),
        ]
        report = research(docs, "2025-04-03")
        bridge = report["bridges"][0]
        self.assertAlmostEqual(bridge["margin"] + bridge["scale"], bridge["delta"])
        self.assertAlmostEqual(bridge["margin"], -3)
        self.assertIsNone(by_key(report, "profit", "2024")["surprise"])
