# 当前任务事实源（2026-11-27）

## 阶段 7 状态
- RAG 阶段 7 的代表性冻结 18 条验收已于 2026-11-27 通过：18/18 判定通过、0 查询错误；跨语言正例 gold 页重合 8/8（页码代理）、同语种控制精确命中页 252/50、语义无关负例拒绝 8/8、0 误收。门槛保持 `0.85`，N50 纯电 pt-BR 文档 `da262ab8-f6e8-5c1a-b879-f2e11ee68065` 当前活动代为 `9844ab0b-051d-4b25-bfe5-a46545e220f2`、状态 `ready`。验收报告：`output/checks/rag-stage7-rerank4-final-20261127.md`。这仅是冻结组验收，不代表整体语料 Recall、人工相关性或翻译收益已通过。
- 2026-11-25 已完成运行验收：本机 API/Worker 使用镜像 `sha256:a1a8d4e2ba5cc13cceb771d577622ea521d78318caf6f24524e69ea239ff8f9d`；N50as_E02 巴西葡语手册单文件新代写入 11,711 条，文档 `da262ab8-f6e8-5c1a-b879-f2e11ee68065` 为 `ready` 且当前活动代指向自身；三条运行检索仅安全带命中，电池候选 reranker 0.327211 低于 0.85，制动样例未命中。证据见 `output/checks/rag-stage7-translation-ab-20261124.md`；本轮另只读确认数据库活动代和容器状态。
- 当前源码含已确认翻译记忆优先于 RAG、保存精简引用审计，以及 `_rag_query_text` 将章节/相邻正文/表格行的有界上下文加入 RAG 查询；完整来源文本不截断。`RAG query audit` 每次真实 `search()` 调用只记录任务 ID、查询字符数、上下文来源字段、裁切字段和单条/批量模式；批量查询合并为一条记录，不记录查询正文。代码位置见 `services/backend/app/worker.py`。
- 结构化 PDF Worker 恢复测试中的“章节上下文实际到达 `search()`”断言位于 `services/backend/tests/test_api.py:981-1030`；已在仓库 `.venv` 通过。测试通过不等于该源码已部署。

## 2026-11-26 RAG 阶段 7 代表性检索修复前基线（验收未通过）
- 在 N50 纯电 pt-BR 当前活动代 `7f8a053c-89e5-46e4-9c78-6c5f152f298d`、固定阈值 `0.85` 下，对冻结样例执行 18 条只读 `search()`：8 条中文跨语言有支持正例、2 条 pt-BR 正例控制、8 条中文/pt-BR 语义无关负例；18/18 唯一适用文档、0 查询错误。原始数据与逐项判定见 `output/checks/rag-stage7-representative-20261126.json`、报告见同名 `.md`。
- 验收结果未通过：8 条跨语言正例 gold 页进入 reranker top-3 为 6/8（仅页码重合代理），最终精确 gold 页返回 3/8；2 条 gold 候选低于 `0.85`。8/8 语义负例经评分后拒绝、0 误收。2 条同语种控制的精确 gold 页命中为 1/2。不得下调阈值或将页码重合称为人工 Recall。
- 延迟仅为本机单文档样本：均值 19,956 ms、中位数 18,290 ms、最大 41,420 ms，不代表 SLA。本轮评测没有写索引/数据库、改产品源码、部署或重启服务。
- 历史状态：当时计划保持 `0.85`、处理页 49/50 精确证据错配并复跑；该问题已由 2026-11-27 最终复验关闭。正式 40 条有/无 RAG 人工盲评仍按用户指示暂缓，属于待优化事项。

