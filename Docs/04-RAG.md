# RAG 检索、生成与评测

## 链路

- **分块**：保留 Markdown 标题祖先，例如 `Task 1 > Band 7`，避免同名 Band/Score 混淆；正文按 500 字符、50 重叠分块，ID 由来源与内容的 SHA-256 前20位生成。不是 token 切块。
- **多路召回**：原问题始终保留；中英领域词扩展，问答时另做最多一次 DeepSeek JSON 改写。应用端最多3条查询、每路BM25/dense前24段，加显式标题/短语召回，经RRF融合及原问题约束重排后返回6段；12候选的旧方案保留作消融。不同模型的相似度不直接相加。扩大样本和留出评测见 `05-RAG-Benchmark.md`。
- **考试隔离**：先在考试对应 `source` 中召回，只有完全无命中才搜索全库；未传考试类型时可从原问题中的单一明确考试推断source，跨考试比较不强行限定。子任务/分数/维度用作标题召回和软重排约束，不将所有召回路线硬过滤到单一子任务。
- **生成**：问答对检索结果执行 query-focused `tree_summarize`。上下文不超过6000字符时直接回答；超过时按最多4段/组逐层压缩，每份摘要不超过1200字符、最多4层，携带来源ID、考试/子任务、数字和例外。不收敛、超预算或出现未知摘要来源时停止，不静默截断。此预算指参考材料字符数，不是模型精确 token 限制，也不包含提示模板/问题。
- **批改**：同样使用多路召回和来源标识；保留原有批改、评分、critic 链路，不增加每篇作文的改写/汇总模型调用。tree_summarize 在知识库问答生成端使用。
- **降级**：向量库未构建、依赖/本地权重不可用时发出服务端 warning，只对真实 Markdown 做 BM25 检索；这不是 dense/hybrid 验收。无证据/生成失败时，问答仍使用明确标注“非知识库原文”的通用建议。无本地文档时批改上下文明确标注未命中。

运行时不下载权重，不更换原有 DeepSeek 模型。Chroma 关闭匿名遥测并显式启用持久化。BM25、分块和离线评测只用 Python 标准库；RAG 重依赖仍可选。

## 构建与缓存

```bash
pip install -r requirements-rag.txt
hf download BAAI/bge-small-en-v1.5
python -m src.rag.build_kb
```

构建为稳定ID upsert，成功后再清理旧ID，重复构建不累加副本。旧版库可直接重建迁移；不是保留旧分块的历史基线。构建后重启 API，刷新进程内 BM25/向量对象缓存。知识库路径以源码根目录为准，不依赖当前工作目录。若保留旧版向量库，BM25 使用库中相同文档，而不是把不同版本 Markdown 的ID混入融合。

### macOS 外置盘注意

exFAT 等外置盘可能导致 wheel 中 `._*` 资源叉安装失败，或 Chroma 内部 SQLite 报只读数据库；不要据此宣称完成向量构建。虚拟环境与索引可放在内置磁盘：

```bash
# 在仓库根目录执行；先将 Python 虚拟环境创建/激活在内置盘上
export RAG_PERSIST_DIR="$HOME/.cache/huibi/chroma_kb"
python -m src.rag.build_kb
python -m scripts.eval_rag --mode local --output reports/rag-local.json
# 启动 API 也须保留相同的 RAG_PERSIST_DIR 环境变量
```

`RAG_PERSIST_DIR` 默认仍为仓库内 `data/processed/chroma_kb`；可指定绝对路径或 `~` 路径。仅在外部目录存可重建索引，不另存原始代码快照。

## 评测方法

`data/eval/rag_cases.jsonl` 包含14条根据现有量表编写的中英冒烟问答，覆盖三个考试类型、雅思两种任务、托福邮件/讨论及仅供参考的 Integrated Writing。**这是开发者编写、未经独立人工复核的小样本，不是生产基准、盲测集或泛化效果证明。** 不用它反复调参后再宣称独立测试提升。

每条标签包含来源文件、标题路径约束、原文证据短引和参考答案。评测从实际分块解析所有包含该证据的块ID；标签过期直接报错，不按整个文件命中冒充块级召回成功。重叠块可能让一个证据对应多个相关ID。标注尚未穷举所有语义等价证据，Precision/F1 受此限制。

- `Recall@k = TP / 相关唯一块总数`。
- `Precision@k = TP / 实际返回的前k个唯一块数`；不足k时不补虚拟非相关块。
- `Retrieval F1@k = 2PR/(P+R)`；每题计算后宏平均。无返回为0；指标函数对空标签返回Recall=0，但本冒烟集要求非空相关标签。
- **Answer Token-F1**：中文按汉字、英文按小写字母数字词计数，去标点和来源标记，按多重集合重叠计算 `2*overlap/(预测token数+参考token数)`，多参考取最高值。它衡量措辞重叠，不能替代事实正确性、引用忠实度或语义评价。检索F1与答案F1不可混用。

### 1. 完全离线：不加载向量模型，不发模型请求

```bash
python -m scripts.eval_rag --mode offline --output reports/rag-offline.json
```

比较 `bm25_original` 与 `bm25_expanded`，验证词法检索/确定性术语扩展。答案F1为 `null`（未测），不是0，不以伪模型输出充当答案质量。

### 2. 本地真实向量召回：无需 DeepSeek key

