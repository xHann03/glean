#!/usr/bin/env python3
"""
逐字稿机械预清洗 — 不需要 LLM，纯规则处理

清理项：
- 高频口语填充词（嗯、啊、那个、就是说 等）
- 连续重复短语
- 冗余标点 / 空白
- 基础格式规范化

用法:
    python pre-clean.py <input.txt> [output.txt]
    不指定 output 时覆盖原文件

依赖: 无（纯标准库）
"""

import re
import sys
from pathlib import Path


FILLER_PATTERNS = [
    r"(?:^|(?<=\s|[，。！？、；：""]))(?:嗯|啊|呃|额|哦|噢|哈|唉)(?:嗯|啊|呃|额|哦|噢|哈|唉|[，、\s])*(?=[，。！？\s]|$)",
    r"(?:那个|那什么|就是说|怎么说呢|就是嘛|对对对|是是是|好好好|然后呢)(?:[，、]\s*(?:那个|那什么|就是说))*",
]

COMPILED_FILLERS = [re.compile(p) for p in FILLER_PATTERNS]


def remove_fillers(text: str) -> str:
    for pattern in COMPILED_FILLERS:
        text = pattern.sub("", text)
    return text


def collapse_punctuation(text: str) -> str:
    text = re.sub(r"[，、]{2,}", "，", text)
    text = re.sub(r"。{2,}", "。", text)
    text = re.sub(r"[！]{2,}", "！", text)
    text = re.sub(r"[？]{2,}", "？", text)
    text = re.sub(r"(?:，\s*。|。\s*，)", "。", text)
    text = re.sub(r"^\s*[，、。]\s*", "", text, flags=re.MULTILINE)
    return text


def collapse_whitespace(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(lines)


def remove_repeated_phrases(text: str) -> str:
    """去除连续重复的短语，如 "对对对对" → "对" """
    text = re.sub(r"([\u4e00-\u9fff]{1,4})\1{2,}", r"\1", text)
    return text


def clean(text: str) -> str:
    text = remove_fillers(text)
    text = remove_repeated_phrases(text)
    text = collapse_punctuation(text)
    text = collapse_whitespace(text)
    return text.strip()


def main():
    if len(sys.argv) < 2:
        print("Usage: python pre-clean.py <input.txt> [output.txt]")
        sys.exit(1)

    input_path = Path(sys.argv[1])
    output_path = Path(sys.argv[2]) if len(sys.argv) > 2 else input_path

    raw = input_path.read_text(encoding="utf-8")
    cleaned = clean(raw)

    reduction = (1 - len(cleaned) / len(raw)) * 100 if raw else 0
    output_path.write_text(cleaned, encoding="utf-8")
    print(f"OK: {len(raw)} → {len(cleaned)} chars ({reduction:.1f}% reduced)")


if __name__ == "__main__":
    main()
