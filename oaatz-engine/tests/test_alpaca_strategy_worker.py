import unittest
from unittest.mock import AsyncMock, patch
from app.alpaca_strategy_worker import run_strategy

class StrategyTests(unittest.IsolatedAsyncioTestCase):
    async def test_filters_and_caps(self):
        rows = [{"symbol": f"T{i}", "price": 100, "change_pct": 2,
                 "estimated_dollar_volume": 2000000} for i in range(7)]
        rows.insert(0, {"symbol": "BAD", "price": 100, "change_pct": 0.5,
                        "estimated_dollar_volume": 2000000})
        with patch("app.alpaca_strategy_worker.opportunities", new=AsyncMock(return_value=rows)):
            result = await run_strategy()
        self.assertEqual(len(result["proposals"]), 5)
        self.assertEqual(result["orders_placed"], 0)
        self.assertFalse(result["live_execution_enabled"])
        self.assertEqual(result["proposals"][0]["stop_reference"], 99)
        self.assertEqual(result["proposals"][0]["target_reference"], 102)
        self.assertFalse(result["proposals"][0]["execution_approved"])

    async def test_invalid_rows(self):
        rows = [{"price": "nan", "change_pct": 2, "estimated_dollar_volume": 2000000},
                {"price": 10, "change_pct": 2, "estimated_dollar_volume": 100}]
        with patch("app.alpaca_strategy_worker.opportunities", new=AsyncMock(return_value=rows)):
            self.assertEqual((await run_strategy())["proposals"], [])
