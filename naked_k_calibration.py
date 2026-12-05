#!/usr/bin/env python3
"""Offline six-line bandwidth calibration.

Selection is frequency-only: the chosen threshold is the smallest one whose median
per-ticker-quarter cluster count lands in the author's implied 1-6 opportunity band
with at least 60% of ticker-quarters inside it. Returns are never inspected, so the
result cannot be an in-sample profit optimization. It is still an in-sample choice.
"""
from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

import naked_k_analysis
import naked_k_verification
from naked_k_config import DualMAConfig
from naked_k_trend import MIN_HISTORY, _setups, indicator_frame

ANCHOR = (1, 6)
ANCHOR_COVERAGE = 0.60
GRID = [round(1.0 + 0.25 * step, 2) for step in range(77)]
TIMEFRAME_SOURCES = {
    'daily': ('1d', '3y'),
    'weekly': ('1wk', '5y'),
    'hourly': ('1h', '1y'),
    'four_hour': ('1h', '1y'),
}
DEFAULT_TICKERS = ('0700.HK', '1810.HK', '9992.HK', 'NVDA', 'GOOG', 'VOO', 'QQQ', 'SMH', 'LITE',
                   'COHR', 'CIEN', 'IBKR', 'PDD', 'RKLB', 'LASR', '513310.SS', '513500.SS',
                   '160644.SZ', '005930.KS', '000660.KS')


def quarter_key(stamp: Any) -> str:
    moment = pd.Timestamp(stamp)
    return f'{moment.year}Q{(moment.month - 1) // 3 + 1}'


def replay(data: pd.DataFrame, width_pct: float) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    settings = replace(DualMAConfig(), cluster_width_pct=width_pct)
    context = _setups(data, settings, sink=events)
    clusters = list(context['historical_clusters'])
    if context['cluster']:
        clusters.append(context['cluster'])
    # Warmup bars can never register a cluster; counting their quarters would understate frequency.
    quarters = {quarter_key(stamp) for stamp in data.index[MIN_HISTORY - 1:]}
    counts = dict.fromkeys(sorted(quarters), 0)
    for cluster in clusters:
        counts[quarter_key(cluster['start'])] += 1
    kinds = [event['kind'] for event in events]
    return {'counts': counts, 'rows': len(data), 'clusters': len(clusters),
            'cluster_breakout': kinds.count('cluster_breakout'),
            'first_pullback_20': kinds.count('first_pullback_20'),
            'setup_state': context['setup_state']}


def summarize(per_ticker: dict[str, dict[str, Any]]) -> dict[str, Any]:
    values = [count for result in per_ticker.values() for count in result['counts'].values()]
    ordered = sorted(values)
    inside = sum(ANCHOR[0] <= value <= ANCHOR[1] for value in ordered)
    return {'ticker_quarters': len(ordered),
            'median': statistics.median(ordered) if ordered else 0,
            'p10': ordered[int(len(ordered) * .10)] if ordered else 0,
            'p90': ordered[min(len(ordered) - 1, int(len(ordered) * .90))] if ordered else 0,
            'anchor_coverage': inside / len(ordered) if ordered else 0.,
            'clusters': sum(result['clusters'] for result in per_ticker.values()),
            'cluster_breakout': sum(result['cluster_breakout'] for result in per_ticker.values()),
            'first_pullback_20': sum(result['first_pullback_20'] for result in per_ticker.values()),
            'rows': sum(result['rows'] for result in per_ticker.values())}


def qualifies(summary: dict[str, Any]) -> bool:
    return (ANCHOR[0] <= summary['median'] <= ANCHOR[1]
            and summary['anchor_coverage'] >= ANCHOR_COVERAGE)


def select(grid: dict[float, dict[str, Any]], measure) -> dict[str, Any] | None:
    for width in sorted(grid):
        if qualifies(grid[width]):
            rounded = round(width * 2) / 2
            summary = grid.get(rounded) or measure(rounded)
            return {'rule': 'anchor_met', 'raw': width, 'rounded': rounded,
                    'rounded_summary': summary, 'rounded_qualifies': qualifies(summary)}
    if not grid:
        return None
    # No threshold reaches the anchor. Fall back to the highest anchor coverage, smallest width on ties,
    # and record that the anchor was missed instead of pretending the rule was satisfied.
    best = max(sorted(grid), key=lambda width: (grid[width]['anchor_coverage'], -width))
    rounded = round(best * 2) / 2
    summary = grid.get(rounded) or measure(rounded)
    return {'rule': 'anchor_not_met_max_coverage_fallback', 'raw': best, 'rounded': rounded,
            'rounded_summary': summary, 'rounded_qualifies': False}


def load_timeframe(ticker: str, timeframe: str, now: pd.Timestamp) -> pd.DataFrame:
    interval, period = TIMEFRAME_SOURCES[timeframe]
    frame = naked_k_analysis.load_ohlcv(ticker, interval, period)
    if timeframe == 'weekly':
        return naked_k_verification.prepare_weekly(frame, ticker, now)
    if timeframe == 'daily':
        return frame
    hourly, four_hour = naked_k_verification.prepare_intraday(frame, ticker, now)
    return four_hour if timeframe == 'four_hour' else hourly


