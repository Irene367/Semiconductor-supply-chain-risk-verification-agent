# 半导体供应链风险核查 Agent｜MVP SDD

| 项目 | 说明 |
| --- | --- |
| 版本 | v0.2 |
| 文档类型 | 软件设计说明（Software Design Document） |
| 实现主参考 | [AWS Capital Markets GraphRAG](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets) |
| 产品依据 | [MVP PRD v0.1](<./半导体供应链风险核查 Agent - MVP PRD.md>) |
| 交付对象 | 本地可运行的查询页、已审核数据快照、可复现的 A/B 离线测评 |
| 数据范围 | NVIDIA、AMD、高通各自 FY2025 Form 10-K 的 Item 1 与 Item 1A |

## 1. 架构与技术选型

| 层 | MVP 选型 | 职责 |
| --- | --- | --- |
| 前端 | React、TypeScript、Vite | 单页提问、结果表、证据展开、状态与重试 |
| 后端 | Python 3.12、FastAPI、Pydantic | 接口校验、查询编排、数据访问和响应模型 |
| 图谱 | Neo4j 5.26 Community、官方 Python 驱动 | 存储公司、代工方、年报、文本段落和带来源的披露关系 |
| 文本检索 | Python BM25、NumPy 精确余弦检索、本地 multilingual-e5-small | 在限定公司与财年的小规模语料内做关键词和向量检索，支持中文提问匹配英文证据 |
| 模型调用 | 可配置的 OpenAI 兼容聊天接口 | 将自然语言解析成查询结构，批量判定证据是否支持待核查主张 |
| 查询编排 | FastAPI 服务内的显式 Python 流程 | 固定三类业务路由，维护分支、超时、证据状态和工具调用摘要 |

### 1.1 AWS 参考实现映射

