import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

import naked_k_analysis as a
import naked_k_longterm as lt


def annual(rows, periods):
    return {label: dict(zip(periods, values)) for label, values in rows.items()}


def equity_payload(**overrides):
    periods = ['2022-12-31', '2023-12-31', '2024-12-31', '2025-12-31']
    payload = {
        'ticker': 'TEST',
        'info': {
            'quoteType': 'EQUITY', 'currency': 'USD', 'financialCurrency': 'USD',
            'regularMarketPrice': 100.0, 'marketCap': 1000e8, 'trailingPE': 20.0, 'forwardPE': 15.0,
            'returnOnEquity': 0.25, 'returnOnAssets': 0.1, 'grossMargins': 0.5,
            'operatingMargins': 0.3, 'profitMargins': 0.2,
            'freeCashflow': 90e8, 'operatingCashflow': 150e8, 'totalRevenue': 500e8,
            'totalDebt': 200e8, 'totalCash': 350e8,
        },
        'annual': {
            'income': annual({'Total Revenue': [400e8, 450e8, 500e8, 600e8],
                              'Net Income': [50e8, 60e8, 70e8, 100e8]}, periods),
            'cashflow': annual({'Free Cash Flow': [40e8, 55e8, 70e8, 90e8],
                                'Operating Cash Flow': [60e8, 80e8, 100e8, 130e8],
                                'Capital Expenditure': [-20e8, -25e8, -30e8, -40e8]}, periods),
            'balance': annual({'Ordinary Shares Number': [100e8, 98e8, 96e8, 94e8],
                               'Total Debt': [180e8, 190e8, 195e8, 200e8]}, periods),
        },
    }
    payload['info'].update(overrides.pop('info', {}))
    payload['annual'].update(overrides.pop('annual', {}))
    payload.update(overrides)
    return payload


def market_frame():
    close = [100.] * 238 + [102., 102.]
    frame = pd.DataFrame({'Open': [v - 0.1 for v in close], 'High': [v + 0.3 for v in close],
                          'Low': [v - 0.8 for v in close], 'Close': close, 'Volume': [1000.] * 240},
                         index=pd.bdate_range(end='2026-09-04', periods=240))
    frame.attrs.update(source='fixture', adjustment='qfq')
    return frame


