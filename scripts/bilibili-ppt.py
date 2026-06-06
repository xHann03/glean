#!/usr/bin/env python3
"""
B站课程视频 PPT 提取工具

从 ffmpeg 提取的帧序列中去除重复画面，保留幻灯片切换点，组装为 PDF。

用法:
    python bilibili-ppt.py <screenshot_dir> <output.pdf> [--threshold 0.90] [--min-interval 3]

依赖: Pillow (pip install Pillow)
"""

import sys
import argparse
from pathlib import Path
from PIL import Image


def perceptual_hash(img: Image.Image, hash_size: int = 16) -> str:
    """感知哈希：缩小为灰度 → 与均值比较 → 生成二进制串"""
    gray = img.convert("L").resize((hash_size, hash_size), Image.LANCZOS)
    pixels = list(gray.getdata())
    avg = sum(pixels) / len(pixels)
    return "".join("1" if p > avg else "0" for p in pixels)


def hamming_distance(h1: str, h2: str) -> int:
    return sum(c1 != c2 for c1, c2 in zip(h1, h2))


def deduplicate_slides(
    input_dir: str,
    similarity_threshold: float = 0.90,
    min_interval: int = 3,
    hash_size: int = 16,
) -> list[Path]:
    """
    遍历按文件名排序的截图，保留与前一张感知哈希差异超过阈值的帧。

    Args:
        input_dir: 截图目录
        similarity_threshold: 0-1，越高越严格（保留更多帧）
        min_interval: 最少间隔帧数，避免过渡动画产生的伪切换
        hash_size: 哈希矩阵边长
    Returns:
        去重后的文件路径列表（按原始顺序）
    """
    screenshots = sorted(Path(input_dir).glob("*.png"))
    if not screenshots:
        print("ERROR: No PNG files found in", input_dir)
        return []

    max_distance = hash_size * hash_size * (1 - similarity_threshold)

    unique: list[Path] = [screenshots[0]]
    prev_hash = perceptual_hash(Image.open(screenshots[0]), hash_size)
    frames_since_last = 0

    for shot in screenshots[1:]:
        frames_since_last += 1
        curr_hash = perceptual_hash(Image.open(shot), hash_size)
        dist = hamming_distance(prev_hash, curr_hash)

        if dist > max_distance and frames_since_last >= min_interval:
            unique.append(shot)
            prev_hash = curr_hash
            frames_since_last = 0

    return unique


def assemble_pdf(slide_paths: list[Path], output_path: str) -> None:
    """将图片列表按顺序组装为多页 PDF"""
    if not slide_paths:
        print("ERROR: No slides to assemble")
        return

    images = []
    first = Image.open(slide_paths[0]).convert("RGB")
    for p in slide_paths[1:]:
        images.append(Image.open(p).convert("RGB"))

    first.save(output_path, "PDF", save_all=True, append_images=images, resolution=150)
    print(f"OK: {output_path} ({len(slide_paths)} slides)")


def main():
    parser = argparse.ArgumentParser(description="B站课程视频 PPT 提取")
    parser.add_argument("input_dir", help="ffmpeg 提取帧的目录")
    parser.add_argument("output_pdf", help="输出 PDF 路径")
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.90,
        help="相似度阈值 0-1，越高保留越多帧 (default: 0.90)",
    )
    parser.add_argument(
        "--min-interval",
        type=int,
        default=3,
        help="最少间隔帧数，过滤过渡动画 (default: 3)",
    )
    args = parser.parse_args()

    screenshots = sorted(Path(args.input_dir).glob("*.png"))
    print(f"Total frames: {len(screenshots)}")

    unique = deduplicate_slides(
        args.input_dir,
        similarity_threshold=args.threshold,
        min_interval=args.min_interval,
    )
    print(f"Unique slides: {len(unique)}")

    if unique:
        assemble_pdf(unique, args.output_pdf)


if __name__ == "__main__":
    main()