```bash
python -m scripts.eval_rag --mode local --output reports/rag-local.json
```

在相同的标题感知分块上另比较：

- `dense_original`：原问题单路向量；
- `hybrid_original`：原问题 BM25+dense；
- `hybrid_expanded`：确定性扩展、多查询 BM25+dense。

这是**检索消融**，不是原提交旧分块/旧前缀/旧k=3的完整端到端重放。默认同时报告 k=3/6，也可 `--k 1 3 6`。向量不可用则拒绝出具“真实混合”结果，不静默降为词法评测。

### 3. 真实改写与生成：付费、显式开启

```bash
# 先在服务端 .env 配置 DEEPSEEK_API_KEY，不将密钥放进命令或评测数据
python -m scripts.eval_rag --mode live --run-live --output reports/rag-live.json
```

此命令将评测问题和相关知识片段发给当前 DeepSeek 配置，产生费用。新增 `hybrid_llm_rewrite_tree`，并对 `dense_original`、`hybrid_expanded`、`hybrid_llm_rewrite_tree` 分别生成 flat 和 tree 答案，输出两者的真实 Token-F1及逐题答案；不调用通用知识 fallback，以免把非检索答案计入RAG指标。短材料不会触发中间层压缩，此时 flat/tree 是同提示独立调用，差异可能只是生成随机性，不能声称树形压缩带来提升。需要另加长证据人工标注集验证真正的多层生成效果。

结果记录数据集/分块校验和、配置、逐题召回ID/相关ID、宏平均；真实生成另记录模型名。`reports/` 被 Git 忽略。14题默认约14次改写、84次最终生成调用，若触发压缩另增加中间摘要调用；不是调用次数/费用上限。缺凭据不运行，不填造答案F1。

## 测试与边界

```bash
pytest -q tests/test_rag.py
python -m scripts.eval_rag --mode offline
```

CI 运行无key的单测及离线消融，不下载 embedding、不访问付费模型。mock dense/LLM 只验证契约：RRF/去重、考试过滤、降级、改写失败回退、树层数/预算/收敛/来源保护、双语F1、证据标签有效性和可复现性。

保留的 `bge-small-en-v1.5` 是英文模型，中英查询存在跨语种语义风险；术语扩展只能缓解，不能替代多语模型实测。扩大/独立复核标签、增加无答案问题与跨题型对抗样本、人工评审长上下文生成，是后续质量验收要求。

## 2026-12-14 首轮14题本机实测（扩大样本结果见05文档）

使用真实 `BAAI/bge-small-en-v1.5` 权重、CPU 嵌入及持久化 Chroma，14题、73个唯一块，同一组标题感知分块。以下是宏平均的**检索指标**，不是答案F1：

| 方案 | Recall@3 | F1@3 | Recall@6 | F1@6 |
| --- | ---: | ---: | ---: | ---: |
| 原问题 BM25 | 64.29% | 32.14% | 71.43% | 20.41% |
| BM25 + 术语扩展 | 71.43% | 35.71% | 85.71% | 24.49% |
| 原问题单路向量 | 57.14% | 28.57% | 71.43% | 20.41% |
| 原问题 BM25 + 向量 / RRF | 71.43% | 35.71% | 78.57% | 22.45% |
| 多路召回 + 术语扩展 / RRF | 71.43% | 35.71% | 85.71% | 24.49% |

相对原问题单路向量，最终方案 Recall@6 增加14.29个百分点、检索F1@6增加4.08个百分点；但与扩展 BM25 在本样本上持平，不能宣称混合检索普遍优于词法方案。多数题只标注一个相关块，取回6段会降低 Precision/F1；此现象与标注完整性、k的取舍均需结合解读。

默认自动MPS设备时曾观察到跨进程的部分排名变化，因此构建与检索统一显式使用CPU。CPU版连续三次独立进程评测（含一次重复构建）逐题召回ID顺序、指标均一致；重复构建后仍为73个唯一块。不是跨硬件/版本的位级复现保证。

本轮 Python **85通过、4跳过**（未配置 `TEST_DATABASE_DSN`）；另在仅安装基础开发依赖、无RAG重依赖的隔离环境验证了离线测试。CI范围 Ruff、`git diff --check` 通过。新RAG单测30项。真实应用检索服务返回6段、有dense/BM25多路来源且考试source过滤正确；未启动完整UI或复测前端。

本机无 DeepSeek key，**没有运行真实问题改写、摘要/最终生成，答案Token-F1为 `null`**。tree_summarize 的多层预算/收敛/引用测试使用假模型边界，只证明机制，不证明真实生成质量；内置小知识库通常不触发多层压缩。

原始报告：`reports/rag-offline.json`、`reports/rag-local.json`，包含逐题结果、校验和、召回配置及依赖版本，均按仓库规则忽略。本轮验证环境位于内置盘 `/private/tmp/huibi-rag-6fdd6b5c`，真实CPU索引位于 `/private/tmp/huibi-rag-cpu-index-6fdd6b5c`；它们是临时路径，重启/系统清理后需按上述命令重建。U盘内初次创建的 `.venv` 未完成依赖安装，不作为可用环境。

依赖仍沿用仓库的 community 包，运行时会出现 HuggingFaceEmbeddings/Chroma 弃用警告；当前测试组合可运行，未来可单独迁移至独立集成包，不在本轮静默扩大依赖升级范围。