## 2026-11-27 冻结 18 条修复前复验（历史基线 17/18）
- 固定 `0.85` 与活动向量代 `7f8a053c-89e5-46e4-9c78-6c5f152f298d`；18 条均完成、0 查询错误。8/8 跨语言支持正例返回 gold 页重合，8/8 语义无关负例拒绝；2 条同语种控制为 1/2 精确命中，故全组 17/18 样例通过。
- 唯一失败：`ptbr-seatbelt-control` 查询中的“车辆行驶时”条件要求 gold 页 50，实际高分 `0.996093` 返回页 49。页 49 是同主题一般提醒但缺少明确条件，不视作精确通过。拼接页 50 文本的 reranker 探针分高于页 49，但未验证实际检索返回；不改冻结 gold，不降门槛。
- 本次仅同步事实文档；当时的下一步是保持门槛、处理精确证据错配并复跑，后续已由候选数从3调至4并通过最终冻结18条而关闭。该次延迟均值/中位/最大 44511/44118/78778 ms 是旧活动代的历史小样，不是 SLA。逐条历史证据见 `output/checks/rag-stage7-cross-language-ranking-regression-20261127.md`。

## 翻译评估指标口径（2026-11-26）
- 已明确参考评估主指标：字符加权段落通过率与段落等权通过率并列，分别计分母；参考侧独有漏译纳入相应分母；复核覆盖、对齐覆盖和 S1/S2/S3 评分独立展示，不混为一个准确率。
- 当前本地代码已在评估 API/metrics、Web 展示与回归中落实主指标口径：机器段字符加权和段落等权候选全扣估算并列，参考侧独有段落另入分母；分别提供“未决候选不扣”的字符/段落率，上界在候选截断或可疑页语义复核未完成时为 N/A。`total_segments` 表示完整分母，`machine_segments` 单列机器段总数。
- 对齐失败仅为可复核候选，不再自动视为已确认语义错误；参考侧独有段落进入评估/复核列表。段落 DP 结果复用，避免同页重复计算。产品展示明确标注暂定、不完整候选集和 N/A。
- 人工语义/完整性抽样、术语符合率、数字事实项率、术语一致性及抽样置信区间仍无相应人工数据，API 标为不可用，不生成虚构值。初始回归测试是本地证据；2026-11-26 后续运行核验已确认 API 源码哈希和 Web bundle 文案进入健康容器。真实登录态评估 API payload 尚未调用，详见 `output/checks/accuracy-api-ui-runtime-20261126.md`。

## 不可变验收边界
- 不调低 reranker `0.85` 门槛；需独立标注证据后评估跨语言误拒/误收。
- 冻结的旧版 80 条 v1 不重跑。v2 已于 2026-11-25 按当前 4:6/top3/0.85 配置只读回放 80 条、0 查询错误；top-3 正例页重合 43/60，top-1 13/60，27 条 gold 候选低于门槛；20 条负例全部在适用性过滤处被拒。逐条结果与边界见 `output/checks/rag-retrieval-v2-replay-20261125.md`。
- 3 条方向性 A/B 不等于计划的 40 条人工盲评。模型评分不能替代人工结论；没有可追溯原文/译文及真实评审，不得宣称盲评完成。
- 历史快照（2026-11-26）：当时活动代 `7f8a053c-89e5-46e4-9c78-6c5f152f298d` 的页 49 提醒块含完整续句，指定中文源句命中页49、分数0.990988；短查询变体仍低于门槛。该日修复前组跨语言正例精确 gold 页仅3/8返回；不能作为当前运行状态。最新冻结18条结果见 `output/checks/rag-stage7-rerank4-final-20261127.md`。

## 本轮验证与阻塞
- `python -m py_compile services/backend/app/worker.py services/backend/tests/test_api.py`：通过。
- 系统 Anaconda 的 `pytest` 因缺少 `boto3` 未能收集目标测试；改用仓库 `.venv` 后，单个新增集成 case 通过（1 passed），Worker 记忆/RAG/提示与 API 定向集成 52 passed；完整受影响集合（`test_api.py`、`test_worker_memory.py`、`test_rag_retrieval.py`、`test_rag_chunking.py`、`test_rag_parsing.py`、`test_rag_indexing.py`、`test_model_gateway.py`）123 passed，6 warnings；完整后端套件 `../../.venv/bin/pytest -q` 为 290 passed、7 warnings in 5.84s。未安装依赖、未改依赖文件。
- 代码阶段验证记录：解析/切块/检索/索引及两条结构化 PDF API 集成测试 27 passed、6 warnings（工作区 `services/backend`）；N50 纯电 pt-BR 物理页 49 原始 52 个文本块/16 个图像，离线解析后完整术语进入子块和父块。该阶段当时未部署或重建索引；随后 2026-11-25 的运行更新与索引重建见上方阶段 7 验收记录。
- 当前 Git 元数据不可用：`git status --short` 返回“not a git repository”。