def calibrate_timeframe(tickers: list[str], timeframe: str, now: pd.Timestamp, grid: list[float]) -> dict[str, Any]:
    frames, excluded = {}, {}
    for ticker in tickers:
        try:
            frame = load_timeframe(ticker, timeframe, now)
            if len(frame) >= MIN_HISTORY:
                frames[ticker] = indicator_frame(frame)
            else:
                excluded[ticker] = f'不足{MIN_HISTORY}根（{len(frame)}根）'
        except Exception as exc:
            excluded[ticker] = f'{type(exc).__name__}: {exc}'

    def measure(width: float) -> dict[str, Any]:
        return summarize({ticker: replay(data, width) for ticker, data in frames.items()})

    summaries = {width: measure(width) for width in grid}
    return {'timeframe': timeframe, 'tickers': sorted(frames), 'excluded': excluded,
            'grid': {str(width): summaries[width] for width in grid}, 'selected': select(summaries, measure)}


def render(payload: dict[str, Any]) -> list[str]:
    lines = ['# 六线带宽阈值标定', '',
             f"- 运行日期：{payload['run_date']}",
             f"- 方法：{payload['method']}",
             f"- 锚：每标的每季密集段数中位数落在{ANCHOR[0]}–{ANCHOR[1]}，且≥{ANCHOR_COVERAGE:.0%}的标的-季度落在带内；取满足条件的最小阈值，四舍五入到0.5。",
             '- 锚未达到时回退到「锚覆盖率最高的一档（同覆盖率取较小阈值）」，并在结果中标记 anchor_not_met_max_coverage_fallback。',
             '- 只使用频率，不使用任何收益、胜率或回撤指标；未优化收益（returns_optimized=false）。',
             '- 第三方逐帧审计结论：原片未公布密集数值；单一带宽阈值无法区分正负样本；原作者隐含日线机会频率约每标的每季1–6次。',
             '- 这是样本内选择，样本与区间改变会改变结果；不构成经济有效性证据。', '']
    for timeframe, block in payload['timeframes'].items():
        selected = block['selected'] or {}
        lines += [f'## {timeframe}', '',
                  f"- 样本标的：{'、'.join(block['tickers'])}",
                  f"- 排除：{'；'.join(f'{k}（{v}）' for k, v in block['excluded'].items()) or '无'}",
                  f"- 选定：{selected.get('rounded')}（规则 {selected.get('rule')}；"
                  f"达到锚：{'是' if selected.get('rounded_qualifies') else '否'}）", '',
                  '| 阈值% | 标的-季度 | 中位 | p10 | p90 | 带内占比 | 密集段 | 突破确认 | 首次回踩 |',
                  '|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
        for width, summary in block['grid'].items():
            lines.append(f"| {float(width):g} | {summary['ticker_quarters']} | {summary['median']:g} | "
                         f"{summary['p10']:g} | {summary['p90']:g} | {summary['anchor_coverage']:.0%} | "
                         f"{summary['clusters']} | {summary['cluster_breakout']} | {summary['first_pullback_20']} |")
        lines.append('')
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tickers', nargs='*', default=list(DEFAULT_TICKERS))
    parser.add_argument('--timeframes', nargs='*', default=list(TIMEFRAME_SOURCES))
    parser.add_argument('--grid', default=None, help='comma-separated thresholds; defaults to 1.00-8.00 step 0.25')
    parser.add_argument('--out', default=None)
    args = parser.parse_args()
    now = pd.Timestamp.now(tz='UTC')
    tickers = [ticker.strip().upper() for ticker in args.tickers if ticker.strip()]
    if not tickers:
        raise ValueError('tickers required')
    grid = GRID if args.grid is None else sorted({float(x) for x in args.grid.split(',') if x.strip()})
    if not grid:
        raise ValueError('grid required')
    payload = {'run_date': date.today().isoformat(),
               'method': 'full-bar replay of the production _setups engine per (ticker, threshold); no prefix reruns',
               'anchor': list(ANCHOR), 'anchor_coverage': ANCHOR_COVERAGE, 'grid': grid,
               'returns_optimized': False, 'timeframes': {}}
    for timeframe in args.timeframes:
        if timeframe not in TIMEFRAME_SOURCES:
            raise ValueError(f'unsupported timeframe: {timeframe}')
        payload['timeframes'][timeframe] = calibrate_timeframe(tickers, timeframe, now, grid)
    stamp = date.today().strftime('%Y%m%d')
    out = Path(args.out or f'reports/calibration/cluster_width_{stamp}')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix('.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                                        encoding='utf-8')
    out.with_suffix('.md').write_text('\n'.join(render(payload)) + '\n', encoding='utf-8')
    print(json.dumps({timeframe: block['selected'] for timeframe, block in payload['timeframes'].items()},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
