# A股量化交易平台 · 阶段一架构设计

> 技术栈：MiniQMT（xtquant）+ Qlib + LLM · 版本 v0.1 · 2026-11-30

---

## 一、交易定位（已确认参数）

| 维度 | 取值 | 对架构的影响 |
|------|------|------------|
| 标的池 | 全A股 | 数据层必须保留退市股防幸存者偏差；需处理 ST/停牌/一字涨跌停；Qlib universe 用全部上市+退市标的 |
| 调仓频率 | 日频 + 周频双策略 | 需多策略资金分配（各 50%）与信号冲突仲裁；label 分别用 T+2 与周度收益 |
| 资金体量 | 100 万以内 | 冲击成本可近似忽略；滑点 5bps；最低佣金 5 元；不触发程序化交易强制报备 |
| 环境 | 研究端 + 执行端均就绪 | 采用信号文件解耦的协同方式（见第三节） |
| 数据源 | 无 Tushare Token → 全免费方案 | AkShare 行情主源 + BaoStock 兜底与 PIT 财务（见第 2.1 节） |

**合规边界**：100 万以内暂不触发强制报备，但仍需遵守交易所关于异常交易监控（撤单率、每秒报单频率）的要求；资金超过 1000 万时须将 `algo_report_required` 置为 true 并完成程序化交易报备。

### 1.1 其余决策（已代拍板）

| 问题 | 决定 | 理由 |
|------|------|------|
| `.qlib` 落盘位置 | `./.qlib` 工作区内默认相对路径 | 免费源数据量可控，无需大盘阵；走 `.env` 的 `QLIB_DATA_DIR` 可随时改 |
| 两端共享目录 | 阶段二~四用本地 `./shared/signal/inbox` 同机模拟；阶段五上 Windows 时改为网盘同步目录 | 同一份 `SIGNAL_DIR` 环境变量，切换零改代码 |
| 回测基准 | 日频 `SH000300` 沪深300；周频 `SH000905` 中证500 | 兼顾大盘与小盘风格，各策略用各自基准做超额归因 |
| LLM 供应商 | DeepSeek（OpenAI 兼容），无 key 时自动降级关闭舆情过滤 | 国内直连、成本低；`LLM_API_KEY` 留空不阻断主链路，阶段二~四零依赖也能跑 |
| 仿真账号 | 未开通不阻塞，阶段二~四照常推进 | 账号走 `.env` 的 `QMT_ACCOUNT_ID`，阶段五联调前填入即可 |

### 1.2 免费数据源方案（无 Tushare Token）

> 2026-11-30 实测后由「AkShare+BaoStock」调整为下列方案。原方案失效原因：东财 push2 接口触发 `Push2RateLimitError`（限流 5~40 分钟）、BaoStock 服务端在本环境 `login()` 永久无响应。

- **行情**：腾讯源 `stock_zh_a_hist_tx`（免费无注册、不限流、单次约 0.6s），代码封装在 `data/collectors/tencent_collector.py`。**后复权价（adjust=hfq）算收益率，不复权价（adjust=""）算涨跌停与委托价**。AkShare 仅用于取指数成分。
- **PIT 财务**：同花顺 `stock_financial_key_indicator_ths`（24 项核心指标） + 巨潮 `stock_zh_a_disclosure_report_cninfo`（**真实公告日期**）。用报告期名映射到公告标题取真实公告日，找不到公告日一律丢弃该报告期，绝不用报告期替代——实测茅台 2023 年报报告期 20231231、公告日 20240403，差 3 个月，用报告期对齐等于偷看未来。
- **交易日历**：从行情数据日期推导，不依赖额外接口。
- **取数时点**：盘后 18:00 之后执行，避免拿到当日半成品数据。
- **降级路由**：`data/collectors/source_router.py` 保留多源接口，全部源失败才抛错。
- **注**：Tushare 免费注册仅 100 积分，带复权日线需 2000 积分，暂不接入；`.env` 保留 `TUSHARE_TOKEN` 字段仅作将来备用。
- **局限**：免费源均为网页数据封装，批量请求需限流（腾讯源已设 0.15s 间隔+失败重试）。资金流向等另类数据免费源不稳定，LLM 因子先基于公告/新闻文本。