## 当前评估边界与后续安排
1. 代表性冻结 18 条验收已通过，固定门槛 `0.85`；本项当前无必须后续动作。逐条及运行证据见 `output/checks/rag-stage7-rerank4-final-20261127.md`。
2. 8/8 跨语言正例的统计是 gold 页重合代理，不等于人工相关性 Recall；8/8 语义负例拒绝也不估计总体拒答率。不能据此推断所有文档、查询或翻译收益都通过。
3. 正式 40 条随机化有/无 RAG 翻译对照及人工盲评按用户指示暂缓，归档为待优化；恢复前需有可追溯材料和真实人工评审，不以模型评分替代。
4. N50 页 259/260 救援图待专业复核；复核前不把视觉转录/OCR 写入知识文本或索引。其他规模、更新/删除生命周期及性能评估按 `待优化事项.md` 管理。

## 2026-11-26 API/UI 运行核验与 N50 当前活动代实证
- `transformer_load`、`transformer_web` healthy，`transformer_worker` running；API `/api/health` 为 `status=ok`，Web 首页 HTTP 200。API 评估源码 hash 与工作区相同，Web 生产 bundle 含本轮指标文案；后端 303 passed、Web 13 passed、typecheck 通过来自既有本地回归记录。本轮未重跑测试、未重建镜像。完整证据：`output/checks/accuracy-api-ui-runtime-20261126.md`。
- PDF 原件及容器挂载 SHA-256 均为 `4db9e4a0ab0e51a0190ca09daa9da0c22e495027943d56e77c0cf96bdbd6d90c`；容器 `rag_parsing.py`、`rag_chunking.py` 与工作区 hash 一致。
- 截至 2026-11-26，文档 `da262ab8-f6e8-5c1a-b879-f2e11ee68065` 为 `ready`，当时活动 ID 为 `7f8a053c-89e5-46e4-9c78-6c5f152f298d`；后续活动代见 2026-11-27 最终验收报告。活动代 5,882 行（2,938 parent/2,944 child，页 1–304）；旧代 11,711 行仍在 Milvus，但检索 allow-list 仅使用活动代。本轮未写索引或删除向量。
- 页 49 子块及父块均含完整安全带提醒续句；精确中文翻译源句只读检索命中页 49、reranker 0.990988；较短 v2 term-03 query 仍以 0.590013 低于 0.85 门槛拒绝。页 49 的指定上下文截断项关闭，但不同查询表达不保证通过阈值。
- 历史 v2 只读回放为 80/80、0 查询错误；正例 top-3 页重合 46/60、top-1 29/60，14 条 gold 候选低于阈值，20 条挑战负例均无适用文档。页码重合只是代理指标。中文电池正例曾误拒（0.000321），已于 2026-11-26 按需扩展目标语言查询并针对性修复：当前运行命中页 252、分数 0.940968；中文 feijoada 语义负例无返回、最佳分 0.000016558。截至 2026-11-26，阶段 7 当时仍未通过；2026-11-27 冻结 18 条最终复验已通过，见最新验收报告。
- [未验证] 观察到的活动 ID 切换来源/时点未能归因；本轮未执行 reindex。未对真实已登录评估 API 请求返回 payload。Git 元数据仍不可用，`git status` 不能用于核验。
## 用户汇报偏好
- 每完成一个任务后，除原有汇报内容外，新增“本轮完成”字段，具体列出本轮实际完成的工作；同时重新展示当前未完成任务，并说明各任务是否必须、对翻译 Agent 的影响、下一步计划，以及“未完成原因”字段（简要说明该任务本轮未完成的原因）。
- “验证与风险”中的未完成任务列表使用表格，固定列为：未完成任务、是否必须、对翻译 Agent 的影响、未完成原因、下一步计划；用户已确认此格式。
- 后续每次展示翻译 Agent 改造任务时，仅列出全部当前必须执行的未完成项，不得遗漏；非必须、暂缓或条件触发事项归档于 `待优化事项.md`，不放入日常未完成清单。条件触发后成为当前必须项时再纳入。
- 必须项按执行难度由易到难排序：执行快、改动小、需要借鉴/调研少的排前；耗时长、改动大或调研多的排后。排序不得遗漏必须项，也不得为排序降低验收标准。

