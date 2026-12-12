"""Long-term fundamental observations. These never vote on the dual-MA trade plan."""
from __future__ import annotations

import math
from datetime import date
from typing import Any

LONGTERM_VERSION = 'long-term-observations-v1'
TTM_DIVERGENCE_RATIO = 0.3
MIN_ANNUAL_YEARS = 3.0

_REVENUE = ('Total Revenue', 'Operating Revenue')
_NET_INCOME = ('Net Income', 'Net Income Common Stockholders')
_FCF = ('Free Cash Flow',)
_OCF = ('Operating Cash Flow',)
_CAPEX = ('Capital Expenditure',)
_SHARES = ('Ordinary Shares Number', 'Share Issued')
_DEBT = ('Total Debt',)
_INFO_FIELDS = ('quoteType', 'currency', 'financialCurrency', 'regularMarketPrice', 'marketCap',
                'trailingPE', 'forwardPE', 'returnOnEquity', 'returnOnAssets', 'grossMargins',
                'operatingMargins', 'profitMargins', 'freeCashflow', 'operatingCashflow',
                'totalRevenue', 'totalDebt', 'totalCash')


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, (bool, str)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _row(statement: Any, names: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(statement, dict):
        return {}
    for name in names:
        series = statement.get(name)
        if isinstance(series, dict):
            return series
    return {}


def _points(series: dict[str, Any]) -> list[tuple[date, float]]:
    points = []
    for label, value in series.items():
        number = _number(value)
        if number is None:
            continue
        try:
            stamp = date.fromisoformat(str(label)[:10])
        except ValueError:
            continue
        points.append((stamp, number))
    points.sort()
    return points


def _compound(points: list[tuple[date, float]]) -> dict[str, Any]:
    """Realized compound rate between the first and last annual observation."""
    if len(points) < 2:
        return {'rate': None, 'reason': '年报期数不足'}
    (start, first), (end, last) = points[0], points[-1]
    years = (end - start).days / 365.25
    result = {'rate': None, 'start': start.isoformat(), 'end': end.isoformat(),
              'years': round(years, 2), 'first': first, 'last': last, 'reason': None}
    if years <= 0:
        result['reason'] = '年报跨度为零'
    elif first <= 0 or last <= 0:
        result['reason'] = '端点非正，复合增速无定义'
    else:
        result['rate'] = (last / first) ** (1 / years) - 1
    return result


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def _amount(value: float | None, currency: str | None) -> str:
    if value is None:
        return '不可计算'
    return f'{value / 1e8:,.1f} 亿 {currency or "未知币种"}'


def _percent(value: float | None, digits: int = 1) -> str:
    return '不可计算' if value is None else f'{value * 100:.{digits}f}%'


def _multiple(value: float | None) -> str:
    return '不可计算' if value is None else f'{value:.2f}'


def build_longterm_observations(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('long-term payload must be a JSON object')
    ticker = payload.get('ticker')
    info = payload.get('info') if isinstance(payload.get('info'), dict) else {}
    annual = payload.get('annual') if isinstance(payload.get('annual'), dict) else {}
    quote_type = info.get('quoteType') or payload.get('quote_type')
    price_currency = info.get('currency')
    financial_currency = info.get('financialCurrency') or price_currency

    result: dict[str, Any] = {
        'version': LONGTERM_VERSION, 'ticker': ticker, 'status': 'unavailable',
        'reason': None, 'currency': {'price': price_currency, 'financial': financial_currency},
        'as_of': {}, 'growth': {}, 'cash_flow': {}, 'returns': {}, 'balance': {},
        'valuation': {}, 'limitations': [],
    }
    limitations: list[str] = result['limitations']

    if quote_type != 'EQUITY':
        result['status'] = 'not_applicable'
        result['reason'] = f'{quote_type or "未知类型"} 无单一公司盈利，长期基本面指标无定义'
        return result

    income, cashflow, balance = annual.get('income'), annual.get('cashflow'), annual.get('balance')
    revenue = _points(_row(income, _REVENUE))
    if not revenue:
        result['reason'] = '缺少年度利润表数据'
        return result

    periods = [stamp.isoformat() for stamp, _ in revenue]
    span_years = (revenue[-1][0] - revenue[0][0]).days / 365.25 if len(revenue) > 1 else 0.0
    result['as_of'] = {'latest_annual': periods[-1], 'periods': periods, 'years': round(span_years, 2)}
    if span_years < MIN_ANNUAL_YEARS:
        limitations.append(f'年报跨度仅 {span_years:.1f} 年，不足 {MIN_ANNUAL_YEARS:.0f} 年')

    if price_currency and financial_currency and price_currency != financial_currency:
        currency_mismatch = True
        limitations.append(f'股价币种 {price_currency} 与财报币种 {financial_currency} 不同，跨币种指标不计算')
    else:
        currency_mismatch = False

    growth = {
        'revenue': _compound(revenue),
        'net_income': _compound(_points(_row(income, _NET_INCOME))),
        'free_cash_flow': _compound(_points(_row(cashflow, _FCF))),
        'share_count': _compound(_points(_row(balance, _SHARES))),
    }
    for label, item in growth.items():
        if item.get('reason'):
            limitations.append(f'{label} 复合增速不可用：{item["reason"]}')
    result['growth'] = growth

    latest_revenue = revenue[-1][1]
    fcf_points = _points(_row(cashflow, _FCF))
    ocf_points = _points(_row(cashflow, _OCF))
    capex_points = _points(_row(cashflow, _CAPEX))
    annual_fcf = fcf_points[-1][1] if fcf_points else None
    annual_ocf = ocf_points[-1][1] if ocf_points else None
    annual_capex = abs(capex_points[-1][1]) if capex_points else None
    ttm_fcf = _number(info.get('freeCashflow'))
    ttm_ocf = _number(info.get('operatingCashflow'))

    divergence = None
    if annual_fcf is not None and ttm_fcf is not None:
        if (annual_fcf > 0) != (ttm_fcf > 0) and annual_fcf != 0 and ttm_fcf != 0:
            divergence = {'kind': 'sign_flip', 'annual': annual_fcf, 'ttm': ttm_fcf, 'ratio': None}
        elif annual_fcf != 0:
            ratio = abs(ttm_fcf - annual_fcf) / abs(annual_fcf)
            if ratio > TTM_DIVERGENCE_RATIO:
                divergence = {'kind': 'magnitude', 'annual': annual_fcf, 'ttm': ttm_fcf, 'ratio': ratio}
        if divergence:
            limitations.append('TTM 自由现金流与最近年报背离，年报与 TTM 口径范围可能不同，需核实后再使用')
    elif annual_fcf is None:
        limitations.append('缺少年度自由现金流数据')

    result['cash_flow'] = {
        'annual': {'free_cash_flow': annual_fcf, 'operating_cash_flow': annual_ocf, 'capex': annual_capex,
                   'fcf_margin': _ratio(annual_fcf, latest_revenue),
                   'capex_to_revenue': _ratio(annual_capex, latest_revenue)},
        'ttm': {'free_cash_flow': ttm_fcf, 'operating_cash_flow': ttm_ocf,
                'fcf_margin': _ratio(ttm_fcf, _number(info.get('totalRevenue')))},
        'ttm_divergence': divergence,
        'ttm_divergence_ratio_threshold': TTM_DIVERGENCE_RATIO,
    }

    result['returns'] = {
        'return_on_equity': _number(info.get('returnOnEquity')),
        'return_on_assets': _number(info.get('returnOnAssets')),
        'gross_margin': _number(info.get('grossMargins')),
        'operating_margin': _number(info.get('operatingMargins')),
        'net_margin': _number(info.get('profitMargins')),
    }

    cash, debt = _number(info.get('totalCash')), _number(info.get('totalDebt'))
    result['balance'] = {'cash': cash, 'debt': debt,
                         'net_cash': None if cash is None or debt is None else cash - debt}

    market_cap = _number(info.get('marketCap'))
    same_currency = bool(price_currency) and price_currency == financial_currency
    fcf_yield = _ratio(annual_fcf, market_cap) if same_currency else None
    if market_cap is None:
        limitations.append('缺少市值，FCF 收益率不可计算')
    elif not same_currency and not currency_mismatch:
        limitations.append('币种未知，FCF 收益率不计算')
    result['valuation'] = {
        'trailing_pe': _number(info.get('trailingPE')),
        'forward_pe': _number(info.get('forwardPE')),
        'fcf_yield': fcf_yield,
        'fcf_yield_basis': '最近年报 FCF ÷ 市值' if fcf_yield is not None else None,
        'price': _number(info.get('regularMarketPrice')),
    }

    result['status'] = 'ok'
    return result


def format_longterm(observations: dict[str, Any]) -> list[str]:
    if not observations:
        return []
    lines = ['', f'### 长期基本面观察（只读，不参与交易决策；{observations.get("version")}）']
    if observations.get('status') == 'not_applicable':
        lines.append(f"- 不适用：{observations.get('reason')}")
        return lines
    if observations.get('status') != 'ok':
        lines.append(f"- 不可用：{observations.get('reason') or '数据不足'}")
        return lines

    as_of = observations['as_of']
    lines.append(f"- 年报期 {as_of['periods'][0]} → {as_of['latest_annual']}（{as_of['years']} 年）。")

    growth = observations['growth']
    parts = []
    for key, label in [('revenue', '营收'), ('net_income', '净利润'),
                       ('free_cash_flow', '自由现金流'), ('share_count', '股本')]:
        item = growth.get(key) or {}
        rate = item.get('rate')
        if rate is None:
            parts.append(f'{label} 不可计算')
        elif key == 'share_count':
            parts.append(f'{label} {_percent(rate, 2)}（{"缩股" if rate < 0 else "稀释"}）')
        else:
            parts.append(f'{label} {_percent(rate)}')
    lines.append('- 实际复合增速：' + '；'.join(parts) + '。')

    flow = observations['cash_flow']
    annual, ttm = flow['annual'], flow['ttm']
    currency = observations['currency']['financial']
    lines.append(
        f"- 现金流质量：最近年报 FCF {_amount(annual['free_cash_flow'], currency)}"
        f"（FCF 利润率 {_percent(annual['fcf_margin'])}），资本开支/营收 {_percent(annual['capex_to_revenue'])}；"
        f"TTM FCF {_amount(ttm['free_cash_flow'], currency)}（FCF 利润率 {_percent(ttm['fcf_margin'])}）。")
    divergence = flow.get('ttm_divergence')
    if divergence:
        kind = '正负号反转' if divergence['kind'] == 'sign_flip' else f'幅度偏离 {_percent(divergence["ratio"])}'
        lines.append(f'- TTM 与最近年报 FCF 背离（{kind}）：年报口径不反映最新资本开支节奏，需核实后再使用。')

    returns = observations['returns']
    lines.append(
        f"- 资本回报：ROE {_percent(returns['return_on_equity'])}；ROA {_percent(returns['return_on_assets'])}；"
        f"毛利率 {_percent(returns['gross_margin'])}；营业利润率 {_percent(returns['operating_margin'])}；"
        f"净利率 {_percent(returns['net_margin'])}。")

    balance = observations['balance']
    lines.append(
        f"- 资产负债表：现金 {_amount(balance['cash'], currency)}；债务 {_amount(balance['debt'], currency)}；"
        f"净现金 {_amount(balance['net_cash'], currency)}。")

    valuation = observations['valuation']
    lines.append(
        f"- 估值观察：TTM PE {_multiple(valuation['trailing_pe'])}；前瞻 PE {_multiple(valuation['forward_pe'])}；"
        f"FCF 收益率 {_percent(valuation['fcf_yield'])}"
        f"{'（' + valuation['fcf_yield_basis'] + '）' if valuation.get('fcf_yield_basis') else ''}。")

    lines.append('- 以上为已实现财务数据与第三方估值字段，不产生方向、评分、排序或仓位。')
    for item in observations['limitations']:
        lines.append(f'- 限制：{item}')
    return lines


def fetch_fundamentals(ticker: str) -> dict[str, Any]:
    """Provider for the CLI only; tests inject payloads instead of calling this."""
    import yfinance as _yf

    handle = _yf.Ticker(ticker)
    try:
        raw = handle.info or {}
    except Exception:
        raw = {}
    info = {field: _number(raw.get(field)) if field not in {'quoteType', 'currency', 'financialCurrency'}
            else raw.get(field) for field in _INFO_FIELDS}
    annual = {}
    for key, attribute in [('income', 'income_stmt'), ('cashflow', 'cashflow'), ('balance', 'balance_sheet')]:
        try:
            statement = getattr(handle, attribute)
            annual[key] = {
                str(label): {str(column): _number(value) for column, value in row.items()}
                for label, row in statement.iterrows()
            }
        except Exception:
            annual[key] = {}
    return {'ticker': ticker, 'info': info, 'annual': annual}
