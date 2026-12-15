"""Author post-policy-freeze TOEFL tests without querying any retrieval system.

Score queries use EXPOSED rubric facts; new-evidence queries use newly summarized
ETS directions. Both are synthetic/developer-authored, not blind human testing.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict

from scripts.eval_rag_v3 import DATASETS, SEAL, check_policy, validate_new
from src.rag.corpus import load_chunks

PDF = "https://www.ets.org/pdfs/toefl/toefl-ibt-lesson-plan-writing.pdf"
WEB = "https://www.ets.org/toefl/test-takers/ibt/about/content.html"
# Facts were researched before policy freeze; these question banks were authored AFTER it.
NEW = [
    ("Email 读题与作答时间", "Email", [7], [
        "托福邮件写作的倒计时从阅读情境开始吗，还是只计算输入回复的时间？",
        "How much total time does TOEFL Write an Email allow for reading and responding?",
        "TOEFL Email的七分钟是否还包含理解题目要求？",
        "我读托福邮件情境也花了时间，正式写信时是否会另给七分钟？",
        "托福写邮件从看题到完成回复总共给多久？",
    ]),
    ("Academic Discussion 读题与作答时间", "Discussion", [4, 7], [
        "托福学术讨论阅读教授提问和打字回复，一共能用多长时间？",
        "Does the TOEFL Discussion ten-minute limit include reading the other posts?",
        "TOEFL Academic Discussion 是读完同学发言后才开始十分钟计时吗？",
        "托福讨论题的十分钟只供写作，还是阅读也会占用这个时间？",
        "In TOEFL Academic Discussion, how is reading time counted within the task limit?",
    ]),
    ("Academic Discussion 建议词数", "Discussion", [4, 7], [
        "托福学术讨论建议至少写多少词，是否能据此断言少一个词就判零分？",
        "Is the TOEFL Discussion 100-word guidance a recommendation or an automatic zero-score cutoff?",
        "TOEFL Academic Discussion 的一百词是怎样的最低建议？",
        "托福讨论区回帖不足100词就必然零分，这能从教学说明推出吗？",
        "What minimum length does ETS recommend for the TOEFL Discussion answer?",
    ]),
    ("Academic Discussion 屏幕材料", "Discussion", [4, 7], [
        "托福学术讨论开始写回复之后，还能看到教授和其他学生的原帖吗？",
        "Do the professor question and student replies stay visible during TOEFL Discussion?",
        "TOEFL Academic Discussion 是必须记住屏幕上已经消失的同学观点吗？",
        "托福讨论题作答全程会保留哪些阅读材料在屏幕上？",
        "While typing a TOEFL Discussion contribution, can I still consult the existing posts?",
    ]),
    ("Email 与 Discussion 词数统计", "Email + Discussion", [7], [
        "托福邮件和学术讨论写到一半，有什么功能能看到当前词数？",
        "Which TOEFL writing response tasks provide a word-count function?",
        "TOEFL Email 和 Academic Discussion 都有词数统计吗？",
        "托福写邮件没有词数统计而讨论题才有，这种说法对吗？",
        "Can I check the number of words typed in both TOEFL Email and Discussion?",
    ]),
    ("Writing 拼写检查", "Writing tools", [7], [
        "托福写邮件或学术讨论，输入界面会替我自动检查拼写吗？",
        "Does any TOEFL Writing task supply spell-check for the response?",
        "TOEFL Writing 的词数统计是否也会自动纠正拼写错误？",
        "考试时托福邮件有自动拼写检查、讨论没有，这样理解是否正确？",
        "Can I rely on a spelling checker when writing a TOEFL Discussion reply?",
    ]),
    ("Build a Sentence 操作要求", "Build a Sentence (reference only)", [4, 7], [
        "托福Build a Sentence是给打乱的词排序，还是写一篇表达观点的作文？",
        "What do test takers arrange in TOEFL Build a Sentence, and what skill does it test?",
        "TOEFL Build a Sentence中可以把词语排成问句吗？",
        "托福句子构建题需要自由阐述个人观点吗，应当怎样操作给定词组？",
        "Does TOEFL Build a Sentence assess grammatical sentence structure or an opinion essay?",
    ]),
    ("Writing 当前整场题量与时间", "Writing format", [], [
        "ETS当前页面列出的托福Writing题量、基础时间和三种题型分别是什么？",
        "How many Writing items and what base time does the current TOEFL content page list?",
        "TOEFL Writing是否总是严格固定12题23分钟，自适应提示有什么限制？",
        "托福当前整场写作包括句子构建吗，基础时间是否等于每次绝对固定的时长？",
        "What are the current TOEFL Writing task types, and can adaptive item counts or timing vary?",
    ]),
]


def evidence(chunks):
    return [{"source": c.source, "section_exact": c.section, "quote": c.text.removeprefix(c.section + "\n")[:100]}
            for c in chunks]


def records() -> tuple[list[dict], list[dict]]:
    check_policy()
    chunks = load_chunks()
    sections = defaultdict(list)
    for c in chunks:
        sections[c.source, c.section].append(c)
    score_rows, new_rows = [], []
    names = {"Email": ("邮件写作", "Discussion"), "Discussion": ("学术讨论", "Email"),
             "Integrated (reference only)": ("综合写作历史参考", "Email")}
    for (source, section), group in sections.items():
        score = re.search(r"Score ([0-5])(?:\s|$)", section.split(" > ")[-1])
        if source != "exam_rubrics/toefl.md" or not score:
            continue
        value = int(score[1])
        task = "Email" if "Email" in section else "Discussion" if "Discussion" in section else "Integrated (reference only)"
        cn, excluded = names[task]
        en = task.replace(" (reference only)", " Writing" if task.startswith("Integrated") else "")
        questions = [
            f"请按托福{cn}Score {value}逐项讲解这一档，而不是把它换成整场分数。",
            f"只查托福{cn}{value}分，详细说明量表怎样界定这一档。",
            f"For TOEFL {en}, explain the complete Score {value} descriptor in the stored rubric.",
            f"不是{excluded}，这里问的是托福{cn}Score {value}，这一档整体作答表现怎样？",
            f"{en} Score {value}: locate and explain this whole rubric level, without switching levels.",
            f"托福{cn}得{value}分时，应如何解读该档量表的整体说明与限制？",
        ]
        for i, question in enumerate(questions):
            score_rows.append({"id": f"toefl-v3-{task.split()[0].lower()}-{value}-{i}", "question": question,
                               "exam": "TOEFL", "task": task, "score": value, "answerable": True,
                               "group": f"exposed-toefl-score-{value}", "holdout_type": "new_query_old_evidence",
                               "evidence_previously_exposed": True, "evidence": evidence(group),
                               "answers": ["\n".join(c.text.removeprefix(section + "\n") for c in group)]})
    for number, (leaf, task, pages, questions) in enumerate(NEW):
        matches = [(section, group) for (source, section), group in sections.items()
                   if source == "exam_rubrics/toefl_reference.md" and section.endswith(" > " + leaf)]
        if len(matches) != 1:
            raise ValueError(f"missing or duplicate fact section: {leaf}")
        section, group = matches[0]
        for i, question in enumerate(questions):
            new_rows.append({"id": f"toefl-v3-new-{number}-{i}", "question": question, "exam": "TOEFL",
                             "task": task, "answerable": True, "group": f"new-toefl-fact-{number}",
                             "holdout_type": "new_evidence", "evidence_previously_exposed": False,
                             "evidence": evidence(group), "answers": ["\n".join(c.text.removeprefix(section + "\n") for c in group)],
                             "provenance": [{"url": PDF if pages else WEB, "pdf_pages": pages, "checked_at": "2026-12-14"}]})
    validate_new(score_rows + new_rows, chunks, check_policy())
    return score_rows, new_rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="reproduce bytes without modifying sealed files")
    args = parser.parse_args()
    datasets = records()
    if not args.check and (SEAL.exists() or any(p.exists() for p in DATASETS)):
        parser.error("data already exists/sealed; never silently overwrite post-freeze tests")
    for path, rows in zip(DATASETS, datasets):
        text = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        if args.check:
            if path.read_text() != text:
                parser.error(f"dataset does not reproduce: {path.name}")
        else:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(text)
        print(f"{'Validated' if args.check else 'Authored'} {len(rows)} questions: {path.name}")


if __name__ == "__main__":
    main()
