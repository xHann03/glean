#!/usr/bin/env python3
"""
Podcast Pipeline — 批量处理播客笔记
支持小宇宙 / Apple Podcasts，使用兼容 OpenAI 格式的 LLM API 做 AI 步骤

用法:
    python podcast_pipeline.py <url1> [url2 ...]
    python podcast_pipeline.py --file urls.txt    # 从文件读取 URL 列表（每行一个）
    python podcast_pipeline.py --resume           # 继续所有有缓存但未完成的任务

并行策略:
    Phase 1  fetch + download    → asyncio 并发（各集独立）
    Phase 2  通义千问 CDP 转写   → 串行（优先）；不可用时回退 Whisper
    Phase 3  LLM 清洗/生成      → asyncio 并发（纯 API 调用）
    Phase 4  交互评分            → 串行（需要用户输入）
    Phase 5  写文件 + 飞书同步   → 异步并发

Checkpoint: 每步结果写 /tmp/podcast_pipeline/<url_hash>/，重跑可断点续行。

依赖安装:
    pip install httpx zhconv
    pip install playwright && playwright install chromium   # 小宇宙必须
    pip install openai-whisper                              # 通义不可用时回退

环境变量（在 .env 或 shell 中配置）:
    LLM_API_KEY    = "sk-..."          # LLM API 密钥（必须）
    LLM_BASE_URL   = "https://..."     # API 地址（默认 https://api.openai.com/v1）
    LLM_MODEL_FAST = "gpt-4o-mini"    # 清洗用模型（默认见下方常量）
    LLM_MODEL_SMART= "gpt-4o"         # 笔记生成用模型（默认见下方常量）
    PKM_BASE_DIR   = "~/Documents/pkm" # 笔记保存根目录

    兼容任何 OpenAI-compatible API：OpenAI、Anthropic（通过兼容层）、
    云雾（yunwu.ai）、OpenRouter、本地 Ollama 等。

转写策略（Phase 2）:
    优先：通义千问音视频速读（CDP，需 Chrome 开启 remote-debugging + 已登录 qianwen.com）
    回退：本地 Whisper（离线可用，M1 约 20min/小时音频）
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

# ─────────────────────────── 路径常量 ───────────────────────────

SKILL_DIR    = Path(__file__).resolve().parent.parent   # skill/ 目录
PRE_CLEAN    = SKILL_DIR / "scripts/pre-clean.py"
CACHE_ROOT   = Path("/tmp/podcast_pipeline")
FEISHU_BASE  = "https://open.feishu.cn/open-apis"


# ─────────────────────────── 环境配置 ───────────────────────────

def _load_env() -> dict:
    env: dict = {}
    env_path = SKILL_DIR / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    # 系统环境变量优先
    env.update({k: v for k, v in os.environ.items()
                if k in env or k.startswith("LLM_") or k.startswith("YUNWU") or k.startswith("FEISHU") or k == "PKM_BASE_DIR"})
    return env

ENV = _load_env()

# ─────────────────────────── LLM API 配置 ───────────────────────────
# 兼容任何 OpenAI-compatible 接口（OpenAI、云雾、OpenRouter、Ollama 等）

LLM_BASE_URL   = ENV.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
LLM_MODEL_FAST  = ENV.get("LLM_MODEL_FAST",  "claude-opus-4-6")   # 清洗用
LLM_MODEL_SMART = ENV.get("LLM_MODEL_SMART", "claude-opus-4-6")   # 笔记生成用

# 笔记保存根目录（可在 .env 中配置 PKM_BASE_DIR）
_pkm_base = ENV.get("PKM_BASE_DIR", "~/Documents/pkm")
PKM_DIR   = Path(_pkm_base).expanduser() / "podcast"

def get_api_key() -> str:
    # 优先 LLM_API_KEY，兼容旧版 YUNWU_API_KEY
    key = ENV.get("LLM_API_KEY") or ENV.get("YUNWU_API_KEY") or \
          os.environ.get("LLM_API_KEY") or os.environ.get("YUNWU_API_KEY", "")
    if not key:
        key = input("\n请输入 LLM API Key (LLM_API_KEY): ").strip()
    return key


# ─────────────────────────── Checkpoint ───────────────────────────

class Checkpoint:
    """管理单集播客的处理进度和缓存文件"""

    def __init__(self, url: str):
        url_hash = hashlib.md5(url.encode()).hexdigest()[:12]
        self.dir = CACHE_ROOT / url_hash
        self.dir.mkdir(parents=True, exist_ok=True)
        self.url = url
        # 按步骤编号存文件，便于查看中间结果
        self.meta_file    = self.dir / "01_meta.json"
        self.audio_file   = self.dir / "02_audio.mp3"
        self.raw_file     = self.dir / "03_raw.txt"
        self.pre_file     = self.dir / "04_pre.txt"
        self.clean_file   = self.dir / "05_clean.txt"
        self.notes_file   = self.dir / "06_notes.md"
        self.rating_file  = self.dir / "07_rating.json"
        self.final_file   = self.dir / "08_final_path.txt"   # 存输出路径
        self.feishu_file  = self.dir / "09_feishu.json"

    def load_meta(self) -> Optional[dict]:
        return json.loads(self.meta_file.read_text()) if self.meta_file.exists() else None

    def save_meta(self, meta: dict):
        self.meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2))

    def load_rating(self) -> Optional[dict]:
        return json.loads(self.rating_file.read_text()) if self.rating_file.exists() else None

    def save_rating(self, rating: dict):
        self.rating_file.write_text(json.dumps(rating, ensure_ascii=False, indent=2))

    def load_feishu(self) -> Optional[dict]:
        return json.loads(self.feishu_file.read_text()) if self.feishu_file.exists() else None

    def save_feishu(self, result: dict):
        self.feishu_file.write_text(json.dumps(result, ensure_ascii=False, indent=2))

    def all_done(self) -> bool:
        return self.feishu_file.exists()


# ─────────────────────────── Phase 1: Fetch ───────────────────────────

async def _fetch_xiaoyuzhou(url: str, cp: Checkpoint) -> dict:
    """Playwright + stealth 抓取小宇宙（绕过反爬）"""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("  [fetch] ✗ playwright 未安装: pip install playwright && playwright install chromium")
        return {"title": url, "source_url": url, "platform": "xiaoyuzhou",
                "cover_url": "", "show_notes": "", "audio_url": "", "podcast_name": ""}

    try:
        from playwright_stealth import stealth_async
        _has_stealth = True
    except ImportError:
        _has_stealth = False

    print("  [fetch] playwright 启动中（小宇宙）...")
    meta: dict = {"source_url": url, "platform": "xiaoyuzhou"}
    audio_urls: list = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-infobars",
                "--window-size=1280,800",
            ],
        )
        ctx = await browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            extra_http_headers={
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"macOS"',
            },
        )
        page = await ctx.new_page()

        # stealth 模式：抹除 navigator.webdriver 等自动化指纹
        if _has_stealth:
            await stealth_async(page)
        else:
            await page.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
                window.chrome = {runtime: {}};
            """)

        # 拦截音频请求
        def _on_req(req):
            if any(x in req.url for x in (".mp3", ".m4a", ".aac", "/audio/", "media")):
                audio_urls.append(req.url)
        page.on("request", _on_req)

        await page.goto(url, wait_until="networkidle", timeout=45000)
        await page.wait_for_timeout(3000)

        # 检测是否被拦截
        raw_title = await page.title()
        if any(x in raw_title.lower() for x in ["403", "forbidden", "blocked", "captcha"]):
            print(f"  [fetch] ✗ 被拦截: {raw_title}，尝试 Jina 回退...")
            await browser.close()
            return await _fetch_xiaoyuzhou_jina(url)

        meta["title"] = re.sub(r"\s*[-|｜]\s*小宇宙.*$", "", raw_title).strip()

        # 封面 og:image
        try:
            meta["cover_url"] = await page.get_attribute('meta[property="og:image"]', "content") or ""
        except Exception:
            meta["cover_url"] = ""

        # show notes
        for sel in [".description", ".shownotes", "[class*='desc']", "[class*='note']",
                    "[class*='EpisodeDetail']", "article"]:
            try:
                text = await page.inner_text(sel, timeout=2000)
                if text and len(text) > 50:
                    meta["show_notes"] = text.strip()
                    break
            except Exception:
                continue
        meta.setdefault("show_notes", "")

        # 节目名
        for sel in ["[class*='podcastName']", "[class*='podcast-name']",
                    "[class*='show-title']", "[class*='ShowName']"]:
            try:
                name = await page.inner_text(sel, timeout=1500)
                if name:
                    meta["podcast_name"] = name.strip()
                    break
            except Exception:
                continue
        meta.setdefault("podcast_name", "")

        # audio src（先从 <audio> 标签取，再从拦截到的请求取）
        try:
            src = await page.eval_on_selector("audio", "el => el.src")
            if src:
                audio_urls.insert(0, src)
        except Exception:
            pass

        meta["audio_url"] = audio_urls[0] if audio_urls else ""
        await browser.close()

    return meta


