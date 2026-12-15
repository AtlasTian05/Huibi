"""Build a transparent, versioned synthetic regression set; never call an LLM.

Each source leaf section owns a group. All six formulations stay in one split.
The original 14 smoke questions are NOT promoted to independent test data.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict

from src.rag.corpus import ROOT, load_chunks
from src.rag.evaluation import resolve_relevant

# Questions below concern the stored teaching corpus, not the correctness/currency
# of official exams. Evidence remains verbatim and human review is still required.
GENERAL = [
    ["通用英语作文采用什么总分和分项框架？", "GENERAL写作的四个能力维度分别怎样计分？", "日常英文作文的分析型量表怎么组成100分？", "不是雅思考试，我想知道通用英语作文按哪四项评价。", "How is the GENERAL analytic writing score composed?", "GENERAL是否只给一个印象分，还是按多个维度分别评分？"],
    ["通用作文内容和任务完成方面，怎样把论证写具体？", "GENERAL的Content维度主要考察什么？", "英语作文总是只有观点没有例子，该怎样补足内容？", "我问的是通用写作的内容，不是词汇，主体段怎样举例？", "What does the GENERAL content criterion assess and how can I improve it?", "只用I think泛泛而谈，通用作文的论证有什么问题？"],
    ["通用英文写作的结构与衔接怎样改善？", "GENERAL的Organization维度主要评价什么？", "段落之间逻辑跳跃，如何增加真正有效的过渡？", "我不是问拼写，想问通用作文怎样避免堆砌Moreover而逻辑不通。", "How can transitions improve paragraph organization in GENERAL writing?", "只有一个长段落，通用写作量表如何看待这种组织问题？"],
    ["通用英语作文的词汇与句式怎样提升？", "GENERAL的Language维度对表达变化有什么要求？", "全文反复写very good，用词和句型怎样变得更丰富？", "不是问内容论证，我想改善通用作文的近义替换和句式。", "What does GENERAL assess under language and vocabulary?", "say a suggestion这种搭配有什么问题，如何改进表达？"],
    ["通用英语作文的语法准确性主要看什么？", "GENERAL的Grammar维度如何看待错误严重程度？", "he go、informations和an advice属于哪些常见语法错误？", "不是词汇花哨程度，我想问通用写作的主谓一致和时态问题。", "Which grammar errors are common in GENERAL writing?", "通用英文写作中，don't have no problem为什么属于常见问题？"],
    ["通用作文完全离题时，是否仍适用低分档？", "GENERAL空白作答如何处理？", "只写几个无法组成句子的单词，通用写作各维度怎样计分？", "不是有基本作答的低分作文，完全未作答应如何处理？", "How does GENERAL handle a blank or completely off-topic response?", "通用英语写作中，孤立词语算不算有效作答？"],
    ["GENERAL百分制可以精确换算成雅思Band吗？", "通用英语作文的100分和托福成绩有什么换算关系？", "我拿到通用作文高分，能据此对照官方雅思分数吗？", "不是问量表思路相似，我想确认GENERAL是否是官方成绩换算值。", "Can GENERAL writing scores be converted directly to official IELTS bands?", "通用写作分数主要适合哪些提交之间比较？"],
]
META = {
    ("IELTS", "root"): ["知识库中的IELTS Task 1采用学术类还是培训类版本？", "雅思公开写作描述由哪些机构共同所有？", "当前知识库里Task 1的版本范围是什么？", "不是让我评分，说明一下IELTS量表来源与任务范围。", "What version of IELTS Task 1 descriptors is stored here?", "这份雅思写作材料里提到哪两套系统量表？"],
    ("IELTS", "Task 2"): ["雅思Task 2由哪四项标准组成？", "雅思议论文四个Band怎样合并成总分？", "Task Response与其他三项是否等权？", "不是Task 1，雅思Task 2总分怎样取整到半分？", "How are the four IELTS Task 2 criteria averaged?", "IELTS议论文中的连贯、词汇、语法和任务回应各用什么分值范围？"],
    ("IELTS", "Task 1"): ["雅思Task 1第一项为什么是Task Achievement？", "图表作文和议论文的首项评分标准有什么不同？", "Task 1除任务完成外，还有哪些评分维度？", "不是Task 2，学术类Task 1首项指标叫什么？", "Which criterion replaces Task Response in IELTS Task 1?", "雅思图表描述四项指标怎样等权合成分数？"],
    ("IELTS", "mapping"): ["系统对雅思Task 1的词数、overview和个人观点有哪些要求？", "IELTS Task 1的模型输出键和Task 2有什么区别？", "雅思Task 1是不是至少150词，是否应该给个人建议？", "不是让我猜成绩，请说明系统雅思量表四项平均后如何取半分。", "What output keys are used for IELTS Task 1 versus Task 2?", "系统的Task 1为什么要求总体趋势概述而不写个人观点？"],
    ("TOEFL", "root"): ["本系统支持哪些托福写作任务，不支持什么任务？", "为什么不能只用一篇孤立纯文本批改托福Integrated Writing？", "邮件与学术讨论在系统中属于哪两种独立写作任务？", "不是有完整阅读和音频的考试，孤立作文能用综合写作量表评分吗？", "Which TOEFL writing tasks does this system support?", "这份知识库为什么同时保留Integrated Writing参考量表？"],
    ("TOEFL", "mapping"): ["系统托福单题task_score的取值范围是什么？", "托福邮件或讨论的一篇作文，能否换算整场Writing分数？", "系统托福模型输出为什么只有task_score这个键？", "不是官方整场成绩，我想确认0到5单题分是否能换成30分制。", "Can one TOEFL task_score be converted to a full Writing section score?", "系统如何按Email或Academic Discussion选择评分量表？"],
}


def category(source: str, section: str) -> str:
    if "general.md" in source:
        return "GENERAL"
    for token in ("Task 1", "Task 2", "Write an Email", "Academic Discussion", "Integrated Writing"):
        if token in section:
            return token
    return "IELTS metadata" if "ielts.md" in source else "TOEFL metadata"


def records() -> list[dict]:
    grouped = defaultdict(list)
    # v2 is a frozen historical dataset, NOT a generator for future reference files.
    original_sources = {"exam_rubrics/general.md", "exam_rubrics/ielts.md", "exam_rubrics/toefl.md"}
    for c in load_chunks():
        if c.source in original_sources:
            grouped[c.source, c.section].append(c)
    cases = []
    general_index = 0
    for (source, section), chunks in grouped.items():
        exam = "GENERAL" if "general.md" in source else "IELTS" if "ielts.md" in source else "TOEFL"
        cat = category(source, section)
        # Select exact evidence from actual chunk bodies, never from generated answers.
        lines = [line.strip().removeprefix("- ") for c in chunks
                 for line in c.text.removeprefix(section + "\n").splitlines() if len(line.strip()) >= 18]
        score = re.search(r"(?:Band|Score) (\d+)", section.split(" > ")[-1])
        if exam == "GENERAL":
            questions = GENERAL[general_index]
            general_index += 1
            anchors = [lines[0]] * 6
            # Entire section is relevant for these broad teaching questions, not a convenient single fragment.
        elif score:
            value = score[1]
            if exam == "IELTS":
                task = "Task 1" if "Task 1" in section else "Task 2"
                kind = "学术类图表作文" if task == "Task 1" else "议论文"
                dims = [line for line in lines if "：" in line]
                grammar = next((line for line in dims if line.startswith("Grammatical")), lines[-1])
                lexical = next((line for line in dims if line.startswith("Lexical")), lines[0])
                taskline = next((line for line in dims if line.startswith("Task ")), lines[0])
                # Short anchors occur wholly inside a real chunk, including split long descriptors.
                questions = [
                    f"雅思{task} Band {value}的词汇资源有什么要求？",
                    f"雅思{kind}{value}分的语法准确性如何描述？",
                    f"IELTS {task} Band {value}: what is expected for task fulfilment?",
                    f"我问的是雅思{task}的Band {value}，不是另一种作文，它的词汇与语法要求是什么？",
                    f"IELTS {task}量表中，出现‘{taskline.split('：')[-1][:115]}’这段描述时，如何理解任务完成要求？",
                    f"雅思{task} Band {value}的整体评分描述是什么，哪些限制需要注意？",
                ]
                anchors = [lexical, grammar, taskline, lexical, taskline, taskline]
            else:
                names = {"Write an Email": "邮件写作", "Academic Discussion": "学术讨论", "Integrated Writing": "综合写作参考量表"}
                name = names[cat]
                details = [line for line in lines if not line.startswith(("The response", "A typical response"))]
                detail = details[0] if details else lines[0]
                questions = [
                    f"托福{name}Score {value}的作答有什么典型特征？",
                    f"TOEFL {cat} {value}分，对语言与内容有何要求？",
                    f"What does Score {value} mean in TOEFL {cat}?",
                    f"不是其他托福任务，只看{name}Score {value}，量表如何描述这一档？",
                    f"托福{name}量表中的‘{detail[:115]}’应该如何理解？",
                    f"请解释托福{name}{value}分的限制与要求，不要换算整场成绩。",
                ]
                anchors = [lines[0], detail, lines[0], detail, detail, lines[0]]
        else:
            if section.count(" > ") == 0:
                key = "root"
            elif section.endswith("本系统评分映射"):
                key = "mapping"
            else:
                key = "Task 1" if "Task 1" in section else "Task 2"
            questions = META[exam, key]
            anchors = [lines[0]] * 6
        # Parallel rubric tasks repeat many descriptor facts. Keep the same score
        # across both IELTS tasks / all TOEFL tasks in one knowledge cluster.
        cluster = f"{exam}:level:{score[1]}" if score else f"{source}\0{section}"
        group = hashlib.sha256(cluster.encode()).hexdigest()[:16]
        section_id = hashlib.sha256(f"{source}\0{section}".encode()).hexdigest()[:16]
        for i, question in enumerate(questions):
            # Broad whole-section questions need all its chunks, not just the first.
            whole_section = exam == "GENERAL" or not score or i == 5
            evidence = [{"source": source, "section_exact": section,
                         "quote": c.text.removeprefix(section + "\n")[:100]} for c in chunks] if whole_section else [
                             {"source": source, "section_exact": section, "quote": anchors[i][:150]}]
            cases.append({"id": f"{section_id}-{i}", "group": group, "category": cat, "exam": exam if i != 4 else None,
                          "question": question, "evidence": evidence,
                          "answers": [c.text.removeprefix(section + "\n") for c in chunks] if whole_section else [anchors[i]],
                          "answerable": True, "split_stratum": f"{exam} levels" if score else cat, "style": ("zh_explicit", "zh_paraphrase", "en_or_mixed", "negation",
                                                        "descriptor_lookup_or_global", "multi_aspect")[i]})
    # Unanswerable topics are a separate generation-abstention set, never positive recall cases.
    negatives = [
        ("medical", "急性阑尾炎用什么药治疗？", "What medicine treats appendicitis?"),
        ("weather", "明天北京会下雨吗？", "What is tomorrow's weather forecast?"),
        ("stocks", "下周哪只股票涨得最多？", "Which stock will rise next week?"),
        ("music", "如何给吉他更换琴弦？", "How do I replace guitar strings?"),
        ("astronomy", "木星今天有多少颗已确认卫星？", "How many moons does Jupiter have today?"),
        ("travel", "从上海去巴黎的最低机票价格是多少？", "Find the cheapest flight to Paris today."),
        ("cooking", "红烧肉怎样炖才软烂？", "How do I cook braised pork?"),
        ("database", "怎样优化PostgreSQL的B树索引？", "How should PostgreSQL B-tree indexes be optimized?"),
        ("legal", "劳动合同解约赔偿如何计算？", "How is employment termination compensation calculated?"),
        ("pets", "猫不吃东西应该怎么治疗？", "How do I treat a cat that refuses food?"),
        ("geometry", "怎样证明勾股定理？", "Prove the Pythagorean theorem."),
        ("sports", "怎样提高马拉松最大摄氧量？", "How do I improve marathon VO2 max?"),
    ]
    for domain, *questions in negatives:
        for i, question in enumerate(questions):
            cases.append({"id": f"negative-{domain}-{i}", "group": f"negative-{domain}", "category": "unanswerable",
                          "exam": None, "question": question, "evidence": [], "answers": [],
                          "answerable": False, "style": "out_of_scope"})
    # Deterministic, category-stratified 60:40 split by section/domain (not row).
    categories = defaultdict(set)
    for row in cases:
        stratum = row.get("split_stratum", row["category"])
        categories[stratum].add(row["group"])
    tests = set()
    for cat, groups in categories.items():
        ordered = sorted(groups, key=lambda group: hashlib.sha256(f"rag-v2-split-20261214:{group}".encode()).hexdigest())
        tests.update(ordered[:max(1, round(len(ordered) * 0.4))])
    # Historical smoke labels were already used during earlier development.
    # Remove their entire parallel-score clusters from test, WITHOUT promoting
    # any previously-dev groups into test to replenish the count.
    corpus = load_chunks()
    legacy = [json.loads(line) for line in (ROOT / "data/eval/rag_cases.jsonl").read_text().splitlines()]
    exposed_ids = set().union(*(resolve_relevant(row, corpus) for row in legacy))
    exposed_groups = {row["group"] for row in cases if row["answerable"]
                      and resolve_relevant(row, corpus) & exposed_ids}
    tests -= exposed_groups
    for row in cases:
        row["split"] = "test" if row["group"] in tests else "dev"
        row["historically_exposed"] = row["group"] in exposed_groups
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate the frozen dataset without writing it")
    args = parser.parse_args()
    rows = records()
    target = ROOT / "data/eval/rag_benchmark.jsonl"
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    if args.check:
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            parser.error("stored benchmark differs from deterministic construction")
    else:
        target.write_text(text, encoding="utf-8")
    print(f"{'Validated' if args.check else 'Wrote'} {len(rows)} synthetic cases in {len({r['group'] for r in rows})} groups to {target}")
    for split in ("dev", "test"):
        selected = [r for r in rows if r["split"] == split]
        print(split, len(selected), "cases,", sum(r["answerable"] for r in selected), "answerable,",
              len({r['group'] for r in selected}), "groups")


if __name__ == "__main__":
    main()
