# 半导体供应链风险核查 Agent

首个可运行切片聚焦一条查询：**如果台积电晶圆供应受限，NVIDIA、AMD、高通里哪些值得进一步核查？**

入口按 SDD v0.2 的 AWS 双路检索设计工作。先从图谱反查候选公司，再逐家限定年报检索范围，最后核验引用、输出对照结果。返回的 trace 记录工具顺序和证据 ID。

## 数据与输出

- [NVIDIA FY2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm)
- [AMD FY2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/2488/000000248826000018/amd-20251227.htm)
- [Qualcomm FY2025 Form 10-K](https://www.sec.gov/Archives/edgar/data/804328/000080432825000085/qcom-20250928.htm)

v2 快照收录上述三份年报的 12 条审核证据。每条含英文短引文、审核摘要和可定位的 SEC 链接。晶圆代工、风险、封测和存储相关段落有各自的证据类型。高通的存储段落是产品规格证据，供误判测试。段落索引范围见 [数据快照](./data/snapshot.json)。

AMD 的具名条件性披露可进入影响栏。NVIDIA 和高通的未具名风险列为背景。假设保留在当次查询范围内。

## 本地快速验证

Python 3.12 推荐。离线演示使用内存关系图与 BM25＋TF-IDF 向量，仅需 Python 标准库。它与 Neo4j 模式共用同一份经审核的关系、证据快照和核验服务。

~~~powershell
python -m unittest discover -s tests -v
python -m backend.app.cli query --graph memory --embedding tfidf
~~~

[带引用的演示结果](./examples/tsmc-result.md) 和 [原始 JSON](./examples/tsmc-result.json) 来自 v2 快照的 CLI 实测。结果中分别记录关系引用、影响引用、一般风险背景以及已排除的证据 ID。

运行首轮人工标注题可使用 python -m eval.run。[人工标注题](./eval/cases.json) · [回归报告](./eval/report.md) · [逐题输出](./eval/results.json)

## Neo4j 模式

1. 安装 Python 3.12 和 Docker Compose。使用项目目录内的 .env.example 作为模板，设置本地数据库密码。CLI 与 API 从进程环境读取配置。
2. 启动 Neo4j，导入已审核快照，执行查询。

~~~powershell
python -m pip install -r requirements.lock.txt
$env:NEO4J_PASSWORD = 'your-local-password'
docker compose up -d
python -m backend.app.cli seed
python -m backend.app.cli query --graph neo4j --embedding tfidf
~~~

配置默认使用 bolt://127.0.0.1:7687、neo4j 数据库和 neo4j 用户。使用已有 Neo4j 实例时，按 .env.example 提供连接参数。可用 requirements-model.txt 安装 E5 依赖，再把 --embedding 改成 e5；第一次加载模型需要本地模型缓存或可用的下载连接。


## Neo4j＋E5 联调复跑

采用 CPU ONNX 方案时，从 [E5 官方 ONNX 文件页](https://huggingface.co/intfloat/multilingual-e5-small/tree/main/onnx) 下载 `model_qint8_avx512_vnni.onnx` 与 `tokenizer.json` 到同一个本地目录。复跑报告记录模型与分词器的 SHA-256。模型权重存放在运行目录。

~~~powershell
python -m pip install -r requirements-e5-onnx.txt
$env:NEO4J_PASSWORD = 'your-local-password'
$env:E5_ONNX_DIR = 'C:\path\to\e5'
docker compose up -d
python -m backend.app.cli seed
python -m eval.compare_backends
~~~

接入已经启动的 Neo4j 时，可通过 `NEO4J_URI`、`NEO4J_USER`、`NEO4J_DATABASE` 配置连接。联调脚本使用原有 12 题，重跑内存图谱＋TF-IDF、Neo4j＋TF-IDF 与 Neo4j＋E5，逐题核对结论、最终引用和检索排序。

[联调报告](./eval/neo4j-e5-report.md) · [完整实测与差异 JSON](./eval/neo4j-e5-results.json)

## FastAPI 查询入口

~~~powershell
$env:GRAPH_BACKEND = 'memory'
$env:EMBEDDING_BACKEND = 'tfidf'
python -m uvicorn backend.app.api:app --host 127.0.0.1 --port 8000
~~~

打开 http://127.0.0.1:8000/docs 进行试查。提供 GET /api/v1/coverage、POST /api/v1/queries 和 GET /api/v1/evidence/{evidence_id}。使用 Neo4j 时先导入快照，再把 GRAPH_BACKEND 设为 neo4j。首条链路提供 CLI 与 API 两个入口。