async def _fetch_xiaoyuzhou_jina(url: str) -> dict:
    """Jina 回退：从小宇宙页面提取基本元数据（无音频 URL）"""
    import httpx
    print("  [fetch] Jina 回退抓取小宇宙元数据...")
    meta: dict = {"source_url": url, "platform": "xiaoyuzhou",
                  "audio_url": "", "cover_url": "", "show_notes": "", "podcast_name": ""}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(
                f"https://r.jina.ai/{url}",
                headers={"User-Agent": "Mozilla/5.0", "Accept": "text/plain"},
            )
            text = resp.text
        m = re.search(r"#\s+(.+)", text)
        meta["title"] = m.group(1).strip() if m else url
        # show notes：取正文前 3000 字
        meta["show_notes"] = text[:3000]
        print(f"  [fetch] ✓ Jina 回退成功（无音频 URL，需手动下载）: {meta['title']}")
    except Exception as e:
        meta["title"] = url
        print(f"  [fetch] ✗ Jina 也失败: {e}")
    return meta


async def _fetch_apple(url: str, cp: Checkpoint) -> dict:
    """httpx + Jina 抓取 Apple Podcasts"""
    import httpx
    print("  [fetch] httpx 抓取 Apple Podcasts...")
    meta: dict = {"source_url": url, "platform": "apple"}

    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        try:
            resp = await client.get(f"https://r.jina.ai/{url}",
                                     headers={"User-Agent": "Mozilla/5.0"})
            text = resp.text
        except Exception:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            text = resp.text

    m = re.search(r"<title>(.*?)</title>", text, re.IGNORECASE)
    meta["title"] = re.sub(r"\s*on Apple Podcasts.*$", "", m.group(1)).strip() if m else url

    m = re.search(r'og:image[^>]*content="([^"]+)"', text, re.DOTALL)
    meta["cover_url"] = m.group(1) if m else ""
    meta["show_notes"] = ""
    meta["audio_url"]  = ""
    meta["podcast_name"] = ""
    return meta


async def fetch_metadata(url: str, cp: Checkpoint) -> dict:
    if cp.meta_file.exists():
        print("  [fetch] ✓ 使用缓存元数据")
        return cp.load_meta()  # type: ignore

    if "xiaoyuzhoufm.com" in url:
        meta = await _fetch_xiaoyuzhou(url, cp)
    elif "podcasts.apple.com" in url:
        meta = await _fetch_apple(url, cp)
    else:
        meta = {"title": url, "source_url": url, "platform": "unknown",
                "cover_url": "", "show_notes": "", "audio_url": "", "podcast_name": ""}

    cp.save_meta(meta)
    print(f"  [fetch] ✓ {meta.get('title', '未知')}")
    return meta


# ─────────────────────────── Phase 2: Transcribe ───────────────────────────

# ── 通义千问辅助 ──────────────────────────────────────────────

def _extract_docx_text(docx_path: Path) -> str:
    """从通义导出的 docx 提取纯文本（无需第三方依赖）"""
    import zipfile
    import xml.etree.ElementTree as ET
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(docx_path) as z:
        with z.open("word/document.xml") as f:
            tree = ET.parse(f)
    lines = []
    for p in tree.findall(".//w:p", ns):
        text = "".join(r.text or "" for r in p.findall(".//w:t", ns))
        if text.strip():
            lines.append(text.strip())
    # 跳过通义导出的文件名行和日期行
    start = 0
    for i, line in enumerate(lines[:6]):
        if re.match(r"^\d{4}年\d{2}月\d{2}日", line) or line.startswith("发言人"):
            start = i
            break
    return "\n".join(lines[start:])


def _cdp(method: str, path: str, **kwargs):
    """调用本地 CDP proxy（http://localhost:3456）
    
    POST 请求支持两种传参方式：
    - json=: 传 dict（如 setFiles 的 selector/files）
    - content=: 传 JS 代码字符串（如 eval），自动转为 text/plain body
    """
    import httpx as _hx
    url = f"http://localhost:3456{path}"
    if method == "GET":
        return _hx.get(url, timeout=30, **kwargs)
    # POST: 如果 content 是字符串，作为纯文本 body 发送
    if "content" in kwargs and isinstance(kwargs["content"], str):
        text_body = kwargs.pop("content")
        return _hx.post(url, content=text_body.encode("utf-8"),
                        headers={"Content-Type": "text/plain; charset=utf-8"},
                        timeout=30, **kwargs)
    return _hx.post(url, timeout=30, **kwargs)