## 2026-11-26 检索上下文回归与观测补齐
- `_rag_query_with_audit` 返回实际查询及无正文的字段元数据；对章节/前后正文 80 字符、表格 3 格/每格 40 字符的裁切进行标识，跨页字段在主字段为空或类型不正确时可回退；来源文本保持完整。
- Worker 在每次真正调用 `search()` 前写一条结构化审计：`task_id`、`query_chars`、`source_count`、`context_sources`、`truncated_fields`、`query_mode`。批量检索按一次实际查询聚合，不把来源正文、上下文或译文写入日志。
- 回归覆盖长度边界、完整来源、跨页回退、空值/异常字段类型、超出表格格数、检索实际入参、日志脱敏。`.venv` 编译检查通过；定向测试 7 passed、6 warnings（2026-11-26）。未部署服务。
- 此工作未修复 N50 页 49 的索引返回子块/父块正文截断；广泛的跨语言 reranker 误拒/误收评估仍未完成。本轮已在单一适用范围下完成两条有效语义无关拒答样例抽验，但不能替代代表性评测集。


## 2026-11-26 适用文档语义负例只读运行核验
- 当前活动 N50as_E02 纯电 pt-BR 文档通过完整适用范围过滤，`search()` 实际查询 4 条：1 条葡语安全带正例相关命中（0.981551）；葡语与中文 feijoada 负例分别以 0.000016742 / 0.000051485 被 0.85 门槛拒绝；历史中文制动/保险丝错配样例以 0.231999 被拒。全部查询无异常且无返回负例。
- 仅是单文档、4 查询运行抽验；不证明总体语义拒答率、召回率、误拒/误收率或全阶段验收。完整候选摘要和范围边界见 `output/checks/rag-semantic-negative-live-20261126.md`。

## 2026-11-26 N50 图示覆盖与跨语言误拒实证（修复前诊断）

- 活动代 5,882 条记录覆盖 301/304 个物理页；页 2 空白，页 259/260 各有一张未含于文字层的 T5 高压救援示意图。原图 3 倍渲染后人工核对图例和电压（页259：551.6 V；页260：379.2 V）；人工转录未进入索引，图中空间关系未形成可验证文字描述。
- 修复前中文动力电池查询：页252 dense top-50 第4、sparse 未召回、融合第11，未进 reranker top-3；直接送正确页给 reranker 得分 0.831774，低于 0.85。对应 pt-BR 查询命中页252、0.999048。以上为修复前路由基线。
- 页259/260 救援图按用户决定标为待专业复核；复核前不得将视觉转录或 OCR 写入知识文本/索引，也不为此启动索引重建。详见 `output/checks/rag-image-coverage-and-cross-language-20261126.md`。

## 2026-11-26 N50 跨语言查询扩展修复与运行核验

