# Transform Agent 容器部署

翻译质量问题统一记录在 [transform_checklist](transform_checklist.md)，每项采用“问题 + 一个直观示例”的简短格式。后续翻译与质量修复按该清单核对；项目协作约定见 [AGENTS.md](AGENTS.md)。任务核对报告保存到 `output/checks/<任务ID>.md`。清单不会直接被 Worker 读取，自动规避需要落实到代码、提示词及回归测试。

## 质量清单、优化项与 RAG 的作用

- [transform_checklist.md](transform_checklist.md)：翻译质量规则与反例，用于人工复核并反哺提示词、校验和测试；Worker 不会自动读取。
- [待优化事项.md](待优化事项.md)：机制、性能、可靠性和体验问题的排期池，按 P0/P1/P2 管理，逐项写验收标准。
- RAG：知识文档解析切块后写入 Milvus；翻译时按产品、版本、市场、目标语言过滤，混合召回并精排，分数 ≥0.85 才取 top1 注入提示词，只用于术语和语境、不复制参考，引用可追溯。参考译文不参与生成，只用于翻后评估。

后端已实现 FastAPI 入口、登录与会话、项目、文本及段落翻译、译文版本与批准、翻译记忆、术语库、知识文档上传检索、文档导入及双语 TXT 导出。Docker Compose 启动 PostgreSQL 16、Redis 7、Milvus 及本地 BGE-M3/reranker 服务；PostgreSQL 保存业务数据，Milvus 保存 RAG 向量索引。

前端提供 PDF 上传、源语言选择、多目标语言任务、原文/译文对照及译文下载。PDF 翻译由独立 Worker 使用数据库持久化队列执行，逐页保存进度；Redis 作为基础服务保留，PDF 任务队列不依赖 Redis。

## 启动基础服务

在本目录执行：

```sh
cp .env.example .env
# 编辑 .env，设置至少 12 位的 BOOTSTRAP_PASSWORD，并修改数据库密码及 DATABASE_URL。
docker compose up -d --build
docker compose ps
```

所有映射端口默认仅监听本机。数据库、Redis 和上传文件分别使用命名卷持久化；`docker compose down` 保留数据，`docker compose down -v` 会删除数据。

如果已有 `.env`，请保留现有配置，不要覆盖。首次实现时已在本机生成随机数据库密码和管理员密码，保存在 `.env` 中。

`.env` 是本地开发配置。首次启动的管理员邮箱由 `BOOTSTRAP_EMAIL` 设置，密码由 `BOOTSTRAP_PASSWORD` 设置，至少 12 位；已有管理员不会因修改环境变量而自动重置密码。修改 `POSTGRES_PASSWORD` 时须同步修改 `DATABASE_URL`，其中的密码需要 URL 编码。已有数据库卷的密码不会随环境变量自动修改。

后端健康检查：http://localhost:8000/api/health；接口文档：http://localhost:8000/docs。先通过 `/api/auth/login` 登录，后续请求携带会话 Cookie。默认 `MODEL_PROVIDER=demo`，仅内置少量演示例句；启用真实翻译需要设置模型供应商、地址、密钥及模型名称。演示候选不能直接批准进入翻译记忆。

## 前后端与 Worker

默认启动 PostgreSQL、Redis、`transformer_load`（API）、三个 Worker 及 `transformer_web`（Next.js 前端）。不需要额外 profile。三个 Worker 共用后端镜像、数据库与数据卷，每个进程同一时刻执行一个作业：

| 服务 | `WORKER_KINDS` | 职责 |
| --- | --- | --- |
| `transformer_worker` | `pdf_translation` | PDF 翻译 |
| `transformer_eval_worker` | `manual_evaluation,semantic_sampling` | 人工对比评估与后台抽检，抽检最后领取 |
| `transformer_rag_worker` | `rag_index_batch` | 知识库索引批次 |

直接启动 `python -m app.worker` 时必须设置 `WORKER_KINDS`；空值或未知类型会拒绝启动。三个池独立领取，不需要互相等待整个作业结束；它们仍共享模型和硬件容量。已经开始的抽检仍会占用评估池，评估页级恢复、抽检让出、公平调度及跨进程模型准入属于后续阶段。

```sh
docker compose up -d --build
docker compose logs -f transformer_load transformer_worker transformer_eval_worker transformer_rag_worker transformer_web
```

已有环境的切换需单独安排，本次代码更新不会自动切换运行服务：

