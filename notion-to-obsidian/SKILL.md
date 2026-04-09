---
name: notion-to-obsidian
description: This skill should be used when the user asks to "sync notion to obsidian", "import notion export", "convert notion to obsidian", "同步notion到obsidian", "导入notion导出", "notion导出到obsidian", or needs to transfer Notion workspace content to an Obsidian vault with directory organization, asset management, markdown format fixing, and Notion link conversion.
---

# Notion → Obsidian Sync

单向同步：Notion → Obsidian。支持 page 树（page + 子 page）和 database 两种结构。自动处理资源下载、目录整理、Markdown 格式修复、链接转换。

## Script

```bash
python3 ~/.claude/skills/notion-to-obsidian/scripts/sync.py <mode> [options]
```

## Agent 工作流程

### Step 1: 选择同步模式（AskUserQuestion）

**始终用 AskUserQuestion**（用户已明确指定 zip 路径时除外）：

```
question: "选择同步方式"
options:
  - CLI 模式：通过 Notion API 实时导出，自动下载图片
  - Zip 模式：从 Notion 桌面端导出的 zip 文件导入，资源最完整
```

### Step 2: 两级页面选择

先运行 `sync.py list` 获取完整列表，将页面按内容分为 4 类。

**第一轮 — 选分类（multiSelect，一个问题）：**

每个 option 的 description 中列出该分类的**所有页面编号+名称**，方便用户预览：
```
question: "选择分类（可多选）"
multiSelect: true
options:
  - label: 安全类        description: 列出所有安全相关页面编号+名称
  - label: 培训/学习类   description: 列出所有培训学习相关页面编号+名称
  - label: WP/靶场类    description: 列出所有 WP 靶场相关页面编号+名称
  - label: 其他          description: 列出剩余页面编号+名称
```

**第二轮 — 选具体页面（multiSelect，每个选中分类出一道题，同时发出）：**

- 每道题对应一个分类，**每个 option = 一个页面**（不合并）
- 分类页面数 ≤4：一题搞定
- 分类页面数 >4：拆成多道题，每道题 4 个 option，同时发出（最多同时发 4 道题）
- 用户选"全部同步"时跳过第二轮

### Step 3: 执行同步

**CLI 模式** — 每个顶层页面单独运行：
```bash
python3 ~/.claude/skills/notion-to-obsidian/scripts/sync.py cli \
  --db "培训项目" \
  --vault "/Users/yym1ng/Documents/Obsidian Vault" \
  --folder "培训项目"
```

**Zip 模式**：
```bash
python3 ~/.claude/skills/notion-to-obsidian/scripts/sync.py zip \
  --input "/path/to/export.zip" \
  --vault "/Users/yym1ng/Documents/Obsidian Vault" \
  --folder "培训项目"
```

### Step 4: 汇报结果

- 导出页面数
- 图片/工具/文档下载数
- Notion 链接转换数
- 任何警告或错误

---

## Mode 1: Zip 导入

适合：大量图片/附件的导出（Notion 桌面端导出 zip，资源文件最完整）。

```bash
python3 sync.py zip --input "export.zip" --vault "<vault>" --folder "<name>"
```

**处理流程：**
1. 解压外层 zip → 发现内层 zip → 解压（处理 CP437→UTF-8 中文文件名编码）
2. 扫描所有 `.html` 文件，构建 `page_id → title` 映射表
3. 识别并跳过索引/目录页（有对应子目录的 HTML）
4. HTML → Obsidian Markdown 转换（自定义解析器）
5. 资源文件分类整理 → `assets/{images|tools|docs}/{文章名}/`
6. Markdown 格式修复
7. Notion 内链 → wikilink 转换
8. 写入 Obsidian vault

