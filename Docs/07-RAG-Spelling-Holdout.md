# 拼写工具召回与新封存测试

## 本轮结果 · 2026-12-14

修复上一轮两道已知拼写检查漏召回。此前说明集的 40 题 Recall@6 从 95% 到 **100%**，其中拼写检查 5 题从 60% 到 **100%**；这些是已暴露回归，不是新独立成绩。原 306 道正例、108 道托福分档题及 13 道本轮开发问题也均完整召回。

策略定稿后封存 **80 道新问题**；首次真实 BGE CPU / Chroma 实测如下。每路候选仍为 24，最终仍只返回 6 块；本轮没有根据新测试结果修改检索策略。

| 首次测量 | 正例数 | Precision@6 | Recall@6 | 检索 F1@6 |
| --- | ---: | ---: | ---: | ---: |
| 旧工具事实上的新问法 | 32 | 19.79% | **93.75%** | 32.14% |
| 其中纯拼写检查问法 | 16 | 14.58% | **87.50%** | 25.00% |
| 新增参考事实的问题 | 48 | 16.67% | **100%** | 28.57% |

旧事实新问法还包含 8 道词数统计、8 道词数/拼写联合问题，两部分 Recall 都为 100%。**不能用混合子集 93.75% 代替纯拼写子集 87.50%**。

**补充评测审计**：48题实际只对应8个金标块，每题1块；同一作者依据参考摘要构造问题，金标完整性尚未独立复核。普通BM25（无向量、无改写、无优化重排）在考试范围或全部91块上Recall@6也为100%；其Recall@1为93.75%，当前优化方案为91.67%。因此该集合在Top-6已饱和，不能据此证明优化收益或生产准确率。当前结果应定位为小型合成留出/回归覆盖；未改写首测报告或用本审计继续调参。

新增事实的 100% 点估计也不能保证生产 90%：普通 cluster bootstrap 已退化到 [1,1]，报告带警告。四个知识簇全部正确的 Wilson 区间为 **51.01%–100%**，这是整簇成功率区间，不是总体 Recall 的置信下界。

## 修复机制

- 增加工具能力意图：识别 `spelling checker`、`spellcheck`、`spell-checking`、检查拼写、自动校对、输入界面、标红等表达，不再只匹配“拼写检查”的固定词序。
- 工具能力标题召回/重排优先于附带的 Email/Discussion 任务加分，避免共用的拼写说明被单一任务的计时、字数等说明挤走。
- 分开处理拼写检查与词数统计；问题问两种能力时，两类证据都参与，不把字数工具当作纠错工具。
- 一般“拼写错误如何扣分”不自动变成界面工具查询；明确 Score/Band 和长引文仍优先，不重现上一轮档位退化。
- 规则不导入测试数据或金标 ID；新增中英检索术语不包含答案。旧语料与历史金标没有改写。

对应实现：`src/rag/ranking.py` 的 `interface_topics` / `interface_priority`，以及 `src/rag/rewrite.py` 的术语扩展。

## 新数据及独立性边界

### 新问法、已暴露工具事实：32 题

`data/eval/spelling_v4_queries.jsonl` 包含拼写 16、词数 8、联合能力 8 题。问题与原14题、330题、上一轮148题及本轮13道开发题做规范化去重。相关证据在冻结前已使用，因此只检验**问法泛化**，不能称为知识独立。

联合题与单能力题共用证据，全部放入同一个相关知识簇，不把32行当32个独立知识观测。

### 新增参考事实：48 题

`data/eval/rag_v4_new_evidence.jsonl` 为8个事实各6种问法：专业背景知识是否必需、Email文字/图示情境、正式拖词与课堂纸上练习的区别、分句/短语定义、并列连词、从属连词、连接副词标点、从属分句位置与逗号。

证据来自新增的 `data/kb/exam_rubrics/toefl_learning_reference.md`，均不在冻结时82块语料的证据 ID 中。标签附官方URL、PDF页码、核查日期及与旧材料的差异说明。新增教学规则不扩展官方评分维度或本系统评分任务。