async def transcribe_tongyi_cdp(cp: Checkpoint) -> bool:
    """通义千问音视频速读转写（CDP 方式）
    需要：Chrome 开启 remote-debugging + 已登录 qianwen.com
    """
    if cp.raw_file.exists() and cp.raw_file.stat().st_size > 100:
        print("  [tongyi] ✓ 使用缓存转写稿")
        return True
    if not cp.audio_file.exists():
        return False

    # 检查 CDP proxy 是否就绪
    try:
        import httpx as _hx
        r = _hx.get("http://localhost:3456/health", timeout=3)
        if r.status_code != 200:
            raise Exception
    except Exception:
        print("  [tongyi] ⚠ CDP proxy 未运行，回退 Whisper")
        return False

    print(f"  [tongyi] 打开通义千问音视频速读...")
    tid = _cdp("GET", "/new?url=https://www.qianwen.com/discover/audioread").json()["targetId"]

    try:
        await asyncio.sleep(8)

        # 上传音频
        print(f"  [tongyi] 上传 {cp.audio_file.name} ({cp.audio_file.stat().st_size // 1024 // 1024}MB)...")
        _cdp("POST", f"/setFiles?target={tid}",
             json={"selector": "input[type=file]", "files": [str(cp.audio_file)]})
        await asyncio.sleep(3)

        # 选"多人讨论"（忽略失败）
        _cdp("POST", f"/eval?target={tid}",
             content='[...document.querySelectorAll("*")].find(el=>el.innerText?.trim()==="多人讨论"&&el.offsetWidth>0)?.click()')
        await asyncio.sleep(1)

        # 点确认
        _cdp("POST", f"/clickAt?target={tid}", content=".ant-btn-primary")
        await asyncio.sleep(5)

        # 轮询等待转写完成（最多 15 分钟，每 10 秒刷一次）
        print("  [tongyi] 等待转写完成（最多 15 分钟）...")
        done = False
        for attempt in range(90):
            await asyncio.sleep(10)
            _cdp("GET", f"/navigate?target={tid}&url=https://www.qianwen.com/discover/audioread")
            await asyncio.sleep(5)
            rows = _cdp("POST", f"/eval?target={tid}",
                        content='document.body.innerText').json().get("value", "")
            audio_name = cp.audio_file.stem  # e.g. "02_audio"
            if audio_name in rows and re.search(r"\d{2}:\d{2}:\d{2}", rows) and "解析中" not in rows:
                print(f"  [tongyi] ✓ 转写完成（{(attempt + 1) * 10}s）")
                done = True
                break
            if attempt % 3 == 2:
                print(f"  [tongyi]   ... 已等待 {(attempt + 1) * 10}s")

        if not done:
            print("  [tongyi] ✗ 超时，回退 Whisper")
            _cdp("GET", f"/close?target={tid}")
            return False

        # 进入转写详情
        _cdp("POST", f"/eval?target={tid}",
             content=f'[...document.querySelectorAll(".sc-fRfEKy,[class*=row-box],[class*=item],[class*=card]")].find(el=>el.innerText?.includes("{cp.audio_file.stem}"))?.click()')
        await asyncio.sleep(6)

        # ── 策略 A：直接从页面抓取转写文本（更可靠）──
        print("  [tongyi] 尝试从页面提取转写文本...")
        page_text = ""
        for extract_attempt in range(3):
            try:
                # 尝试多种选择器提取转写内容区域
                for js_code in [
                    # 选择器1：转写内容区域的段落
                    '[...document.querySelectorAll("[class*=content] p, [class*=transcript] p, [class*=text-content] p, [class*=paragraph]")].map(el=>el.innerText).filter(t=>t.trim()).join("\\n")',
                    # 选择器2：带时间戳的发言人内容
                    '[...document.querySelectorAll("[class*=speaker], [class*=segment], [class*=sentence]")].map(el=>el.innerText).filter(t=>t.trim()).join("\\n")',
                    # 选择器3：主内容区域全文
                    '(document.querySelector("[class*=detail-content], [class*=article], [class*=main-content], main, article") || document.body).innerText',
                ]:
                    result = _cdp("POST", f"/eval?target={tid}", content=js_code)
                    val = result.json().get("value", "")
                    if val and len(val) > 200:
                        page_text = val
                        break
                if page_text:
                    break
            except Exception:
                pass
            await asyncio.sleep(3)

        if page_text and len(page_text) > 200:
            # 清理页面杂质（导航栏、按钮文字等）
            lines = page_text.splitlines()
            clean_lines = []
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                # 跳过UI元素文字
                if any(kw in line for kw in ["登录", "注册", "导出", "复制", "分享", "音视频速读",
                                              "通义千问", "上传", "开始使用", "新建"]):
                    if len(line) < 20:
                        continue
                clean_lines.append(line)
            page_text = "\n".join(clean_lines)

        if page_text and len(page_text) > 200:
            cp.raw_file.write_text(page_text, encoding="utf-8")
            _cdp("GET", f"/close?target={tid}")
            print(f"  [tongyi] ✓ 页面提取完成 {len(page_text):,} 字符")
            return True

        # ── 策略 B：回退到 docx 导出 ──
        print("  [tongyi] 页面提取不足，尝试导出 docx...")
        downloads = Path("~/Downloads").expanduser()
        before = {f: f.stat().st_mtime for f in downloads.glob("*.docx")}

        # 点工具栏「导出」
        for js_click in [
            '[...document.querySelectorAll("button")].find(el=>el.innerText?.trim()==="导出")?.click()',
            '[...document.querySelectorAll("button,div[role=button]")].find(el=>/导出/.test(el.innerText))?.click()',
            '[...document.querySelectorAll("[class*=export],[class*=download]")].find(el=>el.offsetWidth>0)?.click()',
        ]:
            try:
                _cdp("POST", f"/eval?target={tid}", content=js_click)
            except Exception:
                pass
        await asyncio.sleep(3)

        # 尝试点弹窗蓝色确认按钮
        for sel in [".ant-btn-primary", "button[class*=primary]", "[class*=confirm]",
                    ".sc-gnVZno", "[class*=modal] button"]:
            try:
                r = _cdp("POST", f"/clickAt?target={tid}", content=sel)
                if r.json().get("clicked"):
                    break
            except Exception:
                pass
        await asyncio.sleep(2)

        # 再点一次（有些弹窗需要两步确认）
        for sel in [".ant-btn-primary", "button[class*=primary]"]:
            try:
                _cdp("POST", f"/clickAt?target={tid}", content=sel)
            except Exception:
                pass

        # 等待 docx 下载（60s）
        new_docx = None
        for _ in range(60):
            await asyncio.sleep(1)
            for f in downloads.glob("*.docx"):
                if f not in before or f.stat().st_mtime > before.get(f, 0):
                    new_docx = f
                    break
            if new_docx:
                break

        _cdp("GET", f"/close?target={tid}")

        if not new_docx:
            print("  [tongyi] ✗ docx 也未下载成功，回退 Whisper")
            return False

        text = _extract_docx_text(new_docx)
        cp.raw_file.write_text(text, encoding="utf-8")
        print(f"  [tongyi] ✓ 转写完成 {len(text):,} 字符（来自 {new_docx.name}）")
        return True

    except Exception as e:
        print(f"  [tongyi] ✗ 异常: {e}")
        try:
            _cdp("GET", f"/close?target={tid}")
        except Exception:
            pass
        return False


def download_audio(audio_url: str, cp: Checkpoint) -> bool:
    if not audio_url:
        return False
    if cp.audio_file.exists() and cp.audio_file.stat().st_size > 10_000:
        print("  [audio] ✓ 使用缓存音频")
        return True

    print("  [audio] 下载音频...")
    r = subprocess.run(
        ["curl", "-L", "--retry", "3", "--connect-timeout", "30",
         "-H", "User-Agent: Mozilla/5.0",
         "-o", str(cp.audio_file), audio_url],
        capture_output=True
    )
    if r.returncode == 0 and cp.audio_file.exists():
        size_mb = cp.audio_file.stat().st_size / 1024 / 1024
        print(f"  [audio] ✓ {size_mb:.1f} MB")
        return True
    print(f"  [audio] ✗ 下载失败")
    return False


def _is_apple_silicon() -> bool:
    try:
        r = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                           capture_output=True, text=True)
        return "Apple" in r.stdout
    except Exception:
        return False


def transcribe_whisper(cp: Checkpoint) -> bool:
    """转录音频：Apple Silicon 优先用 mlx-whisper（快 ~20x），否则用 openai-whisper"""
    if cp.raw_file.exists() and cp.raw_file.stat().st_size > 100:
        print("  [whisper] ✓ 使用缓存逐字稿")
        return True
    if not cp.audio_file.exists():
        return False

    use_mlx = _is_apple_silicon() and \
              subprocess.run(["python3", "-c", "import mlx_whisper"],
                             capture_output=True).returncode == 0
    if use_mlx:
        return _transcribe_mlx(cp)
    return _transcribe_cpu(cp)


def _transcribe_mlx(cp: Checkpoint) -> bool:
    """mlx-whisper：Apple Silicon 专用，约 4-6 分钟转录 1 小时音频"""
    print("  [whisper] mlx-whisper 转录中（Apple Silicon，约 4-6 min）...")
    script = f"""
import mlx_whisper
result = mlx_whisper.transcribe(
    r"{cp.audio_file}",
    path_or_hf_repo="mlx-community/whisper-medium-mlx",
    language="zh",
    verbose=False,
)
text = "\\n".join(s["text"].strip() for s in result["segments"] if s["text"].strip())
open(r"{cp.raw_file}", "w", encoding="utf-8").write(text)
print(f"OK segments={{len(result['segments'])}}")
"""
    r = subprocess.run(["python3", "-c", script],
                       capture_output=True, text=True, timeout=1800)
    if cp.raw_file.exists() and cp.raw_file.stat().st_size > 100:
        print("  [whisper] ✓ mlx 转录完成")
        return True
    print(f"  [whisper] ✗ mlx 失败，回退 CPU\n{r.stderr[:300]}")
    return _transcribe_cpu(cp)


