# 股票与 ETF 日线研究

> **免责声明：本项目及其生成的报告仅供学习、研究与技术交流，不是投资建议，不构成任何买卖建议或收益承诺。投资决策请独立判断，风险自行承担。**

输入标的代码，生成中文文字报告。交易计划基于 **MA/EMA 20、60、120 六均线**：密集区突破与首次回踩 MA20 两种入场，止损对应原开仓依据，退出方式预先选定。辅助层提供十项交易理念核对、多周期验证、黄金分割、支撑压力、33 项技术指标、长期基本面观察和离线回测，均不改变交易计划。

当前版本 **v6.1.0**，规则 `bige-dual-ma-v2`，经济有效性 **UNVALIDATED**。

```bash
python naked_k_analysis.py 0700.HK
python naked_k_analysis.py 0700.HK TSLA --news --json
python naked_k_analysis.py 0700.HK --account-path account.json
python naked_k_analysis.py 0700.HK --longterm
python -m unittest discover -v
```

## 核心规则

1. **六线齐备**：至少 120 根已收盘日K；不足时不降级到其他均线策略。
2. **密集区开仓**：六线带宽 ≤7%（离线标定），连续 3 根识别密集；冻结突破前边界，连续 2 根收盘站上上沿产生一次多头候选。
3. **首次回踩开仓**：突破并离开 MA20 后，仅第一次触碰、收盘守住且六线多头排列时产生候选；失败后的第二次回踩不会重新标成第一次。
4. **止损对应开仓依据**：密集区开仓用原密集区下沿；回踩开仓用 `MA20 × (1−0.1%)`，保护位只收紧。
5. **预先选定退出**：默认固定 3R，也支持历史密集区目标和显式锚定的斐波那契目标；目标缺失或盈亏比不足则不生成新仓。
6. **下一开盘复核**：实际开盘仍需在形态边界之上，最高接受信号收盘上方 0.5R；按实际成交价重算风险。
7. **账户预算约束**：保留回撤、连续亏损与组合上限，实际账户未知保持未知；股票只做多头/现金。

阈值、连续根数、缓冲与 0.5R 均为可审计的工程参数，未做收益优化；完整边界见[规则文档](docs/dual-ma-system.md)。

## 报告内容

| 部分 | 回答的问题 |
| --- | --- |
| 双均线交易计划 | 当前趋势？有无合格开仓形态？止损与退出依据？ |
| 交易理念核对 | 量价、均线、换手、题材与持仓纪律哪些条件符合？还缺哪项资料？ |
| 多周期核对 | 周线、日线、4小时、1小时方向一致还是分歧？各周期六线带宽与密集判定？ |
| 起涨点与回撤 | 选的是哪一段上涨？当前回吐多少涨幅？ |
| 黄金分割点判断 | 日线/周线最近涨跌阶段的 0.618 在哪里？ |
| 数据与账户边界 | 哪些K线已收盘？复权能否比较？真实持仓和风险是否已知？ |
| 观察附录 | 33 项指标与文字形态提供哪些补充线索？ |
| 长期基本面观察（`--longterm`） | 年报实际增速、现金流质量、资本回报与估值字段是什么？年报与 TTM 是否背离？ |

只读层不改变交易动作、止损、目标或仓位：只有日线阈值能产生交易，多周期密集读数仅描述带宽与形态进度；指标与形态只是观察线索；长期基本面只陈述已实现财务数据与第三方估值字段；新闻只保留来源、日期和标题，采集失败不影响技术报告。

## 数据与配置

行情按 westock-data CLI → 腾讯K线 → Yahoo chart → yfinance 降级。默认 3 年日K、5 年周K、1 年小时K；只用已收盘日K决策，其他周期缺数据时保留主线报告。必须显式提供 ticker，没有内置股票池。

- `strategy` 控制工程阈值与退出方式，`risk` / `portfolio` 保留风险边界，示例见 [config.example.json](config.example.json)。
- 账户快照见 [account.example.json](account.example.json)，补充市场数据见 [context.example.json](context.example.json)；缺失字段保持 `unknown`，不虚构。

```bash
python naked_k_analysis.py 0700.HK --json \
  --report-path reports/report.md --journal-path reports/journal.jsonl \
  --audit-path reports/audit.jsonl > reports/payload.json
```

## 回测

```bash
python naked_k_backtest.py 0700.HK --csv daily.csv \
  --commission-bps 10 --slippage-bps 10 --output reports/backtest.json
```

与计划共用同一套信号和配置：下一开盘成交、不利滑点、显式费用、多日持仓，同日双触价先止损。CSV 列为 `Date,Open,High,Low,Close,Volume`，升序、完整已收盘；生产预热最低 120 根。费用与滑点为单边基点。

## 文档

- [v6.1.0 发布说明](docs/releases/v6.1.0.md)
- [v6.0.0 发布说明](docs/releases/v6.0.0.md)
- [双均线规则](docs/dual-ma-system.md)
- [十项判断口径与数据示例](docs/market-principles.md)
- [技术观察定义](docs/technical-observations.md)
- [长期基本面观察定义](docs/long-term-observations.md)
- [变更记录](CHANGELOG.md)

Python 3.14 验证，依赖见 `requirements.txt`。
