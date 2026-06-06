---
name: pkm-organize
description: >-
  个人知识库整理 skill。用户丢入链接后自动识别平台、抓取内容、生成结构化笔记。
  当前支持 podcast（小宇宙、Apple Podcasts）、bilibili 视频和 YouTube（逐字稿 + 中英双语 + 飞书）。
  触发场景：用户发送 xiaoyuzhoufm.com / podcasts.apple.com / bilibili.com / youtube.com 链接，
  或说"整理播客""整理视频""帮我整理这期节目""bilibili 笔记""YouTube 逐字稿"等。
---

# PKM 知识库整理

## URL 路由

根据链接域名分流：

| 域名 | 分类 | 状态 |
|------|------|------|
| `xiaoyuzhoufm.com` | podcast | 已实现 |
| `podcasts.apple.com` | podcast | 已实现 |
| `bilibili.com` / `b23.tv` | bilibili | 已实现 |
| `youtube.com` / `youtu.be` | youtube | 已实现 |
| `xiaohongshu.com` / `xhslink.com` | redbook | 待实现 |
| `mp.weixin.qq.com` | wechat | 待实现 |

不支持的链接 → 告知用户当前支持 podcast、bilibili 和 YouTube，其他分类开发中。

## Podcast 批量 Pipeline（推荐多集时使用）

需要处理 **2 集以上**时，优先使用 Python pipeline 脚本，效率远高于逐集让 Agent 串行处理。

```bash
# 安装依赖（首次）
pip install anthropic httpx zhconv
pip install playwright && playwright install chromium   # 小宇宙必须
pip install openai-whisper                              # 无页面逐字稿时可选

# 设置 Claude API Key（可写入 shell profile）
export ANTHROPIC_API_KEY=sk-ant-...

# 运行（从 skill 目录）
python3 ~/Documents/pkm/skill/scripts/podcast_pipeline.py \
    https://www.xiaoyuzhoufm.com/episode/xxx \
    https://www.xiaoyuzhoufm.com/episode/yyy

# 或从文件批量
python3 ~/Documents/pkm/skill/scripts/podcast_pipeline.py --file urls.txt

# 恢复中断的任务
python3 ~/Documents/pkm/skill/scripts/podcast_pipeline.py --resume
```

**并行策略**：fetch/download 并发 → 通义千问 CDP 转写串行（回退 Whisper）→ Claude LLM 并发 → 评分交互串行 → 飞书同步并发。
每步结果缓存到 `/tmp/podcast_pipeline/<url_hash>/`，可随时中断后 `--resume` 续跑。

单集处理或 Agent 辅助操作时，仍按以下手动流程执行：

## Podcast 处理流程

收到 podcast 链接后，按以下流程执行。全程自动，仅在 Step 5「收集用户评价」暂停一次。

### Step 1：抓取页面内容

先 Read `~/.cursor/skills/web-access/SKILL.md` 获取联网操作指南。

**小宇宙**（xiaoyuzhoufm.com）：
- 有反爬，使用 web-access skill 的 CDP 模式
- 先查 `~/.cursor/skills/web-access/references/site-patterns/` 是否有站点经验文件
- CDP 提取：标题、节目名、发布日期、时长、show notes、是否有 AI 逐字稿
- **同时**提取 og:image URL 作为封面图（`<meta property="og:image" content="...">`），存入变量备用

**Apple Podcasts**（podcasts.apple.com）：
- 优先 WebFetch / Jina（`https://r.jina.ai/` 前缀）
- 提取：标题、节目名、日期、时长、show notes、og:image
- 不够则回退 CDP

### Step 2：获取逐字稿

优先级：页面自带逐字稿 > Whisper 转录

**情况 A：页面有逐字稿**
- 直接提取，进入 Step 3 校验

**情况 B：无逐字稿，通义千问转写（优先）**

通过 CDP 自动化上传到 `https://www.qianwen.com/discover/audioread`：
1. `setFiles` → `input[type=file]`，语言选**中文**，区分发言人选**多人讨论**
2. `clickAt` → `.ant-btn-primary` 确认上传
3. 轮询等待解析完成：`解析中` 消失且时长出现（90 分钟音频约 2-5 分钟）
4. 进入详情页，点工具栏「导出」→ 弹窗选原文 → 导出 docx 到 `~/Downloads`
5. 解压 docx 提取文字（`_extract_docx_text()`，无需额外依赖）
6. 写入 `/tmp/podcast_episode.txt`