def _transcribe_cpu(cp: Checkpoint) -> bool:
    """openai-whisper CPU 转录（回退方案）"""
    if subprocess.run(["which", "whisper"], capture_output=True).returncode != 0:
        print("  [whisper] ✗ 未安装，请运行: pip install openai-whisper")
        return False
    print("  [whisper] openai-whisper CPU 转录中（较慢）...")
    r = subprocess.run([
        "whisper", str(cp.audio_file),
        "--model", "medium", "--language", "zh",
        "--output_format", "txt", "--output_dir", str(cp.dir),
        "--fp16", "False",
    ], capture_output=True, text=True)
    expected = cp.dir / f"{cp.audio_file.stem}.txt"
    if expected.exists():
        expected.rename(cp.raw_file)
        print("  [whisper] ✓ 转录完成")
        return True
    print(f"  [whisper] ✗ 失败: {r.stderr[:200]}")
    return False


def pre_clean(cp: Checkpoint) -> bool:
    if cp.pre_file.exists():
        print("  [pre-clean] ✓ 使用缓存")
        return True
    src = cp.raw_file
    if not src.exists():
        return False
    r = subprocess.run(
        ["python3", str(PRE_CLEAN), str(src), str(cp.pre_file)],
        capture_output=True, text=True
    )
    if r.returncode == 0:
        print(f"  [pre-clean] ✓ {r.stdout.strip()}")
        return True
    print(f"  [pre-clean] ✗ {r.stderr[:100]}")
    return False


# ─────────────────────────── Phase 3: LLM ───────────────────────────

def _llm_chat(model: str, messages: list, max_tokens: int = 4096,
              temperature: float = 0.7) -> str:
    """调用 LLM API（OpenAI 兼容格式），返回 assistant 回复文本"""
    import httpx

    url = f"{LLM_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {get_api_key()}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }

    timeout = httpx.Timeout(120.0, connect=15.0)
    resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


async def llm_clean_transcript(cp: Checkpoint, meta: dict) -> bool:
    """LLM（快速模型）：语义清洗逐字稿"""
    if cp.clean_file.exists() and cp.clean_file.stat().st_size > 100:
        print("  [clean] ✓ 使用缓存清洗稿")
        return True

    src = cp.pre_file if cp.pre_file.exists() else cp.raw_file
    if not src.exists():
        print("  [clean] ⚠ 无逐字稿，跳过")
        return False

    transcript = src.read_text(encoding="utf-8")
    show_notes = meta.get("show_notes", "")
    print(f"  [clean] LLM 语义清洗中（{len(transcript):,} 字符，模型: {LLM_MODEL_FAST}）...")

    prompt = f"""你是播客逐字稿校对助手。请对以下逐字稿进行语义清洗，输出清洗后的**完整**文本。

节目信息（专有名词校验锚点）：
{show_notes[:2000] if show_notes else "（无节目简介）"}

清洗规则：
1. 同音字/谐音修正：修正 Whisper 常见误识别，对专有名词根据节目信息校正
2. 不确定处标记 [?]
3. 人称代词：根据上下文修正错误的「他/她」
4. 全文输出**简体中文**
5. 成段：将一句一行合并为自然段落，每段 3-6 句，按话题/语义边界划分，段落间留空行
6. 保留原文风格，不改写内容实质

逐字稿（前 20000 字）：
{transcript[:20000]}

直接输出清洗后的完整逐字稿，不加任何说明。"""

    try:
        cleaned = _llm_chat(
            model=LLM_MODEL_FAST,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=8192,
            temperature=0.3,
        )
        cp.clean_file.write_text(cleaned, encoding="utf-8")
        print(f"  [clean] ✓ 清洗完成（{len(cleaned):,} 字符）")
        return True
    except Exception as e:
        print(f"  [clean] ✗ API 调用失败: {e}")
        return False


async def llm_generate_notes(cp: Checkpoint, meta: dict) -> bool:
    """LLM（智能模型）：生成结构化笔记（不含逐字稿正文）"""
    if cp.notes_file.exists() and cp.notes_file.stat().st_size > 200:
        print("  [notes] ✓ 使用缓存笔记")
        return True

    src = cp.clean_file if cp.clean_file.exists() else cp.pre_file
    if not src.exists():
        print("  [notes] ⚠ 无逐字稿，跳过")
        return False

    transcript = src.read_text(encoding="utf-8")
    show_notes = meta.get("show_notes", "")
    title = meta.get("title", "")
    print(f"  [notes] LLM 生成笔记中（模型: {LLM_MODEL_SMART}）...")

    prompt = f"""你是播客内容提炼助手。根据逐字稿生成结构化笔记。

节目标题：{title}
节目简介：{show_notes[:1500] if show_notes else "（无）"}

请输出以下各部分（**不含**逐字稿本体，仅输出 Markdown，无额外说明）：

格式：
> 3-5 句摘要，概括本集核心内容。

## take-away

- 从逐字稿直接摘取的金句原文，以句号结尾。
（共 8-12 条，不加说话人归属）

## mindmap

1. 一级主题A
	1. 子要点
	2. 子要点
2. 一级主题B
	1. 子要点

## todo

### 行动类

- 可立即执行的行动建议（无则省略整个 section）

### 信息类

- 推荐《书名》—— 一句话理由（无则省略整个 section）

**标签** #tag1 #tag2 #tag3

---

逐字稿（前 15000 字）：
{transcript[:15000]}"""

    try:
        notes = _llm_chat(
            model=LLM_MODEL_SMART,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=4096,
            temperature=0.7,
        )
        cp.notes_file.write_text(notes, encoding="utf-8")
        print("  [notes] ✓ 笔记生成完成")
        return True
    except Exception as e:
        print(f"  [notes] ✗ API 调用失败: {e}")
        return False


# ─────────────────────────── Phase 4: 收集评分 ───────────────────────────

def collect_rating(cp: Checkpoint, meta: dict) -> dict:
    if cp.rating_file.exists():
        print("  [rating] ✓ 使用缓存评分")
        return cp.load_rating()  # type: ignore

    title = meta.get("title", "未知")
    print(f"\n{'='*52}")
    print(f"  📻  {title}")
    print(f"{'='*52}")

    # 评分
    while True:
        stars = input("  评分 (1-5 星): ").strip()
        if stars in "12345" and len(stars) == 1:
            rating_num = int(stars)
            break
        print("  请输入 1-5 的整数")

    # 收听时间：支持 1/2 快捷键，也可直接输入 YYYY-MM-DD 或 MM-DD
    print("  收听时间: [1]今天  [2]昨天  或直接输入日期 (如 2026-03-21 或 03-21)")
    today = datetime.now()
    while True:
        choice = input("  选择: ").strip().replace(".", "-").replace("/", "-")
        if choice == "1":
            listen_date = today.strftime("%Y-%m-%d")
            break
        elif choice == "2":
            listen_date = (today - timedelta(days=1)).strftime("%Y-%m-%d")
            break
        elif re.match(r"^\d{4}-\d{2}-\d{2}$", choice):
            listen_date = choice
            break
        elif re.match(r"^\d{2}-\d{2}$", choice):
            # MM-DD 补当前年份
            listen_date = f"{today.year}-{choice}"
            break
        else:
            print("  请输入 1、2 或日期（如 2026-03-21）")

    comment = input("  Comment（可留空直接回车）: ").strip()

    dt = datetime.strptime(listen_date, "%Y-%m-%d")
    rating = {
        "rating_num":   rating_num,
        "rating_stars": "⭐" * rating_num,
        "comment":      comment,
        "listen_date":  listen_date,
        "listen_ts_ms": int(dt.timestamp() * 1000),
    }
    cp.save_rating(rating)
    return rating


