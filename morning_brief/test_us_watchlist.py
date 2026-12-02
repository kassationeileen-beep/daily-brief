import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

from fetchers import market_data, stock_news
from fetchers.telegram_input import _parse_message
from main import build_brief


class USWatchlistTests(unittest.TestCase):
    def test_holiday_and_future_rows(self):
        history = pd.DataFrame(
            {"Close": [100.0, 110.0, 999.0]},
            index=pd.to_datetime(["2026-07-01", "2026-07-02", "2026-07-07"]),
        )
        ticker = Mock(return_value=SimpleNamespace(history=Mock(return_value=history)))
        with patch.dict(sys.modules, {"yfinance": SimpleNamespace(Ticker=ticker)}):
            data = market_data.fetch_us_indices(datetime(2026, 7, 6, 7, 30))
        self.assertEqual(data["sp500"]["trade_date"], "2026-07-02")
        self.assertEqual(data["nasdaq"]["pct"], 10.0)
        self.assertEqual(data["sp500"]["close"], 110.0)
        self.assertEqual([c.args[0] for c in ticker.call_args_list], ["^GSPC", "^IXIC"])

    def test_partial_failure_and_single_close(self):
        history = pd.DataFrame({"Close": [123.0]}, index=pd.to_datetime(["2026-10-13"]))
        ticker = Mock(side_effect=[RuntimeError("offline"), SimpleNamespace(history=lambda **kw: history)])
        with patch.dict(sys.modules, {"yfinance": SimpleNamespace(Ticker=ticker)}):
            data = market_data.fetch_us_indices(datetime(2026, 10, 14, 7, 30))
        self.assertIsNone(data["sp500"]["close"])
        self.assertEqual(data["nasdaq"]["close"], 123)
        self.assertIsNone(data["nasdaq"]["pct"])
        brief = build_brief({"hsi": {"trade_date": "2026-10-12"}, "us": data}, [],
                            datetime(2026, 10, 14, 7, 30, tzinfo=timezone(timedelta(hours=8))))
        self.assertIn("納斯達克綜合指數（2026-10-13）：123.00", brief)
        self.assertIn("標普500指數（日期未取得）：N/A", brief)

    def test_company_news_reaches_pipeline(self):
        with patch.object(stock_news, "HK_STOCKS", {}), patch.object(stock_news, "A_STOCKS", {}), \
             patch.object(stock_news, "JP_STOCKS", {}), \
             patch.object(stock_news, "fetch_us_news", return_value=[]), \
             patch.object(stock_news, "fetch_jp_news", return_value=[]), \
             patch.object(stock_news, "fetch_futu_news", return_value=[{"title": "新產品發布"}]) as fetch, \
             patch.object(stock_news.time, "sleep"):
            data = stock_news.fetch_all_stock_news(0)
        self.assertEqual(data["us"]["TSM"]["name"], "台積電")
        self.assertEqual(set(data["global"]), {"SAMSUNG", "SKHYNIX", "SPACEX"})
        self.assertEqual([c.args[0] for c in fetch.call_args_list], ["三星電子", "SK海力士", "SpaceX"])
        from llm import refiner
        with patch.object(refiner, "load_seen_events", return_value={}), \
             patch.object(refiner, "cleanup_old_events", return_value={}), \
             patch.object(refiner, "get_history_context", return_value=""), \
             patch.object(refiner, "refine_stock_news", return_value="") as refine:
            refiner.refine_all_stocks(data, llm_interval=0)
        self.assertEqual([c.args[0] for c in refine.call_args_list], ["三星電子", "SK海力士", "SpaceX"])

    def test_jp_watchlist(self):
        """伯克希尔日本持仓 6 只：抓取走 fetch_jp_news，进入 jp 市场管线并送 LLM。"""
        with patch.object(stock_news, "HK_STOCKS", {}), patch.object(stock_news, "A_STOCKS", {}), \
             patch.object(stock_news, "US_STOCKS", {}), \
             patch.object(stock_news, "fetch_futu_news", return_value=[]), \
             patch.object(stock_news, "fetch_jp_news",
                          return_value=[{"title": "三菱商事、新型事業へ出資", "lang": "en"}]), \
             patch.object(stock_news.time, "sleep"):
            data = stock_news.fetch_all_stock_news(0)
        self.assertEqual(set(data["jp"]), {"8058", "8031", "8001", "8053", "8002", "8766"})
        self.assertEqual(data["jp"]["8058"]["name"], "三菱商事")
        self.assertEqual(len(data["jp"]["8766"]["news"]), 1)
        from llm import refiner
        with patch.object(refiner, "load_seen_events", return_value={}), \
             patch.object(refiner, "cleanup_old_events", return_value={}), \
             patch.object(refiner, "get_history_context", return_value=""), \
             patch.object(refiner, "refine_stock_news",
                          side_effect=lambda name, *a, **kw: f"🔸{name}") as refine:
            refiner.refine_all_stocks(data, llm_interval=0)
        called_names = [c.args[0] for c in refine.call_args_list]
        self.assertIn("三菱商事", called_names)
        self.assertIn("東京海上控股", called_names)
        # 日股的 is_jp 标志必须传进提炼函数（触发英/日文翻译提示）
        jp_call = next(c for c in refine.call_args_list if c.args[0] == "三菱商事")
        self.assertTrue(jp_call.kwargs.get("is_jp"))

    def test_manual_tags(self):
        for tag, code in [("三星", "SAMSUNG"), ("海力士", "SKHYNIX"),
                          ("台积电", "TSM"), ("SpaceX", "SPACEX")]:
            parsed = _parse_message(f"#{tag}\n新產品發布")
            self.assertEqual(code, parsed["company"])


if __name__ == "__main__":
    unittest.main()