**前提**：Chrome 开启 remote-debugging + 已登录 `qianwen.com`

**回退（CDP 不可用 / 离线）**：Whisper medium 本地转录
```bash
whisper /tmp/podcast_episode.mp3 --model medium --language zh \
  --output_format txt --output_dir /tmp/ --fp16 False
```
M1 约 20-30 分钟/小时音频；mlx-whisper 模型损坏时直接用此命令。

### Step 3：逐字稿校验清洗（子 Agent 执行）

**⚠️ 必须委托子 Agent，主 Agent 不碰全文。** 参见"Token 优化策略"。

1. 写入 `/tmp/podcast_transcript_raw.txt`
2. 机械预清洗：
   ```bash
   python3 ~/Documents/pkm/skill/scripts/pre-clean.py /tmp/podcast_transcript_raw.txt /tmp/podcast_transcript_pre.txt
   ```
3. Task 子 Agent（`model: "fast"`），prompt 含：
   - 文件路径 `/tmp/podcast_transcript_pre.txt`
   - show notes 全文（校验锚点：嘉宾名、专有名词、话题关键词）
   - 校验规则：
     - 同音字/谐音修正、专有名词统一、`[?]` 标记不确定处
     - 人称代词：根据上下文确认说话人性别，修正错误的「他/她」
     - **全文必须输出简体中文**（pre-clean.py 已机械繁转简，但仍需检查遗漏）
     - **成段**：将 Whisper 一句一行格式合并为自然段落，每段 3-6 句，按话题/语义边界划分，段落间留空行
   - 输出：清洗后写入 `/tmp/podcast_transcript_clean.txt`，**返回修改摘要（≤200字），不返回全文**

### Step 4：AI 内容提炼（子 Agent 执行）

**⚠️ 必须委托子 Agent。** 参见"Token 优化策略"。

Task 子 Agent（`model: "fast"`），prompt 含：
- 逐字稿路径 `/tmp/podcast_transcript_clean.txt`
- 模板路径 `~/Documents/pkm/skill/references/podcast-template.md`
- 生成要求：
  - **摘要**：3-5 句概括
  - **take-away**：从逐字稿直接摘取 8-12 条金句原文，**不加说话人归属**，每条以句号结尾
  - **mindmap**：编号有序列表，最多 2 层，格式见模板
  - **逐字稿分段**：按话题加 H3 小标题（参考 show notes 结构），每段不超过 1500 字
  - **todo**：action 类（可执行行动）和 message 类（推荐资源）分 H3 子标题
  - **标签**：3-6 个，`#tag` 格式
- 输出：返回完整笔记 Markdown（不含逐字稿正文，逐字稿从文件读取组装）

### Step 5：收集用户评价（唯一暂停点）

通过 AskQuestion 工具**一次性**收集以下三项：

1. **综合评分**：选项 1-5 星
2. **收听时间**：今天 / 昨天 / 自定义（用户输入格式 `YY.MM.DD` 或 `YYYY-MM-DD`）

收到选择后，紧接着在对话中请用户输入自由 **Comment**。

收集完成后整理：
- `rating_num`：整数（1-5）
- `rating_stars`：对应星号（⭐ × n）
- `comment_text`：纯文本，**不含星号**
- `listen_ts_ms`：收听日期 00:00:00 本地时间的毫秒时间戳（`int(datetime(Y,M,D).timestamp()*1000)`）

### Step 6：写入本地文件

按模板组装全部内容，写入：
```
$PKM_BASE_DIR/podcast/YYYY-MM-DD-简化标题.md
```
- 文件名日期取**收听时间**（Step 5）
- 简化标题：节目标题关键词，去特殊字符，连字符连接，≤50 字符
- `## Comment` 区块格式：
  ```
  **评分** ⭐⭐⭐⭐

  {comment_text}
  ```

### Step 7：同步到飞书

检查配置：
```bash
test -f ~/Documents/pkm/skill/.env && echo "CONFIGURED" || echo "NOT_CONFIGURED"
```

**未配置** → 跳过，提示用户参考 [feishu-setup.md](references/feishu-setup.md)。

**已配置** → 执行 A + B 两步：

**A. 创建飞书知识库文档**
1. 获取 tenant_access_token
2. 飞书 Docx API 创建文档并写入内容块
3. Wiki API 将文档挂到 `FEISHU_PODCAST_PARENT` 节点下
4. 记录文档链接（`wiki_url`）

**B. 写入多维表格记录**

