"""No network or licensed PDFs needed. Values deliberately synthetic."""

import unittest

from research.annual import extract, read_annual
from research.analysis import research
from research.questions import investigate

SAMPLE = """示例股份有限公司 2025 年年度报告
公司代码：600000
\f主要会计数据
单位：万元 币种：人民币
主要会计数据 2025年 2024年 2023年
营业收入 20,000 10,000 100.00 9000
归属于上市公司股东的净
 1,000 800 25 600
利润
归属于上市公司股东的扣除非
经常性损益的净利润 900 750 20 550
经营活动产生的现金流量净额 -120 100 -220 80
2025年末 2024年末 2023年末
主要财务指标 2025年 2024年 2023年
基本每股收益（元／股） 1.25 1 25 0.5
稀释每股收益（元／股） 1.2 1 20 0.5
\f九、2025 年分季度主要财务数据
单位：万元 币种：人民币
第一季度 第二季度 第三季度 第四季度
营业收入 5000 5000 5000 5000
归属于上市公司股东的
净利润 100 200 300 400
经营活动产生的现金
 -160 10 10 20
流量净额
季度数据与已披露定期报告数据差异说明
\f经营活动产生的现金流量净额变动原因说明：应收账款
余额增加。"""


def parse(text=SAMPLE):
    return extract(text, "600000", "2026-03-31")


def filing(text, stamp):
    return dict(
        id=stamp,
        date=stamp,
        title="测试公司年报",
        kind="filing",
        path="test",
        body=text,
        broker="",
        facts=read_annual(text),
    )


class AnnualTests(unittest.TestCase):
    def test_split_labels_units_and_quarters(self):
        docs = read_annual(parse())
        self.assertEqual(
            {f["key"]: f["value"] for f in docs},
            {
                "profit": 0.1,
                "adjusted": 0.09,
                "eps": 1.25,
                "revenue": 2,
                "cash": -0.012,
            },
        )
        self.assertEqual({f["year"] for f in docs}, {"2025"})
        c = next(f for f in docs if f["key"] == "cash")
        self.assertEqual(c["quarters"]["values"], [-0.016, 0.001, 0.001, 0.002])
        self.assertEqual(c["quarters"]["page"], 3)
        self.assertEqual(c["explanation"]["page"], 4)

    def test_reject_wrong_cover_and_date(self):
        for code, stamp in [("600001", "2026-03-31"), ("600000", "2025-12-31")]:
            with self.assertRaises(ValueError):
                extract(SAMPLE, code, stamp)

    def test_refuse_ambiguous_or_unreconciled_data(self):
        for old, new in [
            ("人民币", "港币"),
            ("100 200 300 400", "100 200 300 401"),
            ("1,000 800 25", "1,000 800 15"),
            ("1,000 800 25", "800 25"),
            ("2024年 2023年", "2023年 2024年"),
            ("营业收入 20", "营业总收入 20"),
            ("营业收入 20", "调整前 调整后\n营业收入 20"),
            ("公司代码", "摘要 公司代码"),
            ("2025 年年度报告", "2025 年半年度报告"),
        ]:
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                parse(SAMPLE.replace(old, new))

    def test_asof_and_attribution(self):
        now = filing(parse(), "2026-03-31")
        before = filing(
            parse()
            .replace("2025年", "2024年")
            .replace("1,000 800 25", "800 800 0")
            .replace("100 200 300 400", "200 200 200 200"),
            "2025-03-31",
        )
        docs = [now, before]
        self.assertFalse(
            any(i["year"] == "2025" for i in research(docs, "2026-03-30")["insights"])
        )
        items = research(docs, "2026-03-31")["insights"]
        q = next(
            i
            for i in items
            if i["category"] == "quarters"
            and i["year"] == "2025"
            and i["key"] == "profit"
        )
        self.assertEqual(q["deltas"], [-0.01, 0, 0.01, 0.02])
        for part in q["factors"]:
            self.assertAlmostEqual(part["delta"], part["margin"] + part["scale"])
        self.assertAlmostEqual(sum(q["deltas"]), 0.02)
        self.assertIn("Q4", q["text"])
        self.assertIn(
            "应收账款余额增加",
            investigate(docs, "2025年现金流下降原因", "2026-03-31")["query_answer"],
        )

    def test_missing_and_conflicting_quarters(self):
        a = filing(parse(), "2026-03-31")
        b = filing(parse().replace("100 200 300 400", "400 200 300 100"), "2026-03-31")
        b["id"] = "correction"
        report = research([a, b], "2026-03-31")
        profit = next(r for r in report["rows"] if r["key"] == "profit")
        self.assertTrue(profit["issues"])
        self.assertNotIn("quarters", profit["actual"])
        self.assertFalse(
            any(f.get("quarters") for f in read_annual(parse(SAMPLE.split("九、")[0])))
        )
