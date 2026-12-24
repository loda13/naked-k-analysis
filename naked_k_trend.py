from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import asdict, replace
from typing import Any
import numpy as np
import pandas as pd
from naked_k_config import DualMAConfig, compression_threshold
from naked_k_zones import detect_price_zones, validate_ohlcv

MIN_HISTORY = 120
RULE_VERSION = 'bige-dual-ma-v2'
MA_PERIODS = (20, 60, 120)
SOURCE_URL = 'https://www.youtube.com/watch?v=vdCdg4MdwBs'
READOUT_SCOPE = 'observation_only_no_signal_or_budget_effect'
CLUSTER_WIDTH_CALIBRATION = {
    'sample': '20 tickers requested; daily 18 usable (005930.KS/000660.KS failed OHLCV geometry), weekly 20, '
              'four_hour 15, hourly 17; 3y daily / 5y weekly / 1y hourly; '
              '198 daily, 235 weekly, 60 four-hour and 80 hourly ticker-quarters after the 120-bar warmup',
    'method': 'full-bar replay of the production _setups engine per (ticker, threshold) on a 1.00-20.00 step 0.25 grid; '
              'frequency-only, returns never inspected',
    'run_date': '2026-12-05',
    'anchor': [1, 6],
    'anchor_coverage_required': 0.60,
    'selected_daily': 7.0,
    'selected_readout': {'weekly': 17.0, 'four_hour': 6.0, 'hourly': 2.0},
    'anchor_met': {'daily': False, 'weekly': False, 'four_hour': True, 'hourly': True},
    'selection_rule': {'daily': 'anchor_not_met_max_coverage_fallback',
                       'weekly': 'anchor_not_met_max_coverage_fallback',
                       'four_hour': 'anchor_met', 'hourly': 'anchor_met'},
    'returns_optimized': False,
    'audit_finding': '原片未公布密集数值；第三方逐帧审计显示单一带宽阈值无法区分正负样本；'
                     '日线在1%–20%内无任何阈值达到每标的每季1–6个密集段的锚，密集段数在7%附近见顶后随带宽放宽而下降。',
}


def _validated(frame: pd.DataFrame) -> pd.DataFrame:
    return validate_ohlcv(frame)


def _smooth(values: pd.Series, period: int, alpha: float) -> pd.Series:
    source = values.to_numpy(dtype=float)
    output = np.full(len(source), np.nan)
    if len(values) >= period:
        output[period - 1] = source[:period].mean()
        for i in range(period, len(source)):
            output[i] = output[i - 1] + alpha * (source[i] - output[i - 1])
    return pd.Series(output, index=values.index)


def _true_range(frame: pd.DataFrame) -> pd.Series:
    previous = frame.Close.shift()
    return pd.concat([frame.High - frame.Low, (frame.High - previous).abs(), (frame.Low - previous).abs()], axis=1).max(axis=1)


def _adx(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    up, down = frame.High.diff(), -frame.Low.diff()
    plus = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=frame.index)
    minus = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=frame.index)
    atr = _smooth(_true_range(frame), period, 1 / period)
    plus_di = (100 * _smooth(plus, period, 1 / period) / atr).where(atr != 0, 0.0)
    minus_di = (100 * _smooth(minus, period, 1 / period) / atr).where(atr != 0, 0.0)
    denominator = plus_di + minus_di
    dx = (100 * (plus_di - minus_di).abs() / denominator).where(denominator != 0, 0.0)
    adx = _smooth(dx.iloc[period - 1:], period, 1 / period)
    return adx.reindex(frame.index)


