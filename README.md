# 持仓雷达 · Stock Radar

个人自托管持仓监控与纪律提醒工具（不提供自动委托交易，不构成投资建议），包含两个**物理隔离**的模块，共用同一个手机 PWA 入口并支持**双密码分流登录**：

1. **股票 RSI 卖出风险提醒（默认入口）**：登记自己持有的 A/B 股，按前复权收盘日线计算 RSI6、RSI12、RSI24。RSI6 首次突破 80 产生关注信号，RSI6 在高位下穿 RSI12 产生重点预警；新事件合并推送微信，行情失败单独标记。
2. **个人基金纪律监控（独立模块 `#/fund`）**：面向场外 ETF 联接基金的分层仓位记账与纪律提醒，通过绑定对应场内 ETF 获取盘中与收盘涨跌幅，支持多基金合并方向池、满 7 天 / 30 天免手续费份额（FIFO）计算、四色 10 层仓位标尺、交易日 **14:35** 自动微信日报与 **15:05** 自动更新收盘盈亏。

[GitHub Pages 手机前端](https://lipume.github.io/stock-radar/) · [源码](https://github.com/LiPume/stock-radar) · [本机应用](http://127.0.0.1:8765/stock-radar/)

## 股票模块（V1.2）

每个交易日 14:30 生成逐股中文简报，15:45 按正式日线检测。行情时间或复权无法核实时，简报标记数据异常，并列出最近有效收盘的日期与指标。手机端可查看日 K（叠加 5/10/20 日均线）与 RSI 详情、简报历史、微信回执和行情用量，卖出后可在个股详情页删除持仓。盘中行情通过交易时段验证后可以开启每 30 分钟检测。[V1.1 运行与维护](docs/V1.1运行与维护.md) · [盘中监控与验证](docs/V1.2盘中监控与验证.md)

## 个人基金模块（77 交易纪律）

该模块与股票模块**物理隔离**：使用独立 SQLite 文件（默认同目录 `fund_radar.db`，不改动 `stock_radar.db` 与 Alembic 迁移）、独立后端路由（`/api/v1/funds/*`）、独立调度器和独立方糖推送通道（`FUND_SERVERCHAN_SENDKEY`）。

* **双密码分流与权限隔离**：在 `ADMIN_PASSWORD_HASH_FILE` 同目录放置 `fund.hash`（或配置 `FUND_PASSWORD_HASH_FILE`）后，同一登录页按密码自动分流——管理员密码仅进入股票视图，基金密码仅进入基金名片视图；两类令牌在后端互相拒绝跨模块访问（HTTP 403）。未配置 `fund.hash` 时回退为单密码访问。
* **方向池与场外↔ETF 映射**：支持将多只联接基金合并到同一个预算方向池（合并计算层数、满期可卖份额与累计收益），并自由配置每只基金的支付宝场外代码与盯盘场内 ETF 代码。
* **14:35 盘中判定 + 15:05 收盘盈亏**：
  * 交易日 **14:35** 自动拉取监控 ETF 快照，按纪律规则（25% 保收益清到底仓 > 大跌分档补仓且 8 层封顶 / 大涨分档止盈且仅卖满 7 天份额、≤2 层安全仓硬保护）生成结论并向 `FUND_SERVERCHAN_SENDKEY` 汇总推送 1 条微信日报；
  * 交易日 **15:05** 自动刷新今日收盘价（不重复推微信），手机端卡片切换为收盘态，以红涨绿跌直出今日与累计盈亏。
* **行情源与零 Key 降级**：基金 ETF 快照优先使用同花顺 `/api/fund/market/snapshot`（单次批量、不计入股票模块 `market_usage` 额度）；若未配置同花顺 Key 或上游异常，自动降级到腾讯 / 新浪公开 ETF 行情快照，纯本地自托管零 Key 也可直接运行基金监控。
* **手机名片式界面**：顶部总盈亏与可收起的右上角「77 纪律」抽屉，下方支持左右滑动切换方向名片，内置 10 格四色分层标尺（安全仓 / 日常仓 / 博反弹区 / 封顶区），点击单只基金即可记买卖、校对支付宝市值与收益、查看或修改满 7 天 / 30 天批次日期。

## 在本机使用

需要 Python 3.11+、uv 和 Node 22.12+。在仓库根目录安装锁定依赖，构建 PWA。

```sh
uv sync --locked --python 3.12 --extra server --extra probe
npm --prefix frontend ci
npm --prefix frontend run build
```

首次使用时，将 `.env.example` 复制到 `.env` 并填写所需后端变量（股票推送填 `SERVERCHAN_SENDKEY`，基金独立推送填 `FUND_SERVERCHAN_SENDKEY`）。运行密码设置程序写入股票登录哈希 `data/admin.hash`；Mac 也可双击 `scripts/设置本机登录密码.command`。

```sh
.venv/bin/python scripts/admin_password.py
.venv/bin/python -m uvicorn backend.app.main:app --env-file .env --host 127.0.0.1 --port 8765 --workers 1
```

如需启用基金独立登录密码（写入 Argon2id 哈希到 `data/fund.hash`，权限 `0600`）并测试基金独立微信通道：

```sh
.venv/bin/python -c 'from getpass import getpass; from pathlib import Path; from argon2 import PasswordHasher; p=Path("data/fund.hash"); p.write_text(PasswordHasher().hash(getpass("设置基金密码："))+"\n"); p.chmod(0o600)'
.venv/bin/python -m backend.app.funds.notifications --send-test
```

打开本机应用后：股票端支持添加持仓、手动检测与 15:45 自动收盘扫描（16:15、16:45 陈旧重试）；基金端支持自动初始化默认方向池并按需自由调整预算、映射、买卖批次与纪律公告。

## 部署与验证

正式发布由推送到 `main` 触发。仓库 Settings → Pages → Source 选择 GitHub Actions。唯一工作流先运行后端测试，再将通过前端检查的 Vue 构建包发布到原网址，并用浏览器验收版本、香港 API、图表和旧版 PWA 的升级。用户可在设置底部对照本机版本、线上版本及后端版本。[手机端与发布说明](frontend/README.md)

正式主页默认连接香港 HTTPS API。变更后端时，在仓库 Actions 变量 `VITE_API_BASE_URL` 设置完整 API 根地址（结尾为 `/api/v1`）并重新构建。部署、CORS、备份和恢复步骤见[运维指南](docs/06_部署安全运维.md)，微信投递行为见[调度与通知](docs/调度与通知.md)。

```sh
.venv/bin/python -m unittest discover -s tests -v
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

两次真实数据验证均对三只公开样本各取得 162 根前复权日线，最新收盘日为 2026-11-20。后台联调使用独立临时库，最近三个交易日的全部 27 个 RSI 与第一阶段一致。终端截图逐数对齐、真实微信收件和目标手机安装仍待验收。[阶段验收记录](docs/08_交付检查记录.md)

## 一分钟本地验证

运行于项目虚拟环境。

```bash
python scripts/market_probe.py --provider demo --output reports/demo.json
python scripts/demo_rsi.py
python -m unittest discover -s tests -v
```

实测 A 股：

```bash
export HITHINK_FINANCE_API_KEY='你的Key'  # 仅当前终端；请勿提交到Git
python scripts/market_probe.py --provider hithink --a 600519.SH 688525.SH --days 240
```

实测 B 股（安装可选依赖后运行）：

```bash
python -m pip install -e '.[probe]'
python scripts/market_probe.py --provider akshare-b --b 900901.SH --days 240
```

也可用 `--provider all` 同时检测两类。默认报告写入 `reports/probe_result.json`（已被 Git 忽略）。


[香港 ECS 部署与回退](docs/香港部署与回退.md) · [需求、设计与项目导览](docs/00_项目导览.md)