1. 备份数据库、输出卷与旧 Compose，记录旧镜像标识、作业状态以及本次为切换而暂停的任务；保留任务 ID。
2. 翻译和索引通过现有接口安全暂停，当前评估等待完成；确认旧进程不再执行作业后停止旧 Worker。
3. 构建并验证后端镜像，先更新 API 并等待健康。启动迁移会幂等补建 `job_queue_schedule`、`job_lease_schedule`，保留原索引，不改变 Job 字段。当前本机数据库尚缺 v121 去重逻辑所需的 `knowledge_documents.content_sha256`（2026-12-02 只读核验）；此次更新 API 还会执行该已有版本的补列、唯一索引和历史哈希回填，因此必须先备份，并确认这项待部署迁移一并落地。只更新新 Worker 而不补齐依赖字段，会导致索引路径不兼容。
4. API 健康后启动三个 Worker；仅恢复为本次切换暂停的任务，保留用户原有暂停状态。
5. 验证三个池均能领取对应任务，检查暂停/恢复、重试及下载。结构化 `worker_event` 日志提供池、任务类型、尝试次数、领取等待毫秒、租约接管、执行耗时及最终状态，不包含正文或租约 token。
6. 回滚时先停止三个新 Worker，确认进程退出，再恢复旧镜像和旧 Compose；新增索引可保留。禁止在旧全类型消费者仍运行时直接叠加新消费者。

代码验收使用隔离 SQLite 回归及独立 PostgreSQL 集成测试。后者通过 `TRANSFORM_WORKER_TEST_POSTGRES_URL` 指向一次性测试实例，每例创建并清理随机 schema；不要填写业务数据库地址。测试会覆盖跳过锁行、多消费者唯一领取、过期接管、旧租约拒写、父任务行锁合并和三进程同时执行。模型请求由测试桩替代；生产模型延迟和资源峰值仍需部署后单独验收。

若首次构建下载依赖较慢，可通过可选构建参数使用镜像源；不传参数时仍使用官方源：

```sh
docker compose build \
  --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ \
  --build-arg NPM_REGISTRY=https://registry.npmmirror.com
docker compose up -d --no-build
```

Worker 复用本地构建的后端镜像，不会尝试从公共仓库拉取 `transformer_load`；首次启动前需完成后端构建。

前端服务、容器和镜像名为 `transformer_web`，后端为 `transformer_load`（镜像标签均为 `latest`）。默认前端地址为 http://localhost:3000，API 地址为 http://localhost:8000。前端 `/api/*` 请求通过 Next.js 转发到 `http://transformer_load:8000`，该地址在镜像构建时写入重写配置。

上传文件和生成的 PDF 保存在 `backend_data` 卷的 `/app/data/files`，API 和 Worker 共用该卷。原 PDF 保持不变。当前没有配置 S3。

### RAG 原始资料本地存储

RAG 知识文档原件和解析图片默认保存在宿主机 `/Users/wubiao/Desktop/agent/transform_rag_source`，API 与 Worker 共用该目录；向量及文本块仍保存在 Milvus。可通过本机 `.env` 的 `RAG_SOURCE_HOST_DIR` 更改资料目录。翻译任务上传的 PDF 仍使用原有 `backend_data` 卷。阿里云 OSS 接入因容器到 OSS TLS 握手超时暂列待优化；不要仅为排障将含敏感资料的 Bucket 设为公共读。后续完成网络验证后再切换 `RAG_STORAGE_BACKEND=oss`。

### RAG 检索评测集

当前本地检索规则：稠密/稀疏分数分别按本次候选做 min-max 归一化，以 4:6 加权粗排；reranker 只处理前 3 条，最低归一分暂定 0.85，最终接口仍只返回 top1。每阶段保留打分依据。该新配置已构建并加载到本机 API/Worker 容器，3 条只读冒烟查询验证了排序与 0.85 门槛；80 条新配置评测未执行，旧版回放指标只适用于当时 RRF 配置。

首轮 80 条检索评测集位于 [`data/evaluation_sets/rag-retrieval-v1.json`](data/evaluation_sets/rag-retrieval-v1.json)，结构定义见 [`data/evaluation_sets/rag-retrieval-v1.schema.json`](data/evaluation_sets/rag-retrieval-v1.schema.json)，范围、评分方法及证据状态说明见 [`data/evaluation_sets/rag-retrieval-v1.md`](data/evaluation_sets/rag-retrieval-v1.md)。包含 60 条期望命中样例（术语/概念、操作、安全警示、表格/参数各 15 条）和 20 条车型/版本/市场/语言冲突无命中挑战，仅覆盖当前已索引的 B30X_E12 混动与 N50as_E02 纯电两份巴西葡萄牙语手册。