# ─────────────────────────── Phase 5a: 组装写文件 ───────────────────────────

def _slugify(text: str, max_len: int = 40) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff]", "-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text[:max_len]


def assemble_and_write(cp: Checkpoint, meta: dict, rating: dict) -> Path:
    # 如果已经写过，直接返回路径
    if cp.final_file.exists():
        saved_path = Path(cp.final_file.read_text().strip())
        if saved_path.exists():
            print(f"  [write] ✓ 已存在: {saved_path.name}")
            return saved_path

    title       = meta.get("title", "未知")
    podcast_name= meta.get("podcast_name", "")
    source_url  = meta.get("source_url", "")
    listen_date = rating["listen_date"]
    stars       = rating["rating_stars"]
    comment     = rating.get("comment", "")

    notes_md    = cp.notes_file.read_text(encoding="utf-8") if cp.notes_file.exists() else ""
    transcript  = cp.clean_file.read_text(encoding="utf-8") if cp.clean_file.exists() else \
                  (cp.pre_file.read_text(encoding="utf-8") if cp.pre_file.exists() else "")

    # 提取摘要（> 开头的行）
    summary_lines = [l for l in notes_md.splitlines() if l.startswith("> ")]
    summary = "\n".join(summary_lines) if summary_lines else "> （暂无摘要）"

    # 提取标签
    tags_match = re.search(r"\*\*标签\*\*\s*(#\S+(?:[ \t]+#\S+)*)", notes_md)
    tags = tags_match.group(1) if tags_match else ""

    # 去掉 notes 末尾的标签行，以及顶部摘要（已单独放置）
    notes_body = re.sub(r"\*\*标签\*\*.*", "", notes_md, flags=re.DOTALL).strip()
    notes_body = re.sub(r"^>.*?(?=\n##|\Z)", "", notes_body, flags=re.DOTALL).strip()

    transcript_section = f"\n## 逐字稿\n\n{transcript}\n" if transcript else ""

    md = f"""# {title}

**节目** {podcast_name} ｜ **日期** {listen_date} ｜ **来源** {source_url}
**标签** {tags}

**评分** {stars}

{summary}

{notes_body}
{transcript_section}
## Comment

**评分** {stars}

{comment}
""".strip()

    filename = f"{listen_date}-{_slugify(title)}.md"
    out_path = PKM_DIR / filename
    PKM_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    cp.final_file.write_text(str(out_path))
    print(f"  [write] ✓ {out_path}")
    return out_path


# ─────────────────────────── Phase 5b: 飞书同步 ───────────────────────────

def _md_to_feishu_blocks(md: str) -> list:
    """
    简单 Markdown → 飞书 block 列表
    支持: H1/H2/H3, > 引用, - bullet, 1. ordered, **bold**, | 表格 |, 空行
    """
    def text_elem(content: str, bold: bool = False) -> dict:
        style: dict = {}
        if bold:
            style["bold"] = True
        return {"text_run": {"content": content,
                              "text_element_style": style}}

    def inline_parse(line: str) -> list:
        """处理行内 **bold**"""
        parts = re.split(r"(\*\*[^*]+\*\*)", line)
        return [text_elem(p[2:-2], bold=True) if p.startswith("**") and p.endswith("**")
                else text_elem(p)
                for p in parts if p]

    def _parse_table_row(line: str) -> list[str]:
        """解析 Markdown 表格行，返回各列内容"""
        line = line.strip()
        if line.startswith("|"):
            line = line[1:]
        if line.endswith("|"):
            line = line[:-1]
        return [cell.strip() for cell in line.split("|")]

    def _is_separator_row(line: str) -> bool:
        """判断是否为表格分隔行（如 |---|---|---| 或 |:---:|---:|）"""
        cells = _parse_table_row(line)
        return all(re.match(r"^:?-{2,}:?$", c.strip()) for c in cells if c.strip())

    _TYPE = {2: "text", 3: "heading1", 4: "heading2", 5: "heading3",
             12: "bullet", 13: "ordered"}

    def block(btype: int, elems: list) -> dict:
        name = _TYPE.get(btype, "text")
        return {"block_type": btype, name: {"elements": elems}}

    blocks: list = []
    # 收集连续引用行，最后合并为 quote_container
    quote_buf: list[str] = []
    # 收集连续表格行
    table_buf: list[str] = []

    def flush_quotes():
        """将缓冲的引用行打包成 (quote_container, [子 text 块])"""
        if not quote_buf:
            return
        container = {"block_type": 34, "quote_container": {},
                     "_children": [block(2, inline_parse(q)) for q in quote_buf]}
        blocks.append(container)
        quote_buf.clear()

    def flush_table():
        """将缓冲的 Markdown 表格行解析为飞书 table 块"""
        if not table_buf:
            return
        # 解析所有行
        rows: list[list[str]] = []
        for tline in table_buf:
            if _is_separator_row(tline):
                continue  # 跳过分隔行（|---|---|）
            rows.append(_parse_table_row(tline))
        if not rows:
            table_buf.clear()
            return
        # 统一列数（取最大列数，不足的补空）
        col_count = max(len(r) for r in rows)
        for r in rows:
            while len(r) < col_count:
                r.append("")
        row_count = len(rows)
        # 构建表格数据，用每个 cell 的 inline_parse 结果作为内容块
        # _table_data: [[row0_col0_elems, row0_col1_elems, ...], ...]
        table_data: list[list[list[dict]]] = []
        for r in rows:
            row_elems = []
            for cell_text in r:
                row_elems.append(inline_parse(cell_text) if cell_text else [text_elem("")])
            table_data.append(row_elems)
        # 用特殊标记结构，在 _write_all_blocks 中处理
        table_block = {
            "block_type": 31,
            "_table_data": table_data,
            "_row_count": row_count,
            "_col_count": col_count,
        }
        blocks.append(table_block)
        table_buf.clear()

    def _is_table_line(line: str) -> bool:
        """判断是否为 Markdown 表格行"""
        s = line.strip()
        return s.startswith("|") and s.endswith("|") and s.count("|") >= 2

    for line in md.splitlines():
        s = line.strip()

        # 表格行检测（连续的 | ... | 行）
        if _is_table_line(s):
            flush_quotes()
            table_buf.append(s)
            continue

        # 非表格行，先刷新表格缓冲
        if table_buf:
            flush_table()

        if not s:
            flush_quotes()
            # 避免连续空段落，也避免在表格前后产生空段落
            if blocks and blocks[-1].get("block_type") != 2 and not blocks[-1].get("_table_data"):
                blocks.append(block(2, [text_elem("")]))
            continue

        if s.startswith("> "):
            quote_buf.append(s[2:])
            continue

        flush_quotes()

        if s.startswith("### "):
            blocks.append(block(5, [text_elem(s[4:])]))
        elif s.startswith("## "):
            blocks.append(block(4, [text_elem(s[3:])]))
        elif s.startswith("# "):
            blocks.append(block(3, [text_elem(s[2:])]))
        elif s.startswith("- "):
            blocks.append(block(12, inline_parse(s[2:])))
        elif re.match(r"^\d+\.\s", s):
            content = re.sub(r"^\d+\.\s+", "", s)
            blocks.append(block(13, inline_parse(content)))
        elif s == "---":
            pass  # 分隔线忽略
        else:
            elems = inline_parse(s)
            if elems:
                blocks.append(block(2, elems))

    flush_quotes()
    flush_table()
    return blocks