def indicator_frame(frame: pd.DataFrame) -> pd.DataFrame:
    result = _validated(frame)
    for period in (20, 50, 60, 120, 200):
        result[f"ema{period}"] = _smooth(result.Close, period, 2 / (period + 1))
    for period in MA_PERIODS:
        result[f'ma{period}'] = result.Close.rolling(period).mean()
    result["atr"] = _smooth(_true_range(result), 14, 1 / 14)
    result["atr_pct"] = result.atr / result.Close * 100
    result["adx"] = _adx(result)
    result["channel_high"] = result.High.shift().rolling(20).max()
    result["channel_low"] = result.Low.shift().rolling(20).min()
    baseline = result.Volume.shift().rolling(20).mean()
    result["relative_volume"] = (result.Volume / baseline).where((result.Volume > 0) & (baseline > 0))
    result["ema50_slope"] = result.ema50 - result.ema50.shift(5)
    return result


def _number(value: Any) -> float | None:
    return float(value) if pd.notna(value) and np.isfinite(value) else None


def _bands(row) -> list[tuple[float, float]]:
    return [(min(getattr(row, f'ma{p}'), getattr(row, f'ema{p}')),
             max(getattr(row, f'ma{p}'), getattr(row, f'ema{p}'))) for p in MA_PERIODS]


def _ordered(bands: list[tuple[float, float]], side: str) -> bool:
    if side == 'long':
        return bands[0][0] > bands[1][1] and bands[1][0] > bands[2][1]
    return bands[0][1] < bands[1][0] and bands[1][1] < bands[2][0]


def _setup_states(data: pd.DataFrame, config: DualMAConfig) -> Iterator[dict[str, Any]]:
    """Yield each closed bar's state once all six averages are available."""
    cluster, pending, confirmed = None, None, None
    history, run, episode, registered = [], 0, None, None
    detached = consumed = False
    state = 'waiting_cluster'
    first = MIN_HISTORY - 1
    for i, row in enumerate(data.iloc[first:].itertuples(), first):
        event = None
        bands = _bands(row)
        ma20 = row.ma20
        lower, upper = min(x[0] for x in bands), max(x[1] for x in bands)
        dense = (upper / lower - 1) * 100 <= config.cluster_width_pct
        if dense:
            if run == 0:
                episode = i
            run += 1
        else:
            run = 0
        if run >= config.cluster_min_bars and episode != registered:
            if cluster:
                # Replace rather than mutate objects held by earlier signals.
                history = [*history, cluster]
            registered = episode
            last_index = i
            cluster = {'start': pd.Timestamp(data.index[episode]).isoformat(),
                       'end': pd.Timestamp(row.Index).isoformat(), 'lower': lower, 'upper': upper}
            pending = confirmed = None
            detached = consumed = False
            state = 'cluster_ready'
        elif cluster is not None and confirmed is None and i - last_index > config.setup_max_bars:
            state = 'expired'
        elif cluster is not None and confirmed is None:
            side = 'long' if row.Close > cluster['upper'] else 'short' if row.Close < cluster['lower'] else None
            if side:
                count = pending['count'] + 1 if pending and pending['side'] == side else 1
                pending = {'side': side, 'count': count}
                state = 'breakout_pending'
                if count >= config.confirmation_bars:
                    confirmed = {'side': side, 'index': i}
                    event = {'kind': 'cluster_breakout', 'side': side}
                    state = 'breakout_confirmed'
                    detached = row.Low > ma20 if side == 'long' else row.High < ma20
            else:
                pending = None
                state = 'cluster_ready'
                if dense:
                    last_index = i
                    cluster = {**cluster, 'lower': lower, 'upper': upper, 'end': pd.Timestamp(row.Index).isoformat()}
        elif confirmed is not None:
            side = confirmed['side']
            invalid = row.Close < cluster['lower'] if side == 'long' else row.Close > cluster['upper']
            if invalid:
                consumed, state = True, 'invalidated'
            elif i - confirmed['index'] > config.setup_max_bars:
                consumed, state = True, 'expired'
            elif not consumed:
                touch = row.Low <= ma20 if side == 'long' else row.High >= ma20
                held = row.Close > ma20 if side == 'long' else row.Close < ma20
                if detached and touch:
                    consumed = True
                    state = 'pullback_consumed'
                    if held and _ordered(bands, side):
                        event = {'kind': 'first_pullback_20', 'side': side}
                        state = 'pullback_confirmed'
                else:
                    state = 'waiting_first_pullback'
                    detached = detached or (row.Low > ma20 if side == 'long' else row.High < ma20)
            elif state == 'pullback_confirmed':
                state = 'pullback_consumed'
        if event:
            band = (cluster['lower'], cluster['upper']) if event['kind'] == 'cluster_breakout' else (ma20, ma20)
            stop = band[0] * (1 - config.stop_buffer_pct / 100) if event['side'] == 'long' else band[1] * (1 + config.stop_buffer_pct / 100)
            event.update(confirmed_at=pd.Timestamp(row.Index).isoformat(), stop_loss=stop,
                         entry_floor=band[1] if event['side'] == 'long' else None,
                         cluster_start=cluster['start'])
        yield {'setup': event, 'setup_state': state, 'cluster': cluster,
               'historical_clusters': history, 'dense_run_bars': run}


