# 本地运行与验证

请从完整仓库运行，Web 服务依赖同级的 `src/`。Node.js 20+，Python 3.10+，PDF 使用 Poppler。Ubuntu 可安装 `poppler-utils`，macOS 可安装 `poppler`，Windows 请将包含 `pdftotext.exe` 的目录加入 PATH。默认尝试 python3 和 python，也可在 web/.env 里将 PYTHON 设成解释器绝对路径。

```sh
cd web
npm ci
npm start
```

[首页](http://127.0.0.1:3000/) · [健康检查](http://127.0.0.1:3000/api/health) · [晨会](http://127.0.0.1:3000/landing.html)

## 材料格式

同一股票使用同一代码和一致的机构名。使用实际发布日，避免拿报告期末日期代替发布日。首次导入先检查证据库，再用于论点跟踪。

```text
预计2026年归母净利润12亿元。2026E EPS 1.50元。
财年                  2025A    2026E    2027E
归母净利润(百万元)       950     1200     1450
EPS(元/股)              1.18     1.50     1.81
```

披露材料可使用「2026年归母净利润11.2亿元。」。年报和预测分开导入，表头与数值列数必须一致。表格保留标题行和数据行。仅明确的归母口径参与归母净利润分析。缺少日期的旧材料不参与时点计算。旧版无日期主题可通过不指定 asof 的问答检索。新工作台只读取通过编译登记的来源，原始内容指纹异常会排除并提示。

## 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| POST | /api/example | 写入独立历史案例，不拉取外部报告 |
| POST | /api/ingest-text | JSON 包含 topic_slug、kind、report_date、title、company、text，券商材料需 broker，可选 source 链接 |
| POST | /api/upload | 使用 multipart，字段 pdf 代替 text，最多 10 MB |
| POST | /api/ingest-url | 字段 url 代替 text，接受直接返回的 UTF-8 网页或纯文本，拒绝跳转 |
| GET | /api/research/company-600519?asof=2026-04-17 | 获取研究摘要、修订、预测、分解、触发条件及证据 |
| GET | /api/research/:topic/source/:id | 用材料内容哈希回查本地正文 |
| POST | /api/query | question、topic_slug、可选 asof 和 rerank，分析结果与引文分开返回 |
| POST | /api/research/:topic/rules | claim、counter、next、year 字符串、key、op（小于或大于）、数值 limit 和 due |
| GET | /api/result/:id | 当次编译审计结果，按实际执行项目列示 |
| GET | /api/audit/log | 本地合规规则触发记录 |

kind 取 broker、filing 或 note。公司主题格式为 company- 加六位代码。归档论文和编译索引位于项目根目录 topics/，审计日志在 logs/，上传结果在 web/results/。同一主题的写入在单个 Node 进程中排队。请勿启动多个写入同一数据目录的服务。

## 模型与隐私

不配置密钥即可使用工作台。可将 .env.example 复制为 .env，填入自己可用的 OpenAI 兼容服务地址、模型名与密钥。在新版问答里勾选模型重排会发送问题与至多 24 条候选片段，返回值仅接受候选编号，调用失败则回到本地检索。数字由本地函数计算。旧版单股简报仍可使用既有模型综合流程，处理保密资料时请勿配置外部密钥。

PDF 使用临时文件提取文本。若合规门替换了敏感字段，原始二进制不归档，只保留处理后的文本。规则不能涵盖所有敏感信息。哈希与页内匹配说明材料和摘录的关系，无法证明来源真实性或经济判断。输入的 source 仅标注出处，页面不会自行访问链接。不要把无登录保护的服务直接暴露到公网。

## 验证

```sh
# web/，需 Poppler。新测试在临时副本里生成两份独立 PDF，依次上传并检查正文。
npm test
# 回到仓库根目录，使用隔离的 Python 环境
cd ..
python -m pip install pytest
PYTHONPATH=src python -m pytest -q src/tests
```

研究测试覆盖同日冲突、预测截止日、单位、同比与金额分离、表格页码、并发保存、重复材料、篡改排除、论点触发和历史样本。无须私有 PDF 或在线模型。
