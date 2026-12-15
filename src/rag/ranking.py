"""Label-free, explicit-constraint ranking for repetitive rubric collections.

This module never imports benchmark labels. It uses the original question only,
not generated expansions, to avoid treating an expansion as a user constraint.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.rag.corpus import Chunk
from src.rag.scope import matches_source, source_exam

_NUMBERS = str.maketrans("零一二三四五六七八九", "0123456789")
_DIMENSIONS = {
    "lexical": (r"词汇|用词|搭配|近义|句式|lexical|vocab|word choice|language", "Lexical Resource"),
    "grammar": (r"语法|时态|主谓|冠词|语法准确|grammar|grammatical|syntax|syntactic", "Grammatical Range"),
    "cohesion": (r"衔接|连贯|过渡|段落|结构|组织|cohes|paragraph|organiz|transition", "Coherence and Cohesion"),
    "task": (r"任务|观点|论证|内容|例子|overview|task fulfil|task response|task achievement|content", "Task "),
}


@dataclass(frozen=True)
class Intent:
    exam: str | None
    tasks: frozenset[str]
    levels: frozenset[int]
    dimensions: frozenset[str]
    metadata: bool = False


def parse_intent(question: str) -> Intent:
    text = question.lower().translate(_NUMBERS)
    # Mask explicitly excluded alternatives rather than turning them into positive targets.
    text = re.sub(r"(?:不是|而非|并非|而不是|not)\s*(?:雅思|ielts|托福|toefl)?\s*"
                  r"(?:task\s*[12]|小作文|大作文|邮件|email|综合写作|integrated writing|学术讨论)", " ", text)
    exams = {name for name, pattern in (("IELTS", r"雅思|ielts"), ("TOEFL", r"托福|toefl"),
                                       ("GENERAL", r"通用|general")) if re.search(pattern, text)}
    exam = next(iter(exams)) if len(exams) == 1 else None
    tasks = set()
    for name, pattern in (("Task 1", r"task\s*1(?!\d)|图表|小作文"), ("Task 2", r"task\s*2(?!\d)|议论文|大作文"),
                          ("Email", r"email|邮件"), ("Discussion", r"discussion|学术讨论"),
                          ("Integrated", r"integrated|综合写作")):
        if re.search(pattern, text):
            tasks.add(name)
    levels = {int(value) for value in re.findall(r"(?:band|score)\s*(\d{1,2})(?!\d|\.\d)", text)}
    if not levels and exam in {"IELTS", "TOEFL"}:
        levels = {int(value) for value in re.findall(r"(?<!\d)(\d{1,2})(?:\s*分)(?!制|钟)", text)}
    dimensions = {name for name, (pattern, _) in _DIMENSIONS.items() if re.search(pattern, text)}
    metadata = bool(re.search(r"系统|支持|来源|版本|换算|映射|输出键|孤立|参考量表|范围|\bversion\b|\bstored\b|\bsupport\b|convert", text))
    # A concrete rubric level takes precedence over incidental words such as
    # "stored" or "supports". Format metadata must not crowd out score evidence.
    metadata = (metadata or metadata_kind(question) is not None) and not levels and not quoted_spans(question)
    return Intent(exam, frozenset(tasks), frozenset(levels), frozenset(dimensions), metadata)


def section_intent(chunk: Chunk) -> Intent:
    section = chunk.section.lower()
    exam = source_exam(chunk.source)
    task = {key for key, pattern in (("Task 1", "task 1"), ("Task 2", "task 2"),
                                     ("Email", "email"), ("Discussion", "discussion"),
                                     ("Integrated", "integrated")) if pattern in section}
    level = re.search(r"(?:band|score)\s+(\d+)", section.split(" > ")[-1])
    return Intent(exam, frozenset(task), frozenset([int(level[1])]) if level else frozenset(), frozenset())


def constraint_score(intent: Intent, chunk: Chunk) -> float:
    info = section_intent(chunk)
    score = 0.0
    if intent.exam and info.exam:
        score += 6 if intent.exam == info.exam else -12
    if intent.tasks and info.tasks:
        score += 5 if intent.tasks & info.tasks else -10
    if intent.levels and info.levels:
        score += 10 if intent.levels & info.levels else -15
    if intent.metadata and not info.levels:
        score += 9
    body = chunk.text.removeprefix(chunk.section + "\n")
    for name in intent.dimensions:
        marker = _DIMENSIONS[name][1]
        if marker in body:
            score += 2
    return score


def heading_candidates(question: str, chunks: list[Chunk], source: str | tuple[str, ...] | None) -> list[Chunk]:
    """Recall by explicit exam/task/level metadata, NOT by known answers or IDs."""
    intent = parse_intent(question)
    quoted = quoted_spans(question)
    # Broad/ambiguous questions should not indiscriminately retrieve the entire corpus.
    if not quoted and not intent.metadata and (not intent.levels or not (intent.tasks or intent.exam)):
        return []
    matched = []
    for chunk in chunks:
        info = section_intent(chunk)
        if not matches_source(chunk.source, source):
            continue
        if intent.exam and info.exam and info.exam != intent.exam:
            continue
        if intent.tasks and info.tasks and not intent.tasks & info.tasks and not intent.metadata:
            continue
        level_match = bool(info.levels & intent.levels)
        phrase_match = any(span in chunk.text.lower() for span in quoted)
        metadata_match = intent.metadata and not info.levels
        if not level_match and not phrase_match and not metadata_match:
            continue
        matched.append(chunk)
    tools = interface_topics(question) if intent.metadata else frozenset()
    return sorted(matched, key=lambda c: (-constraint_score(intent, c) - interface_priority(tools, c), c.id))


def quoted_spans(question: str) -> list[str]:
    return [match.lower().strip() for match in re.findall(r"[‘“\"]([^’”\"]{12,250})[’”\"]", question)]


def rerank(question: str, hits: list, lexical_order: list[Chunk]) -> list:
    intent = parse_intent(question)
    quoted = quoted_spans(question)
    kind = metadata_kind(question) if intent.metadata else None
    tools = interface_topics(question) if intent.metadata else frozenset()
    lexical_rank = {c.id: i + 1 for i, c in enumerate(lexical_order)}
    # RRF remains the semantic base; explicit, user-supplied constraints get priority.
    def score(hit):
        lexical = 1 / lexical_rank[hit.chunk.id] if hit.chunk.id in lexical_rank else 0
        phrase = 12 if any(span in hit.chunk.text.lower() for span in quoted) else 0
        return hit.score * 100 + constraint_score(intent, hit.chunk) + lexical + phrase + metadata_priority(kind, hit.chunk) + interface_priority(tools, hit.chunk)
    return sorted(hits, key=lambda h: (-score(h), h.chunk.id))



def metadata_kind(question: str) -> str | None:
    text = question.lower()
    if interface_topics(text):
        return "tools"
    if re.search(r"输出键|映射|字段|取整|四舍五入|半分|词数|多少词|至少\s*\d+\s*词|个人观点|个人建议|"
                 r"\boutput\b|\bkeys?\b|\bschema\b|\bmapping\b|rounding|word count|minimum.*words", text):
        return "requirements"
    if re.search(r"系统|本应用|本工具|\bsystem\b|\bapp(?:lication)?\b", text):
        return "system"
    if re.search(r"来源|版权|机构|版本|所有|学术类|培训类|\bversion\b|\bsource\b|\bowner", text):
        return "provenance"
    if re.search(r"系统|支持|范围|参考量表|孤立|换算|\bstored\b|\bsupport\b|convert|"
                 r"时间|分钟|时长|限时|计时|多少题|题量|屏幕|拼写检查|词数统计|\bminutes?\b|"
                 r"\btiming\b|\bduration\b|spell.check|word.counter|on.screen|directions", text):
        return "format"
    return None


def metadata_priority(kind: str | None, chunk: Chunk) -> float:
    if kind is None or section_intent(chunk).levels:
        return 0.0
    section = chunk.section.lower()
    if kind == "requirements" and re.search(r"映射|mapping|requirements|directions|参考资料", section):
        return 18.0
    if kind == "system" and "本系统" in section:
        return 18.0
    if kind == "system" and " > " not in section and chunk.source in {
        "exam_rubrics/ielts.md", "exam_rubrics/toefl.md", "exam_rubrics/general.md"
    }:
        return 16.0
    if kind == "provenance" and " > " not in section:
        return 16.0
    if kind == "format":
        return 10.0
    return 6.0



def interface_topics(text: str) -> frozenset[str]:
    """Identify interface capabilities, not every mention of spelling in a rubric."""
    text = text.lower()
    interface = bool(re.search(
        r"界面|输入|自动|功能|工具|按钮|屏幕|红线|标红|提醒|检测|检查|校对|提示|统计|查看|显示|"
        r"\b(?:interface|editor|automati\w*|tool|feature|check\w*|correct\w*|"
        r"detect\w*|flag\w*|highlight\w*|underline\w*|display\w*|counter)\b", text))
    spelling = bool(re.search(r"拼写|拼错|错拼|错字|错词|\b(?:mis)?spell(?:ing|ed|ings)?\b|\btypos?\b", text))
    compact = bool(re.search(r"\bspell[-\s]?check(?:er|ing)?\b|\bauto[-\s]?correct(?:ion)?\b", text))
    count = bool(re.search(r"词数|字数|\bword[-\s]*(?:count(?:er|ing)?)\b", text))
    topics = set()
    if compact or (interface and spelling):
        topics.add("spelling")
    if count and (interface or re.search(r"词数统计|字数统计|word[-\s]*counter", text)):
        topics.add("word_count")
    return frozenset(topics)


def interface_priority(topics: frozenset[str], chunk: Chunk) -> float:
    if not topics or section_intent(chunk).levels:
        return 0.0
    # A capability heading applies across subtasks; a generic grammar paragraph
    # or a body mention of 'word counter' must not impersonate that capability.
    heading_topics = interface_topics(chunk.section.split(" > ")[-1])
    return 24.0 if topics & heading_topics else 0.0