def _setups(data: pd.DataFrame, config: DualMAConfig, sink: list | None = None) -> dict[str, Any]:
    context = {'setup': None, 'setup_state': 'waiting_cluster', 'cluster': None,
               'historical_clusters': [], 'dense_run_bars': 0}
    for context in _setup_states(data, config):
        if sink is not None and context['setup']:
            sink.append(dict(context['setup']))
    return context


def _fibonacci(data: pd.DataFrame, config: DualMAConfig, ticker: str | None) -> dict[str, Any]:
    anchor = config.fibonacci_anchors.get(ticker or '')
    if not anchor:
        return {'status': 'missing_explicit_anchors', 'levels': {}}

    def locate(day: str) -> int | None:
        # Search only the visible, sorted index and retain the first bar of the local date.
        i = bisect_left(data.index, day, key=lambda stamp: stamp.date().isoformat())
        return i if i < len(data) and data.index[i].date().isoformat() == day else None

    high_i, low_i = locate(anchor['high_date']), locate(anchor['low_date'])
    if high_i is None or low_i is None:
        return {'status': 'anchors_outside_available_history', 'levels': {}}
    high, low = float(data.High.iloc[high_i]), float(data.Low.iloc[low_i])
    if high <= low or high < data.High.iloc[:high_i + 1].max():
        return {'status': 'invalid_anchor_prices', 'levels': {}}
    levels = {str(r): low + r * (high - low) for r in (1.618, 2.618, 3.618, 4.236)}
    return {'status': 'ready' if data.Close.iloc[-1] > high else 'awaiting_anchor_high_break',
            'high_date': anchor['high_date'], 'low_date': anchor['low_date'], 'high': high, 'low': low,
            'levels': levels, 'scope': 'explicit_available_history_anchors_not_verified_all_time_high'}


def analyze_trend(frame: pd.DataFrame, config: DualMAConfig | None = None, *, ticker: str | None = None) -> dict[str, Any]:
    config = config or DualMAConfig()
    data = indicator_frame(frame)
    if data.empty:
        raise ValueError('OHLCV must contain at least one row')
    signal = _trend_signal(data, config, ticker, _setups(data, config))
    signal['zones'] = detect_price_zones(frame, close=signal['close'])
    return signal


def iter_trend_signals(indicators: pd.DataFrame, config: DualMAConfig, *, ticker: str,
                       min_history: int = MIN_HISTORY) -> Iterator[dict[str, Any]]:
    """Replay causal indicators, passing only the visible prefix to each decision."""
    for size, context in enumerate(_setup_states(indicators, config), MIN_HISTORY):
        if size >= min_history:
            yield _trend_signal(indicators.iloc[:size], config, ticker, context)


