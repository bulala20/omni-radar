# 📡 OmniRadar V4.5 — 多源行业情报雷达与 LLM Wiki 知识沉淀工作流

[![CI & Evals Gate](https://img.shields.io/badge/CI-UnitTests%20%2B%20Golden%20Evals-16a34a?style=flat-square)](#质量保障与离线评测)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B%20Zero--Dep%20Core-2563eb?style=flat-square)](#快速开始)
[![Docker Ready](https://img.shields.io/badge/Docker-App%20%2B%20MySQL%208.0-0ea5e9?style=flat-square)](#docker-容器化部署)

> 一套从个人自用到准生产级演进的 **AI 自动化情报采集、降噪、知识沉淀与群触达工作流**。  
> 核心主干仅依赖 Python 3.12 标准库即可零配置裸跑；配置环境变量后无缝启用 **分层多模型路由、MySQL 存储、Pandas 趋势分析、LLM Wiki 编译与飞书/企微/钉钉增量零重复推送**。

---

## 一、从 V1 到 V4.5 的真实演进脉络

本项目整合重构自作者连续迭代运行的三代自用项目（均开源留痕）：

| 演进阶段 | 代表项目 | 解决的核心痛点 | 关键工程升级 |
|---|---|---|---|
| **V1** | `intl-digests` | 手动跨站刷资讯耗时 1.5h+ | 纯 Python 标准库定时抓官方 RSS + AI HOT，GitHub Actions 每日 8:00 调度 + Cloudflare Pages 自动发布，连续归档近 30 天 |
| **V2** | `ai-radar` | 国内源乱码/残缺 XML、信息噪音大 | UTF-8/GB18030 双编码回退 + 坏 XML 正则兜底；接入 OpenAI 兼容接口分批（batch=20）做 S/A/B/C 评级，异常自动优雅降级至关键词规则；沉淀 Markdown 技能笔记 |
| **V3** | `profit-radar` | 无法区分短期炒作与持续热度、Token 浪费 | SQLite 持久化追踪 `seen_count` 历史复现频次 + 跨源域名交叉验证 + 确定性规则粗筛 / Agent 深度拆解两阶段漏斗 |
| **V4.5（本仓库）** | **`omni-radar`** | 企业级 72h 稳态交付、语义去重、团队群触达与知识复用 | **ThreadPoolExecutor 并发采集 + 64-bit SimHash 中文语义去重 + RRF 热度融合 + 分层多模型路由与 Token 成本账单 + LLM Wiki 增量编译 & 本地 BM25 检索 + 飞书/企微/钉钉增量零重复卡片 + SQLite/MySQL 双后端 + Pandas 报表 + Docker Compose + 工业级 `SOP.md` + CI 离线评测门禁** |

---

## 二、系统架构

```mermaid
flowchart LR
    subgraph C["1. 并发采集与容错层"]
        S1["官方 RSS (双编码+坏XML正则兜底)"]
        S2["AI HOT / HN / GitHub / 掘金"]
        S3["Scrapy 适配器 (无RSS站点)"]
    end

    subgraph D["2. 三层去重与 RRF 漏斗"]
        D1["URL 规范化 + 标题归一 + 64位 SimHash"]
        D2["确定性粗筛 + RRF 融合 + 跨源域名验证"]
    end

    subgraph L["3. 分层多模型与优雅降级"]
        L1["fast_model 分批 S/A/B/C JSON 评级"]
        L2["JSON 校验失败/超限 -> 规则引擎无缝兜底"]
        L3["strong_model 编译高价值方法论 + 成本计量"]
    end

    subgraph O["4. 双轨沉淀、触达与可观测"]
        O1["SQLite / MySQL 幂等落库 + runs 稳态日志"]
        O2["LLM Wiki (topics + notes + index) & 本地 BM25 问答"]
        O3["飞书 / 企微 / 钉钉 增量零重复卡片推送"]
        O4["Pandas 趋势报表 + 静态响应式 HTML 看板"]
    end

    S1 & S2 & S3 --> D1 --> D2 --> L1 --> O1 & O2 & O3 & O4
    L1 -.-> L2
    L1 --> L3 --> O2
```

---

## 三、核心工程亮点（对标生产级 AI 业务工作流）

1. **确定性代码做骨架，大模型只干语义研判**：网络重试、乱码容错、三层去重（含中文 bi-gram 64 位 SimHash）、RRF 融合排序、跨源域名交叉验证全部用确定性 Python 实现，先漏斗筛出 Top-N 再调 LLM，源头压低 Token 成本与幻觉。
2. **边界化 Prompt + 优雅降级不崩流程**：`llm_router.py` 明确声明角色、步骤、S/A/B/C 边界、`SKIP` 退出条件与 JSON 长度校验；无论缺失 API Key、接口限流还是模型输出畸形，系统自动退回确定性规则评分，确保每日简报 100% 准时交付。
3. **RAG（查明细）+ LLM Wiki（读百科）双轨知识库**：每日自动将 S/A 级高价值情报增量编译进 `wiki/topics/*.md`、`wiki/notes/YYYY-MM-DD/*.md` 并重建人机共读的 `wiki/index.md`（直接兼容 Obsidian）；同时内置零依赖 BM25 检索，终端执行 `python -m omni_radar.cli ask "问题"` 即刻返回带出处链接的证据片段。
4. **飞书 / 企业微信 / 钉钉增量零重复推送**：通过数据库 `pushed` 标记保证同一条高价值信号只推一次，卡片底部自动附带当日健康心跳与预估人民币 Token 成本账单。
5. **开箱即用的可交接工程基建**：提供完整 [SOP.md](SOP.md)（部署步骤、5 类故障排查树、最小权限清单、Token 成本口径）、`Dockerfile` + `docker-compose.yml`（App + MySQL 8.0）、GitHub Actions 每日定时与 CI 评测门禁。

---

## 四、快速开始

### 1. 本地零依赖一键运行（Python 3.12+）

```bash
# 克隆仓库
git clone https://github.com/bulala20/omni-radar.git
cd omni-radar

# （可选）配置大模型 API Key / 飞书 Webhook / MySQL
cp .env.example .env

# 1）运行完整流水线（无 API Key 自动降级规则模式，零报错跑通）
python -m omni_radar.cli run --dry-run-notify

# 2）打开生成的静态仪表盘
# 浏览器直接打开 site/index.html

# 3）对沉淀的本地 LLM Wiki 执行 BM25 检索问答
python -m omni_radar.cli ask "Agent 工作流"

# 4）查看近期运行 72h 稳态与累计 Token 成本账单
python -m omni_radar.cli health
```

### 2. Docker 容器化部署（App + MySQL 8.0）

```bash
cp .env.example .env
# 在 .env 中填好 RADAR_API_KEY、FEISHU_WEBHOOK_URL 及强密码
docker compose up -d --build
```

### 3. Scrapy 采集适配器（应对无官方 RSS 站点）

```bash
pip install scrapy
scrapy runspider scrapy_adapter/game_news_spider.py -o data/scrapy_output.jsonl
```

---

## 五、质量保障与离线评测

每次修改必须同时通过**核心单元测试**与**黄金集离线评测（Golden Evals）**（已集成至 `.github/workflows/ci.yml`）：

```bash
# 1. 运行核心单元测试（GBK/坏XML容错、SimHash中文去重、RRF交叉验证、LLM降级、SQLite幂等推群、Wiki BM25）
python -m unittest discover -s tests -v

# 2. 运行离线评测门禁（校验高价值信号与低质噪音区分度）
python evals/run_eval.py
```

---

## 六、项目目录说明

```text
omni-radar/
├── omni_radar/            # 核心引擎（采集 / SimHash去重 / RRF排序 / 分层LLM / SQLite&MySQL / LLM Wiki / 群推送 / Pandas分析 / HTML看板 / CLI）
├── scrapy_adapter/        # Scrapy 采集适配器模板
├── evals/                 # 离线黄金评测集与回归门禁脚本
├── tests/                 # 自动化单元测试套件
├── site/                  # 自动生成的响应式静态仪表盘与每日归档快照
├── wiki/                  # 自动增量编译的 LLM Wiki 知识库（Obsidian 兼容）
├── data/reports/          # Pandas 趋势分析报表与信源有效率统计
├── SOP.md                 # 可直接交接的运维、故障排查、权限与成本口径手册
├── Dockerfile             # 容器镜像构建文件
└── docker-compose.yml     # App + MySQL 8.0 双服务编排
```

> 详细运维、异常恢复、权限边界与单日成本核算请直接查阅 👉 **[SOP.md](SOP.md)**。
