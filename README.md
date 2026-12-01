# MiniQMT + Qlib + LLM AI A股量化交易平台

> 六阶段全流程交付 · 全免费数据源 · **全本地部署** · Python 3.11 · 2026-12-01

这是一条从**数据 → 因子 → 模型 → 回测 → 仿真模拟 → 运维**的完整流水线。研究端、信号目录、执行端全部在同一台机器闭环，**无需券商账号、无需网盘、无需远端服务、无需 LLM Key**。所有代码、配置、数据口径、回测报告均已落盘，可直接运行复现。

---

## 一、本地 Web 控制台（推荐入口）

一条命令启动本地仪表盘，浏览器打开 `http://127.0.0.1:8765`：

```bash
cd 项目根目录
.venv311/bin/python -m uvicorn web.app:app --host 127.0.0.1 --port 8765
```

**五个页面**：总览（净值/回撤/年度收益/关键指标）、回测分析、本机账户（持仓浮盈）、信号中心（信号文件与订单账本）、运行控制台（一键触发本地流水线并实时看日志）。

**安全边界**：服务只绑定 `127.0.0.1`，不对外网开放；运行接口用命令白名单，杜绝任意指令注入；图表全部原生 SVG 绘制，零外部 CDN。所有数据来自本地真实产物，刷新即同步。

---

## 二、快速复现（命令行）

```bash
# 环境：Python 3.11（Qlib/LightGBM 兼容版本，已随项目附 .venv311）
cd 项目根目录

# 1. 阶段二：拉行情（腾讯源，全免费，约 3 分钟）
.venv311/bin/python -m data.pipeline --universe hs300 --start 20230101 --end 20261128 --limit 60 --out data/processed --no-financials

# 2. 阶段二：拉 PIT 财务（同花顺+巨潮，约 5 分钟，归档用）
.venv311/bin/python -m data.fetch_financials --limit 60 --start-year 2023 --end-year 2026

# 3. 阶段三+四：建模 + 回测 + 报告（约 30 秒）
.venv311/bin/python -m research.run_stage3_4 --data data/processed --out reports

# 4. 本地一键执行闭环：预检→信号→本机撮合→对账→报告（无需券商/网络）
.venv311/bin/python -m scripts.local_run                 # 首次运行
.venv311/bin/python -m scripts.local_run --reset-state   # 清空模拟账户重跑

# 5. 全量回归测试
.venv311/bin/python -m pytest -q tests/
```

**本地运行输出**：`reports/local_execution_report.txt`（对账 + 账户快照）、`data/local_state/paper_orders.jsonl` / `paper_fills.jsonl`（本机账本，重启自动回填幂等，绝不重复下单）。

---

## 三、六阶段交付清单

| 阶段 | 状态 | 核心交付物 | 关键文件 |
|------|------|-----------|---------|
| 一 平台规划 | ✅ | 架构文档、五模块脚手架、Pydantic 配置、幂等信号契约 | `ARCHITECTURE.md`、`shared/schema/`、`configs/` |
| 二 数据基建 | ✅ | 免费源采集器、PIT 对齐、质量校验、数据字典、真实数据落盘 | `data/pipeline.py`、`data/collectors/`、`data/DATA_DICTIONARY.md` |
| 三 AI 建模 | ✅ | Alpha158 风格 15 因子 + 12 增强技术因子（共27）、截面 rank 标签、LightGBM、Walk-Forward 33 窗口 | `research/factors/`、`research/models/trainer.py` |
| 四 高保真回测 | ✅ | A股 T+1/涨跌停/交易成本回测、基准超额报告 | `research/backtest/engine.py`、`reports/` |
| 五 仿真联调 | ✅ | Rebalancer、本机撮合器、成交回报、一致性校验、三层调度闭环 | `execution/`、`scripts/local_run.py` |
| 六 灰度运维 | ✅ | 灰度三步走、滚动重训、变更闭环、风险红线 | `OPERATIONS.md`、`llm/attribution.py` |

---

## 四、真实回测结果（未美化）

> 数据：沪深300 成分 60 只，2023-01 ~ 2026-11，55487 条真实行情
> 训练：Walk-Forward 33 个滚动窗口，252 日训练 / 21 日测试，样本外预测
> 详见 `reports/backtest_report.txt` 与 `reports/metrics.json`

| 指标 | 数值 |
|------|------|
| IC / RankIC | **0.0129 / 0.0360** |
| 年化收益率 | **9.76%** |
| 夏普比率 | **0.57** |
| 最大回撤 | **-24.48%** |
| 卡玛比率 | **0.40** |
| 日均换手率 | **8.62%** |
| 沪深300基准年化 | 7.14% |
| 超额年化 | **+2.62%**（跑赢基准） |
| 分年度超额 | 2024: +2.64% / 2025: +9.55% / 2026: -2.74% |

**策略改进（2026-12-02）**：在原有 15 个基础量价因子上补了 12 个增强技术因子（RSI/ATR/偏度峰度/回撤/量价相关/Amihud/换手/市场宽度等，共 27 因子），训练标签改为**每日截面 rank 百分位**，回测启用真正的 TopkDropout 缓冲（`topk=50, n_drop=5`）。三项一起把 RankIC 从 0.0107 提到 0.0360、年化从 6.34% 提到 9.76%、超额从 -0.81% 翻正到 +2.62%、日均换手从 20.71% 降到 8.62%。

