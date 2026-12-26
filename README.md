# 股票与 ETF 日线分析

输入股票或 ETF 代码，生成中文报告，查看趋势、支撑位、压力位和交易计划。

系统用 20、60、120 日的 MA 和 EMA 识别均线密集区突破和突破后首次回踩 MA20。至少需要 120 根已收盘日 K 线。其他周期和基本面仅供参考。

## 快速开始

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python naked_k_analysis.py 0700.HK TSLA
```

报告会打印到终端，并保存到 `reports/naked_k_latest.md`。

- `--json` 在终端输出 JSON，方便脚本读取。
- `--news` 附上近期新闻标题和来源。
- `--longterm` 补充个股的增长、现金流和估值信息。

可用 `--config-path` 加载[策略配置](config.example.json)，用 `--account-path` 读取[账户快照](account.example.json)。

## 离线回测

准备至少 121 根已收盘的日线，按日期升序保存为 `daily.csv`，表头为 `Date,Open,High,Low,Close,Volume`。示例中的单边手续费和滑点各为 10 个基点。

```bash
python naked_k_backtest.py 0700.HK --csv daily.csv \
  --commission-bps 10 --slippage-bps 10 --output reports/backtest.json
```

[交易规则](docs/dual-ma-system.md) · [技术指标](docs/technical-observations.md) · [量价与持仓](docs/market-principles.md) · [长期基本面](docs/long-term-observations.md) · [版本记录](CHANGELOG.md)

仅供研究，策略收益尚未验证，不构成投资建议。