AWS 示例的主流程是读取图谱结构、查询 TigerGraph、调取 Bedrock Knowledge Base 的年报段落，再汇总关系和原文。本项目以这一流程为实现主线。代工关系由图谱发现，业务结论由所属年报的证据支持。 [AWS Agent 编排](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets/blob/main/tenkAnalyzerAgent/src/main.py#L532-L552)

| AWS 实现 | 本项目对应实现 | 工具返回 |
| --- | --- | --- |
| get_schema、get_graph_description | 内部 get_graph_scope，读取当前快照范围、关系类型、已支持的查询及可用实体 | 已审核的公司、财年、关系语义、路由参数 |
| query_graph 调用 TigerGraph 的 GSQL | 内部 query_graph，按已确认意图调用 Neo4j 固定参数化 Cypher | 候选关系、路径、公司与代工方 ID、披露范围、报告 ID、关联证据 ID |
| tenk_retrieve 调用 Bedrock Knowledge Base | 内部 retrieve_filing_passages，按公司和报告限定本地 BM25 与向量检索 | 排序后的年报片段、定位、报告 ID 和 SEC 链接 |
| 汇总图谱与年报结果 | 对每条候选执行证据核验，结构化输出逐公司结果 | 已支持的关系、待核查对象、风险影响、核验状态和逐条引用 |

工具签名由后端管理。query_graph 接收意图和已归一的实体 ID；retrieve_filing_passages 接收问题、报告范围和需要优先召回的证据 ID。两路结果按 snapshot_id、report_id 和 evidence_id 对齐。证据核验用于拦截跨公司、跨财年、跨产品或仅同词出现的错误归因。 [AWS 工具源码](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets/blob/main/tenkAnalyzerAgent/src/main.py#L108-L133) · [AWS 图查询源码](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets/blob/main/tenkAnalyzerAgent/src/main.py#L346-L381)

本地实现采用一个 FastAPI 服务和一个 Neo4j 实例。Neo4j 对应图查询能力，随快照加载的文本与向量索引对应年报知识库。Docker Compose 管理本地数据库，前后端分别使用 uv 和 npm。依赖版本与模型修订版在首次实现时锁定，随代码提交锁文件。

~~~mermaid
flowchart LR
    SEC[SEC 年报] --> Import[离线解析与人工复核]
    Import --> G[(Neo4j 证据图谱)]
    Import --> S[版本化向量与快照清单]
    U[研究员] --> UI[查询页]
    UI --> API[FastAPI]
    API --> Q[get_graph_scope 与查询计划]
    Q --> A[query_graph]
    A --> G
    A --> T[retrieve_filing_passages]
    S --> T
    T --> V[图谱关系与原文核验]
    V --> UI
    E[离线测评] --> Q
~~~

模块按职责组织。HTTP 接口调用查询服务；查询服务通过固定图查询和文本检索接口取得材料；证据核验模块只接收本次候选材料；展示层依据已核验结果填充结构化响应。

~~~text
backend/
  app/api/          HTTP 路由、请求及响应校验
  app/query/        实体归一、查询计划、编排、输出组装
  app/retrieval/    固定 Cypher、BM25、向量检索及融合
  app/evidence/     核验规则、证据读取
  app/models/       模型客户端和结构化输出适配
  app/ingest/       年报解析、人工复核文件校验、快照导入
  tests/            单元、集成与 API 约定测试
frontend/
  src/api/         API 类型与客户端
  src/features/    查询表单、结果对照表、证据面板
data/              快照清单、复核数据、派生检索文件
eval/              题集、评分、逐题结果和对照汇总
~~~

## 2. 数据模型与快照

图谱把代工关系保存为披露记录节点，使同一家公司与同一家代工厂之间可以保存多条有不同产品范围、报告来源的记录。影响披露用独立节点存储，便于分别核查供应关系和风险描述。

| 节点 | 关键字段 |
| --- | --- |
| Company | company_id、名称、ticker、aliases |
| Foundry | foundry_id、名称、aliases |
| Report | report_id、SEC accession、issuer_id、fiscal_year、period_end、source_url |
| Passage | passage_id、report_id、section_code、heading_path、paragraph_index、text、source_url、anchor（可空） |
| FoundryClaim | claim_id、company_id、foundry_id、report_id、scope_terms、scope_text、scope_status、review_status |
| RiskDisclosure | risk_id、company_id、report_id、foundry_id（可空）、risk_kind、condition_text、impact_text、scope_text、scope_terms、review_status |
| Snapshot | snapshot_id、清单、模型修订版、向量维数、索引摘要、状态 |

~~~text
(Company)-[:FILED]->(Report)-[:HAS_PASSAGE]->(Passage)
(Company)-[:DISCLOSED_FOUNDRY]->(FoundryClaim)-[:NAMES]->(Foundry)
(FoundryClaim)-[:IN_REPORT]->(Report)
(FoundryClaim)-[:SUPPORTED_BY]->(Passage)
(Company)-[:DISCLOSED_RISK]->(RiskDisclosure)-[:IN_REPORT]->(Report)
(RiskDisclosure)-[:SUPPORTED_BY]->(Passage)
(RiskDisclosure)-[:NAMES]->(Foundry)    原文点名时建立
~~~

所有读取按快照限定。节点有稳定的业务 ID 和全库唯一的 uid。uid 由 snapshot_id 和带类型前缀的业务 ID 组合。快照内所有连接指向该快照的节点。向量文件将 passage_id 与向量建立一一对应关系，清单记录文件摘要、模型修订版与维数。

### 导入与发布

参考 AWS 示例分别准备图数据和 10-K 知识库的做法，首版生成两套同版本工件。图谱工件来自人工复核的代工关系和风险披露；检索工件来自 PRD 指定的 SEC 年报段落。两者用同一组报告与段落 ID 关联，并在发布前共同校验。 [AWS 数据来源](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets#data-sources)

1. **固定来源。** 通过 PRD 指定的三份 EDGAR HTML 导入。清单保留 accession、财年、报告期截止日、URL、下载日期与原文摘要。
2. **分段。** 只解析 Item 1 和 Item 1A 正文，保留小标题、段落顺序与英文原文。重复目录项依据正文结构校验。每段记录可复核位置，原文过长时在分句处拆分证据片段，并保留父段落定位。
3. **复核。** 编辑 JSONL 审核公司别名、代工角色、适用范围、关系证据和风险证据。scope_status 取 specified 或 undisclosed。把“已审核”记录导入可查询快照。
4. **校验。** 验证报告完整性、别名歧义、ID 唯一性、同报告证据引用、向量覆盖和清单摘要。关系与风险记录各有至少一条同报告证据。对应正文中仅出现封测、存储采购等角色时，按实际角色保留文本，晶圆代工关系由经审核的独立记录决定。
5. **发布。** 先写入 staging 快照，通过校验后标记 ready。服务启动读取配置中指定的 ready 快照，并一次绑定图谱和向量文件。相同输入的重复导入应得到相同 ID 和计数；失败的 staging 快照可修复后重跑。已发布快照作为评测和回放的固定输入。

## 3. 查询、检索与证据核验

### 3.1 查询计划

请求包含问题正文。后端先归一空白、识别别名与财年，再用结构化解析补齐意图、公司、代工方、产品或制程、假设类型。实体 ID 由服务器在快照字典中解析；模型输出字段经 Pydantic 校验。可覆盖的明确输入也可用确定性规则解析。

| intent | 必要参数 | 可选参数 | 图查询 |
| --- | --- | --- | --- |
| company_foundries | 1 个公司 ID | 财年、代工方、产品或制程 | 取该公司经审核、带来源的代工披露 |
| shared_foundries | 2 个不同公司 ID | 财年、产品或制程 | 按代工方 ID 求交集，分别返回两家公司的记录 |
| foundry_exposure | 1 个代工方 ID | 财年、公司限定、产品或制程、产能或供应受限假设 | 从代工方反向取公司和披露记录，保留每条适用范围 |

财年缺省为各公司 FY2025。实体歧义或缺参数时返回一个补充问题。合法但无法覆盖的公司、财年或意图返回范围说明。一个请求仅执行一种已支持意图。实时事件在此流程中作为用户输入的假设，并随响应标识。

### 3.2 查询工具调用顺序

1. **get_graph_scope — 锁定范围。** 根据快照和解析出的公司、财年筛选报告。反查场景的搜索范围是首版覆盖的所有公司，图谱返回在该范围内有匹配披露的候选公司。
2. **query_graph — 发现关系。** 用静态、参数化 Cypher 执行对应查询，获得候选关系和审核证据编号。共同代工方查询为两家公司分别保留证据位置。对每个候选保留可重现的关系路径。
3. **retrieve_filing_passages — 找原文。** 在已限定的报告范围内对证据片段分别做 BM25 与精确余弦排序，再用 RRF 合并。中文查询也使用向量检索，关键词检索保留已解析实体的标准名和已知英文别名。按公司独立保留候选，图谱绑定的证据在同一公司的预算内优先纳入。同一段落去重。索引构建使用 E5 的 passage 前缀，问题使用 query 前缀，送入模型的片段遵守模型长度上限。证据卡读取存档原文。
4. **核验。** 按公司、报告、产品或制程范围对齐两路工具返回。先程序检查快照、报告、候选 ID 和来源绑定，再根据原文确认角色、产品或制程范围与风险条件。仅使用该请求内存在的证据 ID。缺少支持材料或范围不明时，输出待核查或本次资料未证实，保留已被证实的事实。
5. **组装。** 服务层依据核验结果生成对照表、关系路径和简短结论。引用编号、SEC 链接、型号范围与原文从服务端证据对象读取。用户假设、已披露关系、已披露影响有独立字段。

没有图谱候选时，可在已限定的报告范围内继续查原文。文本发现以“关系待核查”反馈，供后续人工复核；已核验的图谱路径、缺失的支持段落及技术查询失败均可从请求记录区分。

首版检索预算建议每家公司最多 12 个证据片段，由后端配置并记录进评测参数。预算不足以检查某个候选时将该候选计入未核验项，并返回部分完成。结果顺序固定为公司标准名、供应商标准名和稳定关系 ID，方便比较和回放。

### 3.3 证据判断规则

| 证据情形 | 输出规则 |
| --- | --- |
| 原文明确披露某公司使用特定晶圆代工方 | 输出该关系和原文披露的范围 |
| 原文只披露到供应商层级 | 保留供应商层级，明示细分产品或制程范围未披露 |
| 原文里的产品或制程与用户追问不一致 | 展示已核验的范围；用户限定标为本次资料未证实 |
| 同一代工方由两家公司分别披露 | 可标记共同代工方，两条关系独立附证据 |
| 假设场景存在已披露依赖 | 标记“列入核查”，同时保留“明确披露的代工关系” |
| 风险描述泛指代工厂或地区 | 按泛化范围展示为背景；只有主体、代工方、范围和条件均匹配的原文才能支持该供应商的具体影响 |
| 证据冲突或缺漏 | 保留原文片段并标记待核查；缺少支持的影响字段标为本次资料未证实 |

## 4. API 与前端约定

统一使用 JSON 和 UTF-8。同步查询返回 request_id 与 snapshot_id。前端通过 request_id 显示本次结果，用户重新提交时取消旧请求并忽略晚到响应。请求处理每次从当前问题和快照建立上下文。

| API | 输入 | 返回 |
| --- | --- | --- |
| GET /api/v1/coverage | 无 | 快照状态、支持的公司、代工风险场景、财年及三条示例 |
| POST /api/v1/queries | question，去首尾空白后 1–800 字符 | 查询状态、解析范围、结论、结果行、证据引用和问题说明 |
| GET /api/v1/evidence/{evidence_id} | evidence_id、snapshot_id | 公司、财年、报告期截止日、章节、定位、英文原文和 SEC 链接 |

### 查询响应字段

| 字段 | 约定 |
| --- | --- |
| request_id、snapshot_id | 所有查询响应携带。日志和离线评测使用同样标识 |
| status | ok、partial、needs_clarification、out_of_scope、insufficient_evidence |
| intent、scope | 解析成功时返回查询类型与确认范围。尚不能确认时允许为空，待补条件由 message 提供 |
| summary | 服务端由已核验事实和状态汇总的一段短文字 |
| rows | 公司、代工方、披露范围、关系状态、核查状态、影响状态和证据引用 |
| unresolved | 暂未核验的对象及原因。完整成功时为空数组 |
| message | 面向用户的范围提示、补充问题或证据不足说明，可为空 |

每个结果行至少含 company_id、foundry_id、scope_text、relationship_status、review_status、impact 和 relationship_evidence_ids。肯定性关系必须有至少一个有效证据编号。review_status 区分 follow_up 与 not_requested；impact.status 区分 disclosed、not_verified 与 not_requested。disclosed 时 impact 必须包含影响摘要和独立的 evidence_ids。共同代工方结果以同一 foundry_id 聚合，保留两家公司各自的关系和证据。

HTTP 200 表示一次产品请求已处理，具体状态由 status 表示。空白或非法请求返回 422；证据 ID 和快照不匹配返回 404；依赖不可用且没有已核验结果时返回 503；意外内部错误返回 500。非 2xx 响应使用 request_id、error.code、error.message、error.retryable。页面按状态决定展示补充信息、证据不足提示或重试。

### 响应示例

下面的证据编号用于说明接口结构。实际编号由入库流程生成。

~~~json
{
  "request_id": "req-demo-01",
  "snapshot_id": "fy2025-v01",
  "status": "ok",
  "intent": "foundry_exposure",
  "scope": {"foundry_id": "tsmc", "fiscal_year": 2025, "hypothesis": "capacity_constraint"},
  "summary": "AMD 披露了对台积电的晶圆代工依赖，列入核查。",
  "rows": [{
    "company_id": "amd",
    "foundry_id": "tsmc",
    "scope_text": "7 纳米及以下微处理器和 GPU 产品的晶圆",
    "relationship_status": "disclosed",
    "review_status": "follow_up",
    "relationship_evidence_ids": ["ev-demo-01"],
    "impact": {"status": "not_verified", "summary": null, "evidence_ids": []}
  }],
  "unresolved": [],
  "message": null
}
~~~

响应状态描述查询是否完成，影响字段描述证据结论。两者独立，例如已完成的查询仍可能没有足以证实事件影响的材料。无肯定性关系的对象放在 unresolved，其元素包含目标公司或供应商以及缺证据、范围待核查或技术失败的原因。

## 5. 异常、运行配置与开发约定

| 情况 | 后端策略 | 页面结果 |
| --- | --- | --- |
| 查询字段缺失或别名对应多个实体 | 保留已解析条件，返回一个待补项 | 待补充，保留原问题 |
| 图谱或文本检索局部失败 | 按公司记录失败范围，返回已核验行和未核验项 | 部分完成，可重试原问题 |
| 模型响应异常或超时 | 对可识别的输入使用确定性解析。证据核验失败时仅输出具备可验证证据的事实 | 部分完成或服务暂不可用 |
| 证据不足 | 保留已验证范围，按业务状态返回 | 解释具体缺失字段或证据 |
| 外部 SEC 链接暂不可达 | 从快照返回已发布证据片段及定位 | 仍可展开证据卡 |
| 快照校验失败 | 阻止加载相应快照，返回 SNAPSHOT_NOT_READY | 显示数据暂不可用 |

- **运行配置** — 使用 ACTIVE_SNAPSHOT_ID、NEO4J_URI、NEO4J_DATABASE、NEO4J_USER、NEO4J_PASSWORD、LLM_BASE_URL、LLM_MODEL、LLM_API_KEY 和 EMBEDDING_MODEL_REVISION。仓库提供 .env.example；本机密钥存入环境变量。前端通过本地代理访问 API。
- **环境与启动** — Python 3.12、Node.js 22.12 或更高兼容版本、Docker Compose。启动顺序为 Neo4j、导入并校验快照、API、前端；模型及向量缓存准备完毕后，查询服务才进入就绪状态。
- **超时** — 暂定单次查询总预算 45 秒、数据库查询 5 秒、单次模型请求 15 秒。瞬时网络失败允许在剩余预算内重试一次。预算值可配置并纳入评测记录。
- **查询与数据边界** — 使用固定读查询和参数绑定。输入及引用材料作为数据传入模型。回答仅引用本次快照中经过核验的证据对象。界面以纯文本呈现引用，原文跳转使用已入库的 SEC 链接。
- **日志** — 记录请求 ID、快照 ID、选定路由、工具名称和调用顺序、处理状态、候选关系 ID、各公司召回的段落 ID、最终引用 ID、阶段耗时及错误码。测评输出可按请求 ID 对照“图谱找到了谁、年报支持了什么”。
- **工程约定** — 业务逻辑放服务层，API 做输入输出校验，Cypher 和模型客户端集中管理。公开接口使用有类型的模型；前端按响应状态处理页面。快照清单、模型配置和评测结果需要可追溯，修改 API 或数据结构时同步维护接口文档及相应用例。

## 6. 测试与评测

### 工程测试

| 层 | 必测用例 |
| --- | --- |
| 导入 | 重复导入计数不变；缺章节、悬空引用或快照与向量维数不匹配时阻止发布 |
| 查询计划 | 台积电与 TSMC 归一；公司重名待确认；同公司输入比较校验；FY2024 返回范围说明 |
| 图关系与证据 | 单公司、共同代工、反查各有正常用例；共同代工为两家公司分别保留证据；封测段落不进入已确认代工结果 |
| 核验 | 三星与 AMD 的可编程逻辑器件证据支持对应范围；追问 GPU 时相应关系显示未证实。泛化风险保留原适用条件 |
| API 与页面 | 成功、待补充、范围外、证据不足、部分完成和 503；点击引用定位正确；晚到响应不覆盖新查询 |
| Demo | 台积电供应受限假设由提问走到对照表和原文；请求记录能看到先执行 query_graph，再执行 retrieve_filing_passages；逐家核对依赖披露、待核查状态和有证据的影响 |
| 双路检索 | 图谱有一条候选但原文缺失或范围不一致时，该候选显示待核查；报告财年错配时证据核验失败；每条肯定性结果均有同公司、同报告的有效原文 |

### A/B 对照

- **A 文本 RAG** — 用关键词和向量对同一批段落检索，输出待核验的关系与影响。
- **B GraphRAG** — 同样的文本检索加上已复核图谱的候选发现与证据关系约束。
- 两组共享输入快照、意图解析、模型配置、每公司证据预算、原文核验规则和输出格式。A 的候选只使用文本与共享元数据；人工标注的标准答案与可接受证据来自评测题目，供评分读取。B 的增益解释为已复核关系图谱加入检索与核验后的整体效果。
- 30 道题按 PRD 建议分为 8 道单公司、8 道共同代工、8 道反查、6 道证据不足或范围边界。题集和模型配置冻结后运行。同一题的两组输出保存在并列记录中。
- **评分** — 公司找全率按题计算后报告平均值，并记录额外召回的公司。关系与引用正确率汇总肯定性关系行，逐行核对公司、代工方、财年、范围和证据。证据不足识别率核对该类题是否补充条件或正确暂缓。分母为零的指标标为不适用，并保留该题的状态和覆盖情况。
- **产物** — 逐题 JSONL、指标汇总及错例分析。记录快照、应用版本、模型参数、证据预算和用时。失败项归因到范围解析、关系召回、原文检索、核验或展示。

## 7. 开发顺序与完成检查

1. **数据快照。** 三份年报可解析，审核关系及证据可入库，重复导入一致。
2. **查询服务。** 先跑通一条“台积电反查 → 按报告取原文 → 对照表”的端到端用例。验证 get_graph_scope、query_graph 与 retrieve_filing_passages 的输入输出后，再复用工具扩展到单公司及两家公司对比。
3. **页面联调。** 查询、对照表、证据展开和异常状态按 PRD 串通。
4. **测评交付。** 冻结 30 道题，复跑两组方案，汇总结果并保留至少一个错例复盘。

合入前检查 API 契约、快照版本、引用完整性和端到端用例；交付时附启动步骤、快照导入方法及评测复跑方式。功能验收与评测完成后，沿台积电供应受限这一条 Demo 路径从提问复核到原文。

## 8. 技术参考

- [Neo4j 约束](https://neo4j.com/docs/cypher-manual/5/constraints/) · [参数化查询](https://neo4j.com/docs/python-manual/current/query-simple/#query-parameters)
- [FastAPI 响应模型](https://fastapi.tiangolo.com/tutorial/response-model/) · [Vite 运行要求](https://vite.dev/guide/)
- [Multilingual E5 模型卡](https://huggingface.co/intfloat/multilingual-e5-small)
- [AWS Capital Markets GraphRAG](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets) · [Agent 工具与调用流程](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets/blob/main/tenkAnalyzerAgent/src/main.py) · [交互测试 Notebook](https://github.com/aws-samples/sample-agentic-graphrag-capital-markets/blob/main/test_agent.ipynb)
