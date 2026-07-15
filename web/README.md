# ICM Marcus — Web Pretotype

上传券商研报 PDF，获取带 12 重机械审计的引用答案。

## 快速开始

### 前置条件

1. **Node.js** 18+ (for backend)
2. **Python** 3.10+ (for pipeline)
3. **pdftotext** (for PDF text extraction)
   - macOS: `brew install poppler`
   - Ubuntu: `apt-get install poppler-utils`
   - Windows: 下载 poppler 并添加到 PATH

### 安装

```bash
cd web
npm install
```

### 生成示例数据

```bash
# 使用已有的 raw/papers/ 数据预生成示例结果
node seed_demo.js
```

### 启动服务

```bash
npm start
# 或
node server.js
```

服务启动后访问 http://localhost:3000

### 运行测试

```bash
npm test
# 或
node test_integration.js
```

## 使用流程

1. 访问 http://localhost:3000 — 上传表单
2. 选择一份券商研报 PDF（最大 10MB）
3. 输入问题（如"目标价是多少？"）
4. 点击"提交分析"
5. 等待 30-90 秒（12 重审计运行中）
6. 查看带引用的答案和审计报告
7. 复制链接分享给他人

## 架构

```
web/
├── server.js              # Koa 后端服务
├── storage.js             # 本地文件存储
├── rate_limiter.js        # IP 限流
├── cli_wrapper.js         # (可选) Node CLI 包装
├── run_pipeline.py        # Python 管道入口
├── run_pipeline_demo.py   # Python 管道（示例模式）
├── seed_demo.js           # 示例数据生成
├── test_integration.js    # 集成测试
├── uploads/               # 上传的 PDF（自动创建）
├── results/               # 分析结果（自动创建）
└── public/
    ├── landing.html       # 落地页
    ├── index.html         # 上传表单
    ├── viewer.html        # 结果查看
    ├── viewer.js          # 结果查看逻辑
    ├── demo.html          # 示例列表
    └── styles.css         # 共享样式
```

## 12 重机械审计

| 门控 | 名称 | 检查内容 |
|------|------|----------|
| G1 | PDF SHA256 | PDF 二进制哈希验证 |
| G2 | 页面引用 | 引用文字在 PDF 指定页面可定位 |
| G3 | 数字覆盖 | wiki 正文中每个数字在引用中出现 |
| G4 | 无占位符 | CJK 感知的占位符检测 |
| G5 | 跨源数字 | wiki 数字在引用的 raw 文件中可找到 |
| G6 | 证伪量化 | 证伪条件含数字阈值 |
| G7 | 引用闭环 | 引用字符串长度≥20且修改时间早于查询 |
| G8 | 来源防洗 | wiki origin 与 raw origin 一致 |
| G9 | 答案锚定 | 答案数字在引用 wiki 文件中可找到 |
| G10 | 日志哈希 | 日志条目哈希与文件一致 |
| G11 | URL 状态 | source_url 返回 HTTP 200 |
| G13 | 来源域名 | origin 标签与 source_url 域名匹配 |

## 限制

- 本原型为本地部署，不涉及云服务
- "提取关键信息"步骤为模板化（非 LLM），Phase 2 将接入真实 LLM
- 无用户认证，IP 限流（10次/小时）
- PDF 上传后保存在本地，7 天后应手动清理

## ⚠️ 非投资建议

本工具仅提供基于公开研报的信息整理与溯源，不构成任何投资建议。