评测集记录 PDF 物理页及创建时证据状态。2026-11-24 已完成 80 条只读首轮回放：按冻结页码重合计算，正例 @1/@5/@10 为 39/60、49/60、54/60，页级 MRR 为 0.735；20 条冲突负例均由适用范围硬过滤排除。该指标尚未经过人工相关性裁定，不代表正式 Recall@k、RAG 阶段 6 或翻译收益验收。逐条 top-10/RRF top-30、过滤元数据、耗时和复核项见 [`首轮回放报告`](output/checks/rag-retrieval-v1-replay-20261124.md) 与 [原始结果](output/checks/rag-retrieval-v1-replay-20261124.json)；v1 作为历史冻结版本保留；人工复核后形成的独立修订版见下方 v2 说明。

2026-11-25 已完成 60 条正例的 PDF 原文核对，并另建 [`rag-retrieval-v2.json`](data/evaluation_sets/rag-retrieval-v2.json) 与[修订说明](data/evaluation_sets/rag-retrieval-v2.md)：仅修订 9 条查询、支持页和章节路径标注，v1 保持冻结。v2 尚未运行检索或模型评测；不重跑 v1 的 80 条旧评测，亦不据旧 RRF 排序评价当前规则。

## 本地 Ollama 翻译

先在本机运行 Ollama，确认模型可用：

```sh
ollama pull qwen3.5:4b
curl http://127.0.0.1:11434/api/tags
```

在已有 `.env` 中设置以下项目，保留其他密码配置：

```dotenv
MODEL_PROVIDER=ollama
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=qwen3.5:4b
MODEL_TIMEOUT=300
```

Docker Desktop 中通过 `host.docker.internal` 访问宿主机 Ollama；直接在宿主机启动后端时将地址改为 `http://127.0.0.1:11434`。本地 Ollama 适配器使用原生 `/api/chat`、关闭思考输出，无需 API Key。设置后执行 `docker compose up -d --build`。`MODEL_PROVIDER=demo` 仍可用于离线演示。

打开 http://localhost:3000，上传 PDF，选择实际源语言（例如中文）与目标语言（例如英语），点击开始翻译。每种目标语言独立生成一份 PDF。旧演示任务不会自动变为真实译文；点击其“重新翻译”会使用当前模型创建新任务并保留原任务。

“开始翻译”下方可选择“全部页”（默认）或“前 N 页”。页数必须为 1 到文档总页数之间的整数。仅翻译前 N 页时，进度按这 N 页计算，下载的 PDF 仍保留完整页数，其余页保持原文；任务列表和结果页面会标明翻译范围，下载文件名包含 `first-N-pages`。人工参考对比会按页面内容自动对应参考译文，不要求参考文件与原文页码完全一致，但参考文件至少需包含这些页数。重试和重新翻译沿用该范围。已有任务继续按原来的全部页处理。

目标语言默认选择英语；创建任务后保留文件与语言选择，填写新的页数即可再次创建任务。直接编辑页数会自动切换为“前 N 页”，按钮下方会提示缺少的条件。

任务列表在“状态 / 进度”后提供“开始 / 暂停”。排队任务可立即暂停；正在执行的任务显示“暂停中”，当前模型请求结束后在安全检查点暂停。暂停保留已完成页，尚未完成的当前页可能在恢复时重做；“开始”将任务重新放入队列，不抢占正在执行的其他任务。失败任务也可点击“开始”重试，已完成任务不能再次启动（使用“重新翻译”创建新任务）。这些操作需要编辑权限，并限制在当前组织内。

每个翻译任务都有唯一的任务 ID，任务列表、译文页面和评估页面均显示完整 ID 并支持复制。列表可按文件名或完整/部分任务 ID 搜索。历史任务直接显示已有 ID；暂停、恢复和重试沿用原 ID，重新翻译会创建新 ID。反馈翻译质量问题时，可提供任务 ID、页码及问题描述，便于定位。

翻译过程中即可点击“查看译文”。已保存的页面会即时提供原版式预览，尚未完成的页面显示等待状态，并每 3 秒自动更新。暂停或失败后仍可查看已完成页；未选中翻译的页面显示原文。单页预览只处理所请求的页面，不会重新翻译或重建整份文档；整份 PDF 下载仍需等待所选页全部完成并导出。

源语言、目标语言和模型信息随任务保存。切换模型后不能在旧的失败任务上续接其他模型的结果，应创建新任务。失败任务在模型未改变时可重试并从已完成页继续。

