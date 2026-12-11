# OmniRadar V4.5 — 生产运行与交接标准操作手册（SOP）

> **手册目的**：确保团队任意成员在 10 分钟内可完成本工作流的部署、接管、异常排障与成本复核，支撑**连续 72 小时无人值守稳定运行**。

---

## 一、标准操作步骤（部署 / 启停 / 调整）

### 1.1 本地 / 服务器日常启停

1. **环境检查**：确认已安装 Python `3.12+`（如需 MySQL 或 Pandas 报表，安装 `pip install -r requirements.txt`）。
2. **配置密钥**：复制 `.env.example` 为 `.env`，填入所需环境变量（严禁提交 `.env` 至 Git 仓库）。
3. **试运行验收**：
   ```bash
   python -m omni_radar.cli run --dry-run-notify --json
   python -m omni_radar.cli health
   ```
   验收标准：`status == "ok"`、`unique_count > 0`、`site/index.html` 与 `wiki/index.md` 成功更新。
4. **正式开启定时调度**：
   - **云端零运维方案**：推送至 GitHub 后，在仓库 `Settings → Secrets and variables → Actions` 配置密钥，`.github/workflows/daily.yml` 每日北京时间 `08:00` 自动运行。
   - **Docker 自托管方案**：执行 `docker compose up -d --build`，并配合宿主机 `cron` 定时执行 `docker compose run --rm omni-radar`。

### 1.2 日常信源与筛选阈值调整

- **增减监控关键词 / RSS 源**：复制 `config.example.json` 为 `config.json`，编辑 `keywords` 与 `rss_feeds` 即可生效，无需修改 Python 代码。
- **控制推群频率与噪音**：在 `config.json` 中调整 `notify.min_grade`（`"S"` 为极简精选，`"A"` 为 S+A 级）及 `notify.max_items_per_push`（建议 `<= 10`）。
- **淘汰低效信源**：每周查看 `data/reports/analytics-latest.md` 中的《各信源有效率排行》，将连续两周 S/A 占比为 0% 且噪音大的源从配置中移除。

---

## 二、异常处理故障树（5 分钟定位与恢复）

| 故障现象 | 排查定位方式 | 自动兜底机制 | 人工恢复动作 |
|---|---|---|---|
| **1. 某个 RSS / API 返回 403、超时或 0 条** | 查看运行日志中 `RSS[xxx] 采集失败` 或 `health` 的 `error_count` | 单源异常完全隔离，自动 2 次退避重试后跳过，绝不中断主流程 | 检查目标源是否触发 WAF 或更换 URL；若是官方源改版，切换至 `scrapy_adapter/` 采集或替换为稳定官方源 |
| **2. 中文源出现乱码或 XML 解析报错** | 检查是否触发 `decode_tolerant` / `_regex_fallback_rss` | 自动按 UTF-8 → GB18030 回退，清理非法实体并用正则提取 `<item>` | 如站点已彻底改为前端渲染 SPA，改用 Playwright/Scrapy 插件替代 RSS |
| **3. 大模型接口超时、欠费或返回非 JSON** | 查看 `health` 输出中的 `llm_mode`（变为 `rule_fallback` 或 `llm_partial_fallback`） | 该批次自动平滑降级为确定性关键词规则评分，日报照常准时产出 | 检查 `RADAR_API_KEY` 余额、网络连通性及 `RADAR_BASE_URL`；恢复后下次运行自动切回 LLM 模式 |
| **4. 飞书 / 企微群未收到推送** | 先执行 `python -m omni_radar.cli run --dry-run-notify` 检查是否无新增未推高价值条目 | 若当日无新增 S/A 级信号，默认跳过以防刷屏；已推送条目按 `pushed=1` 幂等保护 | 核对 `FEISHU_WEBHOOK_URL` 是否过期、机器人是否被移出群或开启了关键词/签名安全校验 |
| **5. MySQL 连接失败** | 查看容器状态 `docker compose ps` 与 MySQL 健康检查日志 | 本地临时排障可清空 `MYSQL_DSN` 环境变量，1 秒切回本地 SQLite 顶上 | 确认 MySQL 容器健康、账号权限及 `.env` 中 `MYSQL_DSN` 密码无特殊字符未 URL 编码 |

---

## 三、权限与安全清单（最小权限原则）

| 凭据 / 权限项 | 用途 | 存放位置 | 权限边界与安全约束 |
|---|---|---|---|
| `RADAR_API_KEY` | 调用 OpenAI 兼容大模型接口（仅文本推理） | 本地 `.env` 或 GitHub Actions Secrets | 必须设置账号月度消费硬上限（Budget Cap），禁止提交至代码仓库或打印进日志 |
| `FEISHU_WEBHOOK_URL` / `WECOM` / `DINGTALK` | 仅向指定内部情报群发送只读卡片 | 本地 `.env` 或 GitHub Actions Secrets | 仅授予目标单群机器人发消息权限，不授予读聊天记录或操作人员权限 |
| `MYSQL_DSN` | 读写 `omni_radar` 单库下的 `items` 与 `runs` 表 | Docker 环境变量 / `.env` | 使用独立账号 `radar_user`，严禁使用 root 账号直连生产库 |
| GitHub Actions `contents: write` | 自动提交每日更新的 `site/`、`wiki/` 与报表 | `.github/workflows/daily.yml` | 仅限当前仓库构建产物提交，且开启 `ci.yml` 测试与评测门禁 |
| 外部站点抓取合规 | 公开 RSS、官方公开 API、遵守 `robots.txt` | `collectors.py` & `scrapy_adapter/` | 严禁抓取需登录的受保护隐私数据，严禁高频并发攻击目标站点 |

---

## 四、单日运行成本与 ROI 口径核算

### 4.1 单日 Token 成本估算（按每日采集 150–250 条、漏斗精排 Top 40 条口径）

| 环节 | 选型模型 | 单日预估调用次数 | 单日预估 Token（输入 + 输出） | 单日预估费用（以 DeepSeek-Chat / `gpt-4o-mini` 计） |
|---|---|---:|---:|---:|
| **批量 S/A/B/C 价值评级** | `fast_model`（每批 20 条） | 2 次 | ~4,500 输入 + ~2,200 输出 | **¥0.013** |
| **LLM Wiki 方法论蒸馏** | `strong_model`（Top 5 篇） | 5 次 | ~3,500 输入 + ~3,000 输出 | **¥0.016** |
| **规则粗筛 / SimHash / 推群 / 看板** | 本地确定性 Python 代码 | — | 0 | **¥0.000** |
| **合计（日均 / 月均）** | 分层混合架构 | **7 次/天** | **~13,200 Tokens/天** | **约 ¥0.03 / 天（< ¥1.0 / 月）** |

> 注：程序每次运行都会根据 API 实际返回的 `usage.prompt_tokens` / `completion_tokens` 写入 `runs` 表，执行 `python -m omni_radar.cli health` 可随时核对真实累计费用。

### 4.2 业务提效 ROI 口径

- **改造前**：业务/研发人员每天手动翻阅 10+ 媒体、社区与开源站点筛选有效动态，平均耗时 **60–90 分钟/人/天**，且易遗漏跨平台热点、看完即忘难以沉淀。
- **改造后**：每日早 8:00 自动完成并发抓取、去重拦截（实测过滤重复与低质噪音 >65%）、价值定级与飞书群卡片推送，人工速览仅需 **5 分钟/天**，且高价值方案自动编译沉淀为可搜索的 LLM Wiki 资产，单月 API 边际成本不足 1 元。