class FeishuClient:
    def __init__(self):
        self.app_id     = ENV.get("FEISHU_APP_ID", "")
        self.app_secret = ENV.get("FEISHU_APP_SECRET", "")
        self._token     = ""
        self._expire    = 0.0

    def _token_headers(self) -> dict:
        return {"Authorization": f"Bearer {self._get_token()}",
                "Content-Type": "application/json"}

    def _write_blocks(self, doc_id: str, parent_block_id: str, blocks: list[dict]):
        """批量写入内容块到指定父块下"""
        import httpx
        for i in range(0, len(blocks), 50):
            batch = blocks[i:i+50]
            wr = httpx.post(
                f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{parent_block_id}/children",
                headers=self._token_headers(),
                json={"children": batch, "index": -1},
                timeout=30,
            )
            if wr.status_code != 200:
                print(f"  [feishu] ⚠ 写入块失败 HTTP {wr.status_code}")
            else:
                wr_data = wr.json()
                if wr_data.get("code") != 0:
                    print(f"  [feishu] ⚠ 写入块失败: {wr_data.get('msg')}")

    def _get_token(self) -> str:
        if self._token and time.time() < self._expire:
            return self._token
        import httpx
        resp = httpx.post(
            f"{FEISHU_BASE}/auth/v3/tenant_access_token/internal",
            json={"app_id": self.app_id, "app_secret": self.app_secret},
            timeout=10,
        ).json()
        if resp.get("code") != 0:
            raise RuntimeError(f"飞书 auth 失败: {resp}")
        self._token  = resp["tenant_access_token"]
        self._expire = time.time() + resp.get("expire", 7200) - 60
        return self._token

    def create_wiki_doc(self, title: str, content_md: str) -> tuple[str, str]:
        """创建飞书知识库文档，返回 (doc_id, wiki_url)
        
        流程: 创建空文档 → 挂到知识库(obj_token会变) → 用新token写内容
        """
        import httpx

        # 1. 创建空文档
        resp = httpx.post(
            f"{FEISHU_BASE}/docx/v1/documents",
            headers=self._token_headers(),
            json={"title": title},
            timeout=15,
        ).json()
        if resp.get("code") != 0:
            raise RuntimeError(f"创建文档失败: {resp.get('msg')}")
        doc_id = resp["data"]["document"]["document_id"]

        # 2. 先挂到知识库（挂载后 obj_token 会变，必须先挂再写内容）
        parent = ENV.get("FEISHU_PODCAST_PARENT", "")
        space  = ENV.get("FEISHU_WIKI_SPACE_ID", "")
        wiki_payload = {
            "obj_type": "docx",
            "obj_token": doc_id,
            "node_type": "origin",       # 飞书 API 必填字段
            "title": title,
        }
        if parent:
            wiki_payload["parent_node_token"] = parent
        wiki_resp = httpx.post(
            f"{FEISHU_BASE}/wiki/v2/spaces/{space}/nodes",
            headers=self._token_headers(),
            json=wiki_payload,
            timeout=15,
        ).json()

        wiki_url = ""
        if wiki_resp.get("code") == 0:
            node_data = wiki_resp["data"]["node"]
            node_token = node_data["node_token"]
            # 挂载后 obj_token 会变，必须用新的 token 来写内容
            actual_doc_id = node_data.get("obj_token", doc_id)
            wiki_url = f"https://my.feishu.cn/wiki/{node_token}"
            print(f"  [feishu] 挂载成功, obj_token: {doc_id} → {actual_doc_id}")
        else:
            print(f"  [feishu] ⚠ 挂载知识库失败: code={wiki_resp.get('code')}, msg={wiki_resp.get('msg')}")
            actual_doc_id = doc_id  # fallback: 不挂载就用原 doc_id

        # 3. 用实际的 doc_id 写入内容块（POST）
        blocks = _md_to_feishu_blocks(content_md)
        if blocks:
            self._write_all_blocks(actual_doc_id, blocks)

        return actual_doc_id, wiki_url

    def _write_all_blocks(self, doc_id: str, blocks: list[dict]):
        """写入所有内容块，处理 quote_container / table 等容器块"""
        import httpx
        normal_batch: list[dict] = []
        for blk in blocks:
            if blk.get("_table_data"):
                # ── 表格：两步写入 ──
                # 先把之前积累的普通块写入
                if normal_batch:
                    self._write_blocks(doc_id, doc_id, normal_batch)
                    normal_batch = []
                self._write_table(doc_id, blk)
            elif blk.get("_children"):
                # ── quote_container：先创建容器，再往里塞子块 ──
                if normal_batch:
                    self._write_blocks(doc_id, doc_id, normal_batch)
                    normal_batch = []
                children_list = blk.pop("_children")
                container = {"block_type": 34, "quote_container": {}}
                qr = httpx.post(
                    f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children",
                    headers=self._token_headers(),
                    json={"children": [container], "index": -1},
                    timeout=20,
                )
                qr_data = qr.json()
                if qr_data.get("code") == 0:
                    qblock_id = qr_data["data"]["children"][0]["block_id"]
                    self._write_blocks(doc_id, qblock_id, children_list)
                else:
                    print(f"  [feishu] ⚠ 引用容器创建失败: {qr_data.get('msg')}")
            else:
                normal_batch.append(blk)
        # 写入剩余普通块
        if normal_batch:
            self._write_blocks(doc_id, doc_id, normal_batch)

    def _write_table(self, doc_id: str, table_blk: dict):
        """写入 Markdown 表格到飞书文档

        流程：
        1. 创建空 table block（指定 row_size / column_size / column_width）
        2. API 返回每个 cell 的 block_id
        3. 往每个 cell 写入文本子块
        4. 用 batch_update 设置列宽使表格撑满页面
        """
        import httpx
        table_data = table_blk["_table_data"]  # [[row0_col0_elems, ...], ...]
        row_count = table_blk["_row_count"]
        col_count = table_blk["_col_count"]

        # 计算列宽：根据每列实际文字内容长度按比例分配
        # 统计每列的「最大文本长度」（中文字符算2，英文/数字算1）
        PAGE_WIDTH = 686
        MIN_COL_WIDTH = 80  # 最小列宽

        def _text_width(elems: list[dict]) -> int:
            """估算 elements 列表的显示宽度"""
            w = 0
            for e in elems:
                tr = e.get("text_run", {})
                content = tr.get("content", "")
                for ch in content:
                    w += 2 if ord(ch) > 127 else 1  # 中文宽、英文窄
            return max(w, 1)

        col_max_widths = [0] * col_count
        for row_elems in table_data:
            for col_idx, cell_elems in enumerate(row_elems):
                if col_idx < col_count:
                    tw = _text_width(cell_elems)
                    if tw > col_max_widths[col_idx]:
                        col_max_widths[col_idx] = tw

        # 按比例分配，但保证最小宽度
        total_text_w = sum(col_max_widths) or 1
        raw_widths = [max(MIN_COL_WIDTH, int(PAGE_WIDTH * w / total_text_w)) for w in col_max_widths]
        # 修正总和使其恰好等于 PAGE_WIDTH
        diff = PAGE_WIDTH - sum(raw_widths)
        # 将差值分配给最宽的列
        if diff != 0:
            widest_idx = raw_widths.index(max(raw_widths))
            raw_widths[widest_idx] += diff
        col_widths = raw_widths

        # 1. 创建空表格（附带 column_width）
        table_payload = {
            "children": [{
                "block_type": 31,
                "table": {
                    "property": {
                        "row_size": row_count,
                        "column_size": col_count,
                        "column_width": col_widths,
                    }
                }
            }],
            "index": -1,
        }
        tr = httpx.post(
            f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children",
            headers=self._token_headers(),
            json=table_payload,
            timeout=30,
        )
        tr_data = tr.json()
        if tr_data.get("code") != 0:
            print(f"  [feishu] ⚠ 表格创建失败: {tr_data.get('msg')}")
            return

        # 2. 获取 cell block_id 列表（行优先排列）及 table_block_id
        table_block = tr_data["data"]["children"][0]
        table_block_id = table_block.get("block_id", "")
        cell_ids = table_block.get("table", {}).get("cells", [])
        if len(cell_ids) != row_count * col_count:
            print(f"  [feishu] ⚠ 表格 cell 数量不匹配: 期望 {row_count * col_count}, 实际 {len(cell_ids)}")
            return

        # 3. 用 batch_update 设置列宽（确保生效）
        if table_block_id:
            width_map = {str(i): col_widths[i] for i in range(col_count)}
            bu = httpx.patch(
                f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/batch_update",
                headers=self._token_headers(),
                json={
                    "requests": [{
                        "block_id": table_block_id,
                        "update_table_property": {
                            "table_property": {
                                "column_width": {
                                    "width_map": width_map,
                                }
                            }
                        }
                    }],
                    "document_revision_id": -1,
                },
                timeout=20,
            )
            bu_data = bu.json()
            if bu_data.get("code") != 0:
                print(f"  [feishu] ⚠ 设置列宽失败: {bu_data.get('msg')}")

        # 4. 往每个 cell 写入内容（text block）
        for row_idx, row_elems in enumerate(table_data):
            for col_idx, cell_elems in enumerate(row_elems):
                if col_idx >= col_count:
                    break
                cell_id = cell_ids[row_idx * col_count + col_idx]
                # 表头行（第一行）加粗处理
                if row_idx == 0:
                    for elem in cell_elems:
                        if "text_run" in elem:
                            elem["text_run"]["text_element_style"]["bold"] = True
                text_block = {
                    "block_type": 2,
                    "text": {"elements": cell_elems, "style": {}},
                }
                wr = httpx.post(
                    f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{cell_id}/children",
                    headers=self._token_headers(),
                    json={"children": [text_block], "index": 0},
                    timeout=15,
                )
                wr_data = wr.json()
                if wr_data.get("code") != 0:
                    print(f"  [feishu] ⚠ 表格 cell[{row_idx},{col_idx}] 写入失败: {wr_data.get('msg')}")
        print(f"  [feishu] ✓ 表格写入完成（{row_count}行×{col_count}列，列宽: {col_widths}）")

    def resync_doc(self, doc_id: str, content_md: str):
        """清空已有飞书文档内容，用新代码重新写入（修复表格等问题）

        流程：
        1. GET  获取文档根块的所有直接子 block_id
        2. DELETE 批量删除这些子 block
        3. 用 _write_all_blocks 重新写入
        """
        import httpx

        # 1. 获取所有子 block_id
        print(f"  [feishu] 读取文档 {doc_id} 的所有子块...")
        all_children: list[str] = []
        page_token = ""
        while True:
            params: dict = {"document_revision_id": -1, "page_size": 500}
            if page_token:
                params["page_token"] = page_token
            gr = httpx.get(
                f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children",
                headers=self._token_headers(),
                params=params,
                timeout=20,
            )
            gr_data = gr.json()
            if gr_data.get("code") != 0:
                print(f"  [feishu] ⚠ 获取子块失败: {gr_data.get('msg')}")
                return
            items = gr_data.get("data", {}).get("items", [])
            for item in items:
                bid = item.get("block_id", "")
                if bid:
                    all_children.append(bid)
            if not gr_data.get("data", {}).get("has_more"):
                break
            page_token = gr_data["data"].get("page_token", "")

        print(f"  [feishu] 共 {len(all_children)} 个子块")

        # 2. 批量删除所有子 block（每次最多 50 个）
        # httpx.delete 不支持 json body，用 httpx.request 发送 DELETE + body
        if all_children:
            for i in range(0, len(all_children), 50):
                batch = all_children[i:i+50]
                dr = httpx.request(
                    "DELETE",
                    f"{FEISHU_BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children/batch_delete",
                    headers=self._token_headers(),
                    params={"document_revision_id": -1},
                    json={"start_index": 0, "end_index": len(batch)},
                    timeout=30,
                )
                dr_data = dr.json()
                if dr_data.get("code") != 0:
                    print(f"  [feishu] ⚠ 删除子块失败: {dr_data.get('msg')}")
                    return
            print(f"  [feishu] ✓ 已清空文档内容")

        # 3. 重新写入
        blocks = _md_to_feishu_blocks(content_md)
        if blocks:
            self._write_all_blocks(doc_id, blocks)
            print(f"  [feishu] ✓ 重新写入完成（{len(blocks)} 个块）")
        else:
            print(f"  [feishu] ⚠ markdown 解析后无内容块")

    def upload_cover(self, cover_url: str) -> str:
        """下载封面图并上传到飞书多维表格，返回 file_token"""
        if not cover_url:
            return ""
        import httpx
        try:
            img = httpx.get(cover_url, headers={"User-Agent": "Mozilla/5.0"},
                             follow_redirects=True, timeout=15).content
        except Exception:
            return ""

        # parent_node = FEISHU_BITABLE_APP_TOKEN（文件上传用）
        parent_node = ENV.get("FEISHU_BITABLE_APP_TOKEN", "")
        resp = httpx.post(
            f"{FEISHU_BASE}/drive/v1/medias/upload_all",
            headers={"Authorization": f"Bearer {self._get_token()}"},
            data={"file_name": "cover.jpg", "parent_type": "bitable_file",
                  "parent_node": parent_node, "size": str(len(img))},
            files={"file": ("cover.jpg", img, "image/jpeg")},
            timeout=30,
        ).json()
        if resp.get("code") == 0:
            return resp["data"]["file_token"]
        print(f"  [feishu] ⚠ 封面上传失败: {resp.get('msg')}")
        return ""

    def add_bitable_record(self, meta: dict, rating: dict,
                            wiki_url: str, file_token: str) -> bool:
        """写入多维表格记录"""
        import httpx

        fields: dict = {
            "单集名称": meta.get("title", ""),
            "播客":     meta.get("podcast_name", ""),
            "收听时间": rating["listen_ts_ms"],
            "播客链接": {"text": "原链接", "link": meta.get("source_url", "")},
            "评分":     rating["rating_num"],
            "评价":     rating.get("comment", ""),
        }
        if wiki_url:
            fields["内容整理"] = {"text": "飞书文档", "link": wiki_url}
        if file_token:
            fields["封面"] = [{"file_token": file_token, "name": "cover.jpg"}]

        # app_token = FEISHU_BITABLE_WIKI_TOKEN（记录 CRUD 用）
        app_token = ENV.get("FEISHU_BITABLE_WIKI_TOKEN", "")
        table_id  = ENV.get("FEISHU_BITABLE_TABLE_ID", "")
        resp = httpx.post(
            f"{FEISHU_BASE}/bitable/v1/apps/{app_token}/tables/{table_id}/records",
            headers=self._token_headers(),
            json={"fields": fields},
            timeout=15,
        ).json()
        if resp.get("code") != 0:
            print(f"  [feishu] ⚠ 多维表格写入失败: {resp.get('msg')}")
            return False
        return True


