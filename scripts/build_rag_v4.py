"""Construct fresh synthetic questions AFTER the final v4 policy freeze, no retrieval."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict

from scripts.eval_rag_v4 import DATASETS, SEAL, check_policy, validate
from src.rag.corpus import load_chunks

PDF = "https://www.ets.org/pdfs/toefl/toefl-ibt-lesson-plan-writing.pdf"
WEB = "https://www.ets.org/toefl/test-takers/ibt/about/content/writing.html"
TOOLS = [
    ("spelling", ["Writing 拼写检查"], [
        "TOEFL写作页面会把错拼单词画上红线吗？",
        "我在托福讨论回复中打错英文单词，考试编辑器是否会提示？",
        "托福邮件的输入框有没有自动发现错字的功能？",
        "写托福学术讨论时，能不能指望系统替我做拼写检测？",
        "托福Email打字时会出现检查拼写的按钮吗？",
        "托福有‘spelling checker’这样的输入功能吗？",
        "托福讨论里拼写没把握，界面是否自带校对工具？",
        "托福邮件中出现typo，编辑器会自动修正吗？",
        "Will the TOEFL response editor underline misspelled words for me?",
        "Is an automatic spell checker available while composing a TOEFL Email?",
        "Does the TOEFL Discussion typing box detect spelling mistakes?",
        "Can TOEFL test takers use a built-in spellcheck feature for their written replies?",
        "Does TOEFL automatically fix typographical mistakes as I type my response?",
        "Will TOEFL highlight a typo in an Academic Discussion contribution?",
        "TOEFL Email: is spelling correction supplied by the on-screen editor?",
        "When drafting a TOEFL reply, must I check spelling without an automated checker?",
    ]),
    ("word_count", ["Email 与 Discussion 词数统计"], [
        "写托福邮件时有没有地方显示已经输入多少词？",
        "托福讨论区的回复能查看当前字数统计吗？",
        "托福Email的编辑窗口是否提供词数计数器？",
        "在托福学术讨论打字期间，怎样查看当前单词数量？",
        "Is a word counter present in the TOEFL Email response interface?",
        "Does the TOEFL Discussion screen show the number of words already typed?",
        "Can writers view an on-screen word count in both TOEFL response tasks?",
        "Where does TOEFL provide a function to count the words in a typed reply?",
    ]),
    ("both", ["Writing 拼写检查", "Email 与 Discussion 词数统计"], [
        "托福回复框显示词数，是否就说明同时有自动拼写检查？",
        "托福邮件界面中，数单词和纠正拼错词是同一个功能吗？",
        "托福讨论题的计词工具能顺便给错别词标红吗？",
        "TOEFL输入时哪些辅助功能可用：词数计数器还是自动拼写校对？",
        "Does having a word counter in TOEFL imply that misspellings are automatically corrected?",
        "Which TOEFL tools are available: word counting, spell checking, or both?",
        "Can the TOEFL word-count display flag spelling errors in an Email answer?",
        "Are word counting and spelling correction both supplied for TOEFL Discussion replies?",
    ]),
]
NEW = [
    ("专业背景知识", "accessible-topics", WEB, [], "旧材料介绍题型，但没有说明专业背景知识是否为作答前提。", [
        "托福Writing是否必须事先掌握某个专业领域的知识才能回应题目？",
        "ETS的托福写作任务会要求专门学科背景吗？",
        "Does TOEFL Writing require specialized background knowledge?",
        "Are the TOEFL writing topics designed to be accessible without specialist study?",
        "我不是某门学科的学生，也可以理解托福写作任务吗？",
        "托福写作是在考查专业学科知识，还是设计为一般考生可理解的任务？",
    ]),
    ("Email 情境呈现", "email-scenarios", PDF, [4], "旧材料没有同时说明文字情境与视觉图示，也没有明确情境可学术或社会。", [
        "托福Email题怎样提供情境，除了文字解释还会用到什么？",
        "Write an Email的背景是否可能来自社会场景而不只是学术邮件？",
        "How do written explanations and visual graphics provide context for TOEFL Email?",
        "Is every TOEFL Email prompt simply an academic email to read?",
        "托福邮件任务的学术或社会情境以哪些形式呈现？",
        "TOEFL Email scenario: can visual graphics accompany the written explanation?",
    ]),
    ("Build a Sentence 正式操作与课堂练习", "sentence-interface", PDF, [2], "旧材料只有重排目标，未区别正式拖词界面与课堂纸上练习。", [
        "托福Build a Sentence正式考试怎样填空，课堂写纸上又是什么安排？",
        "把句子词序写在草稿纸上，是托福正式考试的操作方式还是课堂替代练习？",
        "Does the actual TOEFL Build a Sentence test use dragging words into blanks?",
        "How does writing word order on a lesson handout differ from the actual TOEFL interface?",
        "托福组句课可以手写词序，是否说明正式考试也要在纸上写？",
        "For TOEFL sentence building, distinguish the real drag-to-blank action from classroom practice.",
    ]),
    ("独立分句、从属分句与短语", "grammar-lesson-2", PDF, [8], "旧语法评分描述没有主语/动词/独立成句三者的定义对照。", [
        "ETS托福写作课程怎样区分独立分句、从属分句和短语？",
        "有主语和动词就一定能独立成句吗，托福课程怎样解释dependent clause？",
        "In the TOEFL grammar lesson, how do independent clauses, dependent clauses and phrases differ?",
        "What does an ETS lesson say a phrase lacks, compared with a clause?",
        "托福语法备考中，能否独立成句与是否有主语动词各说明什么？",
        "Explain the stand-alone sentence test used to distinguish clause types in the TOEFL lesson.",
    ]),
    ("并列连词与标点", "grammar-lesson-2", PDF, [9, 12], "旧材料无并列连词列表及连接分句时通常在连词前加逗号的规则。", [
        "ETS托福课程把哪些词列为并列连词，连接分句时逗号通常放哪里？",
        "托福写作备考中and、but、so属于什么连接词，是否每次前面都必须加逗号？",
        "Which coordinating conjunctions does the TOEFL lesson list and where is the comma generally placed?",
        "Does the ETS writing lesson classify for, nor and yet as coordinating conjunctions?",
        "托福句子练习把两个分句用并列连词连接时，标点一般怎样安排？",
        "Is the TOEFL lesson's coordinating-conjunction comma guidance an absolute rule for every use of and?",
    ]),
    ("从属连词分类", "grammar-lesson-2", PDF, [10, 12], "旧材料没有because/although/unless等具体词的从属连词分类表。", [
        "托福语法课程把because、although和unless归入哪类连接词？",
        "even though、since、while在ETS托福课程中是并列连词还是从属连词？",
        "How are because, although and unless categorized in the TOEFL lesson?",
        "Does the ETS connector table classify while and since as subordinating conjunctions?",
        "托福写作备考的连接词分类表中，从属连词列了哪些例子？",
        "In the TOEFL teaching table, are even though and unless conjunctive adverbs or subordinators?",
    ]),
    ("连接副词与标点", "grammar-lesson-2", PDF, [10, 12], "旧结构建议提过Moreover但没有连接副词分类和however分号/逗号结构。", [
        "托福课程中however连接两个独立分句时，前后标点怎样处理？",
        "therefore与moreover在ETS课程属于哪类词，放句首时后面用什么标点？",
        "In the TOEFL lesson, what punctuation goes before and after however between independent clauses?",
        "How does ETS classify furthermore and nevertheless, and punctuate a sentence-initial conjunctive adverb?",
        "托福备考把however另起一句，与前面用分号连接，两种示例有什么标点差别？",
        "Does the TOEFL teaching material illustrate a semicolon before however and a comma after it?",
    ]),
    ("从属分句位置与逗号", "grammar-lesson-2", PDF, [9, 12], "旧材料没有从属分句前置/后置与逗号位置的对照规则。", [
        "托福课程中，从属分句放句首和放主句之后，逗号规则一般有什么不同？",
        "用Because引导的从句先于主句时，ETS课程如何安排逗号？",
        "What comma guidance does the TOEFL lesson give for initial versus following subordinate clauses?",
        "Does a subordinate clause after the main clause generally need a comma before its conjunction?",
        "托福语法备考中，句首从句之后和后置从句之前是否都必须有逗号？",
        "In ETS teaching guidance, how does moving a subordinate clause to the beginning affect punctuation?",
    ]),
]


def records():
    policy = check_policy()
    chunks = load_chunks()
    sections = defaultdict(list)
    for c in chunks:
        sections[c.source, c.section].append(c)

    def make(question, identity, group, cluster, leaves, source, novel=False, url=PDF, pages=None, note=None):
        gold = [c for (s, section), group_chunks in sections.items() if s == source and section.split(" > ")[-1] in leaves for c in group_chunks]
        if {c.section.split(" > ")[-1] for c in gold} != set(leaves):
            raise ValueError("missing target section")
        row = {"id": identity, "question": question, "exam": "TOEFL", "task": "Writing tools" if not novel else leaves[0],
               "group": group, "cluster": cluster, "answerable": True,
               "holdout_type": "new_evidence" if novel else "new_query_old_evidence", "evidence_previously_exposed": not novel,
               "evidence": [{"source": c.source, "section_exact": c.section, "quote": c.text.removeprefix(c.section + "\n")[:100]} for c in gold],
               "answers": ["\n".join(c.text.removeprefix(c.section + "\n") for c in gold)],
               "provenance": [{"url": url, "pdf_pages": pages or [], "checked_at": "2026-12-14"}]}
        if novel:
            row["novelty_note"] = note
        return row

    tools, novel = [], []
    for topic, leaves, questions in TOOLS:
        for i, q in enumerate(questions):
            tools.append(make(q, f"v4-tools-{topic}-{i}", "exposed-writing-tools", "exposed-writing-tools", leaves,
                              "exam_rubrics/toefl_reference.md", pages=[7]))
    for number, (leaf, cluster, url, pages, note, questions) in enumerate(NEW):
        for i,q in enumerate(questions):
            novel.append(make(q, f"v4-new-{number}-{i}", f"new-fact-{number}", cluster, [leaf],
                              "exam_rubrics/toefl_learning_reference.md", True, url, pages, note))
    validate(tools + novel, chunks, policy)
    return tools, novel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    datasets = records()
    if not args.check and (SEAL.exists() or any(p.exists() for p in DATASETS)):
        parser.error("never overwrite sealed/previously authored tests")
    for path, rows in zip(DATASETS, datasets):
        text = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        if args.check:
            if path.read_text() != text:
                parser.error("dataset reconstruction changed")
        else:
            with path.open("x", encoding="utf-8") as f:
                f.write(text)
        print(f"{'Validated' if args.check else 'Authored'} {len(rows)} questions: {path.name}")


if __name__ == "__main__":
    main()
