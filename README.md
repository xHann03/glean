# Glean

> 把播客、B站视频、YouTube 一键提炼成结构化笔记，可选同步飞书知识库。

一个 [Cursor Agent Skill](https://docs.cursor.com/agent/skills)，在 Cursor 对话框里丢入链接，自动完成：
抓取内容 → 获取逐字稿 → AI 提炼笔记 → 保存本地 → 同步飞书。

---

## 支持平台

| 平台 | 链接格式 | 功能 |
|------|----------|------|
| 小宇宙 | `xiaoyuzhoufm.com/episode/...` | 抓取页面 + 通义千问转写 + 笔记 |
| Apple Podcasts | `podcasts.apple.com/...` | 抓取页面 + 转写 + 笔记 |
| Bilibili | `bilibili.com/video/...` / `b23.tv/...` | CC字幕/转写 + 笔记 + PPT提取 |
| YouTube | `youtube.com/watch?v=...` / `youtu.be/...` | 字幕 + 中英双语稿 + 笔记 |

---

## 快速开始

### 1. 安装到 Cursor

```bash
# 克隆到 Cursor Skills 目录
git clone git@github.com:xHann03/glean.git ~/.cursor/skills/pkm-organize
```

### 2. 安装依赖

```bash
pip install httpx zhconv playwright
playwright install chromium   # 小宇宙抓取必须

# 可选
pip install yt-dlp            # YouTube/B站下载
pip install openai-whisper    # 离线转写回退
pip install Pillow            # B站 PPT 提取
```

### 3. 配置

```bash
cd ~/.cursor/skills/glean
cp .env.example .env
# 用编辑器打开 .env，填入你的 API Key 和目录
```

**最简配置**（只填 LLM，其余可选）：
```
LLM_API_KEY=sk-你的key
LLM_BASE_URL=https://api.openai.com/v1   # 或任何 OpenAI-compatible 地址
PKM_BASE_DIR=~/Documents/pkm             # 笔记保存目录
```

### 4. 在 Cursor 中使用

直接在对话框里发链接，Agent 会自动识别并处理：

```
https://www.xiaoyuzhoufm.com/episode/xxx
https://www.bilibili.com/video/BVxxxxx
https://www.youtube.com/watch?v=xxx
```

或者说：
- "帮我整理这期播客"
- "bilibili 笔记"
- "YouTube 逐字稿"

---

## 批量处理播客（Pipeline 脚本）

处理多集播客时，用 pipeline 脚本效率远高于 Agent 逐集串行处理：

```bash
# 批量处理
python scripts/podcast_pipeline.py \
    https://www.xiaoyuzhoufm.com/episode/xxx \
    https://www.xiaoyuzhoufm.com/episode/yyy

# 从文件批量
python scripts/podcast_pipeline.py --file urls.txt

# 恢复中断的任务
python scripts/podcast_pipeline.py --resume
```

**Pipeline 并行策略**：
- Phase 1：并发抓取页面 + 下载音频
- Phase 2：通义千问 CDP 转写（串行）→ 回退 Whisper
- Phase 3：并发调用 LLM 清洗和生成笔记
- Phase 4：串行收集用户评分
- Phase 5：并发写文件 + 飞书同步

每步结果缓存到 `/tmp/podcast_pipeline/<hash>/`，可随时中断后 `--resume` 续跑。

---

## 飞书同步（可选）

配置飞书后，笔记自动同步到飞书知识库 + 多维表格。

详见 [references/feishu-setup.md](references/feishu-setup.md)。

---

## 逐字稿转写策略

**优先**：通义千问音视频速读（免费，质量高）
- 需要 Chrome 开启 remote-debugging + 已登录 [qianwen.com](https://www.qianwen.com)

**回退**：本地 Whisper（离线可用）
```bash
# M1 约 20-30 分钟/小时音频
whisper audio.mp3 --model medium --language zh --fp16 False
```

---

## 兼容的 LLM 服务商

`LLM_BASE_URL` 填对应地址，`LLM_API_KEY` 填对应 Key，`LLM_MODEL_*` 填该服务商可用的模型名：

| 服务商 | BASE_URL | 推荐模型 |
|--------|----------|---------|
| OpenAI | `https://api.openai.com/v1` | `gpt-4o` / `gpt-4o-mini` |
| 云雾（国内代理） | `https://yunwu.ai/v1` | `claude-opus-4-6` |
| OpenRouter | `https://openrouter.ai/api/v1` | `anthropic/claude-opus-4-6` |
| 本地 Ollama | `http://localhost:11434/v1` | `qwen2.5:7b` |

---

## 目录结构

```
glean/
├── SKILL.md                  # Agent 行为规范（Cursor 读取）
├── .env.example              # 配置模板
├── scripts/
│   ├── podcast_pipeline.py   # 批量播客处理脚本
│   ├── pre-clean.py          # 逐字稿机械预清洗
│   ├── vtt-to-txt.py         # YouTube VTT 字幕转文本
│   └── bilibili-ppt.py       # B站课程 PPT 提取
└── references/
    ├── podcast-template.md   # 播客笔记模板
    ├── bilibili-template.md  # B站笔记模板
    ├── youtube-template.md   # YouTube 笔记模板
    └── feishu-setup.md       # 飞书集成配置指南
```

---

## License

MIT