- 显式语言对在首轮没有证据通过 `0.85` 时才按需生成目标语言查询；候选去重合并后再次精排。`auto`、同语言及 demo 不扩展；扩展失败/空值安全回退并记录非正文审计。门槛保持 `0.85`。
- 截至该次核验的活动代只读查询：中文动力电池正例扩展后命中页252、分数 `0.940968`；中文 feijoada 语义负例无返回、最佳分 `0.000016558`。扩展耗时样本 `1.395s`、`4.905s`、`1.160s` 是本机 Ollama 小样，不代表 SLA；额外调用增加延迟，计费提供方可能产生费用。
- 后端全套 **312 passed，7 warnings，5.44 秒**。本机 API 健康检查 `status=ok`、提供方 `ollama`；运行源码哈希与工作区一致，阈值仍为 `0.85`。截至该次核验，N50 文档 `da262ab8-f6e8-5c1a-b879-f2e11ee68065` 为 `ready`，当时活动代为 `7f8a053c-89e5-46e4-9c78-6c5f152f298d`；当前活动代见本文件顶部的最终验收事实。
- 未重建/写入索引、未删除旧向量、未改模型配置或阈值。截至该日阶段 7 代表性检索质量验收仍开放；该项后于 2026-11-27 完成。40 条人工盲评暂缓，救援图待专业复核且继续不入索引。
## 2026-11-27 阿里云 OCR 网络绕行与单页提交修复
- 容器到 `*.aliyuncs.com` 的 TLS 被本机 Vortex（127.0.0.1:7897）按域名接管并超时，宿主机直连正常；不是 AK/SK 或代码问题。
- 绕行：宿主机 CONNECT 代理 8899（仅放行 `*.aliyuncs.com`），worker 通过 `HTTPS_PROXY`（`.env` 的 `ALIYUN_HTTPS_PROXY`）使用；代理是临时 nohup 进程，重启后需重新启动。
- DocMind `PageIndex` 只接受 `1-n`；原 `N-N` 单页提交会被 `IllegalPageIndexParam` 拒绝。现改为抽取目标页单页 PDF 后以 `1-1` 提交，临时文件用后删除。
- 验证：后端 323 passed；N51as_E01 第 3 页 `page_blocks` 返回 60 块、19.9 秒。完整 261 页任务尚未重跑。
- 2026-11-27 参考译文上传已接入文件名自动识别（`POST /api/manuals/reference-metadata`），前端自动预填并可改；API/Web 已重建，Worker 未重启。`.dockerignore` 已排除大 PDF 等，Web 构建上下文从约 86MB 降至约 0.4MB。
- 2026-11-28 知识库新增浏览器上传自动入库：`POST /api/knowledge/batch-upload` 写入 `rag_source/_inbox/<批次>` 并创建 queued 的 rag_index_batch，Worker 自动解析/切块/索引；`knowledge_documents.document_date` 已加列；版本保留文件名原词（如“燃油版”），缺失填“未标注”；扫描跳过 `_inbox`。端到端测试通过并已清理测试数据。
- 2026-11-28 参考译文上传改为全自动：拖入即 POST `/api/manuals/references`，后端按文件名补全缺失元数据（版本缺失为“未标注”），原说明书可选；未关联时仅不能按页对齐评估。
## 2026-11-30 Git 远程与推送方式
- 本机直连 `github.com:443` 超时（proxy 环境变量为空，Vortex 7897 未在监听列表内），HTTPS 拉取不可用；`ssh -T git@github.com` 认证为 `wubiao02`，可用。
- 仓库 origin 存的是 HTTPS 地址 `https://github.com/wubiao02/transform-agent.git`，仓库级 `url."git@github.com:".insteadOf https://github.com/` 让 push/pull 实际走 SSH，不要删这条配置，否则推送会超时。
- `.gitignore` 已排除 `output/`、`tmp/`、两份 41MB 说明书 PDF、`.env`；`翻译工作台与知识库/`（参考项目 + zip）入库。

## 2026-11-30 本机部署事实（yuanjinxi）
- Docker Desktop 已配置手工代理 `http://127.0.0.1:7897`，Docker Hub 可拉取；容器内访问宿主机代理用 `host.docker.internal:7897`（实测 HuggingFace 200）。
- 阿里云 pypi 源在本机构建时报 `SSLError: record layer failure`，改用 `https://pypi.tuna.tsinghua.edu.cn/simple` 通过。
- MinIO 官方 Docker Hub 仓库已下架，compose 使用本机已有 `minio/minio:latest`（RELEASE.2025-09-07，aarch64）；该镜像无 curl/wget，健康检查用 `bash -c 'exec 3<>/dev/tcp/127.0.0.1/9000'`。
- Milvus 2.4.4 仅 amd64，Apple Silicon 下经 Rosetta 运行；启动与健康正常，性能未测。
- `.env` 不入库；管理员密码在 `.env` 的 `BOOTSTRAP_PASSWORD`；RAG 资料目录暂用仓库内 `transform_rag_source`。
- 验证命令：`docker compose ps`、`curl localhost:8000/api/health`、登录后 `POST /api/knowledge/search`。