**这些材料在策略冻结前已经研究，之后才保存新参考摘要和问题；不是对开发者保密的盲测，也没有独立人工复核。**“新增证据”只说明相对历史知识库/评测的证据隔离，不能用新文件名证明语义独立。分句与连接词等5个高度相关事实统一归入同一个语法课程簇，8个事实实际只有 **4个知识簇、2份共同来源**；不能当作8个独立文档。

新文件为项目撰写的事实摘要，不冒充ETS原文；保留原有82块，新增9块，当前共 **91块**。

## 未隐藏的失败

保留首次测量的两道新问法，不删题、不换金标、不用本次结果继续调参：

- `v4-tools-spelling-7`：“托福邮件中出现typo，编辑器会自动修正吗？”中英文相邻的词边界识别不足。
- `v4-tools-spelling-12`：“Does TOEFL automatically fix typographical mistakes as I type my response?”尚未覆盖 `typographical mistakes` 的工具表达。

下一轮可把这两题作为开发回归，但不能在修复后仍称本批80题为未见测试。生成答案、真实模型拒答、答案Token-F1仍未评测，后者为 `null`。

## 冻结、封存与复跑

- 当前使用 `data/eval/rag_v4_policy_final.lock.json`：固定策略、全部历史输入/开发问题、82块暴露证据和运行依赖。最终定稿修正输出路径处理后，才生成新题；未用于测量的初始准备锁已在交付清理中移除，不影响当前冻结与首测校验。
- `data/eval/rag_v4_test.lock.json`：封存问题、生成器、91块语料及计数。
- `data/eval/rag_v4_first_receipt.json`：持久保存首次测量摘要、封存哈希及报告哈希。即使删除 Git 忽略目录中的报告，也不能重新宣称“首次测试”。这是本地防误用，不是不可篡改的外部审计。
- 首次报告：`reports/rag-v4-first.json`；扩库后旧题回归：`reports/rag-v4-regression-expanded.json`；工具细分的描述性统计：`reports/rag-v4-descriptive-strata.json`。后者未改变检索或首次报告。
- v2/v3原始数据、锁、来源内容及首次报告保留。旧归档检查允许新增KB文件，但必须保留每个已封存文件哈希及原始chunk，不能通过扩库改写历史证据。

```bash
# 无模型、无网络、无key：校验当前封存及旧归档
python -m scripts.build_rag_benchmark --check
python -m scripts.eval_rag_v3_regression --check-archive
python -m scripts.build_rag_v4 --check
python -m scripts.eval_rag_v4 --check

# 可选依赖与模型缓存按04-RAG文档准备；选择内置盘可写目录
export RAG_PERSIST_DIR="$HOME/.cache/huibi-rag/chroma"
python -m src.rag.build_kb
# 旧数据回归，不能覆盖已有报告
python -m scripts.eval_rag_v4 --regression --output reports/regression-v4-new.json
# 同策略重复新测试，仅为已暴露复现，不是新的独立验收
python -m scripts.eval_rag_v4 --run --allow-test --repeat --output reports/replay-v4-new.json
```

新题已封存和测量，勿覆盖锁或重复生成来制造新的独立集。代码/数据/依赖变化会阻止原协议重跑。当前本机CPU索引为 `/private/tmp/huibi-rag-v4-cpu-index-6fdd6b5c`，是临时路径；构建后重启API并使用相同 `RAG_PERSIST_DIR`。

## 验证

Python **143通过 / 4项数据库测试因无DSN跳过**，基础开发依赖隔离环境同样通过；Ruff、diff及数据重建、封存校验通过。新测试覆盖中英工具识别、计词/纠错区别、档位保护、问法去重、证据暴露、课程知识簇、固定k标签上限、封存时序、删除报告后仍禁止重新首测。CI只检查离线完整性，不下载embedding、不调用付费模型。

未启动UI，未运行真实生成，未commit/push。advisor前置与后置调用均因 `PROXY_FAILOVER_ENABLED` 拒发，未获得意见。

## 来源

- [ETS Writing 内容说明](https://www.ets.org/toefl/test-takers/ibt/about/content/writing.html)
- [ETS Writing lesson plan（PDF，第2、4、8–10、12页）](https://www.ets.org/pdfs/toefl/toefl-ibt-lesson-plan-writing.pdf)
