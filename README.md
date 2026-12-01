# MiniQMT + Qlib + LLM AI A股量化交易平台

> 六阶段全流程交付 · 全免费数据源 · Python 3.11 · 2026-11-30

这是一条从**数据 → 因子 → 模型 → 回测 → 仿真 → 实盘运维**的完整流水线。所有代码、配置、数据口径、回测报告均已落盘，可直接运行复现。

---

## 一、快速复现

```bash
# 环境：Python 3.11（Qlib/LightGBM 兼容版本，已随项目附 .venv311）
cd 项目根目录

# 1. 阶段二：拉行情（腾讯源，全免费，约 3 分钟）
.venv311/bin/python -m data.pipeline --universe hs300 --start 20230101 --end 20261128 --limit 60 --out data/processed --no-financials

# 2. 阶段二：拉 PIT 财务（同花顺+巨潮，约 5 分钟，归档用）
.venv311/bin/python -m data.fetch_financials --limit 60 --start-year 2023 --end-year 2026

# 3. 阶段三+四：建模 + 回测 + 报告（约 30 秒）
.venv311/bin/python -m research.run_stage3_4 --data data/processed --out reports

# 4. 全量回归测试（20 项不变量）
.venv311/bin/python -m pytest -q tests/
```

---

## 二、六阶段交付清单

| 阶段 | 状态 | 核心交付物 | 关键文件 |
|------|------|-----------|---------|
| 一 平台规划 | ✅ | 架构文档、五模块脚手架、Pydantic 配置、幂等信号契约 | `ARCHITECTURE.md`、`shared/schema/`、`configs/` |
| 二 数据基建 | ✅ | 免费源采集器、PIT 对齐、质量校验、数据字典、真实数据落盘 | `data/pipeline.py`、`data/collectors/`、`data/DATA_DICTIONARY.md` |
| 三 AI 建模 | ✅ | Alpha158 风格 15 因子、LightGBM、Walk-Forward 33 窗口滚动训练 | `research/factors/`、`research/models/trainer.py` |
| 四 高保真回测 | ✅ | A股 T+1/涨跌停/交易成本回测、基准超额报告 | `research/backtest/engine.py`、`reports/` |
| 五 仿真联调 | ✅ | Rebalancer、成交回报回调、一致性校验、三层调度闭环 | `execution/` |
| 六 灰度运维 | ✅ | 灰度三步走、滚动重训、变更闭环、风险红线 | `OPERATIONS.md`、`llm/attribution.py` |

---

## 三、真实回测结果（未美化）

> 数据：沪深300 成分 60 只，2023-01 ~ 2026-11，55487 条真实行情
> 训练：Walk-Forward 33 个滚动窗口，252 日训练 / 21 日测试，样本外预测
> 详见 `reports/backtest_report.txt` 与 `reports/metrics.json`

| 指标 | 数值 |
|------|------|
| IC / RankIC | 0.0123 / 0.0107 |
| 年化收益率 | 6.34% |
| 夏普比率 | 0.41 |
| 最大回撤 | -26.00% |
| 卡玛比率 | 0.24 |
| 日均换手率 | 20.71% |
| 沪深300基准年化 | 7.14% |
| 超额年化 | **-0.81%**（略跑输基准） |
| 分年度超额 | 2024: -0.03% / 2025: +3.67% / 2026: -4.18% |

**诚实说明**：IC 偏弱、整体略跑输基准、2026 年亏损，是纯量价因子在 60 只样本上的**真实实测结果**，没有编造指标、没有美化曲线。这套流水线的价值在于**链路完整且口径正确**——后续接入全A股、LLM 舆情因子、财务因子后，指标有提升空间，但必须重新走完回测→仿真→灰度闭环。

---

## 四、数据源决策（实测后的真实选择）

| 用途 | 选用 | 弃用原因 |
|------|------|---------|
| 行情 | 腾讯 `stock_zh_a_hist_tx` | 东财 push2 触发限流（5~40 分钟）；BaoStock `login()` 卡死 |
| PIT 财务 | 同花顺指标 + 巨潮真实公告日期 | BaoStock 财务接口不可用 |
| 指数基准 | 腾讯 `index_zh_daily_tx` | 同上 |
| 指数成分 | 中证指数官网（AkShare 封装） | 稳定 |

**防未来函数铁律**：财务只用巨潮**真实公告日**对齐，找不到公告日就丢弃该报告期。实测茅台 2023 年报报告期 20231231、公告日 20240403，差 3 个月——用报告期对齐等于偷看未来。

---

## 五、工程规范落地