async def sync_feishu(cp: Checkpoint, meta: dict, rating: dict, out_path: Path) -> dict:
    if cp.feishu_file.exists():
        print("  [feishu] ✓ 已同步（缓存）")
        return cp.load_feishu()  # type: ignore

    if not ENV.get("FEISHU_APP_ID"):
        print("  [feishu] ⚠ 未配置飞书凭证，跳过")
        result = {"skipped": True}
        cp.save_feishu(result)
        return result

    print("  [feishu] 同步中...")
    client = FeishuClient()
    content_md = out_path.read_text(encoding="utf-8")
    title = meta.get("title", "未知播客")

    wiki_url = ""
    doc_id = ""
    try:
        doc_id, wiki_url = client.create_wiki_doc(title, content_md)
        print(f"  [feishu] ✓ 知识库: {wiki_url or doc_id}")
    except Exception as e:
        print(f"  [feishu] ✗ 文档创建失败: {e}")

    file_token = client.upload_cover(meta.get("cover_url", ""))
    client.add_bitable_record(meta, rating, wiki_url, file_token)

    result = {"doc_id": doc_id, "wiki_url": wiki_url}
    cp.save_feishu(result)
    return result


# ─────────────────────────── Pipeline 编排 ───────────────────────────

async def _process_one_async(url: str) -> Checkpoint:
    """单集：fetch → download（并发入口，不含 Whisper）"""
    cp = Checkpoint(url)
    print(f"\n{'─'*52}")
    print(f"  🎙  {url}")
    print(f"{'─'*52}")
    meta = await fetch_metadata(url, cp)
    if meta.get("audio_url"):
        download_audio(meta["audio_url"], cp)
    return cp