---

## 二、核心数据流

```
数据源(腾讯行情 + 同花顺财务 + 巨潮公告日期，全免费)
    ↓  采集：全A股行情、带真实公告日的PIT财务、退市/复权因子；失败自动降级
DuckDB / Parquet 清洗层
    ↓  按 ann_date 做 PIT 对齐；保留退市股；标记 ST/停牌/涨跌停
Qlib .bin 数据集
    ↓  dump_bin 全量 + dump_update 盘后增量
DataHandlerLP (Alpha158 + 自定义量价/LLM舆情因子)
    ↓
LightGBM 模型 + LLM 负面过滤
    ↓  Walk-Forward 滚动训练；R/MLflow 记录实验
目标持仓信号（带 checksum）
    ↓  共享目录 / 内部 API 跨端同步
MiniQMT 执行（EARS 风控 → Rebalancer → xttrader）
    ↓
成交回报 + 与 Qlib 同日回测偏差分析
```

---

## 三、部署架构（两端协同）

- **研究端（macOS / Linux）**：跑 Qlib 训练与回测。产出目标持仓信号文件。
- **执行端（Windows 宿主机）**：运行 MiniQMT 客户端与 xtquant，轮询共享目录加载信号。
- **协同方式**：信号文件 + sha256 校验和。研究端原子写入（临时文件 + rename），执行端校验 checksum 后执行。相比 FastAPI/ZeroMQ 直连，文件方式在跨物理机、跨网络环境下更简单可靠；后续可平滑升级为内部 API。

信号契约见 `shared/schema/signal.py`，关键字段：`strategy_name / frequency / trade_date / checksum / payload`。

---

## 四、目录职责隔离

```
.
├── configs/       # YAML 参数配置 + Pydantic Schema（schema/ 在 shared 下）
│   ├── base.yaml              # 资金与交易摩擦
│   ├── universe/all_a.yaml    # 全A股标的池
│   ├── strategy/allocation.yaml  # 双策略资金分配与冲突仲裁
│   ├── risk/rules.yaml        # EARS 风控阈值
│   ├── llm/sentiment.yaml     # LLM 接口（密钥不落此）
│   └── execution/trader.yaml  # MiniQMT 执行参数
├── data/          # 采集清洗（禁止混入模型逻辑）
│   ├── collectors/            # Tushare / xtdata 采集
│   ├── cleaners/pit_aligner.py  # 财务 PIT 对齐
│   ├── etl/dump_bin.py        # Qlib .bin 转换与增量
│   └── quality/validator.py   # 缺失率/复权跳变/日期对齐校验
├── research/      # Qlib 因子与模型
│   ├── factors/target_position.py  # 目标持仓生成
│   ├── models/                 # LightGBM baseline（阶段三填充）
│   ├── workflows/experiment.py # qrun + R 实验追踪
│   └── backtest/backtest.py    # 高保真回测配置
├── llm/           # 提示词 + 结构化解析（与交易逻辑隔离）
│   ├── prompts/sentiment.py
│   ├── parsers/sentiment.py   # Pydantic 输出校验
│   └── pipeline.py            # 异步打分 + 按发布时间对齐
├── execution/     # MiniQMT 执行与风控（禁止混入训练逻辑）
│   ├── signal/sync.py         # 信号同步 + checksum 校验
│   ├── trading/trader.py      # xttrader + 幂等流水号
│   ├── trading/callback.py    # 异步回调
│   ├── risk/ears.py           # EARS 风控引擎
│   └── scheduler/aps.py       # 盘前/盘中/盘后调度
└── shared/        # 跨端共享的 Schema 与日志
    ├── schema/config.py       # 全局配置 Pydantic 模型
    ├── schema/signal.py       # 信号契约 + 幂等流水号
    └── logger.py              # Loguru 统一日志
```