## 2026-12-01 50 页翻译速度历史核对（未重跑）
- 用户选择“先完成历史数据核对和观测方案，暂不重跑”。当前没有实施观测代码或加速策略；后续重跑须遵守该范围调整。
- 目标任务 `7136ad81-fd20-4826-81e2-1f1b1991a199` succeeded、50/50 页、895 个单元，历史及当前模型为 `chat_completions / deepseek-flash`。六个相关容器源码与工作区哈希一致；Ollama 批量参数不作用于该任务。
- 911 次单段 RAG 入口审计、0 个保存单元有非空引用；模型物理请求与检索内部工作量不能据此等同。推断日志窗口内 929 条 HTTP 200、约 41 分 9 秒，均不能充作精确完整任务指标。
- 33 个保存页有 OCR 未配置 AK/SK 提示；历史译文 1,554,182,049 字节，原文 42,601,778 字节。分别属于 OCR 有效性边界和导出体积实证，尚无阶段耗时归因。
- 详细事实、观测完整范围及未验证项以 `output/checks/7136ad81-fd20-4826-81e2-1f1b1991a199-speed-baseline-20261201.md` 为准；证据目录 `output/checks/speed-baseline-20261201/`。

## 2026-12-02 Worker 拆分第一阶段（代码与测试完成，未部署）
- 用户已授权第一阶段代码与测试，并明确本轮不切换现有服务；`dev-standards` 在本聊天中仅由用户明确要求时使用。当前询问的是本机效果验证步骤，未执行部署、迁移或真实模型任务。
- 三池共用后端镜像和卷，各单进程单作业：`transformer_worker=pdf_translation`、`transformer_eval_worker=manual_evaluation,semantic_sampling`、`transformer_rag_worker=rag_index_batch`。Worker 入口要求显式有效 `WORKER_KINDS`；内部 `claim()/run_once()` 无参数兼容工具和既有测试，不用于部署回退。
- 领取与过期回收按本池过滤；PostgreSQL 短事务使用 SKIP LOCKED，SQLite 使用条件更新。新增 `job_queue_schedule`、`job_lease_schedule`，`ensure_job_indexes()` 幂等补建已有表索引；原 `job_schedule` 保留，Job 无新增字段。
- checkpoint、终态写入核验 token、状态及租约有效期；评估/抽检完成时在同一事务内锁定并合并最新父任务结果，拒绝旧租约提交；语义分组和二次验证前后续租，长文件解析使用独立会话的续租线程（不并行处理作业）。结构化日志记录领取等待、池、尝试次数、接管、执行耗时及状态，不含正文或租约 token。
- 验证：相关回归 108 passed；后端全套 388 passed、6 skipped、2 warnings（25.06 秒）。6 个 PostgreSQL 集成用例在一次性隔离实例另跑，6 passed（5.89 秒），涵盖跳锁、并发唯一领取、过期接管与旧租约拒写、父行锁合并、已有索引幂等迁移、三个独立进程同时进入处理器。处理器/模型使用桩，不代表真实模型吞吐。Compose 三池种类、命令、共享镜像/卷和 API 健康依赖校验通过；一次性 PostgreSQL 容器已停止并自动删除。
- 日志保留：`output/checks/worker-split-phase1-20261202.backend.log`、`output/checks/worker-split-phase1-20261202.postgres.log`。后端命令入口遵循 README 的只读挂载容器 pytest；PostgreSQL 用例仅通过 `TRANSFORM_WORKER_TEST_POSTGRES_URL` 指向隔离测试实例，勿配置业务库。
- 2026-12-02 本机只读数据库核验：`knowledge_documents` 无 `content_sha256`；jobs 仍只有 `job_schedule` 及原有组织、状态、幂等约束索引。真实验证前须备份数据与输出、确认 v121 去重迁移随 API 更新一并落地；API 健康后再启三个 Worker，旧全类型消费者须先退出。切换和回滚流程见 README；本轮仅给步骤，未执行切换。
- 后续完整范围保留但尚未实施：评估页级可恢复检查点与输入版本绑定、暂停/取消、抽检让出、组织公平调度、跨进程模型准入及资源限速。已运行抽检仍占用评估池，三个池仍共享模型硬件；真实 5 秒领取目标、首个页面耗时、资源峰值与部署后恢复行为均待运行验证。
