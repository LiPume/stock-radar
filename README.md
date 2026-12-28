<h1 align="center">
  <a href="https://lipume.github.io/stock-radar/quickstart/">
    <img src="docs/assets/header.svg" width="960" alt="持仓雷达 · Stock Radar — 10 层仓位纪律与微信日报手机工作台" />
  </a>
</h1>

<p align="center">
  <a href="https://lipume.github.io/stock-radar/quickstart/"><strong>3 分钟快速上手指南</strong></a>
  &nbsp;&middot;&nbsp;
  <a href="https://lipume.github.io/stock-radar/backtest/"><strong>77 纪律量化回测</strong></a>
  &nbsp;&middot;&nbsp;
  <a href="https://lipume.github.io/stock-radar/#/fund"><strong>在线基金工作台</strong></a>
  &nbsp;&middot;&nbsp;
  <a href="#77-交易纪律说明与出处致谢">77 纪律出处</a>
  &nbsp;&middot;&nbsp;
  <a href="#界面预览">界面预览</a>
  &nbsp;&middot;&nbsp;
  <a href="#核心能力一览">核心能力</a>
  &nbsp;&middot;&nbsp;
  <a href="#开发者自托管与验证">自托管部署</a>
  &nbsp;&middot;&nbsp;
  <a href="docs/00_项目导览.md">完整文档</a>
</p>

<p align="center">
  <strong>给基金定投与场内持仓装上「10 层仓位纪律 + 满 7 天追踪 + 14:35 微信日报」的轻量开源手机工作台。</strong><br />
  同时包含物理隔离的个人股票 RSI 卖出风险监控模块；纯个人记账与规则提醒工具，绝不接资金账户、不构成投资建议。
</p>

<p align="center">
  <a href="https://lipume.github.io/stock-radar/quickstart/"><img src="https://img.shields.io/badge/Quickstart-3分钟上手指南-143862?style=flat-square" alt="3分钟上手指南" /></a>
  <a href="https://github.com/LiPume/stock-radar/actions"><img src="https://img.shields.io/github/actions/workflow/status/LiPume/stock-radar/pages.yml?style=flat-square&label=Pages%20CI" alt="GitHub Actions" /></a>
  <img src="https://img.shields.io/badge/Version-v2.6.0-1d5bbf?style=flat-square" alt="Version v2.6.0" />
  <img src="https://img.shields.io/badge/Markets-A股%20·%20港股%20·%20美股QDII-13855c?style=flat-square" alt="CN HK US Markets" />
  <img src="https://img.shields.io/badge/Fund%20Quotes-零Key开箱即用-d97706?style=flat-square" alt="Zero Key Fund Quotes" />
</p>

<br />

<p align="center">
  <a href="https://lipume.github.io/stock-radar/quickstart/">
    <img src="docs/assets/hero-showcase.png" width="920" alt="持仓雷达实机界面：交易纪律抽屉、名片式四色 10 层标尺与 14:35 微信日报" />
  </a>
</p>

---

## 快速开始

### 方式一：免部署直接使用（手机 3 分钟配好）

适合只想用起来、或把工具分享给朋友的投资者，**无需安装任何开发环境**：