**隔离红线**：execution/ 下禁止 import research/ 或 qlib；data/ 下禁止 import execution/；所有跨模块数据结构走 shared/schema 的 Pydantic 模型。

---

## 五、工程规范落地

1. **类型与配置校验**：Python 3.10+（`requires-python >=3.10,<3.13`），核心函数均有 Type Hints；策略参数、风控阈值、LLM 输出全部经 Pydantic 校验；密钥统一 `.env` 注入（`.env.example` 为模板）。
2. **交易幂等与防重**：`order_remark = strategy_date_symbol_seq` 唯一流水号；断线重连先查当日委托（`check_orders_before_reconnect: true`）；重复请求跳过并记日志。
3. **可观测性**：`shared/logger.py` 提供 `log_order / log_risk_block / log_llm_error`，所有下单、撤单、风控拦截、LLM 异常带时间戳完整上下文，按日轮转保留 30 天。

---

## 六、MVP 阶段划分

| 阶段 | 交付物 | 验收标准 | 状态 |
|------|--------|---------|------|
| 一 平台规划 | 本架构文档 + 目录脚手架 + 配置 Schema | 目录隔离、配置可校验 | ✅ 已完成 |
| 二 数据基建 | 采集/清洗/ETL/质量校验脚本 + Qlib .bin | 数据校验通过、无未来函数 | ⬜ 待开始 |
| 三 AI 建模 | Alpha158 + LLM 舆情因子、LightGBM Baseline | IC/RankIC 达标、Walk-Forward 验证 | ⬜ 待开始 |
| 四 回测风控 | 高保真回测报告 + EARS 规则配置 | 摩擦参数齐全、风控规则冻结 | ⬜ 待开始 |
| 五 仿真联调 | xttrader 执行器 + 调度 + 一致性校验 | 仿真稳定运行、断线/撤单演练通过 | ⬜ 待开始 |
| 六 实盘迭代 | 灰度上线 + 归因报告 + 滚动重训 | 小资金试跑达标后逐步放大 | ⬜ 待开始 |

---

## 七、待办与遗留（不阻塞阶段二）

| 事项 | 何时处理 | 说明 |
|------|---------|------|
| MiniQMT 仿真账号 ID | 阶段五联调前 | 当前无账号不影响阶段二~四；届时填入 `.env` 的 `QMT_ACCOUNT_ID` 并向券商申请开通极简模式 |
| LLM API Key（可选） | 想启用舆情过滤时 | 留空则自动降级关闭；填 DeepSeek key 即可启用，无需改代码 |
| 两端共享目录切网盘 | 阶段五上 Windows 时 | 改 `.env` 的 `SIGNAL_DIR` 指向网盘同步文件夹即可 |

**零阻塞确认**：阶段二（数据基建）所需的行情、财务、日历数据全部来自免费源，无需任何账号或 Token，可立即开工。

---

## 八、下一步提醒

- 阶段二实施顺序：写采集调度脚本 → 跑全A股行情+财务拉取 → **数据校验脚本（缺失率/复权跳变/日期对齐）必须通过** → dump_bin 转 Qlib → 归档数据口径文档 → 才进入建模。
- PIT 财务只认 `pubDate`，禁止用 `statDate`（报告期）对齐，否则引入未来函数；财务表无公告日直接拒绝入库。
- 后复权价算收益率、原始价算涨跌停与委托价，两者都要落库，不能只存一种。
- 盘后 ETL 在 18:00 之后执行（免费源当日数据 17:30 后趋于完整）。
- 阶段二完成后复核本地 Python 与 `xtquant` 兼容性（xtquant 需 Windows，建议 3.10~3.11）。
- 任何实盘资金账号切换、风控阈值放宽，均需人工二次确认。
- 严禁编造行情数据、虚假回测指标或承诺收益。
