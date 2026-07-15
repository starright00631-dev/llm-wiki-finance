# ICM Marcus — 晨会简报与研报审计系统

> ICM-Marcus pretotype — upload broker PDF, get cited answer with 12-gate audit.

## 是什么

ICM Marcus 是一个面向金融分析师的晨会简报与研报审计系统。它把券商研报 PDF 摄入到 LLM-Wiki 知识库，通过 12 门机械审计 + 4 遍深度审计，生成**可溯源**的投研结论——每一个数字、每一个判断都能追回到原始研报的原文。

## 核心能力

- **晨会简报（Morning Brief）** — 分析师每日首页，聚合覆盖列表、24 小时判决变更、未解矛盾
- **研报摄入（PDF / URL / 文本）** — 12 门审计 + ComplianceGate 合规门，拦截 PII 与内幕信息
- **投研问答** — 基于已编译知识库的 RAG 查询，答案附带原文引用与置信度
- **跨券商比较** — 同一标的多券商观点对比，自动识别矛盾
- **审计日志** — 公开 `/api/audit/log` 端点，每一次拦截可追溯

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Node.js (Koa 2.15) — 原生 Koa，无 Express 包装 |
| 管线 | Python 3 (stdlib + 本地 src/) — PDF 提取 + 正则解析 + 审计门 |
| LLM | GLM-4-Flash (via NVIDIA integrate endpoint) |
| 前端 | 原生 HTML/CSS/JS — 编辑式 × Swiss Grid 设计系统 |
| 检索 | BM25F 段落检索 + 来源溯源 |

## 快速开始

```bash
# 1. 进入 web 目录
cd web

# 2. 安装依赖
npm install

# 3. 配置环境变量
cp .env.example .env
# 编辑 .env 填入 LLM_API_KEY

# 4. 启动
npm start
# 打开 http://localhost:3000/landing.html
```

## 项目结构

```
web/
├── server.js            # Koa 后端 — 36 个 API 路由
├── run_pipeline.py      # Python 管线 — PDF → 提取 → 审计 → 编译
├── public/              # 9 个 HTML 页面 + 静态资源
│   ├── landing.html     # 晨会简报首页
│   ├── upload.html      # 研报摄入
│   ├── query.html       # 投研问答
│   ├── wiki.html        # 知识库浏览
│   ├── compare.html     # 跨券商比较
│   └── ...
└── src/                 # Python 审计模块
    ├── pipeline/        # ComplianceGate, egress_gate
    └── audit_mechanical/  # 12 门机械审计
```

## 反幻觉设计

本项目的核心差异化是**反幻觉**——不是"能生成答案"，而是"能证明答案的每个字来自哪里"。

- **Gate G1（No-URL-No-Claim）** — 没有来源 URL 的断言直接拒绝
- **Gate G3（Anti-Hallucination）** — 摘要中禁止出现数字（数字必须来自原文表格）
- **Gate G7（Byte-Found Check）** — 引用必须在原文中字节级匹配
- **ComplianceGate** — PII 拦截 + 内幕信息过滤
- **4-Pass Audit** — supported / weakened / contradicted / unresolved 判决

## 部署

参见 `render.yaml`（Render 一键部署）或 `scripts/bootstrap-git.ps1`（GitHub 初始化）。

## License

MIT