⚠️ `.env` 中两个 token 用途不同：
- `FEISHU_BITABLE_WIKI_TOKEN`：记录 CRUD 时用作 `app_token`
- `FEISHU_BITABLE_APP_TOKEN`：**文件上传时**用作 `parent_node`（两者值不同，切勿混用）

**B1. 下载并上传封面图**
```python
import urllib.request, re, io

# 1. 从 Step1 已获取的 cover_url 下载
img = urllib.request.urlopen(Request(cover_url, headers={"User-Agent":"Mozilla/5.0"})).read()

# 2. multipart 上传，parent_type="bitable_file", parent_node=FEISHU_BITABLE_APP_TOKEN
#    POST /open-apis/drive/v1/medias/upload_all
#    返回 file_token
```

**B2. 写入记录**
```python
fields = {
    "单集名称": episode_title,
    "播客":     podcast_name,
    "收听时间": listen_ts_ms,           # 毫秒时间戳
    "标签":     ["tag1", "tag2"],        # 字符串数组
    "播客链接": {"text": "小宇宙", "link": episode_url},
    "内容整理": {"text": "飞书文档", "link": wiki_url},
    "评分":     rating_num,              # 整数 1-5
    "评价":     comment_text,            # 纯文本，不含星号
    "封面":     [{"file_token": file_token, "name": "cover.jpg"}],
}
# PUT /open-apis/bitable/v1/apps/{FEISHU_BITABLE_WIKI_TOKEN}/tables/{TABLE_ID}/records
```

同步完成后告知用户：本地文件路径 + 飞书文档链接。

## Bilibili 视频处理流程

收到 bilibili 链接后，按以下流程执行。全程自动，仅在"收集用户评价"和"确认PPT提取"步骤暂停。

### Step 1：抓取视频信息

先通过 Read 工具读取 `~/Documents/pkm/skill/SKILL.md` 获取联网操作指南。

- 查站点经验文件
- CDP 打开视频页面，提取：标题、UP主、发布日期、时长、BV号、cid、视频简介
- **判断是否为课程类视频**：标题或简介含"课""lecture""PPT""教程""讲座"等关键词，或视频画面以幻灯片为主

### Step 2：获取字幕 / 转写稿

优先级：B站 CC 字幕 > Whisper 转录

**情况 A：B站自带字幕**
1. 通过 CDP `/eval` 从 `window.__playinfo__` 或页面接口提取字幕信息
2. 或请求字幕 API：
   ```
   https://api.bilibili.com/x/player/wbi/v2?bvid=BV号&cid=CID
   ```
   从返回的 `subtitle.subtitles` 中获取字幕 JSON URL
3. 下载字幕 JSON，提取 `body[].content` 按时间顺序拼接为文本

**情况 B：无字幕，通义千问转写（优先）**
1. 检查 yt-dlp：`which yt-dlp || pip install yt-dlp`
2. 下载音频：
   ```bash
   yt-dlp -x --audio-format mp3 -o /tmp/bili_audio.mp3 "VIDEO_URL"
   ```
3. 通过 CDP 上传到通义千问（同 Podcast Step 2 情况 B 流程，文件路径改为 `/tmp/bilibili_transcript_*.txt`）

**回退（CDP 不可用）**：Whisper medium
```bash
whisper /tmp/bili_audio.mp3 --model medium --language zh \
  --output_format txt --output_dir /tmp/bili_transcripts --fp16 False
```
Whisper 对中文可能输出繁体字，需经 Step 3 子 Agent 转为简体并成段。

### Step 3：字幕校验清洗（子 Agent 执行）

**B站 CC 字幕（情况 A）直接跳过此步骤** — CC 字幕无口语填充词，格式整齐，直接写入 `/tmp/bilibili_transcript_clean.txt` 即可。仅当 show notes 中有明确专有名词拼写时，用简单 sed 替换。

**Whisper 转录（情况 B）走子 Agent 清洗**，同 Podcast Step 3 流程（含繁转简、成段）。文件路径改为 `/tmp/bilibili_transcript_*.txt`。

### Step 4：课程类视频 PPT 提取

**仅当 Step 1 判断为课程类视频时执行。** 通过 AskQuestion 确认用户是否需要提取 PPT 课件。

前置依赖检查：
```bash
which yt-dlp && which ffmpeg && python3 -c "from PIL import Image; print('OK')" && echo "READY" || echo "MISSING_DEPS"
```
缺失依赖 → 提示用户安装（`pip install yt-dlp Pillow`，ffmpeg 通过 `brew install ffmpeg`）。