**诚实说明**：PIT 财务因子在同一 60 只样本上实测**降低 IC**，因此没有默认启用；2026 年仍跑输基准 2.74%。所有数字仍是 60 只样本、真实免费源、Walk-Forward 样本外结果，没有编造指标或美化曲线。扩到全A股、更多因子后必须重新走完回测→仿真→灰度闭环。

---

## 五、数据源决策（实测后的真实选择）

| 用途 | 选用 | 弃用原因 |
|------|------|---------|
| 行情 | 腾讯 `stock_zh_a_hist_tx` | 东财 push2 触发限流（5~40 分钟）；BaoStock `login()` 卡死 |
| PIT 财务 | 同花顺指标 + 巨潮真实公告日期 | BaoStock 财务接口不可用 |
| 指数基准 | 腾讯 `index_zh_daily_tx` | 同上 |
| 指数成分 | 中证指数官网（AkShare 封装） | 稳定 |

**防未来函数铁律**：财务只用巨潮**真实公告日**对齐，找不到公告日就丢弃该报告期。实测茅台 2023 年报报告期 20231231、公告日 20240403，差 3 个月——用报告期对齐等于偷看未来。

---

## 六、工程规范落地

- **模块隔离**：`data/` `research/` `llm/` `execution/` `configs/` 五模块职责分离，实盘脚本不混写训练逻辑
- **强类型校验**：所有配置与 LLM 输出走 Pydantic，密钥只从 `.env` 注入
- **幂等防重**：`order_remark = strategy_date_symbol_seq`，断线重连先查当日委托再补单
- **可观测性**：下单/撤单/风控拦截/LLM 异常全部 Loguru 留痕并告警
- **EARS 风控**：T+1 硬约束、涨停/利空拒买、回撤熔断、ST/停牌/流动性过滤、LLM 择时降仓
- **前视偏差防控**：信号滞后一期执行，昨日持仓吃今日收益（45 项回归测试固化）

---

## 七、部署与边界（全本地）

**当前即全本地闭环**：研究端 + 信号目录 + 执行端在同一台机器，`PaperBroker` 本机模拟撮合（同券商执行器接口，A股费用/T+1/涨跌停/幂等全部生效）。零网盘、零远端服务、零券商账号即可跑完整条链路。

**本地与真实交易的分界**（如需切换到实盘，均为可选、需人工确认）：

1. **真实通道**：需 Windows + 券商 QMT 客户端 SDK，申请极简模式与仿真账号，填 `.env` 的 `QMT_ACCOUNT_ID` / `QMT_DATA_DIR`，再用 `--strict-live` 预检
2. **仿真验证**：真实通道跑 1~3 个月，演练断线重连、异常撤单、风控熔断
3. **扩大标的池**：从 60 只样本扩到全A股（改 `--universe all_a --limit 0`，耗时相应增加）
4. **实盘切换 / 风控阈值放宽**：必须人工二次确认
5. **程序化交易合规**：100 万以内暂不强制报备，但需遵守撤单率、报单频率等异常交易监控

> ⚠️ `PaperBroker` 是模拟撮合（参考价±滑点），不是真实盘口成交；本地报告只验证链路与口径，**不代表实盘结果**。回测结果不代表未来收益，严禁据此承诺稳赚。

> ⚠️ 本项目为量化投研工具，回测结果不代表未来收益，严禁据此承诺稳赚。所有实盘操作前请完成人工复核与合规确认。

---

## 八、GitHub 成熟方案调研与借鉴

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

回归测试增至 **45 项**（新增 WAL 恢复、notifier 格式、预检、ensemble 筛选，本地撮合的幂等/资金/T+1/涨跌停/重启对账/负分过滤 9 类不变量，TopkDropout 缓冲与 rank 标签不变量，以及 Web API 真实性与命令白名单 8 项校验）。

---

## 九、全本地部署说明

**一条命令跑完整链路**（研究端、信号、执行端全在本机）：

```bash
.venv311/bin/python -m scripts.local_run
```

执行内容：本地预检 → 读样本外预测 → 生成带 checksum 的本地信号 → 校验加载 → Rebalancer 生成指令 → `PaperBroker` 本机撮合（佣金/印花税/滑点/T+1/涨跌停）→ 理论 vs 实际对账 → 落盘报告。

**关键文件**：

| 文件 | 作用 |
|------|------|
| `scripts/local_run.py` | 本地一键主控 |
| `execution/trading/paper_broker.py` | 本机撮合器（与券商执行器同接口） |
| `data/local_state/paper_orders.jsonl` | 本机订单账本（重启回填幂等） |
| `data/local_state/paper_fills.jsonl` | 本机成交流水 |
| `reports/local_execution_report.txt` | 对账与账户快照 |

**实测验证**：2026-11-26 交易日生成 26 只目标标的、20 笔买单全部成交、0 笔未成交、偏差 5 bps；重启重跑后现金/持仓分文不差，无重复下单。

**零依赖清单**：免费行情源（无需 Token）、LLM 无 Key 自动降级、告警无 Webhook 仅写本地日志、执行端本机撮合（无需券商账号）。真正零外部服务。