def _trend_signal(data: pd.DataFrame, config: DualMAConfig, ticker: str | None,
                  context: dict[str, Any]) -> dict[str, Any]:
    row, ready = data.iloc[-1], len(data) >= MIN_HISTORY
    close, adx = _number(row.Close), _number(row.adx)
    bands = _bands(row)
    lower, upper = min(x[0] for x in bands), max(x[1] for x in bands)
    width = (upper / lower - 1) * 100 if ready else None
    direction = ('up' if close > upper else 'down' if close < lower else 'transition') if ready else 'unknown'
    ma_state = ('compression' if width <= config.cluster_width_pct else
                'expanding_up' if _ordered(bands, 'long') else 'expanding_down' if _ordered(bands, 'short') else 'mixed') if ready else 'insufficient'
    setup = context['setup']
    stop = setup['stop_loss'] if setup and setup['side'] == 'long' else None
    risk = close - stop if stop is not None and 0 < stop < close else None
    resistance = min((c['lower'] for c in context['historical_clusters'] if c['lower'] > close), default=None)
    fibonacci = _fibonacci(data, config, ticker)
    target = None
    if config.exit_method == 'fixed_r' and risk is not None:
        target = close + risk * config.take_profit_r
    elif config.exit_method == 'previous_cluster':
        target = resistance
    elif config.exit_method == 'fibonacci' and fibonacci['status'] == 'ready':
        target = fibonacci['levels'][str(config.fibonacci_ratio)]
    rr = (target - close) / risk if risk is not None and target is not None else None
    candidate = bool(ready and direction == 'up' and setup and setup['side'] == 'long' and risk is not None
                     and rr is not None and rr + 1e-9 >= config.min_reward_risk)
    reasons = [f'trend_{direction}', setup['kind'] if setup else 'no_new_setup']
    if setup and setup['side'] == 'short':
        reasons.append('long_only_defensive')
    if setup and setup['side'] == 'long' and direction != 'up':
        reasons.append('price_not_above_six_lines')
    if setup and setup['side'] == 'long' and target is None:
        reasons.append('target_unavailable')
    elif setup and setup['side'] == 'long' and (rr is None or rr + 1e-9 < config.min_reward_risk):
        reasons.append('insufficient_reward_risk')
    keys = [f'{kind}{p}' for p in MA_PERIODS for kind in ('ma', 'ema')]
    keys += ['ema50', 'ema200', 'atr', 'atr_pct', 'adx', 'channel_high', 'channel_low', 'relative_volume', 'ema50_slope']
    return {'status': 'ready' if ready else 'insufficient_history', 'direction': direction,
            'strength': 'unknown' if adx is None else 'strong' if adx >= 25 else 'developing' if adx >= 20 else 'weak',
            'history_mode': 'full' if ready else 'insufficient', 'daily_rows': len(data), 'rule_version': RULE_VERSION,
            'direction_basis': 'ma_ema_20_60_120' if ready else 'unavailable',
            'as_of': pd.Timestamp(data.index[-1]).isoformat(), 'close': close,
            'indicators': {key: _number(row[key]) for key in keys}, 'ma_state': ma_state, 'ma_width_pct': width,
            'setup': setup, 'setup_state': context['setup_state'], 'cluster': context['cluster'],
            'historical_clusters': context['historical_clusters'], 'breakout': bool(setup and setup['kind'] == 'cluster_breakout'),
            'entry_candidate': candidate, 'exit_signal': False,
            'entry_reference': close, 'entry_floor': setup['entry_floor'] if setup else None,
            'stop_loss': stop, 'max_entry': close + config.max_entry_gap_r * risk if risk is not None else None,
            'resistance': resistance,
            'target_price': target, 'reward_to_risk': rr, 'fibonacci': fibonacci,
            'exit_plan': {'method': config.exit_method, 'target_r': config.take_profit_r,
                          'target_price': target, 'min_reward_risk': config.min_reward_risk},
            'strategy': {'source_url': SOURCE_URL, 'implementation': 'documented_engineering_adaptation',
                         'parameters': asdict(config), 'calibration': CLUSTER_WIDTH_CALIBRATION},
            'reasons': reasons, 'validation_status': 'UNVALIDATED'}