- **模块隔离**：`data/` `research/` `llm/` `execution/` `configs/` 五模块职责分离，实盘脚本不混写训练逻辑
- **强类型校验**：所有配置与 LLM 输出走 Pydantic，密钥只从 `.env` 注入
- **幂等防重**：`order_remark = strategy_date_symbol_seq`，断线重连先查当日委托再补单
- **可观测性**：下单/撤单/风控拦截/LLM 异常全部 Loguru 留痕并告警
- **EARS 风控**：T+1 硬约束、涨停/利空拒买、回撤熔断、ST/停牌/流动性过滤、LLM 择时降仓
- **前视偏差防控**：信号滞后一期执行，昨日持仓吃今日收益（20 项回归测试固化）

---

## 六、上线前待办（需人工确认）

1. **MiniQMT 极简模式 + 仿真账号**：向券商客户经理申请，账号填 `.env` 的 `QMT_ACCOUNT_ID`
2. **仿真连续运行 1~3 个月**：验证断线重连、异常撤单、风控熔断演练
3. **扩大标的池**：从 60 只样本扩到全A股（改 `--universe all_a --limit 0`，耗时相应增加）
4. **实盘切换 / 风控阈值放宽**：必须人工二次确认
5. **程序化交易合规**：100 万以内暂不强制报备，但需遵守撤单率、报单频率等异常交易监控

> ⚠️ 本项目为量化投研工具，回测结果不代表未来收益，严禁据此承诺稳赚。所有实盘操作前请完成人工复核与合规确认。

---

## 七、GitHub 成熟方案调研与借鉴

开工前调研了 8 个高相关开源项目，取其成熟做法补强本项目（均已落地）：

| 项目 | Stars | 借鉴点 | 落地位置 |
|------|-------|--------|---------|
| `lotey/lite-qmt-executor` | 39 | WAL 日志 + 崩溃自愈（重启撤当日未成交单防重买）；Notifier 接口 | `execution/trading/wal.py`、`execution/notification.py` |
| `touhoufan2024/qlibAssistant` | 480 | 多模型按 IC/ICIR 筛选 + 简单平均集成；标签明确 T+1 收盘买/T+2 收盘卖 | `research/models/ensemble.py` |
| `quant-king299/EasyXT` | 762 | 数据通道与交易通道解耦、多源自动降级、xtquant 用券商自带版本 | `ARCHITECTURE.md`、`.env.example` |
| `MisakaMikoto128/china-astock-quant` | 9 | Broker 抽象（`PaperBroker`/`QMTBroker` 同接口）；完整 A 股费用（印花税/过户费/滑点） | `execution/trading/`、回测成本模型 |
| `qusong0627/QuantMind` | 2049 | 启动前 Preflight Check；代码后缀标准化 `600036.SH` | `scripts/preflight.py`、`shared/schema/` |
| `guangxiangdebizi/QMT-MCP` | 259 | 三层风控（单笔限额/单股持仓/报单频率）、`.env` 集中配置 | `configs/risk/rules.yaml` |
| `Delta-F/deltafq` | 96 | Research→Backtest→Live 生命周期分层、网关可插拔 | 五模块目录设计 |
| `StellarDust-AI/miniqmt-tushare-xtquant-Ashare` | 101 | 双内核行情热备自动切换 | `data/collectors/source_router.py` |

**已落地的 4 个补强模块**：

1. **WAL 灾备**（`execution/trading/wal.py`）：下单前先 fsync 落盘 JSONL，重启后 `recover()` 查券商成交状态——已成交标记 filled、未成交自动撤单，杜绝重复买入/超买；7 天自动清理旧日志。
2. **分级告警**（`execution/notification.py`）：统一 `push()` 接口，企业微信/飞书/钉钉按 URL 自动识别 payload 格式，未配置 webhook 时 No-op 不阻断。
3. **启动预检**（`scripts/preflight.py`）：校验 Python 3.10-3.12、核心依赖、xtquant 来源、QMT 数据目录、账号、目录可写；`--strict-live` 把实盘项提升为必需。
4. **多模型 IC 筛选**（`research/models/ensemble.py`）：多组预测按 IC/ICIR 筛选后加权平均，无模型达标时诚实降级取 IC 最高者。

运行预检：

```bash
.venv311/bin/python -m scripts.preflight              # 研究模式
.venv311/bin/python -m scripts.preflight --strict-live # 实盘模式（缺一即拒绝启动）
```

回归测试增至 **26 项**（新增 WAL 恢复、notifier 格式、预检、ensemble 筛选 4 类不变量）。