**HTML → Markdown 转换规则：**
- `<h1/h2/h3>` → `# ## ###`
- `<pre><code class="language-X">` → ` ```x ` 代码块
- `<figure class="callout">` → `> [!important]` callout
- `<details>/<summary>` → `> [!note]-` 折叠 callout
- `<ul class="to-do-list">` → `- [ ] / - [x]` 任务列表
- `<table>` → 标准 Markdown 表格
- `<a href="notion.so/xxx">` → `[[wikilink]]`（有映射时）或保留原链接
- 本地图片/附件链接 → `![[文章名/文件名]]`
- `<nav class="table_of_contents">` → 完全跳过
- `<figure class="bookmark">` → `[title](url)` 普通链接

---

## Mode 2: CLI 全自动

适合：小型页面树、实时同步、图片以 S3 URL 为主的页面。

```bash
python3 sync.py list                         # 列出所有顶层页面
python3 sync.py cli --db "<name>" --vault "<vault>" --folder "<name>"
```

**处理流程：**
1. 通过 Notion search API 匹配目标页面（支持名称或 UUID）
2. 递归遍历子页面树（通过 `GET /blocks/{id}/children`）：
   - 有子页面的页面 → 创建目录，同时也导出自身内容为 `.md`
   - 叶子页面 → 直接导出为 `.md`
   - 跳过纯空的索引页（只有 child_page 标记无实际内容的）
3. 每页调用 `notion page read <id>` 获取 Markdown
4. **修复 Unsupported 块**（通过 API 获取实际内容）：
   - `table` → 调用 `/blocks/{id}/children` 获取行数据 → 标准 MD 表格
   - `file/pdf/audio/video` → 下载到 `assets/{category}/{文章名}/` → `![[...]]`
   - `link_preview/bookmark/embed` → `[title](url)` 普通链接
   - `child_page/table_of_contents/table_row` → 移除
5. 从 Markdown 中提取 S3 图片 URL → 立即下载到 `assets/images/{文章名}/`（URL 有时效，需立即下载）
6. Markdown 格式修复
7. Notion 内链 → wikilink 转换

---

## 目录结构规范

```
Obsidian Vault/
  └── {顶层页面名}/
      ├── assets/
      │   ├── images/{文章名}/    ← .png .jpg .gif .svg .webp
      │   ├── tools/{文章名}/     ← .zip .jar .exe .tar.gz .7z
      │   └── docs/{文章名}/      ← .pdf .pptx .xlsx .docx
      ├── {中间层页面}/           ← 有子页面的页面，建目录并导出 .md
      │   ├── {中间层页面}.md
      │   ├── {子页面}.md
      │   └── {更深层}/
      │       └── *.md
      └── {叶子页面}.md
```

**资源分类规则：**
| 类别 | 扩展名 |
|------|--------|
| images | .png .jpg .jpeg .gif .svg .webp .bmp .ico |
| docs | .pdf .pptx .xlsx .docx .txt .csv .xls .ppt .doc |
| tools | 其他所有（.zip .jar .exe .tar.gz .7z .rar .pcap 等）|

资源引用格式：`![[文章名/文件名]]`（按文章名建子目录避免同名冲突）

---

## Markdown 格式修复规则（fix_markdown）

按执行顺序：

1. **剥离 Notion CLI 缩进**（CLI 模式专用）
   - 仅对 fence 行（` ``` ` 开头的行）剥离前导空格
   - 代码块内容行：若所有行都有 2 空格前缀则统一去除

2. **[TOC] 标签移除**
   - Notion 的 `[TOC]` 标签在 Obsidian 中无效，直接删除
   - Obsidian 有内置大纲面板（右侧边栏）

3. **代码块语言自动检测**（仅当声明语言为 `bash` 时触发）
   - 通过正则特征匹配：`java / python / javascript / html / http / sql / php / go / yaml / json / xml / dockerfile / powershell / c / bash`
   - 零 token 消耗，纯正则匹配
   - 使用 Notion CLI 原始声明的语言（非 bash）时不覆盖

4. **移除 Unsupported 块标记**
   - `<!-- Unsupported block type: xxx -->` 在 CLI 修复函数处理后剩余的都静默删除

5. **转义字符修复**（代码块外）
   - `\#` → `#`
   - `\-` → `-`
   - `\*` → `*`

6. **空行规范**
   - 3 行以上空行 → 压缩为 2 行
   - 标题前确保有空行（标题后不强制加空行，保持原始间距）

7. **行尾空格清理**

---

## 链接转换规则

| 来源 | 转换结果 |
|------|---------|
| `notion.so/Title-{32hex}` | `[[Title]]`（页面在同步范围内时） |
| `notion.so/Title-{32hex}` | 保留原 URL（页面不在同步范围时） |
| `[text](notion.so/...)` | `[[Title\|text]]`（有别名时） |
| `[text](#anchor)` | `[[#text]]`（页内锚点） |
| 本地文件路径（zip 模式） | `![[文章名/文件名]]` |
| S3 签名图片 URL（CLI 模式） | 下载后 `![[文章名/文件名]]` |

---

## Token 说明

- **sync.py 本身**：0 token（纯 Python CLI，不调用 Claude API）
- **对话中的同步命令**：仅命令输出出现在上下文，约 200-500 tokens
- **代码语言检测**：纯正则，0 token

---

## 依赖

- Python 3（标准库，无需 pip 安装）
- `notion` CLI（notion-cli-agent，全局安装）
- Notion API Token：`~/.config/notion/api_key`
- Obsidian vault 路径：`/Users/yym1ng/Documents/Obsidian Vault/`

## 相关 Skills

- **notion-cli-agent** — Notion API 数据来源
- **obsidian-markdown** — Obsidian MD 语法参考
- **obsidian-cli** — vault 交互验证

## References

- `references/directory-spec.md` — 完整目录结构规范