**提取流程：**
1. 下载视频（仅视频流）：
   ```bash
   yt-dlp -f "bestvideo[ext=mp4]/bestvideo" --merge-output-format mp4 -o /tmp/bilibili_video.mp4 "VIDEO_URL"
   ```
2. ffmpeg 按间隔提取帧（默认每 5 秒）：
   ```bash
   mkdir -p /tmp/bilibili_slides
   ffmpeg -i /tmp/bilibili_video.mp4 -vf "fps=1/5" /tmp/bilibili_slides/frame_%04d.png
   ```
3. 运行去重脚本，组装 PDF：
   ```bash
   python3 ~/Documents/pkm/skill/scripts/bilibili-ppt.py /tmp/bilibili_slides /tmp/bilibili_slides.pdf
   ```
4. 移动 PDF 到本地知识库（与笔记同目录）

长视频下载和帧提取可能耗时，用 `block_until_ms: 0` 后台执行并轮询。

### Step 5：AI 笔记生成（子 Agent 执行）

**⚠️ 此步骤必须委托子 Agent。** 参见"Token 优化策略"。

通过 Read 工具读取 [bilibili-template.md](references/bilibili-template.md) 了解笔记格式要求。

通过 Task 工具派发子 Agent（`model: "fast"`），prompt 包含：
- 逐字稿路径：`/tmp/bili_transcripts/xxx_clean.txt`
- 模板路径：`~/Documents/pkm/skill/references/bilibili-template.md`
- 视频标题、UP主、课程背景（作为笔记结构的参考）
- 生成要求：
  - 笔记用中文编号分节（一、二、三…），结构跟内容走，不套固定框架
  - 每条 bullet 是完整知识点，嵌套最多三层
  - 重要概念用【】标注
  - **只生成笔记部分**，不含逐字稿（逐字稿主 Agent 直接从文件读取追加）
  - 返回完整笔记 Markdown
- 标签：从内容自动提炼，3-6 个 `#tag`

### Step 6：收集用户评价

同 Podcast Step 5。

### Step 7：写入本地文件

所有内容按模板组装，写入：
```
$PKM_BASE_DIR/bilibili/YYYY-MM-DD-简化标题.md
```
PDF 课件同目录：`YYYY-MM-DD-简化标题-slides.pdf`

**逐字稿格式**：飞书文档中用 `quote_container`（block_type=34）包裹；本地 Markdown 文件中用 `>` 引用块。

### Step 8：同步到飞书

同 Podcast Step 7 逻辑，差异点：
- 知识库父节点使用 `FEISHU_BILIBILI_PARENT`
- 如有 PDF 课件，先上传到飞书云空间获取链接：
  ```bash
  source ~/Documents/pkm/skill/scripts/feishu-api.sh
  upload_to_drive "/path/to/slides.pdf" "视频标题-slides.pdf"
  ```
- Bitable 记录字段：
  ```bash
  add_bitable_record '{"标题":"视频标题","UP主":"UP主名","日期":1733270400000,"时长":"01:37:00","类型":"课程","实用价值":4,"标签":"#tag1","来源":{"text":"链接","link":"URL"},"笔记链接":{"text":"Wiki","link":"WIKI_URL"},"课件链接":{"text":"PDF","link":"PDF_URL"},"Comment":"评论"}'
  ```

## YouTube 视频处理流程

收到 `youtube.com` / `youtu.be`（含 `m.youtube.com`）链接后执行。全程自动，仅在「收集用户评价」暂停（与 Podcast 相同）。

本地笔记目录：`$PKM_BASE_DIR/youtube/`（由 `.env` 中 `PKM_BASE_DIR` 配置）。

### Step 1：获取元数据

优先用 **yt-dlp**（无需浏览器）：

```bash
yt-dlp --dump-json --no-download -o "/tmp/youtube_meta.%(id)s" "VIDEO_URL"
```

从 JSON 读取：`title`、`uploader`（频道名）、`upload_date`、`duration`、`description`、`thumbnail`（封面 URL）。若未安装：`pip install yt-dlp`。

### Step 2：获取逐字稿（转写）

优先级：**YouTube 字幕（含自动字幕）** > Whisper 转录

**情况 A：拉取字幕**

