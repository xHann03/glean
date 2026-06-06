# Podcast 输出模板

Agent 按此模板组装最终 Markdown 文件。变量用 `{variable}` 表示。

---

```markdown
# {episode_title}

**节目** {podcast_name} ｜ **日期** {publish_date} ｜ **时长** {duration}
**来源** {episode_url}
**标签** {tags}

**评分** {rating_stars}

> {summary}

## take-away

- {金句原文，以句号结尾。}
- {金句原文，以句号结尾。}
- {金句原文，以句号结尾。}

## mindmap

1. {一级主题A}
	1. {子要点}
	2. {子要点}
2. {一级主题B}
	1. {子要点}
	2. {子要点}
	3. {子要点}
3. {一级主题C}
	1. {子要点}

## 逐字稿

### {话题小标题1}

{逐字稿段落...}

### {话题小标题2}

{逐字稿段落...}

## todo

### 行动类

- {可立即执行的行动建议}

### 信息类

- 推荐书籍《{书名}》—— {一句话理由}
- 推荐播客「{播客名}」—— {一句话理由}

## Comment

**评分** {rating_stars}

{comment_text}
```

---

## 填写说明

| 字段 | 说明 |
|------|------|
| `{episode_title}` | 节目标题原文 |
| `{podcast_name}` | 所属播客名称 |
| `{publish_date}` | 发布日期，格式 YYYY-MM-DD |
| `{duration}` | 时长，格式 HH:MM:SS |
| `{episode_url}` | 原始链接 |
| `{tags}` | 自动提炼标签，`#tag1 #tag2` 格式，3-6 个 |
| `{rating_stars}` | 用户评分转星号，如 ⭐⭐⭐⭐ |
| `{summary}` | 引用块摘要，3-5 句，放在评分下方 |
| take-away 条目 | 从逐字稿直接摘取的金句原文，8-12 条，**不加说话人**，以句号结尾 |
| mindmap | 有序编号列表，最多 2 层，用 tab 缩进子项 |
| 逐字稿 section | 按话题加 H3 小标题（参考 show notes），每段 ≤1500 字 |
| todo → 行动类 | 可执行的实用建议；无则省略整个 section |
| todo → 信息类 | 推荐书影音播客等资源；无则省略整个 section |
| `{comment_text}` | 用户自由输入的评论纯文本 |

## 格式约束

- 标题层级最深 H3（`###`）
- 不使用 YAML frontmatter
- 不使用 checkbox 语法（`- [ ]`）
- 摘要以 Markdown 引用块（`> ...`）呈现，置于评分正下方，无独立标题
- Comment 区块置于文件最末尾
- 某个 section 无对应内容时直接省略，不输出空 section
