# notion-to-obsidian

将 Notion 工作区内容同步到 Obsidian vault 的 Claude Code Skill。支持实时 API 导出和 Notion 桌面端 zip 导入两种模式，自动处理图片下载、目录整理、格式转换和链接转换。

## 安装

### 方式一：通过 `npx skills`（推荐）

```bash
npx skills add git@github.com:yimingy72/notion-to-obsidian.git
```

运行后按提示选择 `notion-to-obsidian` skill 和目标 AI Agent（如 Claude Code），自动安装到对应目录。

### 方式二：手动安装

```bash
git clone git@github.com:yimingy72/notion-to-obsidian.git
cp -r notion-to-obsidian/notion-to-obsidian ~/.claude/skills/notion-to-obsidian
```

## 依赖配置

### 1. notion-cli-agent

本 skill 依赖 [notion-cli-agent](https://github.com/Balneario-de-Cofrentes/notion-cli-agent) 提供 `notion` CLI 命令。

```bash
# 安装
npm install -g notion-cli-agent

# 验证安装
notion --version
```

### 2. Notion API Token

前往 [https://www.notion.so/my-integrations](https://www.notion.so/my-integrations) 创建 Integration，复制 Token 后写入配置文件：

```bash
mkdir -p ~/.config/notion
echo "ntn_your_token_here" > ~/.config/notion/api_key
```

然后在 Notion 中将需要同步的页面 **Share → 添加你的 Integration**，赋予访问权限。

### 3. Python 3

标准库即可，无需额外安装依赖包。

```bash
python3 --version  # 需要 3.8+
```

---

## 使用方法

### 方式一：Claude Code 对话触发（推荐）

安装 skill 后，在 Claude Code 中直接说：

> **"同步 notion 到 obsidian"** 或 **"sync notion to obsidian"**

Claude 会自动启动交互式流程：

1. **选择同步模式**（CLI 实时导出 / Zip 文件导入）
2. **选择分类**（安全类 / 培训学习 / WP靶场 / 其他）
3. **选择具体页面**（分类内逐个选择，支持多选）
4. **自动执行同步**并汇报结果

### 方式二：直接调用脚本

**列出工作区所有顶层页面：**
```bash
python3 ~/.claude/skills/notion-to-obsidian/scripts/sync.py list
```

**CLI 模式 — 实时 API 导出：**
```bash
python3 ~/.claude/skills/notion-to-obsidian/scripts/sync.py cli \
  --db "培训项目" \
  --vault "/path/to/obsidian/vault" \
  --folder "培训项目"
```

**Zip 模式 — 导入 Notion 桌面端导出文件：**
```bash
# 先在 Notion 桌面端：Settings → Export → Markdown & CSV → 导出 zip
python3 ~/.claude/skills/notion-to-obsidian/scripts/sync.py zip \
  --input "/path/to/Export-xxx.zip" \
  --vault "/path/to/obsidian/vault" \
  --folder "培训项目"
```

**参数说明：**

| 参数 | 说明 |
|------|------|
| `--db` | 页面名称或 UUID（CLI 模式） |
| `--vault` | Obsidian vault 根目录路径 |
| `--folder` | 在 vault 中创建的文件夹名 |
| `--input` | zip 文件路径（Zip 模式） |

---

## 输出目录结构

```
Obsidian Vault/
  └── {页面名}/
      ├── assets/
      │   ├── images/{文章名}/    ← 图片（.png .jpg .gif .svg .webp）
      │   ├── tools/{文章名}/     ← 工具文件（.zip .jar .exe .tar.gz）
      │   └── docs/{文章名}/      ← 文档（.pdf .pptx .xlsx .docx）
      ├── {中间层页面}/
      │   ├── {中间层页面}.md     ← 有子页面的页面同时导出自身内容
      │   └── {子页面}.md
      └── {叶子页面}.md
```

---

## 支持的 Notion 块类型

| Notion 块类型 | Obsidian 输出 |
|---|---|
| paragraph、heading | 标准 Markdown 文本 / `# ## ###` |
| bulleted_list、numbered_list | `- ` / `1.` 列表 |
| to_do | `- [ ]` / `- [x]` |
| code | ` ``` ` 代码块（自动识别语言） |
| image | 下载到本地 → `![[文章名/image.png]]` |
| table | Markdown 表格 `\| col \| col \|` |
| child_database | 查询全部行 → Markdown 表格 |
| file / pdf | 下载到本地 → `![[文章名/file.pdf]]` |
| bookmark / link_preview | `[标题](url)` |
| callout | `> [!note]` callout（Zip 模式） |
| toggle | `> [!note]-` 折叠 callout（Zip 模式） |
| child_page | 递归导出为独立 `.md` 文件 |
| table_of_contents | 删除（Obsidian 有内置大纲面板） |
| divider | `---` |

---

## 自动修复的格式问题

| 问题 | 处理方式 |
|---|---|
| Notion CLI 输出的 2 空格缩进 | 自动剥离（保留列表相对缩进） |
| `[TOC]` 标签 | 删除 |
| 代码块语言全为 `bash` | 正则特征匹配自动识别真实语言 |
| 代码 fence 与文字粘连 | 确保 ` ``` ` 独占一行 |
| `<!-- Unsupported block type -->` | 转换为对应格式或静默删除 |
| `\#` `\-` `\*` 转义字符 | 去除多余转义 |
| 3 行以上连续空行 | 压缩为 2 行 |
| 标题前无空行 | 补充空行 |

**自动识别的代码语言：** `java` `python` `javascript` `html` `http` `sql` `php` `go` `yaml` `json` `xml` `dockerfile` `powershell` `c` `bash`

---

## Token 消耗

- **sync.py 脚本本身：0 token**（纯 Python CLI，不调用 Claude API）
- **代码语言识别：0 token**（纯正则匹配）
- **Claude Code 对话中的同步输出：约 200–500 tokens**

---

## License

MIT