class LongtermObservationTests(unittest.TestCase):
    def test_realized_compound_rates_and_span(self):
        result = lt.build_longterm_observations(equity_payload())
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['version'], lt.LONGTERM_VERSION)
        self.assertEqual(result['as_of']['latest_annual'], '2025-12-31')
        years = (date(2025, 12, 31) - date(2022, 12, 31)).days / 365.25
        self.assertAlmostEqual(result['as_of']['years'], 3.0, places=2)
        growth = result['growth']
        self.assertAlmostEqual(growth['revenue']['rate'], (600 / 400) ** (1 / years) - 1)
        self.assertAlmostEqual(growth['net_income']['rate'], (100 / 50) ** (1 / years) - 1)
        self.assertAlmostEqual(growth['free_cash_flow']['rate'], (90 / 40) ** (1 / years) - 1)
        self.assertLess(growth['share_count']['rate'], 0)

    def test_non_positive_endpoint_has_no_rate_and_is_disclosed(self):
        payload = equity_payload()
        payload['annual']['income']['Net Income'] = {'2022-12-31': -50e8, '2023-12-31': 60e8,
                                                     '2024-12-31': 70e8, '2025-12-31': 100e8}
        result = lt.build_longterm_observations(payload)
        self.assertIsNone(result['growth']['net_income']['rate'])
        self.assertTrue(any('net_income 复合增速不可用' in item for item in result['limitations']))

    def test_fund_without_company_earnings_is_not_applicable(self):
        payload = equity_payload()
        payload['info']['quoteType'] = 'ETF'
        result = lt.build_longterm_observations(payload)
        self.assertEqual(result['status'], 'not_applicable')
        self.assertIn('无单一公司盈利', result['reason'])
        self.assertEqual(result['growth'], {})
        self.assertEqual(lt.format_longterm(result)[-1], f"- 不适用：{result['reason']}")

    def test_missing_income_statement_is_unavailable(self):
        payload = equity_payload()
        payload['annual']['income'] = {}
        result = lt.build_longterm_observations(payload)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('缺少年度利润表数据', result['reason'])

    def test_ttm_divergence_is_flagged_for_sign_flip_and_magnitude(self):
        flipped = lt.build_longterm_observations(equity_payload(info={'freeCashflow': -5e8}))
        self.assertEqual(flipped['cash_flow']['ttm_divergence']['kind'], 'sign_flip')
        wide = lt.build_longterm_observations(equity_payload(info={'freeCashflow': 30e8}))
        self.assertEqual(wide['cash_flow']['ttm_divergence']['kind'], 'magnitude')
        steady = lt.build_longterm_observations(equity_payload(info={'freeCashflow': 95e8}))
        self.assertIsNone(steady['cash_flow']['ttm_divergence'])

    def test_currency_mismatch_blocks_cross_currency_fcf_yield(self):
        result = lt.build_longterm_observations(
            equity_payload(info={'currency': 'HKD', 'financialCurrency': 'CNY'}))
        self.assertIsNone(result['valuation']['fcf_yield'])
        self.assertTrue(any('跨币种指标不计算' in item for item in result['limitations']))
        same = lt.build_longterm_observations(equity_payload())
        self.assertAlmostEqual(same['valuation']['fcf_yield'], 90e8 / 1000e8)

    def test_short_annual_span_is_disclosed(self):
        payload = equity_payload()
        for statement in payload['annual'].values():
            for label in statement:
                statement[label] = {k: v for k, v in statement[label].items() if k >= '2024-12-31'}
        result = lt.build_longterm_observations(payload)
        self.assertLess(result['as_of']['years'], lt.MIN_ANNUAL_YEARS)
        self.assertTrue(any('不足' in item for item in result['limitations']))

    def test_observations_never_expose_actions_or_budgets(self):
        result = lt.build_longterm_observations(equity_payload())
        forbidden = {'action', 'signal_state', 'stop_loss', 'target_price', 'position_size',
                     'risk_plan', 'entry_trigger', 'suggested_gross_pct'}
        self.assertEqual(forbidden & set(result), set())
        lines = lt.format_longterm(result)
        disclaimer = '- 以上为已实现财务数据与第三方估值字段，不产生方向、评分、排序或仓位。'
        self.assertIn(disclaimer, lines)
        data_text = '\n'.join(line for line in lines if line != disclaimer)
        for word in ['买入', '卖出', '加仓', '减仓', '止损', '止盈', '仓位', '评分', '排序']:
            self.assertNotIn(word, data_text)
        self.assertIn('不参与交易决策', '\n'.join(lines))

    def test_invalid_payload_rejected(self):
        for bad in [None, [], 'x', 3]:
            with self.subTest(payload=bad):
                with self.assertRaises(ValueError):
                    lt.build_longterm_observations(bad)

    def test_json_round_trip_is_finite(self):
        result = lt.build_longterm_observations(equity_payload())
        json.dumps(result, ensure_ascii=False, allow_nan=False)

    def test_non_finite_provider_values_are_dropped(self):
        payload = equity_payload(info={'freeCashflow': float('nan'), 'marketCap': float('inf'),
                                       'returnOnEquity': float('nan')})
        payload['annual']['income']['Net Income']['2022-12-31'] = float('nan')
        result = lt.build_longterm_observations(payload)
        json.dumps(result, ensure_ascii=False, allow_nan=False)
        self.assertIsNone(result['cash_flow']['ttm']['free_cash_flow'])
        self.assertIsNone(result['returns']['return_on_equity'])
        self.assertIsNone(result['valuation']['fcf_yield'])
        self.assertEqual(result['growth']['net_income']['start'], '2023-12-31')


class LongtermIntegrationTests(unittest.TestCase):
    def test_longterm_layer_leaves_plan_untouched_and_degrades_safely(self):
        with TemporaryDirectory() as d, patch.object(a, 'load_ohlcv', return_value=market_frame()):
            journal = Path(d) / 'j.jsonl'
            _, base = a.run_analysis([('测试', 'TEST')], journal)
            text, with_layer = a.run_analysis(
                [('测试', 'TEST')], Path(d) / 'k.jsonl', longterm=True,
                fundamentals_provider=lambda ticker: equity_payload(ticker=ticker))
            self.assertEqual(base[0].action, with_layer[0].action)
            self.assertEqual(base[0].trend, with_layer[0].trend)
            self.assertEqual(base[0].risk_plan, with_layer[0].risk_plan)
            self.assertEqual(base[0].stop_loss, with_layer[0].stop_loss)
            self.assertEqual(base[0].target_price, with_layer[0].target_price)
            self.assertEqual(base[0].position_size, with_layer[0].position_size)
            self.assertIn('长期基本面观察', text)
            self.assertEqual(with_layer[0].longterm['status'], 'ok')

            _, failed = a.run_analysis(
                [('测试', 'TEST')], Path(d) / 'f.jsonl', longterm=True,
                fundamentals_provider=lambda ticker: (_ for _ in ()).throw(RuntimeError('secret')))
            self.assertEqual(base[0].action, failed[0].action)
            self.assertEqual(failed[0].longterm['status'], 'unavailable')
            self.assertNotIn('secret', '\n'.join(lt.format_longterm(failed[0].longterm)))

    def test_report_without_flag_has_no_longterm_section(self):
        with TemporaryDirectory() as d, patch.object(a, 'load_ohlcv', return_value=market_frame()):
            text, reports = a.run_analysis([('测试', 'TEST')], Path(d) / 'j.jsonl')
            self.assertEqual(reports[0].longterm, {})
            self.assertNotIn('长期基本面观察', text)


if __name__ == '__main__':
    unittest.main()