def evaluate_entry(signal: dict[str, Any], open_price: float) -> dict[str, Any]:
    entry, stop, resistance = _number(open_price), _number(signal.get("stop_loss")), _number(signal.get("resistance"))
    result = {"eligible": False, "reason": "not_a_candidate", "entry": entry, "stop": stop,
              "risk_per_share": None, "resistance": resistance, "reward_to_risk": None, "target": None}
    if entry is None or entry <= 0:
        result["reason"] = "invalid_open"
    elif not signal.get("entry_candidate"):
        pass
    elif entry > signal.get("max_entry", -np.inf):
        result["reason"] = "open_above_max_entry"
    elif stop is None or entry <= stop:
        result["reason"] = "invalid_stop"
    elif signal.get('entry_floor') is not None and entry <= signal['entry_floor']:
        result['reason'] = 'open_back_inside_setup'
    else:
        risk = entry - stop
        plan = signal.get('exit_plan')
        target = (entry + risk * plan['target_r'] if plan['method'] == 'fixed_r' else plan['target_price']) if plan else resistance
        reward = target - entry if target is not None else None
        ratio = reward / risk if reward is not None else None
        result.update(risk_per_share=risk, reward_to_risk=ratio, target=target)
        if plan and (ratio is None or ratio + 1e-9 < plan['min_reward_risk']):
            result['reason'] = 'insufficient_reward_risk'
        elif not plan and resistance is not None and (reward <= 0 or ratio < 1):
            result['reason'] = 'insufficient_resistance_room'
        else:
            result.update(eligible=True, reason="eligible")
    return result


def protective_stop(signal: dict[str, Any], entry_setup: str | None, previous_stop: float | None) -> float | None:
    """Keep the original stop family: cluster fixed, first-pullback MA20 trailing."""
    if entry_setup != 'first_pullback_20' or previous_stop is None or signal.get('status') != 'ready':
        return previous_stop
    ind = signal['indicators']
    buffer = signal['strategy']['parameters']['stop_buffer_pct'] / 100
    return max(previous_stop, ind['ma20'] * (1 - buffer))


def compression_readout(frame: pd.DataFrame, config: DualMAConfig | None = None, *, timeframe: str = 'daily') -> dict[str, Any]:
    """Bandwidth, compression verdict and pattern progress for one timeframe; never an order."""
    data = indicator_frame(frame) if frame is not None and not frame.empty else None
    return compression_from_indicators(data, config, timeframe=timeframe)


def compression_from_indicators(data: pd.DataFrame | None, config: DualMAConfig | None, *, timeframe: str) -> dict[str, Any]:
    settings = config or DualMAConfig()
    threshold = compression_threshold(settings, timeframe)
    base = {'timeframe': timeframe, 'threshold_pct': threshold, 'ma_width_pct': None, 'verdict': 'unavailable',
            'dense_run_bars': 0, 'pattern_state': None, 'cluster': None, 'historical_cluster_count': 0,
            'scope': READOUT_SCOPE}
    if data is None or data.empty:
        return {**base, 'status': 'unavailable', 'reason': '未取得该周期K线'}
    if len(data) < MIN_HISTORY:
        return {**base, 'status': 'insufficient', 'verdict': 'insufficient',
                'reason': f'不足{MIN_HISTORY}根完整K线（{len(data)}根），六线不可比较'}
    row = data.iloc[-1]
    bands = _bands(row)
    lower, upper = min(x[0] for x in bands), max(x[1] for x in bands)
    width = (upper / lower - 1) * 100
    context = _setups(data, replace(settings, cluster_width_pct=threshold))
    return {**base, 'status': 'ready', 'reason': '', 'ma_width_pct': width,
            'verdict': 'compressed' if width <= threshold else 'not_compressed',
            'dense_run_bars': context['dense_run_bars'], 'pattern_state': context['setup_state'],
            'cluster': context['cluster'], 'historical_cluster_count': len(context['historical_clusters'])}