1. 打开图文版 **[👉 3 分钟快速上手指南](https://lipume.github.io/stock-radar/quickstart/)**（内置交互式 10 层纪律演示，支持直接转发微信）。
2. 访问 **[在线基金工作台](https://lipume.github.io/stock-radar/#/fund)**，使用手机号 + 密码创建个人独立空间（30 天免重复登录），并添加到手机桌面。
3. 搜 6 位代码建方向池 → 照支付宝一键校准一次 → 粘贴个人免费方糖 SendKey，每个交易日 **14:35** 自动收微信日报。

### 方式二：本地或服务器自托管（基金模块零 Key 可跑）

需要 Python `3.11+`、`uv` 与 Node `22.12+`：

```sh
git clone https://github.com/LiPume/stock-radar.git
cd stock-radar
uv sync --locked --python 3.12 --extra server --extra probe
npm --prefix frontend ci && npm --prefix frontend run build
cp .env.example .env
.venv/bin/python -m uvicorn backend.app.main:app --env-file .env --host 127.0.0.1 --port 8765 --workers 1
```

启动后打开 `http://127.0.0.1:8765/stock-radar/#/fund` 即可使用（个人基金行情默认走公开接口，**无需付费 API Key**）。

---

## 77 交易纪律说明与出处致谢

本项目个人基金模块默认内置的「**77 纪律标准**」规则模板，灵感来源于微信公众号 **Oops77** 的原创文章：[《关于77确定接下来的做T交易纪律》](https://mp.weixin.qq.com/s/mcfi9xgSnFiNWkOdX1p0jQ)。我们仅因个人认可这套仓位纪律思路，将其参数化做成便于日常执行与提醒的免费开源模板，**方法论原创版权归原作者 Oops77 所有**（本工具与原作者无任何商业关联）；使用者也可以在系统内一键切换「均分网格 / 保守早止盈」或完全自定义自己的买卖阶梯。

| 纪律维度 | 核心要点（详细说明请点击上方链接查看原作者公众号原文） |
| --- | --- |
| **10 层分仓 & 仓位节奏** | 每个基金方向平均分成 **10 层**（如预算 10,000 元，1 层 = 1,000 元）；平时围绕约 5 层日常仓运行，2～3 层为安全底仓 |
| **大跌分档补仓（8 层封顶）** | 跌 3% 以下观望或轻补 0.25 层；大跌 ≥3% / 4% / 6% / 8% 依次加 0.5～2 层；**加到 8 层封顶后继续跌保持不动**，博完反弹后及时回收回日常仓 |
| **大涨分档止盈（安全仓保护）** | 温和上涨手动减 1 层，大涨 ≥4% / 5% / 8% 分别减 1/4、1/3、1/2；**仓位减至 2～3 层安全仓后继续涨保持不动** |
| **做 T 只做满 7 天份额** | 减仓仅计算已满 7 天（免 1.5% 惩罚性赎回费）部分，未满 7 天默认观望睡觉，当天减仓默认不含昨日新加仓份额 |
| **25% 保收益线一键清底仓** | 单方向累计收益达到满仓预算的 **25%** 时（如满仓 4 万元赚到约 1 万元），一键清到底仓 1 层落袋为安，等回调再视情况接回 |

> ⚠️ **声明**：纯个人编程记账与规则提醒工具分享，图中标的仅为个人记录，不构成任何投资建议，理财有风险，入市需谨慎。

---

## 界面预览

> 所有公开展示截图均已对真实手机号、SendKey、服务器 IP 及具体持仓标的做隐私打码处理。

<table>
  <tr>
    <td align="center" width="25%">
      <a href="https://lipume.github.io/stock-radar/quickstart/#step-2">
        <img src="frontend/public/quickstart/img/03-mapping.jpg" width="190" alt="搜代码映射资产" />
      </a><br />
      <strong>搜代码自动识别</strong><br />
      <sub>场外基金 / ETF / A股 / 港美QDII</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://lipume.github.io/stock-radar/quickstart/#step-3">
        <img src="frontend/public/quickstart/img/04-calibrate.jpg" width="190" alt="一键校准持仓" />
      </a><br />
      <strong>一键校准自动复利</strong><br />
      <sub>对齐一次，晚间官方净值自动滚算</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://lipume.github.io/stock-radar/quickstart/#step-4">
        <img src="frontend/public/quickstart/img/05-sip.jpg" width="190" alt="定时定投计划" />
      </a><br />
      <strong>定时定投自动记账</strong><br />
      <sub>A / 港 / 美休市日历自动顺延</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://lipume.github.io/stock-radar/quickstart/#step-6">
        <img src="frontend/public/quickstart/img/09-rules-edit.jpg" width="190" alt="自定义交易纪律" />
      </a><br />
      <strong>规则阶梯全可定制</strong><br />
      <sub>预算 / 档位 / 硬保护自由开关</sub>
    </td>
  </tr>
</table>

---

## 核心能力一览

### 1. 个人基金纪律模块（`#/fund` · 多用户独立空间）

与股票模块**物理隔离**（独立 SQLite `fund_radar.db`、独立 `/api/v1/funds/*` 路由、独立调度器与独立方糖推送通道）：

- **四色 10 层仓位标尺**：按方向池汇总多只同类基金，直观划分 `1-2 安全仓`、`3-5 日常仓`、`6-8 博反弹`、`9-10 封顶区`，红涨绿跌一目了然。
- **场外穿透估值 + 晚间正式净值复利**：盘中通过底层重仓 ETF 与穿透仓位实时估算涨跌，晚间按官方净值在最新市值上自动复利滚算；支持场外联接、场内 ETF、A 股、港股与美股 QDII，自动区分 `T+1` / `T+2`。
- **FIFO 满 7 天 / 30 天免手续费追踪**：精确记录每笔买入确认日，自动计算可免赎回费份额与最近解冻倒计时，大涨止盈建议自动排除锁定份额。
- **定时定投与全球休市日历**：支持每日 / 每周 / 每两周 / 每月自动记账，内置 A 股、港交所、纽交所/纳斯达克休市表（含圣诞、复活、感恩等），休市日自动顺延并标注。
- **交易日 14:35 专属微信日报**：每人独立绑定免费方糖（Server酱）SendKey，专为手机微信窄屏排版的 3 列总览表 + 完整方向账本，留足 25 分钟在 15:00 截单前决策；15:05 自动刷新收盘盈亏不重复打扰。
- **确定性自定义纪律引擎**：内置「77 纪律标准 / 均分网格 / 保守止盈 / 空白自定义」4 套模板，可按方向自由调整加减仓涨跌幅档位、≤2 层安全仓硬保护、8 层封顶与 25% 保收益清底仓线。

### 2. 股票 RSI 卖出风险提醒模块（默认入口 · V1.2）

- 登记个人持有的 A 股（同花顺 REST）与 B 股（AKShare 日线），按前复权收盘日线计算 `RSI6 / RSI12 / RSI24`。
- `RSI6` 首次上破 80 触发关注信号，`RSI6` 高位下穿 `RSI12` 触发重点预警；交易日 14:30 简报、15:45 正式日线扫描（16:15 / 16:45 滞后重试）并合并推送微信。
- 支持双密码分流登录：管理员密码进入股票工作台，基金账号密码进入基金工作台，后端严格按角色拒绝跨模块访问（HTTP `403`）。

---

## 隐私与安全边界

| 维度 | 实现方式 |
| --- | --- |
| **资金隔离** | 纯本地/云端记账与纪律提醒，不绑定支付宝或券商资金账号，代码库中不存在任何下单接口 |
| **凭证安全** | 密码经 Argon2id 哈希存储；密钥与 SendKey 严禁硬编码或提交 Git；多用户按账号完全隔离 |
| **数据自主权** | 网页「设置」底部支持随时**一键导出全部个人数据（JSON）**，或**一键注销并彻底清空账号** |
| **自托管自由** | 全部前后端代码开源，支持部署在个人电脑或私有服务器，数据 100% 掌握在自己手里 |

---

## 开发者自托管与验证

<details>
<summary><strong>展开查看：密码初始化、测试微信通道、自动化测试与发布说明</strong></summary>

### 初始化登录密码与微信测试

```sh
# 1. 初始化股票模块管理员密码（写入 data/admin.hash，Mac 也可双击 scripts/设置本机登录密码.command）
.venv/bin/python scripts/admin_password.py

# 2. （可选）配置基金快捷密码哈希 data/fund.hash（权限 0600）；多用户手机号注册无需此文件
.venv/bin/python -c 'from getpass import getpass; from pathlib import Path; from argon2 import PasswordHasher; p=Path("data/fund.hash"); p.write_text(PasswordHasher().hash(getpass("设置基金密码："))+"\n"); p.chmod(0o600)'

# 3. 测试基金独立微信推送（需在 .env 中设置 FUND_SERVERCHAN_SENDKEY）
.venv/bin/python -m backend.app.funds.notifications --send-test
```

### 运行全量测试与前端检查

```sh
.venv/bin/python -m unittest discover -s tests -v
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

### 行情接口独立探针

```sh
.venv/bin/python scripts/market_probe.py --provider demo --output reports/demo.json
.venv/bin/python scripts/demo_rsi.py

# 实测同花顺 A 股 REST（仅当前终端注入环境变量，切勿提交）
export HITHINK_FINANCE_API_KEY='你的Key'
.venv/bin/python scripts/market_probe.py --provider hithink --a 600519.SH 688525.SH --days 240
```

### CI / GitHub Pages 发布

推送到 `main` 自动触发 `.github/workflows/pages.yml`：先运行全部后端单元测试与前端 Lint / Typecheck / Build，将 Vue PWA 与独立 `/quickstart/` 指南页发布至 GitHub Pages，并用 Playwright 对线上版本、CORS、股票 K 线图表及旧版 PWA 升级做全自动验收。变更线上后端地址时，在仓库 Actions 变量 `VITE_API_BASE_URL` 中配置完整 API 根地址（结尾为 `/api/v1`）。

</details>

---

## 文档索引

- [🚀 3 分钟快速上手指南（网页版）](https://lipume.github.io/stock-radar/quickstart/)
- [📖 项目导览与需求设计](docs/00_项目导览.md) · [RSI 策略与计算口径](docs/03_RSI策略与计算口径.md)
- [☁️ 香港 ECS 部署与回退](docs/香港部署与回退.md) · [安全与运维指南](docs/06_部署安全运维.md) · [调度与通知](docs/调度与通知.md)
- [📱 前端构建与发布说明](frontend/README.md) · [股票模块 V1.1 运行维护](docs/V1.1运行与维护.md) · [V1.2 盘中监控验证](docs/V1.2盘中监控与验证.md)
