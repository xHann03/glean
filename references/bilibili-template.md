# Bilibili 视频输出模板

Agent 按此模板组装最终 Markdown 文件。变量用 `{variable}` 表示。

---

```markdown
# {video_title}

**UP主** {uploader} ｜ **日期** {date} ｜ **时长** {duration}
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
    - {detail_2}
  - {branch_b}
    - {detail_3}

## 课件
> 本视频 PPT 课件已提取为 PDF：[{pdf_filename}]({pdf_relative_path})

## 逐字稿
### {section_title_1}
{transcript_section_1}

### {section_title_2}
{transcript_section_2}

## todo
### action
- {actionable_advice_1}
- {actionable_advice_2}

### message
- 推荐书籍《{book_name}》—— {reason}
- 推荐工具「{tool_name}」—— {reason}
```

---

## 填写说明

| 字段 | 说明 |
|------|------|
| `{video_title}` | 视频标题原文 |
| `{uploader}` | UP主名称 |
| `{date}` | 发布日期，格式 YYYY-MM-DD |
| `{duration}` | 时长，格式 HH:MM:SS |
| `{source_url}` | 原始 bilibili 链接 |
| `{tags}` | 自动提炼的标签，`#tag1 #tag2` 格式，3-6 个 |
| `{rating_stars}` | 用户综合评分转星号，如 ⭐⭐⭐⭐ |
| `{user_comment}` | 用户自由输入的评论 |
| `{summary}` | 一段话概括，3-5 句 |
| take-away 条目 | 最有价值的知识点，5-10 条，附时间戳（如有） |
| 思维导图 | 缩进列表，最多 3 层嵌套 |
| 课件 section | 仅课程类视频有 PDF 时显示，非课程类省略 |
| 逐字稿 section | 按话题分段，每段一个 H3 标题 |
| action 条目 | 可执行建议，无则省略整个 section |
| message 条目 | 推荐资源，无则省略整个 section |
