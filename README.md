# notion-to-obsidian

A Claude Code skill + standalone Python script for syncing Notion workspace content to an Obsidian vault. Supports two modes: real-time CLI export and Notion desktop zip import.

## Features

- **Two sync modes**: CLI (live API) and Zip (Notion desktop export)
- **Full page tree traversal**: recursively exports nested pages, preserving directory structure
- **Asset management**: downloads images, PDFs, attachments — organized into `assets/{images|tools|docs}/{article}/`
- **Format fixes**: strips Notion CLI indentation, removes `[TOC]`, auto-detects code language via regex (zero token cost)
- **Unsupported block conversion**:
  - `table` → Markdown table
  - `child_database` (inline database) → Markdown table (queries all rows via API)
  - `file/pdf` → downloaded + `![[wikilink]]`
  - `link_preview/bookmark/embed` → `[title](url)`
  - `child_page` → separate `.md` file (recursive)
- **Link conversion**: Notion internal links → Obsidian `[[wikilinks]]`
- **Claude Code integration**: interactive page selection via `AskUserQuestion` (two-level: category → specific pages)

## Requirements

- Python 3.8+ (standard library only, no pip installs)
- [notion-cli-agent](https://github.com/makenotion/notion-sdk-js) — `notion` CLI available in PATH
- Notion API token configured at `~/.config/notion/api_key`

## Installation

```bash
git clone https://github.com/YOUR_USERNAME/notion-to-obsidian
cd notion-to-obsidian
```

For Claude Code skill integration, copy to your skills directory:

```bash
cp -r . ~/.claude/skills/notion-to-obsidian
```

## Usage

### CLI mode — live API export

```bash
python3 scripts/sync.py cli \
  --db "培训项目" \
  --vault "/path/to/obsidian/vault" \
  --folder "培训项目"
```

### Zip mode — Notion desktop export

Export your workspace from Notion desktop app (Settings → Export → Markdown & CSV), then:

```bash
python3 scripts/sync.py zip \
  --input "/path/to/Export-xxx.zip" \
  --vault "/path/to/obsidian/vault" \
  --folder "培训项目"
```

### List all top-level pages

```bash
python3 scripts/sync.py list
```

## Output Structure

```
Obsidian Vault/
  └── {page name}/
      ├── assets/
      │   ├── images/{article}/   ← .png .jpg .gif .svg .webp
      │   ├── tools/{article}/    ← .zip .jar .exe .tar.gz
      │   └── docs/{article}/     ← .pdf .pptx .xlsx .docx
      ├── {parent page}/
      │   ├── {parent page}.md    ← parent pages export their own content too
      │   └── {child page}.md
      └── {leaf page}.md
```

## Supported Notion Block Types

| Block Type | Obsidian Output |
|---|---|
| paragraph, heading | Standard Markdown |
| bulleted_list, numbered_list | `- ` / `1.` lists |
| to_do | `- [ ]` / `- [x]` |
| code | ` ``` ` fenced block (language auto-detected) |
| image | Downloaded → `![[article/image.png]]` |
| table | Markdown table `\| col \| col \|` |
| child_database | Queries all rows → Markdown table |
| file / pdf | Downloaded → `![[article/file.pdf]]` |
| bookmark / link_preview | `[title](url)` |
| callout | `> [!note]` callout (zip mode) |
| toggle | `> [!note]-` collapsible callout (zip mode) |
| child_page | Exported as separate `.md` file |
| table_of_contents | Removed (Obsidian has built-in outline) |
| divider | `---` |

## Markdown Fixes Applied

1. Strip Notion CLI's 2-space indentation from non-code lines
2. Remove `[TOC]` markers
3. Auto-detect code language from content (java/python/javascript/html/http/sql/php/go/yaml/bash/etc.)
4. Normalize code fence placement (ensure ` ``` ` is on its own line)
5. Remove `<!-- Unsupported block type: xxx -->` markers
6. Fix escaped chars outside code blocks (`\#` → `#`, `\-` → `-`)
7. Collapse 3+ blank lines to 2
8. Ensure blank line before headings

## Claude Code Skill

When installed as a Claude Code skill, the sync is triggered by saying:

> "同步 notion 到 obsidian" / "sync notion to obsidian"

The skill provides interactive two-level page selection:

1. **Level 1**: Select category (安全类 / 培训学习 / WP靶场 / 其他)
2. **Level 2**: Select specific pages within that category (one option per page)

## Token Cost

- `sync.py` itself: **0 tokens** (pure Python CLI, no Claude API calls)
- Code language detection: **0 tokens** (regex-based heuristics)
- Claude Code conversation context: ~200–500 tokens per sync command output

## License

MIT