1. 查看可用语言：`yt-dlp --list-subs --skip-download "VIDEO_URL"`
2. 下载人工字幕 + 自动字幕（按视频需求选语言；常见 `en`、中文简繁）：
   ```bash
   mkdir -p /tmp/youtube_sub
   yt-dlp --write-subs --write-auto-subs \
     --sub-langs "en.*,zh-Hans,zh-Hant,zh-CN,zh-TW,ja,ko" \
     --skip-download -o "/tmp/youtube_sub/%(id)s" "VIDEO_URL"
   ```
3. 得到 `.vtt` 后转为纯文本：
   ```bash
   python3 ~/Documents/pkm/skill/scripts/vtt-to-txt.py /tmp/youtube_sub/某文件.en.vtt /tmp/youtube_transcript_raw.txt
   ```
4. **多语言轨**：若同时存在中英字轨，分别导出 `.txt` 后，在 Step 4 双语子 Agent 中按时间轴或段落对齐合并；**优先采用上传者提供的人工字幕**，自动字幕次之。

**情况 B：无可用字幕**

1. 下载音频：`yt-dlp -x --audio-format mp3 -o /tmp/youtube_audio.mp3 "VIDEO_URL"`
2. 通过 CDP 上传到通义千问（同 Podcast Step 2 情况 B，语言按视频选中文/英语）
3. 输出写入 `/tmp/youtube_transcript_raw.txt`
4. **回退（CDP 不可用）**：Whisper medium，语言参数按听感选 `en` / `zh` 或 `auto`

### Step 3：逐字稿校验清洗

目标：得到 **单一主语言** 的 `/tmp/youtube_transcript_clean.txt`，供 Step 5 摘要与 Step 4 翻译锚点共用（若 Step 2 已另存第二语言 `.txt`，文件名记在 prompt 里交给 Step 4 对齐）。

- **来自 YouTube 字幕的纯文本**：可先 `pre-clean.py` 自 `raw` → `pre`，再视情况跳过 LLM，将 `pre` **复制或轻度修订** 为 `clean`；口语杂质多再走 Podcast 同款校验子 Agent。
- **Whisper 结果**：`pre-clean.py` 后 **必须** Task 子 Agent 语义清洗（同 Podcast Step 3），输出 `/tmp/youtube_transcript_clean.txt`。

```bash
python3 ~/Documents/pkm/skill/scripts/pre-clean.py /tmp/youtube_transcript_raw.txt /tmp/youtube_transcript_pre.txt
```

（Whisper 路径在 pre-clean 后走校验子 Agent；字幕质量已高时可省略校验，但 `clean` 路径名保持不变。）

### Step 4：生成中英双语稿（子 Agent，必须委托）

**⚠️ 主 Agent 不在对话中输出完整逐字稿或完整双语稿。**

Task 子 Agent（`model: "fast"`），prompt 含：

- 清洗稿路径 `/tmp/youtube_transcript_clean.txt`；若 Step 2 另存有第二语言 `.txt`，一并提供路径
- 视频标题、`description` 中的专有名词作锚点
- 模板双语块格式见 `~/Documents/pkm/skill/references/youtube-template.md` 中的「中英双语块格式」
- **任务**：输出 **完整** 双语 Markdown 正文至文件 `/tmp/youtube_transcript_bilingual.md`（按话题分 `###` 小节）；**返回**仅含：完成确认 + 主语言判断（中文为主 / 英文为主）+ 翻译难点摘要（≤200 字）

### Step 5：AI 内容提炼（子 Agent）

Task 子 Agent（`model: "fast"`），prompt 含：

- 只读 `/tmp/youtube_transcript_clean.txt` 做摘要与结构提炼（避免重复读取双语超长文本）
- 模板：`~/Documents/pkm/skill/references/youtube-template.md`
- 生成：摘要、take-away（附时间戳，若可）、思维导图（最多 3 层）、todo-action、todo-message、标签
- 输出：返回 **不含「逐字稿」章节** 的笔记 Markdown 片段（或写入 `/tmp/youtube_notes_partial.md`）

### Step 6：收集用户评价

同 Podcast Step 5（评分、收听/观看时间、Comment）。

### Step 7：写入本地文件

1. 组装最终文件时，**用 Shell 拼接**，避免把逐字稿全文读入主 Agent 上下文：
   ```bash
   # 示例：笔记主体 + 双语逐字稿
   cat /tmp/youtube_notes_partial.md > "$PKM_BASE_DIR/youtube/YYYY-MM-DD-简化标题.md"
   echo "" >> "$PKM_BASE_DIR/youtube/YYYY-MM-DD-简化标题.md"
   cat /tmp/youtube_transcript_bilingual.md >> "$PKM_BASE_DIR/youtube/YYYY-MM-DD-简化标题.md"
   ```
