# YouTube 视频输出模板

Agent 按此模板组装最终 Markdown 文件。变量用 `{variable}` 表示。

---

```markdown
# {video_title}

**频道** {channel} ｜ **日期** {date} ｜ **时长** {duration}
**来源** {source_url}
**标签** {tags}

## 我的评价
**评分** {rating_stars}
**Comment** {user_comment}

## 摘要
{summary}

## take-away
- {insight_1} —— {timestamp}
- {insight_2} —— {timestamp}

## 思维导图
- {main_topic}
  - {branch_a}
    - {detail_1}
  - {branch_b}

## 逐字稿（中英双语）
### {section_title_1}
{bilingual_block_1}

### {section_title_2}
{bilingual_block_2}

## todo
### action
- {actionable_advice_1}

### message
- 推荐书籍《{book_name}》—— {reason}
```

---

## 中英双语块格式 `{bilingual_block}`

每个分段内，**同一话题**下连续呈现英文与中文，便于对照阅读（飞书 Doc 兼容）：

```
**English**
{与视频原声一致的英文整理句段，可多条短句。}

**中文**
{对应中文译文，语义对齐上一段英文。}
```

规则：
- 若视频以中文为主（中文演讲、中文字幕为主），则 **中文** 在上、**English** 在下，内容仍为「中文原文 + 英文翻译」。
- 若视频以英文为主，则 **English** 在上、**中文** 在下。
- 翻译要求准确、口语可适度书面化；专有名词在中文侧可加括号注明英文。
- 禁止只输出一种语言（除非视频本身单语且另一种语言确实无法生成——此时须在分段标题旁注 `[仅{语言}]`）。

---

## 填写说明

| 字段 | 说明 |
|------|------|
| `{video_title}` | 视频标题原文 |
| `{channel}` | YouTube 频道名 |
| `{date}` | 发布日期 YYYY-MM-DD |
| `{duration}` | 时长 HH:MM:SS |
| `{source_url}` | 原始 YouTube 链接（可含时间戳参数则去掉） |
| `{tags}` | `#tag1 #tag2`，3-6 个 |
| 逐字稿 | 按话题分 `###` 小节，每节内双语块完整、勿拆碎到单句级（除非极短视频） |