Ollama 批量输出含空译文时，保留有效结果，只对失败文本拆小批次重试；JSON、编号异常或输出截断时，将该批拆分重试。单段译文为空或异常缩短时先对照原文（原文并非空或单字符才判为异常），再以 2 秒、4 秒指数退避重试两次。两次后仍无效时保留原文继续翻译，并在“版式检查”中记为“译文”异常（含原文、失败输出和原因）；连续 5 段出现该异常则停止任务并保留已完成页。所有重试均刷新 Worker 租约。模型缺失和连接故障等服务错误不会触发拆批。


数字校验采用“识别 → 定点修正 → 再验证”流程。归一化相同的数量表达（如 `2次 → twice`、`2秒 → two seconds`、`1公里 → 1,000 meters`）直接通过，不进入版式调整。疑似数值、单位、范围、编号等差异最多进行两次段落修正；每次重新核对整段数量、占位符和术语，并独立调用模型检查完整原文与修正译文是否一致。通过后使用修正译文，版式调整不显示该记录；两次后仍不能确认正确时保留初译，版式调整展示原文、实际采用译文、疑点、修正次数及未采用的最后候选。所有修正过程保存在段落 `numeric_review` 中，不依赖模型自述判断通过。历史等价表达提示在读取时隐藏，原有 PDF 不会被后台静默改写；历史文档重新翻译后使用新流程。

PDF 会重组被拆开的段落，在原位置替换可提取的文字，保留原图片、图形、页数及页面旋转。默认利用相邻空白并将字号适当缩小到最低 6pt；仍无法放入时保留该框原文并报告版式异常，完整译文保存在段落视图。图片文字使用阿里云文档智能“大模型版”VLM 识别，并保留坐标和置信度；高置信结果可进入现有图片译文回填流程，低置信或文字层冲突内容保留原文并提示复核。VLM 处理会将 PDF 上传至所配置的阿里云地域，并可能增加处理时间和每页费用。生成译文仍需人工审校。

若端口冲突，可在 `.env` 修改 `WEB_PORT`、`API_PORT`、`POSTGRES_PORT` 或 `REDIS_PORT`。本机已有 Redis 时可使用 `REDIS_PORT=16379`。更改前端端口时同步更新 `ALLOWED_ORIGINS`。

PostgreSQL 保存用户、任务、术语库、已确认译文记忆及知识文档元数据；RAG 父子块和向量保存在 Milvus 的 `transform_knowledge_chunks` 集合。旧 pgvector 检索和扩展已移除。后端启动时创建缺失的业务表；当前没有版本化数据库迁移，后续修改已有表结构需要增加迁移。

## 后端验证

前端交互回归测试（模拟接口，不启动翻译任务）：

```sh
npm test --workspace apps/web
npm run typecheck
```

覆盖页数输入后启用“开始翻译”、条件不足时的提示、重复创建任务保留配置，以及列表中的开始/暂停操作。

```sh
docker compose build transformer_load
docker run --rm -v "$PWD/services/backend:/qa:ro" -w /qa transformer_load:latest python -m pytest tests -q -p no:cacheprovider
```

测试使用独立临时 SQLite 数据库，覆盖登录与退出、组织隔离、译文修改冲突、批准与记忆复用、语言方向、PDF 队列、模型适配器异常，以及真实 PDF 的图片内容/位置、图形和旋转页面保留。自动化测试模拟模型响应，不会调用外部模型；真实 Ollama 验证需在已安装对应模型的环境单独执行。

## 原文结构与翻译单元

PDF 翻译现在保留原始行、字体与坐标，并以稳定标识关联到翻译单元。解析器使用保守的阅读顺序、段落合并和表格识别规则，区分标题、警示短标题、正文、列表、目录、表格单元格和页眉页脚。重复页边文字通过文档内比对识别；页码按原文保留。每行可提取原文必须恰好归属一个单元，遗漏、重复分配或内容不一致会使覆盖校验失败。

翻译请求分别传递待译原文与理解上下文（章节、相邻正文、跨页正文或表格同行信息），上下文不得添加到译文。跨页文字仅建立上下文关联，暂不合并翻译或拆分回填；已识别的不同章节之间不传递跨页正文。Ollama 译文及数字复核缓存同时考虑上下文，批量拆分、超时降级和单段重试均保留对应关系。新结构随页面保存，兼容原有预览、下载及历史页面数据。

原文预览下方的“原文结构核对”展示覆盖数量、OCR 证据和待复核项。覆盖通过仅代表已识别内容完成关联，不能代表页面文字完整、结构理解正确或译文准确。阿里云未返回置信度、版面置信度低于默认 80，或文字框超过页面 25% 时会保留原图并提示复核；尚未验收的范围见 `output/checks/parser-module-scope.md`。版本变更见 `CHANGE.md`。
