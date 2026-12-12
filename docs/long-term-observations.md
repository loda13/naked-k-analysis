# 长期基本面观察（`long-term-observations-v1`）

`naked_k_longterm.py` 提供的只读层。它只在显式传入 `--longterm` 时运行，附加在技术报告之后，**不改变**交易动作、止损、目标、风险预算或持仓处理。

## 为什么单独一层

日线双均线只回答「现在有没有合格形态」。持仓的长期判断需要另一组事实：实际兑现的年报增速、现金流质量与资本开支节奏、资产负债表和估值字段。PEG 这类每股收益口径的指标看不到资本开支变化，因此本层直接读年报与 TTM 现金流。

## 数据来源

`fetch_fundamentals(ticker)` 通过 yfinance 读取：

| 内容 | 字段 |
| --- | --- |
| 类型与币种 | `quoteType`、`currency`、`financialCurrency` |
| 估值 | `regularMarketPrice`、`marketCap`、`trailingPE`、`forwardPE` |
| 回报率 | `returnOnEquity`、`returnOnAssets`、`grossMargins`、`operatingMargins`、`profitMargins` |
| TTM 现金流 | `freeCashflow`、`operatingCashflow`、`totalRevenue` |
| 资产负债 | `totalCash`、`totalDebt` |
| 年报 | `income_stmt`、`cashflow`、`balance_sheet` |

年报表格按 `年报科目 → {日期: 数值}` 传入，科目名兼容 `Total Revenue`/`Operating Revenue`、`Net Income`/`Net Income Common Stockholders`、`Ordinary Shares Number`/`Share Issued`。非有限数值（`None`、`NaN`、`inf`）一律丢弃，缺失保持缺失。

## 指标定义

| 输出 | 口径 |
| --- | --- |
| 复合增速 | 年报首末两期的实际复合率 `(末/首)^(1/年数) − 1`；年数为实际日期间隔 ÷ 365.25。端点非正或期数不足时不给数字，只写原因。 |
| FCF 利润率 | 年报 FCF ÷ 最近年报营收；TTM 版本除以 TTM 营收。 |
| 资本开支/营收 | 最近年报资本开支绝对值 ÷ 最近年报营收。 |
| TTM 背离 | 年报 FCF 与 TTM FCF 正负号相反记为 `sign_flip`；相对偏离 > 30% 记为 `magnitude`。 |
| 净现金 | `totalCash − totalDebt`（财报币种）。 |
| FCF 收益率 | 最近年报 FCF ÷ 市值，**仅在股价币种与财报币种一致时计算**。 |

股本增速为负写作「缩股」，为正写作「稀释」。

## 状态

| `status` | 触发条件 |
| --- | --- |
| `not_applicable` | `quoteType` 不是 `EQUITY`（基金/ETF 无单一公司盈利，不穿透到底层成分股）。 |
| `unavailable` | 缺少年度营收科目，或数据获取失败。 |
| `ok` | 正常输出。 |

## 限制披露

以下情况写入 `limitations` 并打印在报告中：

- 年报跨度不足 3 年。
- 股价币种与财报币种不同（此时 FCF 收益率不计算）。
- 任一复合增速不可计算（端点非正、期数不足）。
- TTM FCF 与最近年报背离。
- 缺少年度自由现金流、缺少市值或币种未知。

## 边界

- 本层不产生方向、评分、排序或仓位，不含 `action`、`stop_loss`、`target_price`、`position_size`、`risk_plan` 等字段。
- 数值来自单一第三方源，未做二次核价；港股等以人民币报告、以港币交易的标的，TTM 口径未独立验证。
- 年报跨度、TTM 与年报口径差异都是事实陈述，不是对未来收益的预测。
- 通过单元测试只验证实现与字段边界，**不构成**投资有效性证据；`validation_status` 仍为 `UNVALIDATED`。