async def _llm_one(cp: Checkpoint) -> None:
    """单集 LLM 步骤（并发）"""
    meta = cp.load_meta() or {}
    await llm_clean_transcript(cp, meta)
    await llm_generate_notes(cp, meta)


async def run_pipeline(urls: list[str], no_feishu: bool = False) -> None:
    print(f"\n{'='*52}")
    print(f"  📋 共 {len(urls)} 集")
    for i, u in enumerate(urls, 1):
        print(f"  {i}. {u}")
    print(f"{'='*52}")

    # ── Phase 1: 并发 fetch + download ──────────────────────────
    print("\n🚀 Phase 1  fetch & download（并发）")
    cps: list[Checkpoint] = list(await asyncio.gather(
        *[_process_one_async(u) for u in urls]
    ))

    # ── Phase 2: 串行转写（通义千问 CDP 优先，回退 Whisper）──────
    needs_tx = [cp for cp in cps
                if cp.audio_file.exists() and not cp.raw_file.exists()]
    if needs_tx:
        print(f"\n🎙  Phase 2  转写（共 {len(needs_tx)} 集，通义千问 CDP 优先）")
        for cp in needs_tx:
            ok = await transcribe_tongyi_cdp(cp)
            if not ok:
                print(f"  [whisper] 回退本地 Whisper 转录...")
                transcribe_whisper(cp)

    for cp in cps:
        pre_clean(cp)

    # ── Phase 3: 并发 LLM ────────────────────────────────────────
    print("\n🤖 Phase 3  LLM 处理（并发）")
    await asyncio.gather(*[_llm_one(cp) for cp in cps])

    # ── Phase 4: 串行交互评分 ────────────────────────────────────
    print(f"\n⭐ Phase 4  收集评分（共 {len(cps)} 集）")
    rated: list[tuple[Checkpoint, dict, dict, Path]] = []
    for cp, url in zip(cps, urls):
        meta   = cp.load_meta() or {"title": url, "source_url": url}
        rating = collect_rating(cp, meta)
        out    = assemble_and_write(cp, meta, rating)
        rated.append((cp, meta, rating, out))

    # ── Phase 5: 并发飞书同步 ────────────────────────────────────
    if not no_feishu:
        print(f"\n☁️  Phase 5  飞书同步（并发）")
        await asyncio.gather(*[
            sync_feishu(cp, meta, rating, out)
            for cp, meta, rating, out in rated
        ])

    # ── 汇总 ─────────────────────────────────────────────────────
    print(f"\n{'='*52}")
    print("  ✅ 全部完成！")
    print(f"{'='*52}")
    for cp, meta, rating, out in rated:
        feishu = cp.load_feishu() or {}
        print(f"\n  📄 {out}")
        wiki = feishu.get("wiki_url", "")
        if wiki:
            print(f"  🔗 {wiki}")


# ─────────────────────────── CLI ───────────────────────────

def _do_resync(wiki_url: str, md_file: str):
    """重新同步指定飞书文档：清空内容后用修复后的代码重新写入"""
    import re as _re
    # 从 wiki URL 中提取 node_token，再通过 API 获取实际 doc_id
    # wiki URL 格式: https://my.feishu.cn/wiki/{node_token}
    m = _re.search(r"/wiki/([A-Za-z0-9]+)", wiki_url)
    if not m:
        print(f"✗ 无法从 URL 中提取 node_token: {wiki_url}")
        sys.exit(1)
    node_token = m.group(1)

    md_path = Path(md_file)
    if not md_path.exists():
        print(f"✗ Markdown 文件不存在: {md_file}")
        sys.exit(1)
    content_md = md_path.read_text(encoding="utf-8")

    client = FeishuClient()
    # 通过知识库 API 获取 node 对应的实际 obj_token（即 doc_id）
    import httpx
    space = ENV.get("FEISHU_WIKI_SPACE_ID", "")
    nr = httpx.get(
        f"{FEISHU_BASE}/wiki/v2/spaces/get_node",
        headers=client._token_headers(),
        params={"token": node_token, "obj_type": "wiki"},
        timeout=15,
    ).json()
    if nr.get("code") == 0:
        doc_id = nr["data"]["node"]["obj_token"]
        print(f"  [feishu] node_token={node_token} → doc_id={doc_id}")
    else:
        # fallback：直接用 node_token 当 doc_id 试
        print(f"  [feishu] ⚠ 无法查询 node 信息({nr.get('msg')})，尝试直接使用 node_token")
        doc_id = node_token

    print(f"  [feishu] 开始重新同步文档...")
    client.resync_doc(doc_id, content_md)
    print(f"\n✅ 重新同步完成！请刷新飞书文档查看: {wiki_url}")


def main():
    global CACHE_ROOT

    ap = argparse.ArgumentParser(
        description="Podcast Pipeline — 批量处理播客笔记（小宇宙/Apple Podcasts）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例:
  python podcast_pipeline.py https://www.xiaoyuzhoufm.com/episode/xxx
  python podcast_pipeline.py --file my_episodes.txt
  python podcast_pipeline.py --resume
  python podcast_pipeline.py <url1> <url2> --no-feishu
  python podcast_pipeline.py --resync <wiki_url> <md_file>
""",
    )
    ap.add_argument("urls", nargs="*", help="播客链接（可多个）")
    ap.add_argument("--file", "-f", metavar="FILE",
                    help="URL 列表文件，每行一个，# 开头为注释")
    ap.add_argument("--resume", action="store_true",
                    help="继续处理所有有缓存但未完成（无 09_feishu.json）的任务")
    ap.add_argument("--no-feishu", action="store_true",
                    help="跳过飞书同步")
    ap.add_argument("--resync", nargs=2, metavar=("WIKI_URL", "MD_FILE"),
                    help="重新同步已有飞书文档（清空后重写，修复表格等问题）")
    ap.add_argument("--cache-dir", metavar="DIR",
                    help=f"指定缓存目录（默认 {CACHE_ROOT}）")
    args = ap.parse_args()

    if args.resync:
        _do_resync(args.resync[0], args.resync[1])
        return

    if args.cache_dir:
        CACHE_ROOT = Path(args.cache_dir)

    urls: list[str] = list(args.urls)

    if args.file:
        file_path = Path(args.file)
        if not file_path.exists():
            print(f"✗ 文件不存在: {file_path}")
            sys.exit(1)
        for line in file_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)

    if args.resume:
        if CACHE_ROOT.exists():
            for d in sorted(CACHE_ROOT.iterdir()):
                meta_f   = d / "01_meta.json"
                feishu_f = d / "09_feishu.json"
                if meta_f.exists() and not feishu_f.exists():
                    saved_url = json.loads(meta_f.read_text()).get("source_url", "")
                    if saved_url and saved_url not in urls:
                        urls.append(saved_url)
                        title = json.loads(meta_f.read_text()).get("title", saved_url)
                        print(f"  ↩ 恢复: {title}")

    if not urls:
        ap.print_help()
        sys.exit(0)

    asyncio.run(run_pipeline(urls, no_feishu=args.no_feishu))


if __name__ == "__main__":
    main()
