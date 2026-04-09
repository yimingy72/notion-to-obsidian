# Directory Structure Specification

## Target Layout

```
Obsidian Vault/
  └── {workspace}/                    ← --folder parameter (e.g. 培训项目)
      ├── assets/
      │   ├── images/
      │   │   ├── {article_1}/        ← per-article subdirectory
      │   │   │   ├── image.png
      │   │   │   ├── image 1.png
      │   │   │   └── screenshot.jpg
      │   │   └── {article_2}/
      │   │       └── ...
      │   ├── tools/
      │   │   ├── {article_1}/
      │   │   │   ├── fscan-main.zip
      │   │   │   └── tool.jar
      │   │   └── {article_2}/
      │   │       └── ...
      │   └── docs/
      │       ├── {article_1}/
      │       │   ├── report.pdf
      │       │   └── slides.pptx
      │       └── {article_2}/
      │           └── ...
      ├── {sub_group_1}/              ← e.g. 2025年培训项目
      │   ├── article_1.md
      │   └── article_2.md
      └── {sub_group_2}/              ← e.g. 2026年培训项目
          └── article_3.md
```

## Asset Classification Rules

| Category | Extensions | Directory |
|----------|-----------|-----------|
| images | .png .jpg .jpeg .gif .svg .webp .bmp .ico | assets/images/{article}/ |
| tools | .zip .gz .tar .jar .exe .msi .dmg .7z .rar + other | assets/tools/{article}/ |
| docs | .pdf .pptx .xlsx .docx .txt .csv .xls .ppt .doc | assets/docs/{article}/ |

Files not matching images or docs categories default to tools.

## Asset References in Markdown

Images and attachments are referenced using Obsidian wikilink format with the article subdirectory for disambiguation:

```markdown
![[article_name/image.png]]
![[article_name/tool.zip]]
![[article_name/document.pdf]]
```

This avoids filename collisions when multiple articles have assets like `image.png`.

## Notion Export Zip Structure (Input)

Notion desktop exports produce:

```
outer.zip
  └── ExportBlock-xxx-Part-1.zip      ← inner zip (large, ~1GB+)
      └── {workspace_name} {32hex}.html
          ├── {sub_group} {32hex}.html
          │   ├── {article} {32hex}.html
          │   └── {article}/           ← asset directory (same name as article)
          │       ├── image.png
          │       ├── image 1.png
          │       ├── tool.zip
          │       └── document.pdf
          └── ...
```

Key details:
- Filenames include Notion page ID as 32-char hex suffix
- Chinese filenames encoded as CP437 in zip metadata
- Assets are in directories named after their parent article (without the hex ID)
- HTML files reference assets via URL-encoded relative paths