2. 若笔记与逐字稿已由子 Agent 合并为单文件，则直接 `mv` 到上述路径即可。
3. 文件名：`YYYY-MM-DD` 取自用户评价中的观看日期；简化标题来自视频标题。

### Step 8：同步到飞书

检查 `~/Documents/pkm/skill/.env`（同 Podcast Step 7）。

**差异点：**

- Wiki 父节点使用 **`FEISHU_YOUTUBE_PARENT`**（在知识库中为 YouTube 笔记单独归类；未配置时可退化为 `FEISHU_BILIBILI_PARENT` 或通用目录，并在对话中提示用户补全 `.env`）。
- 多维表格「来源类型」填 `youtube`；「节目/UP主」列填 **频道名**；其余列与 Bilibili 类似（标题、日期、时长、标签、来源链接、笔记链接、Comment 等）。
- 封面：可用 Step 1 的 `thumbnail` URL 下载后按 Podcast 封面上传流程上传（若需）。

同步完成后告知用户：本地文件路径 + 飞书文档链接。

## Token 优化策略（强制执行）

逐字稿是主要成本来源。核心原则：**主 Agent 对话上下文中永远不出现完整逐字稿。**

### 子 Agent 委托模式

转写稿校验和内容提炼必须委托给 Task 子 Agent 执行。主 Agent 只做调度，不碰全文。

**架构流程：**
```
主 Agent（轻量调度）
  ├→ 获取元数据 + 写入 /tmp/transcript_raw.txt
  ├→ 运行 pre-clean.py 机械预清洗（脚本，0 token）
  ├→ Task 子 Agent A：读 /tmp/transcript_pre.txt → 语义校验 → 写 /tmp/transcript_clean.txt
  │   └ 子 Agent 返回摘要（200字以内），不返回全文
  ├→ Task 子 Agent B：读 /tmp/transcript_clean.txt → 按模板生成笔记 → 写 /tmp/notes_draft.md
  │   └ 子 Agent 返回笔记全文（这是最终产物，需要返回）
  └→ 主 Agent 组装最终文件 + 飞书同步
```

**子 Agent prompt 要点：**
- 告知文件路径、模板路径、show notes / 简介内容（作为校验锚点）
- 指定用 `model: "fast"` 降低成本
- 校验子 Agent：返回修改摘要（改了哪些类型的错误、约多少处），**不返回逐字稿全文**
- 提炼子 Agent：返回完整笔记 Markdown（摘要+takeaway+导图+todo，不含逐字稿 section）
- **YouTube 双语子 Agent**：全文只写入 `/tmp/youtube_transcript_bilingual.md`，对话中仅返回短摘要

### 机械预清洗

在 LLM 校验前，先跑脚本去除口语填充词，通常可减少 10-20% 文本量：
```bash
python3 ~/Documents/pkm/skill/scripts/pre-clean.py /tmp/transcript_raw.txt /tmp/transcript_pre.txt
```

### B站 CC 字幕免清洗

B站 CC 字幕是机器生成的文本，无口语填充词（"嗯""啊"等），格式整齐。获取到 CC 字幕后：
- **跳过** pre-clean.py 和语义校验子 Agent
- 直接写入 `/tmp/transcript_clean.txt`
- 仅在 show notes 包含明确专有名词时，做一次轻量替换（脚本 sed 级别，不用 LLM）

### 逐字稿分段规则

子 Agent 内部处理时，如逐字稿超 2 万字，按自然段落边界切为 ~1 万字的段，逐段处理后合并。

## 格式约束

产出最终放入飞书知识库，遵守：
- 标题层级最深 H3（`###`）
- 不使用 YAML frontmatter
- 不使用 checkbox 语法（`- [ ]`）
- 思维导图缩进列表最多 3 层
- 整体精炼，不过于细碎
- 某个 section 无对应内容时直接省略，不输出空 section

## 输出模板

- Podcast：[references/podcast-template.md](references/podcast-template.md)
- Bilibili：[references/bilibili-template.md](references/bilibili-template.md)
- YouTube：[references/youtube-template.md](references/youtube-template.md)

## 飞书集成

配置指南详见 [references/feishu-setup.md](references/feishu-setup.md)
API 脚本位于 `scripts/feishu-api.sh`，凭证存于 `.env`（从 `.env.example` 复制后填写）。
验证命令：`bash ~/Documents/pkm/skill/scripts/feishu-api.sh`
