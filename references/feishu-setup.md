# 飞书集成配置指南

## 1. 创建飞书应用

1. 打开 https://open.feishu.cn → 登录 → 「创建应用」→「企业自建应用」
2. 填写应用名称（如"PKM 知识库"），创建完成

## 2. 开通权限

进入应用 →「权限管理」→ 搜索并开通：

| 权限 | 用途 |
|------|------|
| `wiki:wiki` | 知识库空间读写 |
| `docx:document` | 创建和编辑文档 |
| `bitable:app` | 多维表格读写 |
| `drive:drive` | 云空间文件上传（PDF 课件等） |

## 3. 发布应用

「版本管理与发布」→ 创建版本 → 申请发布

## 4. 获取凭证

「凭证与基础信息」→ 复制 App ID 和 App Secret

## 5. 准备飞书空间

**知识库**：创建一个知识库空间，从 URL 中获取 `space_id`
- URL 格式：`https://xxx.feishu.cn/wiki/space/{space_id}`

**多维表格**：创建表格。Podcast、Bilibili、YouTube 可共用一张表或分开，推荐列配置：

| 列名 | 类型 | 说明 |
|------|------|------|
| 标题 | 文本 | 节目/视频标题 |
| 来源类型 | 单选 | podcast / bilibili / youtube |
| 节目/UP主 | 文本 | 播客名、UP 主名或 YouTube 频道名 |
| 日期 | 日期 | 发布日期 |
| 时长 | 文本 | 如 01:37:00 |
| 类型 | 单选 | 课程/访谈/知识/其他（bilibili 用） |
| 实用价值 | 评分 | 1-5 |
| 情绪价值 | 评分 | 1-5 |
| 标签 | 文本 | #tag1 #tag2 |
| 来源 | 链接 | 原始链接 |
| 笔记链接 | 链接 | 飞书 Wiki 文档链接 |
| 课件链接 | 链接 | PDF 课件链接（bilibili 课程类视频） |
| Comment | 文本 | 个人评论 |

从 URL 中获取 `app_token` 和 `table_id`：
- URL 格式：`https://xxx.feishu.cn/base/{app_token}?table={table_id}`

**云空间文件夹**（用于上传 PDF 课件）：
- 打开飞书云文档 → 创建或选择目标文件夹
- 从 URL 中获取 `folder_token`：`https://xxx.feishu.cn/drive/folder/{folder_token}`

## 6. 配置 .env

```bash
cp ~/.cursor/skills/pkm-organize/.env.example ~/.cursor/skills/pkm-organize/.env
```

填入所有凭证和 ID。必填项：`APP_ID`、`APP_SECRET`、`WIKI_SPACE_ID`、`BITABLE_APP_TOKEN`、`BITABLE_TABLE_ID`。
可选项：`PODCAST_PARENT`、`BILIBILI_PARENT`、`YOUTUBE_PARENT`（知识库归类）、`DRIVE_FOLDER`（课件上传）。

## 7. 验证

```bash
bash ~/.cursor/skills/pkm-organize/scripts/feishu-api.sh
```

三项检查全部 OK 即配置成功。
