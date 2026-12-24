"""Contract for bige-dual-ma-v2: calibrated thresholds, MA20-only pullback, read-only compression."""
import json
import unittest

import numpy as np
import pandas as pd

import naked_k_config as config
import naked_k_trend as trend
import naked_k_verification as v
from tests.test_dual_ma_system import breakout_frame, candles

ORDER_KEYS = {'setup', 'entry_candidate', 'stop_loss', 'entry_floor', 'target_price',
              'max_entry', 'reward_to_risk', 'risk_plan', 'exit_plan'}


def keys(payload):
    found, stack = set(), [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            found.update(item)
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return found


def pullback_frame():
    base = candles([100.] * 125 + [102., 102.] + list(np.linspace(103, 110, 8)))
    data = candles(list(base.Close) + [float(base.Close.iloc[-1])])
    ind = trend.indicator_frame(data).iloc[-1]
    data.iloc[-1, data.columns.get_loc('Low')] = float(ind.ma20) - .01
    return data, ind


class CalibratedThresholdConfigTests(unittest.TestCase):
    def test_readout_width_pct_rejects_bad_shapes_and_values(self):
        for values in ({'readout_width_pct': 3.0}, {'readout_width_pct': ['weekly']},
                       {'readout_width_pct': {'daily': 3.0}}, {'readout_width_pct': {'hourly': True}},
                       {'readout_width_pct': {'hourly': 0}}, {'readout_width_pct': {'hourly': 25}}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                config.build_trading_config({'strategy': values})

    def test_partial_readout_width_pct_keeps_the_other_timeframes(self):
        settings = config.build_trading_config({'strategy': {'readout_width_pct': {'hourly': 6.5}}}).strategy
        self.assertEqual(settings.readout_width_pct['hourly'], 6.5)
        self.assertEqual(set(settings.readout_width_pct), {'weekly', 'four_hour', 'hourly'})

    def test_legacy_float_cluster_width_still_loads(self):
        settings = config.build_trading_config({'strategy': {'cluster_width_pct': 1.0}}).strategy
        self.assertEqual(settings.cluster_width_pct, 1.0)

    def test_compression_threshold_resolves_each_timeframe(self):
        settings = config.DualMAConfig(cluster_width_pct=2., readout_width_pct={'weekly': 4., 'four_hour': 5., 'hourly': 6.})
        self.assertEqual(config.compression_threshold(settings, 'daily'), 2.)
        self.assertEqual(config.compression_threshold(settings, 'weekly'), 4.)
        self.assertEqual(config.compression_threshold(settings, 'four_hour'), 5.)
        self.assertEqual(config.compression_threshold(settings, 'hourly'), 6.)
        with self.assertRaises(ValueError):
            config.compression_threshold(settings, 'monthly')

    def test_default_threshold_is_the_recorded_calibration(self):
        defaults = config.DualMAConfig()
        calibration = trend.CLUSTER_WIDTH_CALIBRATION
        self.assertEqual(defaults.cluster_width_pct, calibration['selected_daily'])
        for timeframe, value in calibration['selected_readout'].items():
            self.assertEqual(config.compression_threshold(defaults, timeframe), value)


class PullbackReferenceTests(unittest.TestCase):
    def test_pullback_uses_ma20_alone(self):
        data, ind = pullback_frame()
        self.assertGreater(float(ind.ema20), float(ind.ma20))
        signal = trend.analyze_trend(data)
        self.assertTrue(signal['entry_candidate'])
        self.assertEqual(signal['setup']['kind'], 'first_pullback_20')
        self.assertAlmostEqual(signal['stop_loss'], float(ind.ma20) * .999)
        self.assertAlmostEqual(signal['entry_floor'], float(ind.ma20))

    def test_low_that_only_reaches_inside_the_20_band_is_not_a_touch(self):
        data, ind = pullback_frame()
        shallow = data.copy()
        shallow.iloc[-1, shallow.columns.get_loc('Low')] = float(ind.ma20) + .01
        signal = trend.analyze_trend(shallow)
        self.assertIsNone(signal['setup'])
        self.assertFalse(signal['entry_candidate'])

    def test_protective_stop_trails_ma20_only(self):
        signal = {'status': 'ready', 'indicators': {'ma20': 99., 'ema20': 95.},
                  'strategy': {'parameters': {'stop_buffer_pct': 0.1}}}
        self.assertAlmostEqual(trend.protective_stop(signal, 'first_pullback_20', 90.), 99 * .999)
        self.assertEqual(trend.protective_stop(signal, 'cluster_breakout', 90.), 90.)
        self.assertEqual(trend.protective_stop(signal, 'first_pullback_20', 99.5), 99.5)
        self.assertEqual(trend.protective_stop(signal, 'first_pullback_20', None), None)

    def test_threshold_decides_whether_six_lines_count_as_compressed(self):
        frame = candles([100.] * 125 + list(np.linspace(100.5, 103.0, 60)))
        self.assertNotEqual(trend.analyze_trend(frame, config.DualMAConfig(cluster_width_pct=1.))['ma_state'], 'compression')
        self.assertEqual(trend.analyze_trend(frame, config.DualMAConfig(cluster_width_pct=2.))['ma_state'], 'compression')


class CompressionReadoutTests(unittest.TestCase):
    def test_readout_never_carries_order_or_risk_fields(self):
        for timeframe in ('daily', 'weekly', 'four_hour', 'hourly'):
            with self.subTest(timeframe=timeframe):
                readout = trend.compression_readout(breakout_frame(), timeframe=timeframe)
                self.assertEqual(readout['scope'], 'observation_only_no_signal_or_budget_effect')
                self.assertEqual(readout['timeframe'], timeframe)
                self.assertEqual(keys(readout) & ORDER_KEYS, set())
                json.dumps(readout, allow_nan=False)

    def test_readout_threshold_follows_the_timeframe(self):
        settings = config.DualMAConfig(cluster_width_pct=2., readout_width_pct={'weekly': 4., 'four_hour': 5., 'hourly': 6.})
        for timeframe, expected in [('daily', 2.), ('weekly', 4.), ('four_hour', 5.), ('hourly', 6.)]:
            with self.subTest(timeframe=timeframe):
                self.assertEqual(trend.compression_readout(breakout_frame(), settings, timeframe=timeframe)['threshold_pct'], expected)

    def test_readout_does_not_mutate_the_supplied_config(self):
        settings = config.DualMAConfig()
        trend.compression_readout(breakout_frame(), settings, timeframe='hourly')
        self.assertEqual(settings, config.DualMAConfig())

    def test_short_history_is_explicit_instead_of_a_substituted_average(self):
        readout = trend.compression_readout(candles([100.] * 30))
        self.assertEqual(readout['status'], 'insufficient')
        self.assertIsNone(readout['cluster'])
        self.assertEqual(readout['historical_cluster_count'], 0)
        self.assertIsNone(readout['ma_width_pct'])

    def test_dense_run_starts_with_the_first_complete_six_line_bar(self):
        data = candles([100.] * 122 + [250.])
        for size, expected in [(119, 0), (120, 1), (121, 2), (122, 3), (123, 0)]:
            with self.subTest(size=size):
                readout = trend.compression_readout(data.iloc[:size])
                self.assertEqual(readout['dense_run_bars'], expected)
        self.assertEqual(trend.compression_readout(data.iloc[:120], timeframe='weekly')['dense_run_bars'], 1)

    def test_readout_reports_cluster_and_pattern_progress(self):
        readout = trend.compression_readout(breakout_frame())
        self.assertEqual(readout['status'], 'ready')
        self.assertEqual(readout['verdict'], 'compressed')
        self.assertEqual(readout['pattern_state'], 'breakout_confirmed')
        self.assertIsNotNone(readout['cluster'])
        self.assertGreaterEqual(readout['dense_run_bars'], 3)


class CalibrationDisclosureTests(unittest.TestCase):
    def test_calibration_is_disclosed_and_frequency_only(self):
        signal = trend.analyze_trend(breakout_frame())
        calibration = signal['strategy']['calibration']
        for key in ('sample', 'method', 'run_date', 'anchor', 'selected_daily', 'selected_readout'):
            self.assertIn(key, calibration)
        self.assertIs(calibration['returns_optimized'], False)
        self.assertEqual(signal['validation_status'], 'UNVALIDATED')
        self.assertEqual(signal['rule_version'], 'bige-dual-ma-v2')

    def test_calibration_sample_and_method_are_not_empty(self):
        calibration = trend.CLUSTER_WIDTH_CALIBRATION
        self.assertTrue(calibration['sample'])
        self.assertTrue(calibration['method'])
        self.assertEqual(calibration['anchor'], [1, 6])
        self.assertGreater(calibration['selected_daily'], 1.0)


class VerificationCompressionTests(unittest.TestCase):
    def test_snapshot_carries_compression_without_orders(self):
        daily = candles([100.] * 130)
        weekly = candles([100.] * 130).set_axis(pd.date_range('2025-01-01', periods=130, freq='W-FRI'))
        result = v.build_verification('TEST', daily, weekly, None, trend.analyze_trend(daily),
                                      pd.Timestamp('2026-09-06', tz='UTC'))
        for key, item in result['timeframes'].items():
            with self.subTest(timeframe=key):
                self.assertIn('compression', item)
                self.assertEqual(keys(item['compression']) & ORDER_KEYS, set())
                self.assertEqual(item['compression']['timeframe'], key)
        json.dumps(result, allow_nan=False)

    def test_verification_accepts_the_strategy_config(self):
        daily = candles([100.] * 130)
        weekly = candles([100.] * 130).set_axis(pd.date_range('2025-01-01', periods=130, freq='W-FRI'))
        settings = config.DualMAConfig(cluster_width_pct=2., readout_width_pct={'weekly': 4., 'four_hour': 5., 'hourly': 6.})
        result = v.build_verification('TEST', daily, weekly, None, trend.analyze_trend(daily),
                                      pd.Timestamp('2026-09-06', tz='UTC'), config=settings)
        self.assertEqual(result['timeframes']['weekly']['compression']['threshold_pct'], 4.)
        self.assertEqual(result['timeframes']['daily']['compression']['threshold_pct'], 2.)

    def test_short_timeframe_compression_is_explicit(self):
        daily = candles([100.] * 130)
        weekly = candles([100.] * 20).set_axis(pd.date_range('2025-01-01', periods=20, freq='W-FRI'))
        result = v.build_verification('TEST', daily, weekly, None, trend.analyze_trend(daily),
                                      pd.Timestamp('2026-09-06', tz='UTC'))
        self.assertEqual(result['timeframes']['weekly']['compression']['status'], 'insufficient')

    def test_compression_table_renders_inside_the_verification_block(self):
        daily = candles([100.] * 130)
        weekly = candles([100.] * 130).set_axis(pd.date_range('2025-01-01', periods=130, freq='W-FRI'))
        result = v.build_verification('TEST', daily, weekly, None, trend.analyze_trend(daily),
                                      pd.Timestamp('2026-09-06', tz='UTC'))
        text = '\n'.join(v.format_verification(result))
        self.assertIn('| 周期 | 六线带宽 | 阈值 | 压缩判定 | 形态进度 |', text)
        self.assertIn('未按周期缩放', text)


if __name__ == '__main__':
    unittest.main()
