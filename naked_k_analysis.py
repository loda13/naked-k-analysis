#!/usr/bin/env python3
"""Daily swing trend reports. News is a factual appendix, never a signal input."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import timedelta
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd

import naked_k_audit
import naked_k_config
import naked_k_news_enhanced
import naked_k_planner
import naked_k_portfolio
import naked_k_trend
import naked_k_observations
import naked_k_principles
import naked_k_verification
import naked_k_longterm
import westock_wrapper as yf

DEFAULT_JOURNAL_PATH = Path("reports/naked_k_journal.jsonl")
DEFAULT_REPORT_PATH = Path("reports/naked_k_latest.md")
DEFAULT_AUDIT_PATH = Path("reports/naked_k_audit.jsonl")
InstrumentReport = naked_k_planner.InstrumentReport
build_trade_plan = naked_k_planner.build_trade_plan
classify_market = naked_k_portfolio.classify_market



def market_timezone(market: str) -> ZoneInfo:
    """Session zone for a market, including UTC for 24/7 crypto bars."""
    return ZoneInfo(naked_k_portfolio.market_timezone_name(market))


def market_close_hour(market: str) -> int:
    return 16


def trim_to_closed_bars(
    frame: pd.DataFrame,
    market: str,
    interval: str,
    now: pd.Timestamp | None = None,
) -> pd.DataFrame:
    if frame.empty:
        return frame

    tz = market_timezone(market)
    clock = now or pd.Timestamp.now(tz=tz)
    if clock.tzinfo is None:
        clock = clock.tz_localize(tz)
    else:
        clock = clock.tz_convert(tz)

    # Reject future observations before deciding whether the current bar is closed.
    stamps = pd.DatetimeIndex(frame.index)
    if stamps.tz is None:
        stamp_zone = "UTC" if interval == "1h" else tz
        stamps = stamps.tz_localize(stamp_zone)
    frame = frame.loc[stamps <= clock]
    if frame.empty:
        return frame

    if market == "crypto" and interval in {"1d", "1wk", "1mo"}:
        stamps = pd.DatetimeIndex(frame.index)
        stamps = stamps.tz_localize("UTC") if stamps.tz is None else stamps.tz_convert("UTC")
        if interval == "1d":
            return frame.loc[[stamp.date() != clock.date() for stamp in stamps]]
        if interval == "1wk":
            current_week = clock.isocalendar()[:2]
            return frame.loc[[stamp.isocalendar()[:2] != current_week for stamp in stamps]]
        current_month = (clock.year, clock.month)
        return frame.loc[[(stamp.year, stamp.month) != current_month for stamp in stamps]]

    last_ts = pd.Timestamp(frame.index[-1])
    last_date = last_ts.date()
    current_date = clock.date()

    if interval == "1d" and last_date == current_date and clock.hour < market_close_hour(market):
        return frame.iloc[:-1]

    if interval == "1wk":
        current_week = clock.isocalendar()[:2]
        before_weekly_close = clock.weekday() < 4 or (clock.weekday() == 4 and clock.hour < market_close_hour(market))
        if before_weekly_close:
            return frame.loc[
                [pd.Timestamp(index).isocalendar()[:2] != current_week for index in frame.index]
            ]

    if interval == "1mo":
        current_month = (clock.year, clock.month)
        return frame.loc[
            [(pd.Timestamp(index).year, pd.Timestamp(index).month) != current_month for index in frame.index]
        ]

    if interval == "1h" and len(frame) > 1:
        latest_volume = pd.to_numeric(pd.Series([frame.iloc[-1].get("Volume")]), errors="coerce").iloc[0]
        if pd.notna(latest_volume) and float(latest_volume) <= 0:
            return frame.iloc[:-1]

    return frame


def load_ohlcv(ticker: str, interval: str, period: str) -> pd.DataFrame:
    frame = yf.download(ticker, period=period, interval=interval, progress=False)
    if frame is None or getattr(frame, "empty", True):
        raise ValueError(f"{ticker} {interval} 无可用数据")
    frame = frame.copy()
    frame.index = pd.to_datetime(frame.index)
    if interval == '1d' and (frame.attrs.get('source') == 'yahoo_chart' or frame.index.tz is not None):
        stamps = frame.index.tz_localize('UTC') if frame.index.tz is None else frame.index
        frame.index = stamps.tz_convert(market_timezone(classify_market(ticker))).normalize().tz_localize(None)
    frame = frame.sort_index()
    frame = trim_to_closed_bars(frame, market=classify_market(ticker), interval=interval)
    if frame.empty:
        raise ValueError(f"{ticker} {interval} 只有未收盘K线")
    return naked_k_trend.validate_ohlcv(frame)



def load_journal(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def latest_journal_entry(
    rows: list[dict[str, Any]],
    ticker: str,
    current_daily_date: str | None = None,
) -> dict[str, Any] | None:
    matches = [row for row in rows if row.get("ticker") == ticker]
    if current_daily_date is not None:
        current_ts = pd.Timestamp(current_daily_date)
        matches = [
            row
            for row in matches
            if (
                (row.get("latest_k_dates") or {}).get("daily")
                and pd.Timestamp((row.get("latest_k_dates") or {}).get("daily")) < current_ts
            )
        ]
    return matches[-1] if matches else None



def build_data_audit_payload(ticker: str, interval: str, period: str, frame: pd.DataFrame) -> dict[str, Any]:
    latest = pd.Timestamp(frame.index[-1]).isoformat() if not frame.empty else None
    return {
        "ticker": ticker,
        "interval": interval,
        "period": period,
        "rows": len(frame),
        "latest": latest,
        "source": str(frame.attrs.get("source", "unknown")),
        "adjustment": str(frame.attrs.get("adjustment", yf.ADJUSTMENT_UNKNOWN)),
    }


_TIMEFRAME_LABELS = {
    "daily": "日线",
    "weekly": "周线",
    "monthly": "月线",
}

# Keep this legacy structural warning stable. The verification layer separately
# checks hourly bases and suppresses comparisons when they are unknown.
_ADJUSTMENT_CHECKED_TIMEFRAMES = ("daily", "weekly", "monthly")


def detect_adjustment_conflict(
    frames: dict[str, pd.DataFrame | None],
) -> dict[str, Any] | None:
    """Report when the timeframes of one ticker do not share a price basis.

    Every timeframe runs `load_ohlcv` independently, so each walks the whole
    westock → Tencent → Yahoo chain on its own. Daily can land on Tencent qfq
    while weekly falls through to Yahoo's split-only OHLC; the candles then sit
    on different price axes, and any level read off one and applied to the other
    is wrong. Returns None when every present timeframe agrees.
    """
    present: dict[str, str] = {}
    sources: dict[str, str] = {}
    for timeframe in _ADJUSTMENT_CHECKED_TIMEFRAMES:
        frame = frames.get(timeframe)
        if frame is None or getattr(frame, "empty", True):
            continue
        present[timeframe] = str(frame.attrs.get("adjustment", yf.ADJUSTMENT_UNKNOWN))
        sources[timeframe] = str(frame.attrs.get("source", "unknown"))

    if len(present) < 2:
        return None

    # Compare every timeframe against the first. Sources are passed through
    # because `unknown` resolves only against an identical source: the westock-data
    # CLI is first in the fallback chain and so supplies every timeframe when
    # installed, and one provider cannot disagree with itself. Judging that by
    # source *identity alone* would be too coarse — Tencent picks its label per
    # request from whichever key answered, so it can legitimately return qfq daily
    # and split_only weekly, and that mismatch must still be reported.
    reference_timeframe, reference_basis = next(iter(present.items()))
    reference_source = sources[reference_timeframe]
    if all(
        yf.adjustments_comparable(reference_basis, basis, reference_source, sources[timeframe])
        for timeframe, basis in present.items()
    ):
        return None

    parts = [
        f"{_TIMEFRAME_LABELS.get(timeframe, timeframe)} "
        f"{yf.describe_adjustment(basis)}（{sources[timeframe]}）"
        for timeframe, basis in present.items()
    ]
    return {
        "bases": present,
        "sources": sources,
        "message": "；".join(parts) + " —— 口径不一致",
    }


def format_adjustment_warning(conflict: dict[str, Any] | None) -> str:
    """Render an adjustment conflict as a Markdown report line."""
    if not conflict:
        return ""
    return f"- ⚠️ 复权口径警告：{conflict['message']}，跨周期价位不可直接比较"



def _single_line(value: Any) -> str:
    return " ".join(str("" if value is None else value).split())



def _markdown_label(value: Any) -> str:
    text = escape(_single_line(value), quote=False)
    return (
        text.replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _safe_http_url(value: Any) -> str:
    url = _single_line(value)
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")



def serialize_report(report: InstrumentReport) -> dict[str, Any]:
    return asdict(report)


def append_journal(path: Path, run_date: str, report: InstrumentReport) -> None:
    payload = {'run_date': run_date, **serialize_report(report)}
    # Append only: old schemas, same-day reruns and their original evidence survive.
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    separator = ''
    if path.exists() and path.stat().st_size:
        with path.open('rb') as existing:
            existing.seek(-1, 2)
            separator = '' if existing.read(1) == b'\n' else '\n'
    with path.open('a', encoding='utf-8') as handle:
        handle.write(separator + encoded + '\n')


def _display(value: Any, decimals: int = 2) -> str:
    return '不可计算' if value is None else f'{value:.{decimals}f}'


def _news_appendix(report: InstrumentReport) -> list[str]:
    if not report.news:
        return []
    lines = ['', '### 新闻事实附录', '标题未经正文核验；只作事件提醒，不改变技术方向。']
    if report.news.get('status') != 'ok':
        lines.append('- 新闻不可用或窗口内无相关消息；技术评估保留。')
    for item in report.news.get('items', []):
        title = _markdown_label(item.get('title'))
        url = _safe_http_url(item.get('url'))
        label = f'[{title}]({url})' if url else title
        lines.append(f"- {_markdown_label(item.get('published_at'))} | {_markdown_label(item.get('publisher'))} | {label}")
    return lines


def format_report(run_date: str, reports: list[InstrumentReport], journal_path: Path,
                  config: naked_k_config.TradingConfig | None = None,
                  adjustment_conflicts: dict | None = None) -> str:
    lines = ['# 股票日线研究 · 趋势、量价与持仓纪律', f'生成日期：{run_date}', f'日志：{journal_path}',
             f'周期：数周至数月；规则版本 {naked_k_trend.RULE_VERSION}；经济有效性 UNVALIDATED。',
             '交易计划采用 MA/EMA 20、60、120 六均线。量价、持仓纪律与多周期证据供独立复核。', '']
    directions = {'up': '上涨', 'down': '下跌', 'transition': '过渡', 'unknown': '数据不足'}
    modes = {'full': '六均线完整模式：MA/EMA 20、60、120', 'insufficient': '样本不足120根，暂停趋势定向和新仓计划'}
    states = {'compression': '六线密集', 'expanding_up': '多头发散', 'expanding_down': '空头发散',
              'mixed': '排列交错', 'insufficient': '样本不足'}
    setups = {'cluster_breakout': '均线密集突破确认', 'first_pullback_20': '突破后首次回踩20均线不破'}
    stages = {'waiting_cluster': '等待合格密集区', 'cluster_ready': '密集区已识别，等待方向确认',
              'breakout_pending': '突破待收盘确认', 'breakout_confirmed': '密集区突破已确认',
              'waiting_first_pullback': '等待首次回踩20均线', 'pullback_confirmed': '首次回踩已确认',
              'pullback_consumed': '首次触碰机会已用完，不追认后续回踩', 'invalidated': '原密集区方向失效',
              'expired': '原形态观察窗口已过'}
    expired_while_compressed = '本段密集的形态窗口已过，需带宽先扩后缩才开启新一轮'
    exits = {'fixed_r': '固定赔率', 'previous_cluster': '历史密集区', 'fibonacci': '显式锚点斐波那契'}
    for report in reports:
        trend, ind = report.trend, report.trend['indicators']
        stage = (expired_while_compressed
                 if trend['setup_state'] == 'expired' and trend['ma_state'] == 'compression'
                 else stages[trend['setup_state']])
        warning = format_adjustment_warning((adjustment_conflicts or {}).get(report.ticker))
        lines += [f'## {_markdown_label(report.name)} {_markdown_label(report.ticker)}',
                  '- 数据源：' + '；'.join(f'{k} `{v}`' for k, v in report.data_sources.items()),
                  *([warning] if warning else []),
                  f"- 最新K线：日线 {report.latest_k_dates['daily']} 收 {_display(trend['close'])}",
                  f"- 评估依据：{modes[trend['history_mode']]}；完整日K {trend['daily_rows']} 根",
                  '', '### 双均线主线与交易计划',
                  f"- 价格方向：{directions[trend['direction']]}；六线形态：{states[trend['ma_state']]}",
                  f'- 当前计划：{report.action}；状态：{report.signal_state}',
                  f"- MA20 / EMA20：{_display(ind.get('ma20'))} / {_display(ind.get('ema20'))}",
                  f"- MA60 / EMA60：{_display(ind.get('ma60'))} / {_display(ind.get('ema60'))}",
                  f"- MA120 / EMA120：{_display(ind.get('ma120'))} / {_display(ind.get('ema120'))}",
                  f"- 六线带宽：{_display(trend['ma_width_pct'])}%；形态进度：{stage}"]
        parameters = trend['strategy']['parameters']
        lines.append(f"- 程序口径：六线带宽≤{parameters['cluster_width_pct']:g}%且连续{parameters['cluster_min_bars']}根；"
                     f"突破连续{parameters['confirmation_bars']}根收盘确认；止损缓冲{parameters['stop_buffer_pct']:g}%。")
        calibration = trend['strategy']['calibration']
        lines.append(f"- 阈值标定：{calibration['run_date']} 离线回放，样本 {calibration['sample']}；方法 {calibration['method']}；"
                     f"锚为每标的每季密集段数中位数落在{calibration['anchor'][0]}–{calibration['anchor'][1]}；未优化收益。")
        lines.append('- 阈值是样本内工程选择，不是原作者公布的参数，也不代表胜率或未来收益。')
        cluster = trend['cluster']
        if cluster:
            lines.append(f"- 当前密集区：{_display(cluster['lower'])}–{_display(cluster['upper'])}；"
                         f"识别范围 {cluster['start'][:10]} 至 {cluster['end'][:10]}，突破开始后冻结边界。")
        if trend['setup']:
            setup = trend['setup']
            lines.append(f"- 本次形态：{setups[setup['kind']]}；{'多头' if setup['side'] == 'long' else '空头观察（仅防守，不开空仓）'}；确认于 {setup['confirmed_at'][:10]}。")
        lines.append(f"- 平仓方式：{exits[trend['exit_plan']['method']]}；计划止盈价 {_display(report.target_price)}；"
                     f"参考盈亏比 {_display(report.reward_to_risk)}R，最低要求{parameters['min_reward_risk']:g}R。")
        if parameters['exit_method'] == 'fibonacci':
            fib = trend['fibonacci']
            fib_states = {'missing_explicit_anchors': '未指定锚点', 'anchors_outside_available_history': '锚点尚未出现或不在输入历史中',
                          'invalid_anchor_prices': '锚点价格关系无效', 'awaiting_anchor_high_break': '等待突破指定高点', 'ready': '锚点可用'}
            lines.append(f"- 斐波那契锚点状态：{fib_states[fib['status']]}；只使用显式指定且已出现的高低点，不自动认定历史新高。")
            if 'high' in fib:
                lines.append(f"- 指定高点：{fib['high_date']} {_display(fib['high'])}；后续低点：{fib['low_date']} {_display(fib['low'])}；本次目标系数 {parameters['fibonacci_ratio']}。")
        if report.signal_state == 'planned_long':
            lines += [f"- 候选入场：仅信号日后的下一交易日开盘有效，盘中不追补；参考收盘 {_display(report.entry_trigger)}，最高开盘价 {_display(trend['max_entry'])}",
                      f"- 初始止损：{_display(report.stop_loss)}；开盘须仍高于形态边界 {_display(trend['entry_floor'])}；按实际开盘重算风险与盈亏比。",
                      f'- 仓位预算：{report.position_size}',
                      '- 退出：密集区开仓使用原密集区止损；首次回踩开仓使用MA20保护位，只收紧。触及计划止盈位退出。']
        else:
            lines.append('- 新仓：0%；当前没有可执行的新仓计划。')
        if report.risk_plan.get('guardrails'):
            lines.append('- 风控限制：' + '；'.join(report.risk_plan['guardrails']))
        if report.account['status'] == 'known':
            lines.append(f"- 账户快照：{report.account['as_of']}；实际总仓位 {_display(report.account['total_gross_pct'])}%；实际账户风险 {_display(report.account['total_account_risk_pct'])}%")
        else:
            lines.append(f"- 账户状态：{report.account['status']}；真实持仓未知；{report.account['note']}")
        if report.management['holding_status'] == 'held':
            lines.append(f"- 已有多头：{'核实订单并安排下一交易日开盘退出' if report.management['exit_next_open'] else '按原开仓依据管理'}；建议保护位 {_display(report.management['suggested_stop'])}（账户原止损 {_display(report.management['previous_stop'])}）")
        else:
            lines.append('- 持仓处理：' + report.management['note'])
        if report.management.get('stop_breached'):
            lines.append('- 止损异常：收盘已触及或跌破账户原保护价，但快照仍有持仓；核实订单并安排退出，不能假设已成交。')
        if report.management.get('target_reached'):
            lines.append('- 止盈核实：收盘已达到账户原目标，但快照仍有持仓；核实订单，不能假设已成交。')
        reason_labels = {'trend_up': '价格与均线支持上涨趋势', 'trend_down': '价格与均线支持下跌趋势',
                         'trend_transition': '趋势处于过渡状态', 'trend_unknown': '样本不足，趋势不可评估',
                         **setups, 'no_new_setup': '没有新的双均线开仓形态',
                         'target_unavailable': '所选平仓方式缺少可用目标，暂停新仓',
                         'insufficient_reward_risk': '预定目标的盈亏比不足，暂停新仓',
                         'price_not_above_six_lines': '收盘未站上当前全部六线，暂停多头候选',
                         'long_only_defensive': '股票多头/现金模式只作防守提示'}
        lines += ['- 依据：' + '；'.join(reason_labels.get(x, str(x)) for x in trend['reasons']),
                  '- 止盈价是预先制定的退出条件，R是风险尺度，不是目标预测或盈利概率。',
                  '- 复盘：' + report.review['note']]
        if report.data_quality.get('warnings'):
            lines.append('- 数据限制：' + '；'.join(report.data_quality['warnings']))
        lines.extend(naked_k_principles.format_principles(report.principles, _markdown_label))
        lines.extend(naked_k_verification.format_verification(report.verification))
        lines += ['', '### 辅助结构（不参与交易决策）']
        for key, label in [('nearest_support', '支撑'), ('nearest_resistance', '压力')]:
            zone = trend['zones'].get(key)
            bounds = f"{_display(zone['lower'])}–{_display(zone['upper'])}" if zone else '未识别'
            lines.append(f'- 结构{label}区间：{bounds}')
        lines.append(f"- ADX14：{_display(ind.get('adx'))}（只描述强度，不参与方向或开平仓）；ATR14：{_display(ind.get('atr'))}。")
        vwap = trend['zones'].get('anchored_vwap')
        if vwap:
            lines.append(f"- 锚定VWAP：{_display(vwap['value'])}；锚点 {vwap['anchor_date']}，确认于 {vwap['confirmed_at']}（HLC3成交量近似）")
        lines.extend(naked_k_observations.format_observations(report.observations))
        lines.extend(naked_k_longterm.format_longterm(report.longterm))
        lines.extend(_news_appendix(report))
        lines.append('')
    proposal = naked_k_portfolio.evaluate_portfolio_exposure(reports, (config or naked_k_config.TradingConfig()).portfolio)
    lines += ['## 候选预算汇总',
              f"- 候选新仓合计 {_display(proposal['total_gross_pct'])}%；候选账户风险 {_display(proposal['total_account_risk_pct'])}%。",
              '- 以上为条件预算，不能当作实际成交或真实账户暴露；资金按输入顺序分配。',
              '- 指标描述当前趋势，不提供经验证的未来涨跌概率。']
    return '\n'.join(lines)



def _next_possible_open(signal_date: str, market: str) -> pd.Timestamp:
    """Conservative deadline: ordinary weekdays only, no holiday calendar assumed."""
    day = pd.Timestamp(signal_date).date() + timedelta(days=1)
    if market != 'crypto':
        while day.weekday() >= 5:
            day += timedelta(days=1)
    hour, minute = {'us': (9, 30), 'hk': (9, 30), 'cn': (9, 30),
                    'kr': (9, 0), 'crypto': (0, 0)}[market]
    return pd.Timestamp(day).tz_localize(market_timezone(market)).replace(hour=hour, minute=minute)


def run_analysis(tickers: list[tuple[str, str]], journal_path: Path,
                 config: naked_k_config.TradingConfig | None = None,
                 audit_path: Path | None = None, *, account_state: dict | None = None, contexts: dict | None = None,
                 news: bool = False, news_lookback_days: int = 7, news_max_items: int = 12,
                 news_get=None, news_search_factory=None, now: pd.Timestamp | None = None,
                 longterm: bool = False, fundamentals_provider=None) -> tuple[str, list[InstrumentReport]]:
    if not tickers or news_lookback_days <= 0 or news_max_items <= 0:
        raise ValueError('tickers required; news limits must be positive')
    if longterm and fundamentals_provider is None:
        fundamentals_provider = naked_k_longterm.fetch_fundamentals
    symbols = [symbol.strip().upper() for _, symbol in tickers]
    if any(not s for s in symbols) or len(set(symbols)) != len(symbols):
        raise ValueError('tickers must be nonempty and unique')
    if contexts is None:
        contexts = {}
    if not isinstance(contexts, dict) or any(not isinstance(k, str) or not k or k != k.strip().upper()
                                             or not isinstance(v, dict) for k, v in contexts.items()):
        raise ValueError('context requires a JSON object keyed by uppercase ticker, with one snapshot per ticker')
    config = config or naked_k_config.TradingConfig()
    audit = naked_k_audit.AuditLogger(audit_path)
    rows, reports, conflicts = load_journal(journal_path), [], {}
    clock = pd.Timestamp.now(tz='Asia/Shanghai') if now is None else pd.Timestamp(now)
    if clock.tzinfo is None:
        clock = clock.tz_localize('Asia/Shanghai')
    run_date = clock.isoformat()
    audit.info('run_started', ticker_count=len(tickers), schema_version=naked_k_trend.RULE_VERSION)
    for (name, _), ticker in zip(tickers, symbols):
        try:
            daily = trim_to_closed_bars(load_ohlcv(ticker, '1d', '3y'), classify_market(ticker), '1d', now=clock)
            quote = daily.attrs.get('closing_quote')
            if quote and pd.Timestamp(quote['observed_at']) > clock:
                daily = daily.copy(deep=False)
                daily.attrs.pop('closing_quote')
            audit.info('data_loaded', **build_data_audit_payload(ticker, '1d', '3y', daily))
            try:
                weekly = load_ohlcv(ticker, '1wk', '5y')
                weekly = naked_k_verification.prepare_weekly(weekly, ticker, clock)
                audit.info('data_loaded', **build_data_audit_payload(ticker, '1wk', '5y', weekly))
            except Exception as exc:
                weekly = None
                audit.warning('data_unavailable', ticker=ticker, interval='1wk', error_type=type(exc).__name__)
            try:
                hourly = load_ohlcv(ticker, '1h', '1y')
                audit.info('data_loaded', **build_data_audit_payload(ticker, '1h', '1y', hourly))
            except Exception as exc:
                hourly = None
                audit.warning('data_unavailable', ticker=ticker, interval='1h', error_type=type(exc).__name__)
            conflicts[ticker] = detect_adjustment_conflict({'daily': daily, 'weekly': weekly})
            previous = latest_journal_entry(rows, ticker, daily.index[-1].strftime('%Y-%m-%d'))
            session = naked_k_verification.closed_session_moves(ticker, daily.index[-1].date(), hourly, clock)
            report = build_trade_plan(name, ticker, daily, weekly, previous, config=config, account_state=account_state,
                                      context=contexts.get(ticker), session=session)
            try:
                report.verification = naked_k_verification.build_verification(ticker, daily, weekly, hourly, report.trend, clock,
                                                                              config=config.strategy)
                for key, item in report.verification['timeframes'].items():
                    if 'as_of' in item:
                        report.data_sources[key] = item['source']
                        report.latest_k_dates[key] = item['as_of'] if key != 'daily' else report.latest_k_dates['daily']
                        report.latest_closes[key] = item['close']
            except Exception as exc:
                report.verification = {'version': naked_k_verification.VERSION, 'status': 'unavailable',
                                       'limitations': ['交叉验证数据不足，主线技术报告保留']}
                audit.warning('verification_unavailable', ticker=ticker, error_type=type(exc).__name__)
            warnings = []
            if conflicts[ticker]:
                warnings.append('周线与日线复权口径不同；交易价位只使用日线，周线不参与信号')
                audit.warning('adjustment_basis_conflict', ticker=ticker, **conflicts[ticker])
            if daily.attrs.get('adjustment', 'unknown') == 'unknown':
                warnings.append('行情复权口径未知，实盘价格需核对')
            if report.trend['status'] != 'ready':
                warnings.append(f'不足{naked_k_trend.MIN_HISTORY}根完整日K，暂停趋势定向和新仓计划')
            deadline = _next_possible_open(report.latest_k_dates['daily'], classify_market(ticker))
            if report.signal_state == 'planned_long' and clock >= deadline:
                warnings.append('候选开盘窗口已过或交易日历未核实，暂停沿用旧信号；需核对节假日和下一有效交易时点')
                report.action, report.signal_state = '观望', 'watching'
                report.risk_plan = naked_k_planner._flat_risk(warnings[-1])
                report.position_size = report.risk_plan['position_size']
            age = (clock.tz_convert(market_timezone(classify_market(ticker))).date() - daily.index[-1].date()).days
            if age > 7:
                warnings.append('行情超过7个自然日未更新，暂停新仓计划（保守新鲜度检查）')
                report.action, report.signal_state = '观望', 'watching'
                report.risk_plan = naked_k_planner._flat_risk(warnings[-1])
                report.position_size = report.risk_plan['position_size']
            report.data_quality = {'daily_rows': len(daily), 'age_calendar_days': age, 'candidate_open_deadline': deadline.isoformat(),
                                   'calendar_status': 'weekday_schedule_only', 'warnings': warnings,
                                   'adjustment': daily.attrs.get('adjustment', 'unknown')}
            if news:
                try:
                    collected = naked_k_news_enhanced.collect_news_enhanced(
                        name, ticker, lookback_days=news_lookback_days, fallback_days=news_lookback_days,
                        max_items=news_max_items, get=news_get, search_factory=news_search_factory)
                    report.news = {'status': collected.get('status', 'unavailable'), 'items': [
                        {key: item.get(key) for key in ('title', 'publisher', 'published_at', 'url')}
                        for item in collected.get('items', [])]}
                except Exception as exc:
                    report.news = {'status': 'unavailable', 'items': []}
                    audit.warning('news_unavailable', ticker=ticker, error_type=type(exc).__name__)
            if longterm:
                try:
                    report.longterm = naked_k_longterm.build_longterm_observations(fundamentals_provider(ticker))
                except Exception as exc:
                    report.longterm = {'version': naked_k_longterm.LONGTERM_VERSION, 'ticker': ticker,
                                       'status': 'unavailable', 'reason': '长期基本面数据获取失败', 'limitations': []}
                    audit.warning('longterm_unavailable', ticker=ticker, error_type=type(exc).__name__)
            reports.append(report)
        except Exception as exc:
            audit.error('run_failed', ticker=ticker, error_type=type(exc).__name__)
            raise
    naked_k_planner.apply_portfolio_limits(reports, config)
    for report in reports:
        append_journal(journal_path, run_date, report)
        audit.info('plan_generated', ticker=report.ticker, action=report.action,
                   signal_state=report.signal_state, account_status=report.account['status'],
                   observation_version=report.observations.get('version'),
                   principles_version=report.principles.get('version'),
                   longterm_version=report.longterm.get('version'),
                   longterm_status=report.longterm.get('status'),
                   verification_version=report.verification.get('version'), verification_status=report.verification.get('status'),
                   entry_setup=(report.trend.get('setup') or {}).get('kind'),
                   setup_state=report.trend['setup_state'], exit_method=config.strategy.exit_method,
                   rule_version=naked_k_trend.RULE_VERSION, history_mode=report.trend['history_mode'],
                   daily_rows=report.trend['daily_rows'], direction_basis=report.trend['direction_basis'])
    text = format_report(run_date, reports, journal_path, config, conflicts)
    audit.info('run_completed', ticker_count=len(reports), schema_version=naked_k_trend.RULE_VERSION)
    return text, reports


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='生成股票日线趋势、量价与持仓纪律报告')
    parser.add_argument('tickers', nargs='+', metavar='TICKER')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--journal-path', default=str(DEFAULT_JOURNAL_PATH))
    parser.add_argument('--report-path', default=str(DEFAULT_REPORT_PATH))
    parser.add_argument('--audit-path', default=str(DEFAULT_AUDIT_PATH))
    parser.add_argument('--config-path')
    parser.add_argument('--account-path', help='只读账户JSON快照；缺失时真实持仓未知')
    parser.add_argument('--context-path', help='按标的提供有日期和来源的换手率、板态、板块或盘中数据（JSON）')
    parser.add_argument('--news', action='store_true', help='仅附新闻日期、来源和标题，不调用模型')
    parser.add_argument('--news-lookback-days', type=int, default=7)
    parser.add_argument('--news-max-items', type=int, default=12)
    parser.add_argument('--longterm', action='store_true',
                        help='附加只读长期基本面观察（已实现年报与第三方估值字段），不改变交易计划')
    removed = {'--llm', '--llm-base-url', '--llm-model', '--news-model'}
    if any(arg.split('=')[0] in removed for arg in sys.argv[1:]):
        parser.error('LLM与新闻模型选项已移除；--news 现在只提供事实附录')
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        config = naked_k_config.load_trading_config(args.config_path)
        state = json.loads(Path(args.account_path).read_text(encoding='utf-8')) if args.account_path else None
        contexts = json.loads(Path(args.context_path).read_text(encoding='utf-8')) if args.context_path else None
        text, reports = run_analysis([(t, t) for t in args.tickers], Path(args.journal_path),
                                     config=config, audit_path=Path(args.audit_path) if args.audit_path else None,
                                     account_state=state, contexts=contexts, news=args.news,
                                     news_lookback_days=args.news_lookback_days, news_max_items=args.news_max_items,
                                     longterm=args.longterm)
        path = Path(args.report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if args.json:
            print(json.dumps({'schema_version': naked_k_trend.RULE_VERSION, 'report': text,
                              'items': [serialize_report(r) for r in reports],
                              'report_path': str(path), 'audit_path': args.audit_path or None},
                             ensure_ascii=False, indent=2, allow_nan=False))
        else:
            print(text)
        return 0
    except (ValueError, OSError) as exc:
        print(f'无法生成报告：{exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
