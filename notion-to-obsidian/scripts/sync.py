#!/usr/bin/env python3
"""
Notion → Obsidian Sync Tool

Two modes:
  cli  - Export via notion CLI API + download assets
  zip  - Import from Notion desktop export zip (HTML→Markdown)

Usage:
  python3 sync.py zip --input export.zip --vault ~/vault --folder 培训项目
  python3 sync.py cli --db "培训项目" --vault ~/vault --folder 培训项目
"""

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import urlretrieve


# ─── Asset classification ───────────────────────────────────────────

IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.bmp', '.ico'}
TOOL_EXTS = {'.zip', '.gz', '.tar', '.jar', '.exe', '.msi', '.dmg', '.deb', '.rpm', '.7z', '.rar'}
DOC_EXTS = {'.pdf', '.pptx', '.xlsx', '.docx', '.txt', '.csv', '.xls', '.ppt', '.doc'}
# Everything else (e.g. .pcap, .pcapng, .py, .db) goes to tools/

def classify_asset(filename):
    """Return 'images', 'tools', or 'docs' based on file extension."""
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS:
        return 'images'
    if ext in DOC_EXTS:
        return 'docs'
    return 'tools'


# ─── Notion HTML → Markdown converter ───────────────────────────────

class NotionHTMLConverter(HTMLParser):
    """Convert Notion export HTML to Obsidian-compatible Markdown."""

    def __init__(self, article_name='', page_id_map=None):
        super().__init__()
        self.article_name = article_name
        self.page_id_map = page_id_map or {}
        self.output = []
        self.current_line = []
        self._tag_stack = []
        self._list_stack = []  # ('ul'|'ol', counter)
        self._in_code_block = False
        self._code_lang = ''
        self._code_content = []
        self._in_callout = False
        self._callout_lines = []
        self._in_bookmark = False
        self._bookmark_url = ''
        self._bookmark_title = ''
        self._in_bookmark_title = False
        self._in_toc = False
        self._in_toggle_summary = False
        self._toggle_summary_text = []
        self._in_table = False
        self._table_rows = []
        self._current_row = []
        self._current_cell = []
        self._in_cell = False
        self._skip_content = False  # skip style/script content
        self._in_page_title = False
        self._page_title = ''
        self._heading_level = 0
        self._in_link = False
        self._link_href = ''
        self._link_text = []
        self._in_figure = False
        self._figure_source = []
        self._in_source_div = False
        self._in_todo_item = False
        self._todo_checked = False

    def _flush_line(self):
        text = ''.join(self.current_line)
        if text.strip() or self.output:
            self.output.append(text)
        self.current_line = []

    def _get_indent(self):
        depth = len(self._list_stack)
        if depth <= 1:
            return ''
        return '    ' * (depth - 1)

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        cls = attr.get('class', '')

        # Skip script/style
        if tag in ('script', 'link', 'style'):
            self._skip_content = True
            self._tag_stack.append(tag)
            return

        # Table of contents - skip entirely
        if 'table_of_contents' in cls:
            self._in_toc = True
            self._tag_stack.append(tag)
            return

        if self._in_toc:
            self._tag_stack.append(tag)
            return

        # Page title
        if 'page-title' in cls:
            self._in_page_title = True
            self._tag_stack.append(tag)
            return

        # Headings
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6') and not self._in_page_title:
            self._flush_line()
            level = int(tag[1])
            self._heading_level = level
            self.output.append('')
            self.current_line.append('#' * level + ' ')
            self._tag_stack.append(tag)
            return

        # Code block
        if tag == 'pre' and 'code' in cls:
            self._flush_line()
            self._in_code_block = True
            self._code_content = []
            self._tag_stack.append(tag)
            return

        if tag == 'code':
            if self._in_code_block:
                # Extract language from class
                lang_match = re.search(r'language-(\w+)', cls)
                if lang_match:
                    self._code_lang = lang_match.group(1).lower()
            else:
                self.current_line.append('`')
            self._tag_stack.append(tag)
            return

        # Callout
        if 'callout' in cls:
            self._flush_line()
            self._in_callout = True
            self._callout_lines = []
            self._tag_stack.append(tag)
            return

        # Bookmark
        if 'bookmark' in cls and tag == 'a':
            self._in_bookmark = True
            self._bookmark_url = attr.get('href', '')
            self._bookmark_title = ''
            self._tag_stack.append(tag)
            return

        if self._in_bookmark and 'bookmark-title' in cls:
            self._in_bookmark_title = True
            self._tag_stack.append(tag)
            return

        # Toggle / details
        if tag == 'details':
            self._flush_line()
            self._tag_stack.append(tag)
            return

        if tag == 'summary':
            self._in_toggle_summary = True
            self._toggle_summary_text = []
            self._tag_stack.append(tag)
            return

        # Table
        if tag == 'table':
            self._flush_line()
            self._in_table = True
            self._table_rows = []
            self._tag_stack.append(tag)
            return

        if tag == 'tr' and self._in_table:
            self._current_row = []
            self._tag_stack.append(tag)
            return

        if tag in ('td', 'th') and self._in_table:
            self._in_cell = True
            self._current_cell = []
            self._tag_stack.append(tag)
            return

        # Lists
        if tag in ('ul', 'ol'):
            if not self._in_callout:
                self._flush_line()
            if 'to-do-list' in cls:
                self._list_stack.append(('todo', 0))
            elif tag == 'ol':
                self._list_stack.append(('ol', 0))
            else:
                self._list_stack.append(('ul', 0))
            self._tag_stack.append(tag)
            return

        if tag == 'li':
            if self._list_stack:
                kind, count = self._list_stack[-1]
                indent = self._get_indent()
                if kind == 'ol':
                    count += 1
                    self._list_stack[-1] = (kind, count)
                    self.current_line.append(f'{indent}{count}. ')
                elif kind == 'todo':
                    pass  # handled by checkbox input
                else:
                    self.current_line.append(f'{indent}- ')
                # Check for to-do
                if 'to-do-children-checked' in cls:
                    self._todo_checked = True
            self._tag_stack.append(tag)
            return

        # Checkbox input (in to-do items)
        if tag == 'input' and attr.get('type') == 'checkbox':
            checked = 'checked' in attr
            indent = self._get_indent()
            self.current_line.append(f'{indent}- [{"x" if checked else " "}] ')
            self._tag_stack.append(tag)
            return

        # Links
        if tag == 'a' and not self._in_bookmark:
            href = attr.get('href', '')
            self._in_link = True
            self._link_href = href
            self._link_text = []
            self._tag_stack.append(tag)
            return

        # Figure (contains images, bookmarks, or source divs)
        if tag == 'figure':
            self._in_figure = True
            self._tag_stack.append(tag)
            return

        # Source div inside figure (plain URL)
        if tag == 'div' and 'source' in cls and self._in_figure:
            self._in_source_div = True
            self._figure_source = []
            self._tag_stack.append(tag)
            return

        # Images
        if tag == 'img':
            src = attr.get('src', '')
            if src and 'bookmark-icon' not in cls and 'bookmark-image' not in cls:
                # Only process local images (not external favicons etc.)
                if not src.startswith('http'):
                    # Local image from export
                    decoded_src = unquote(src)
                    filename = os.path.basename(decoded_src)
                    if self._in_callout:
                        self._callout_lines.append(f'![[{self.article_name}/{filename}]]')
                    else:
                        self._flush_line()
                        self.output.append(f'![[{self.article_name}/{filename}]]')
                        self.output.append('')
            self._tag_stack.append(tag)
            return

        # Inline formatting
        if tag == 'strong' or tag == 'b':
            target = self._get_text_target()
            target.append('**')
            self._tag_stack.append(tag)
            return

        if tag == 'em' or tag == 'i':
            target = self._get_text_target()
            target.append('*')
            self._tag_stack.append(tag)
            return

        if tag == 'mark':
            target = self._get_text_target()
            target.append('==')
            self._tag_stack.append(tag)
            return

        if tag == 's' or tag == 'del':
            target = self._get_text_target()
            target.append('~~')
            self._tag_stack.append(tag)
            return

        # Blockquote
        if tag == 'blockquote':
            self._flush_line()
            self._tag_stack.append(tag)
            return

        # Horizontal rule
        if tag == 'hr':
            self._flush_line()
            self.output.append('')
            self.output.append('---')
            self.output.append('')
            self._tag_stack.append(tag)
            return

        # Paragraph
        if tag == 'p':
            if not self._in_callout and not self._list_stack and not self._in_cell:
                pass  # will flush on close
            self._tag_stack.append(tag)
            return

        # Line break
        if tag == 'br':
            if self._in_code_block:
                self._code_content.append('\n')
            elif self._in_callout:
                self._callout_lines.append(''.join(self.current_line))
                self.current_line = []
            else:
                self._flush_line()
            self._tag_stack.append(tag)
            return

        self._tag_stack.append(tag)

    def _get_text_target(self):
        """Get the appropriate text target for current context."""
        if self._in_cell:
            return self._current_cell
        if self._in_callout:
            return self.current_line
        if self._in_bookmark_title:
            return []  # discard
        return self.current_line

    def handle_endtag(self, tag):
        if self._tag_stack:
            self._tag_stack.pop()

        if tag in ('script', 'link', 'style'):
            self._skip_content = False
            return

        if self._in_toc:
            if tag == 'nav':
                self._in_toc = False
            return

        if tag == 'h1' and self._in_page_title:
            self._in_page_title = False
            self._page_title = ''.join(self.current_line).replace('# ', '', 1)
            self.current_line = []
            return

        # Headings
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6') and self._heading_level > 0:
            self._flush_line()
            self.output.append('')
            self._heading_level = 0
            return

        # Code block
        if tag == 'pre' and self._in_code_block:
            self._in_code_block = False
            code = ''.join(self._code_content)
            # Clean up HTML entities
            code = code.replace('&lt;', '<').replace('&gt;', '>').replace('&amp;', '&').replace('&quot;', '"')
            self.output.append('')
            self.output.append(f'```{self._code_lang}')
            self.output.append(code.rstrip())
            self.output.append('```')
            self.output.append('')
            self._code_lang = ''
            self._code_content = []
            return

        if tag == 'code' and not self._in_code_block:
            self.current_line.append('`')
            return

        # Callout
        if tag == 'figure' and self._in_callout:
            self._in_callout = False
            # Flush remaining callout content
            remaining = ''.join(self.current_line).strip()
            if remaining:
                self._callout_lines.append(remaining)
            self.current_line = []

            self.output.append('')
            self.output.append('> [!important]')
            for line in self._callout_lines:
                if line.strip():
                    self.output.append(f'> {line}')
            self.output.append('')
            self._callout_lines = []
            return

        # Bookmark
        if tag == 'a' and self._in_bookmark:
            self._in_bookmark = False
            if self._bookmark_url:
                title = self._bookmark_title or self._bookmark_url
                self._flush_line()
                self.output.append(f'[{title}]({self._bookmark_url})')
                self.output.append('')
            self._bookmark_title = ''
            return

        if self._in_bookmark_title and tag == 'div':
            self._in_bookmark_title = False
            return

        # Toggle summary
        if tag == 'summary':
            self._in_toggle_summary = False
            summary = ''.join(self._toggle_summary_text).strip()
            self.output.append('')
            self.output.append(f'> [!note]- {summary}')
            self._toggle_summary_text = []
            return

        if tag == 'details':
            # End toggle - close the callout
            self.output.append('')
            return

        # Table
        if tag in ('td', 'th') and self._in_cell:
            self._in_cell = False
            cell_text = ''.join(self._current_cell).strip().replace('|', '\\|')
            self._current_row.append(cell_text)
            return

        if tag == 'tr' and self._in_table:
            self._table_rows.append(self._current_row)
            return

        if tag == 'table' and self._in_table:
            self._in_table = False
            if self._table_rows:
                self.output.append('')
                for i, row in enumerate(self._table_rows):
                    self.output.append('| ' + ' | '.join(row) + ' |')
                    if i == 0:
                        self.output.append('| ' + ' | '.join(['---'] * len(row)) + ' |')
                self.output.append('')
            self._table_rows = []
            return

        # Lists
        if tag in ('ul', 'ol'):
            if self._list_stack:
                self._list_stack.pop()
            if not self._list_stack:
                self._flush_line()
                self.output.append('')
            return

        if tag == 'li':
            self._flush_line()
            self._todo_checked = False
            return

        # Links
        if tag == 'a' and self._in_link:
            self._in_link = False
            text = ''.join(self._link_text)
            href = self._link_href

            # Convert Notion internal links to wikilinks
            converted = self._convert_notion_link(text, href)
            if self._in_callout:
                self.current_line.append(converted)
            elif self._in_cell:
                self._current_cell.append(converted)
            else:
                self.current_line.append(converted)
            self._link_text = []
            return

        # Figure with source div (plain URL)
        if tag == 'div' and self._in_source_div:
            self._in_source_div = False
            url = ''.join(self._figure_source).strip()
            if url:
                self._flush_line()
                self.output.append(url)
                self.output.append('')
            return

        if tag == 'figure' and self._in_figure:
            self._in_figure = False
            return

        # Inline formatting
        if tag in ('strong', 'b'):
            target = self._get_text_target()
            target.append('**')
            return

        if tag in ('em', 'i'):
            target = self._get_text_target()
            target.append('*')
            return

        if tag == 'mark':
            target = self._get_text_target()
            target.append('==')
            return

        if tag in ('s', 'del'):
            target = self._get_text_target()
            target.append('~~')
            return

        # Paragraph
        if tag == 'p':
            if self._in_callout:
                remaining = ''.join(self.current_line).strip()
                if remaining:
                    self._callout_lines.append(remaining)
                self.current_line = []
            elif self._in_cell:
                pass  # cells handle their own content
            elif self._list_stack:
                self._flush_line()
            else:
                self._flush_line()
                self.output.append('')
            return

        # Blockquote
        if tag == 'blockquote':
            # Prefix buffered lines with >
            self._flush_line()
            return

    def handle_data(self, data):
        if self._skip_content:
            return
        if self._in_toc:
            return
        if self._in_code_block:
            self._code_content.append(data)
            return
        if self._in_bookmark_title:
            self._bookmark_title += data
            return
        if self._in_bookmark:
            return
        if self._in_toggle_summary:
            self._toggle_summary_text.append(data)
            return
        if self._in_source_div:
            self._figure_source.append(data)
            return
        if self._in_link:
            self._link_text.append(data)
            return
        if self._in_cell:
            self._current_cell.append(data)
            return

        # Callout icon (emoji) - skip the icon span
        if self._in_callout:
            self.current_line.append(data)
            return

        self.current_line.append(data)

    def handle_entityref(self, name):
        entities = {'amp': '&', 'lt': '<', 'gt': '>', 'quot': '"', 'apos': "'", 'nbsp': ' '}
        char = entities.get(name, f'&{name};')
        if self._in_code_block:
            self._code_content.append(char)
        elif self._in_link:
            self._link_text.append(char)
        elif self._in_cell:
            self._current_cell.append(char)
        else:
            self.current_line.append(char)

    def handle_charref(self, name):
        if name.startswith('x'):
            char = chr(int(name[1:], 16))
        else:
            char = chr(int(name))
        if self._in_code_block:
            self._code_content.append(char)
        elif self._in_link:
            self._link_text.append(char)
        elif self._in_cell:
            self._current_cell.append(char)
        else:
            self.current_line.append(char)

    def _convert_notion_link(self, text, href):
        """Convert a Notion internal link to wikilink if possible."""
        # Match notion.so links
        notion_match = re.match(
            r'https?://(?:www\.)?notion\.so/(?:[^/]+/)?(?:.*?)([0-9a-f]{32})(?:\?.*)?$',
            href
        )
        if notion_match:
            page_id = notion_match.group(1)
            # Format as standard Notion UUID
            formatted_id = f'{page_id[:8]}-{page_id[8:12]}-{page_id[12:16]}-{page_id[16:20]}-{page_id[20:]}'
            # Look up in page map
            if formatted_id in self.page_id_map:
                target_title = self.page_id_map[formatted_id]
                if text and text != href:
                    return f'[[{target_title}|{text}]]'
                return f'[[{target_title}]]'
            elif page_id in self.page_id_map:
                target_title = self.page_id_map[page_id]
                if text and text != href:
                    return f'[[{target_title}|{text}]]'
                return f'[[{target_title}]]'
            # No match - keep original link
            return f'[{text}]({href})'

        # Local file reference (image or attachment from export)
        if not href.startswith('http') and not href.startswith('#') and not href.startswith('mailto:'):
            decoded_href = unquote(href)
            filename = os.path.basename(decoded_href)
            ext = Path(filename).suffix.lower()
            if ext in IMAGE_EXTS:
                # Local image link - convert to wikilink embed
                return f'![[{self.article_name}/{filename}]]'
            elif ext:
                # Local file attachment - convert to wikilink
                return f'![[{self.article_name}/{filename}]]'

        # Internal anchor - convert to Obsidian heading link
        if href.startswith('#'):
            return f'[[#{text}]]' if text else ''

        # Regular external link
        return f'[{text}]({href})'

    def get_markdown(self):
        self._flush_line()
        return '\n'.join(self.output)


# ─── Markdown format fixer ──────────────────────────────────────────

def _detect_code_language(code_content):
    """Detect programming language from code content heuristics."""
    code = code_content.strip()
    if not code:
        return ''

    # Java
    if re.search(r'\b(public\s+class|import\s+java\.|System\.out|void\s+main|new\s+\w+\()', code):
        return 'java'
    # Python
    if re.search(r'\b(def\s+\w+|import\s+\w+|from\s+\w+\s+import|print\s*\(|if\s+__name__)', code):
        return 'python'
    # JavaScript / TypeScript
    if re.search(r'\b(const\s+|let\s+|var\s+|function\s+|=>\s*\{|require\(|module\.exports)', code):
        return 'javascript'
    # HTML/XML
    if re.search(r'<(!DOCTYPE|html|head|body|div|span|script|style|table|form)\b', code, re.I):
        return 'html'
    # HTTP request/response
    if re.match(r'^(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s+/', code) or re.match(r'^HTTP/\d', code):
        return 'http'
    # SQL
    if re.search(r'\b(SELECT|INSERT|UPDATE|DELETE|CREATE\s+TABLE|ALTER\s+TABLE|DROP\s+TABLE)\b', code, re.I):
        return 'sql'
    # PHP
    if re.search(r'<\?php|\$_(?:GET|POST|REQUEST|SESSION|SERVER)', code):
        return 'php'
    # Go
    if re.search(r'\b(func\s+\w+|package\s+main|fmt\.Print)', code):
        return 'go'
    # YAML
    if re.match(r'^[\w-]+:\s', code) and not re.search(r'[{};]', code):
        return 'yaml'
    # JSON
    if code.startswith('{') and code.endswith('}'):
        return 'json'
    # XML
    if code.startswith('<?xml') or (code.startswith('<') and re.search(r'</\w+>', code)):
        return 'xml'
    # Dockerfile
    if re.match(r'^FROM\s+', code):
        return 'dockerfile'
    # PowerShell
    if re.search(r'\$\w+\s*=|\bGet-\w+|\bSet-\w+|Write-Host', code):
        return 'powershell'
    # C/C++
    if re.search(r'#include\s*<|int\s+main\s*\(|printf\s*\(|std::', code):
        return 'c'
    # Shell/Bash (default for command-like content)
    if re.search(r'^\s*(#.*\n)?\s*(\$\s+|sudo\s+|apt\s+|yum\s+|brew\s+|pip\s+|npm\s+|curl\s+|wget\s+|docker\s+|kubectl\s+|chmod\s+|echo\s+|cat\s+|grep\s+|find\s+|ls\s+|cd\s+|mkdir\s+)', code, re.M):
        return 'bash'
    # Plain text / unknown
    return 'bash'


def fix_markdown(content, strip_leading_spaces=False):
    """Fix common Markdown issues from Notion export.

    Args:
        strip_leading_spaces: If True, remove Notion CLI's indentation on non-code lines.
    """
    # Pre-pass: strip leading whitespace from code fence lines only
    # Notion CLI outputs "  ```bash" (indented fences)
    if strip_leading_spaces:
        def _strip_fence_indent(line):
            stripped = line.lstrip(' \t')
            if stripped.startswith('```'):
                return stripped
            return line
        content = '\n'.join(_strip_fence_indent(l) for l in content.split('\n'))

    # First pass: handle code blocks with language detection
    # Split by code fences, process alternating text/code sections
    parts = re.split(r'(```\w*\n[\s\S]*?\n```)', content)
    processed_parts = []

    for i, part in enumerate(parts):
        code_match = re.match(r'^\s*```(\w*)\n([\s\S]*?)\n\s*```$', part)
        if code_match:
            declared_lang = code_match.group(1).lower()
            code_body = code_match.group(2)

            # Strip Notion CLI's leading 2-space indent from code lines
            if strip_leading_spaces:
                code_lines = code_body.split('\n')
                # Check if all non-empty lines have 2+ space prefix
                if all(l.startswith('  ') or l.strip() == '' for l in code_lines):
                    code_body = '\n'.join(
                        l[2:] if l.startswith('  ') else l for l in code_lines
                    )

            # Auto-detect language if it's generic 'bash' (Notion CLI default)
            if declared_lang == 'bash':
                detected = _detect_code_language(code_body)
                lang = detected
            else:
                lang = declared_lang

            processed_parts.append(f'```{lang}\n{code_body}\n```')
        else:
            processed_parts.append(part)

    content = ''.join(processed_parts)

    # Second pass: line-by-line fixes
    lines = content.split('\n')
    result = []
    in_code_block = False

    for line in lines:
        stripped = line.strip()

        # Track code blocks (already processed, just pass through)
        if stripped.startswith('```'):
            in_code_block = not in_code_block
            result.append(line)
            continue

        if in_code_block:
            result.append(line)
            continue

        # Remove [TOC] — Obsidian doesn't support it (has its own outline panel)
        if stripped == '[TOC]':
            continue

        # Strip Notion CLI's leading indentation (outside code blocks)
        if strip_leading_spaces and line.startswith('  '):
            # Count leading spaces
            space_count = len(line) - len(line.lstrip(' '))
            content_after = line.lstrip(' ')

            # List items: keep relative indent but reduce by 2
            if re.match(r'[-*+]\s|>\s|\d+\.\s', content_after):
                if space_count >= 2:
                    line = ' ' * max(0, space_count - 2) + content_after
            else:
                # Regular text: strip all leading Notion indent
                line = content_after

        # Remove <!-- Unsupported block type: xxx --> comments
        unsupported_match = re.match(r'^\s*<!--\s*Unsupported block type:\s*(\w+)\s*-->\s*$', line)
        if unsupported_match:
            continue  # Remove all unsupported block markers

        # Fix escaped characters outside code blocks
        line = re.sub(r'\\#', '#', line)
        line = re.sub(r'\\-', '-', line)
        line = re.sub(r'\\\*', '*', line)

        # Fix trailing whitespace
        line = line.rstrip()

        result.append(line)

    text = '\n'.join(result)

    # Collapse 3+ blank lines to 2
    text = re.sub(r'\n{4,}', '\n\n\n', text)

    # Ensure headings have blank line before (but not at start of file)
    text = re.sub(r'([^\n])\n(#{1,6} )', r'\1\n\n\2', text)

    # Ensure file ends with single newline
    text = text.strip() + '\n'

    return text


# ─── Zip Import mode ────────────────────────────────────────────────

def decode_zip_filename(raw_name):
    """Decode Notion zip filename (CP437 → UTF-8 for Chinese)."""
    try:
        return raw_name.encode('cp437').decode('utf-8')
    except (UnicodeDecodeError, UnicodeEncodeError):
        return raw_name


def extract_notion_zip(zip_path, extract_dir):
    """Extract Notion export zip, handling nested zips and encoding."""
    print(f'  Extracting outer zip: {zip_path}')
    with zipfile.ZipFile(zip_path, 'r') as zf:
        zf.extractall(extract_dir)

    # Check for inner zip (Notion often double-zips)
    for f in os.listdir(extract_dir):
        if f.endswith('.zip'):
            inner_zip = os.path.join(extract_dir, f)
            inner_dir = os.path.join(extract_dir, '_inner')
            print(f'  Found inner zip: {f}, extracting...')
            try:
                with zipfile.ZipFile(inner_zip, 'r') as zf:
                    # Extract with proper filename decoding
                    for info in zf.infolist():
                        decoded_name = decode_zip_filename(info.filename)
                        # Create target path
                        target_path = os.path.join(inner_dir, decoded_name)
                        if info.is_dir():
                            os.makedirs(target_path, exist_ok=True)
                        else:
                            os.makedirs(os.path.dirname(target_path), exist_ok=True)
                            with zf.open(info) as src, open(target_path, 'wb') as dst:
                                shutil.copyfileobj(src, dst)
                os.remove(inner_zip)
                # Move inner contents up
                for item in os.listdir(inner_dir):
                    src = os.path.join(inner_dir, item)
                    dst = os.path.join(extract_dir, item)
                    if os.path.exists(dst):
                        if os.path.isdir(dst):
                            shutil.rmtree(dst)
                        else:
                            os.remove(dst)
                    shutil.move(src, dst)
                shutil.rmtree(inner_dir, ignore_errors=True)
            except zipfile.BadZipFile:
                print(f'  Warning: {f} is not a valid zip, skipping inner extraction')


def build_page_id_map(extract_dir):
    """Build page_id → title mapping from extracted HTML filenames."""
    page_map = {}
    for root, dirs, files in os.walk(extract_dir):
        for f in files:
            if f.endswith('.html'):
                # Extract Notion ID from filename: "Title 32hexchars.html"
                match = re.match(r'^(.+?)\s+([0-9a-f]{32})\.html$', f)
                if match:
                    title = match.group(1).strip()
                    page_id = match.group(2)
                    # Store both raw and formatted UUID
                    page_map[page_id] = title
                    formatted = f'{page_id[:8]}-{page_id[8:12]}-{page_id[12:16]}-{page_id[16:20]}-{page_id[20:]}'
                    page_map[formatted] = title
    return page_map


def _is_index_page(html_content, html_filename, extract_dir):
    """Check if an HTML page is a database index/overview (just a list of child page links).
    An index page has a matching subdirectory with child HTML files."""
    # Notion database index pages contain a collection-content table
    if 'class="collection-content"' in html_content:
        return True

    # Check if there's a corresponding subdirectory with child HTML files
    # e.g., "2025年培训项目 xxx.html" has dir "2025年培训项目 xxx/" or similar
    html_path = Path(html_filename)
    stem = html_path.stem  # "2025年培训项目 xxx"
    parent = html_path.parent
    sibling_dir = parent / stem
    if sibling_dir.exists() and sibling_dir.is_dir():
        # Has a child directory → this is a parent/index page
        child_htmls = list(sibling_dir.glob('*.html'))
        if child_htmls:
            return True

    # Also check without Notion ID
    name_no_id = re.sub(r'\s+[0-9a-f]{32}$', '', stem)
    for d in parent.iterdir():
        if d.is_dir():
            d_clean = re.sub(r'\s+[0-9a-f]{32}$', '', d.name)
            if d_clean == name_no_id:
                child_htmls = list(d.glob('*.html'))
                if child_htmls:
                    return True

    return False


def process_zip_export(extract_dir, vault_path, folder_name, page_id_map):
    """Process extracted Notion HTML export into Obsidian vault structure."""
    output_dir = os.path.join(vault_path, folder_name)
    os.makedirs(output_dir, exist_ok=True)

    stats = {'pages': 0, 'images': 0, 'tools': 0, 'docs': 0, 'links_converted': 0}

    # First pass: identify the top-level workspace directory name in the extract
    top_dirs = [d for d in os.listdir(extract_dir)
                if os.path.isdir(os.path.join(extract_dir, d)) and not d.startswith('.')]
    workspace_dir_name = top_dirs[0] if len(top_dirs) == 1 else None

    # Walk the extracted directory
    for root, dirs, files in os.walk(extract_dir):
        rel_root = os.path.relpath(root, extract_dir)
        parts = Path(rel_root).parts

        for f in files:
            src_path = os.path.join(root, f)

            if f.endswith('.html'):
                # Convert HTML to Markdown
                match = re.match(r'^(.+?)\s+[0-9a-f]{32}\.html$', f)
                if not match:
                    continue
                article_name = match.group(1).strip()

                with open(src_path, 'r', encoding='utf-8') as fh:
                    html_content = fh.read()

                # Skip index/overview pages (database views that just list child pages)
                if _is_index_page(html_content, src_path, extract_dir):
                    print(f'  Skipping index page: {article_name}')
                    continue

                # Determine output subdirectory:
                # Extract structure: workspace/sub_group/article.html
                # Target: output_dir/sub_group/article.md
                depth = len(parts)
                if workspace_dir_name and depth >= 2 and parts[0] == workspace_dir_name:
                    # Under workspace: workspace/sub_group/article.html → sub_group/article.md
                    sub_dir = re.sub(r'\s+[0-9a-f]{32}$', '', parts[1])
                    md_dir = os.path.join(output_dir, sub_dir)
                elif depth >= 2:
                    # Nested without known workspace root
                    sub_dir = re.sub(r'\s+[0-9a-f]{32}$', '', parts[-1] if len(parts) > 1 else parts[0])
                    md_dir = os.path.join(output_dir, sub_dir)
                elif depth == 1 and parts[0] != '.':
                    # Direct child of a directory - article pages at sub-group level
                    sub_dir = re.sub(r'\s+[0-9a-f]{32}$', '', parts[0])
                    md_dir = os.path.join(output_dir, sub_dir)
                else:
                    # Root level
                    md_dir = output_dir

                os.makedirs(md_dir, exist_ok=True)

                print(f'  Converting: {article_name}')

                converter = NotionHTMLConverter(
                    article_name=article_name,
                    page_id_map=page_id_map
                )
                converter.feed(html_content)
                md_content = converter.get_markdown()

                # Fix markdown formatting
                md_content = fix_markdown(md_content)

                # Count actually converted Notion links (not image embeds)
                notion_wikilinks = len(re.findall(r'\[\[(?!.*\.\w{2,4}\]\])[^\]]+\]\]', md_content))
                stats['links_converted'] += notion_wikilinks

                # Write markdown file
                md_path = os.path.join(md_dir, f'{article_name}.md')
                with open(md_path, 'w', encoding='utf-8') as fh:
                    fh.write(md_content)
                stats['pages'] += 1

            else:
                # Asset file - determine article context from parent directory
                parent_dir_name = os.path.basename(root)
                # Remove Notion ID from directory name
                article_name = re.sub(r'\s+[0-9a-f]{32}$', '', parent_dir_name)

                # Skip if this is a workspace root or sub-group dir (not an article asset dir)
                if parent_dir_name == os.path.basename(extract_dir):
                    continue

                # Classify and copy
                category = classify_asset(f)
                asset_dir = os.path.join(output_dir, 'assets', category, article_name)
                os.makedirs(asset_dir, exist_ok=True)

                dst_path = os.path.join(asset_dir, f)
                shutil.copy2(src_path, dst_path)
                stats[category] = stats.get(category, 0) + 1

    return stats


def run_zip_mode(args):
    """Execute zip import mode."""
    zip_path = os.path.expanduser(args.input)
    vault_path = os.path.expanduser(args.vault)
    folder = args.folder

    if not os.path.exists(zip_path):
        print(f'Error: zip file not found: {zip_path}')
        sys.exit(1)

    print(f'Notion → Obsidian Sync (Zip Mode)')
    print(f'  Input:  {zip_path}')
    print(f'  Vault:  {vault_path}')
    print(f'  Folder: {folder}')
    print()

    # Extract to temp directory
    with tempfile.TemporaryDirectory() as tmp_dir:
        print('Phase 1: Extracting zip...')
        extract_notion_zip(zip_path, tmp_dir)

        print('Phase 2: Building page ID mapping...')
        page_id_map = build_page_id_map(tmp_dir)
        print(f'  Found {len(page_id_map) // 2} pages')

        print('Phase 3: Converting and organizing...')
        stats = process_zip_export(tmp_dir, vault_path, folder, page_id_map)

    print()
    print('Done!')
    print(f'  Pages converted:  {stats["pages"]}')
    print(f'  Images organized: {stats["images"]}')
    print(f'  Tools organized:  {stats["tools"]}')
    print(f'  Docs organized:   {stats["docs"]}')
    print(f'  Links converted:  {stats["links_converted"]}')


# ─── CLI Export mode ────────────────────────────────────────────────

def run_cli_list():
    """List all top-level pages and databases (parent=workspace) with pagination."""
    all_items = []
    has_more = True
    start_cursor = None

    # Paginate through Notion search API via notion CLI
    while has_more:
        cmd = ['notion', 'search', '', '--limit', '100', '--json']
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f'Error running notion search: {result.stderr}')
            break
        try:
            data = json.loads(result.stdout)
            results = data if isinstance(data, list) else data.get('results', [])
            for item in results:
                parent = item.get('parent', {})
                parent_type = parent.get('type', '')
                # Only top-level items (parent is workspace)
                if parent_type != 'workspace':
                    continue

                obj_type = item.get('object', '')
                title = ''
                if obj_type == 'page':
                    props = item.get('properties', {})
                    for pv in props.values():
                        if isinstance(pv, dict) and pv.get('type') == 'title':
                            title_arr = pv.get('title', [])
                            title = ''.join(t.get('plain_text', '') for t in title_arr)
                            break
                elif obj_type == 'database':
                    title_arr = item.get('title', [])
                    title = ''.join(t.get('plain_text', '') for t in title_arr)

                if not title:
                    title = 'Untitled'

                pid = item.get('id', '')
                # Deduplicate
                if not any(x['id'] == pid for x in all_items):
                    all_items.append({
                        'type': 'db' if obj_type == 'database' else 'page',
                        'id': pid,
                        'title': title
                    })
            # notion CLI search doesn't support cursor pagination easily, break after first batch
            has_more = False
        except json.JSONDecodeError:
            break

    return sorted(all_items, key=lambda x: x['title'])


def get_page_blocks_json(page_id):
    """Get page blocks as JSON to extract image/file URLs."""
    result = subprocess.run(
        ['notion', 'page', 'get', page_id, '--content', '--json'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def download_asset(url, dest_path):
    """Download a file from URL to local path."""
    try:
        urlretrieve(url, dest_path)
        return True
    except Exception as e:
        print(f'    Warning: Failed to download {url}: {e}')
        return False


def extract_assets_from_blocks(blocks, article_name, assets_base_dir):
    """Extract and download image/file assets from Notion blocks."""
    stats = {'images': 0, 'tools': 0, 'docs': 0}

    if not isinstance(blocks, list):
        return stats

    for block in blocks:
        if not isinstance(block, dict):
            continue

        block_type = block.get('type', '')

        # Image blocks
        if block_type == 'image':
            image_data = block.get('image', {})
            url = None
            if image_data.get('type') == 'file':
                url = image_data.get('file', {}).get('url')
            elif image_data.get('type') == 'external':
                url = image_data.get('external', {}).get('url')

            if url and not url.startswith('data:'):
                filename = _url_to_filename(url, 'image', '.png')
                category = 'images'
                dest_dir = os.path.join(assets_base_dir, category, article_name)
                os.makedirs(dest_dir, exist_ok=True)
                dest_path = os.path.join(dest_dir, filename)
                if download_asset(url, dest_path):
                    stats[category] += 1

        # File blocks
        elif block_type == 'file':
            file_data = block.get('file', {})
            url = None
            name = file_data.get('name', '')
            if file_data.get('type') == 'file':
                url = file_data.get('file', {}).get('url')
            elif file_data.get('type') == 'external':
                url = file_data.get('external', {}).get('url')

            if url:
                filename = name or _url_to_filename(url, 'file', '')
                category = classify_asset(filename)
                dest_dir = os.path.join(assets_base_dir, category, article_name)
                os.makedirs(dest_dir, exist_ok=True)
                dest_path = os.path.join(dest_dir, filename)
                if download_asset(url, dest_path):
                    stats[category] += 1

        # PDF blocks
        elif block_type == 'pdf':
            pdf_data = block.get('pdf', {})
            url = None
            if pdf_data.get('type') == 'file':
                url = pdf_data.get('file', {}).get('url')
            if url:
                filename = _url_to_filename(url, 'document', '.pdf')
                dest_dir = os.path.join(assets_base_dir, 'docs', article_name)
                os.makedirs(dest_dir, exist_ok=True)
                dest_path = os.path.join(dest_dir, filename)
                if download_asset(url, dest_path):
                    stats['docs'] += 1

        # Recurse into children
        children = block.get('children', [])
        if children:
            child_stats = extract_assets_from_blocks(children, article_name, assets_base_dir)
            for k, v in child_stats.items():
                stats[k] = stats.get(k, 0) + v

    return stats


def _url_to_filename(url, prefix, default_ext):
    """Extract a reasonable filename from a URL."""
    parsed = urlparse(url)
    path = unquote(parsed.path)
    basename = os.path.basename(path)
    if basename and '.' in basename:
        return basename
    return f'{prefix}{default_ext}'


def download_and_rewrite_md_assets(md_content, article_name, assets_base_dir):
    """Download images/files from S3 URLs in markdown and rewrite to local wikilinks.
    Returns (new_md_content, stats_dict)."""
    stats = {'images': 0, 'tools': 0, 'docs': 0}
    img_counter = [0]

    def replace_image(match):
        alt = match.group(1)
        url = match.group(2)
        # Only process Notion S3 / prod-files URLs
        if not ('prod-files-secure' in url or 's3.us-west' in url or
                'secure.notion-static.com' in url):
            return match.group(0)

        # Determine filename
        filename = _url_to_filename(url, 'image', '.png')
        # Avoid duplicates by numbering
        if filename == 'image.png' or filename == 'Untitled.png':
            img_counter[0] += 1
            base, ext = os.path.splitext(filename)
            filename = f'{base}_{img_counter[0]}{ext}'

        category = classify_asset(filename)
        dest_dir = os.path.join(assets_base_dir, category, article_name)
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, filename)

        if download_asset(url, dest_path):
            stats[category] += 1
            return f'![[{article_name}/{filename}]]'
        else:
            # Download failed - keep original URL
            return match.group(0)

    new_content = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', replace_image, md_content)
    return new_content, stats


def _rich_text_to_plain(rich_text_arr):
    """Extract plain text from Notion rich_text array."""
    return ''.join(t.get('plain_text', '') for t in rich_text_arr if isinstance(t, dict))


def fetch_table_as_markdown(block_id):
    """Fetch a table block and its rows via API, return as Markdown table."""
    result = subprocess.run(
        ['notion', 'api', 'get', f'blocks/{block_id}/children'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    rows = []
    for block in data.get('results', []):
        if block.get('type') == 'table_row':
            cells = block.get('table_row', {}).get('cells', [])
            rows.append([_rich_text_to_plain(cell) for cell in cells])

    if not rows:
        return None

    lines = []
    # Header row
    lines.append('| ' + ' | '.join(rows[0]) + ' |')
    lines.append('| ' + ' | '.join(['---'] * len(rows[0])) + ' |')
    # Data rows
    for row in rows[1:]:
        # Pad/trim to match header column count
        while len(row) < len(rows[0]):
            row.append('')
        lines.append('| ' + ' | '.join(row[:len(rows[0])]) + ' |')

    return '\n'.join(lines)


def fetch_file_block_as_markdown(block_id, article_name, assets_base_dir):
    """Fetch a file block via API, download it, return Markdown wikilink."""
    result = subprocess.run(
        ['notion', 'api', 'get', f'blocks/{block_id}'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        block = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    btype = block.get('type', '')
    file_data = block.get(btype, {})
    if not file_data:
        return None

    url = None
    name = file_data.get('name', '')
    if file_data.get('type') == 'file':
        url = file_data.get('file', {}).get('url')
    elif file_data.get('type') == 'external':
        url = file_data.get('external', {}).get('url')

    if not url:
        return None

    filename = name or _url_to_filename(url, btype, '')
    category = classify_asset(filename)
    dest_dir = os.path.join(assets_base_dir, category, article_name)
    os.makedirs(dest_dir, exist_ok=True)
    dest_path = os.path.join(dest_dir, filename)

    if download_asset(url, dest_path):
        return f'![[{article_name}/{filename}]]'
    return f'[{filename}]({url})'  # Fallback: keep URL


def fetch_child_database_as_markdown(db_id, title=''):
    """Query an inline child_database and return as a Markdown table with optional title."""
    result = subprocess.run(
        ['notion', 'database', 'query', db_id, '--json'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        rows_raw = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    rows_raw = rows_raw if isinstance(rows_raw, list) else rows_raw.get('results', [])
    if not rows_raw:
        return None

    # Extract column names (preserve insertion order; title col first)
    sample_props = rows_raw[0].get('properties', {})
    # Put title-type column first
    cols = sorted(sample_props.keys(),
                  key=lambda k: (0 if sample_props[k].get('type') == 'title' else 1, k))

    def cell_value(prop):
        vtype = prop.get('type', '')
        if vtype == 'title':
            return ''.join(t.get('plain_text', '') for t in prop.get('title', []))
        elif vtype == 'rich_text':
            return ''.join(t.get('plain_text', '') for t in prop.get('rich_text', []))
        elif vtype == 'select':
            return (prop.get('select') or {}).get('name', '')
        elif vtype == 'multi_select':
            return ', '.join(s.get('name', '') for s in prop.get('multi_select', []))
        elif vtype == 'checkbox':
            return '✅' if prop.get('checkbox') else '☐'
        elif vtype == 'url':
            url = prop.get('url', '') or ''
            return f'[link]({url})' if url else ''
        elif vtype == 'email':
            return prop.get('email', '') or ''
        elif vtype == 'phone_number':
            return prop.get('phone_number', '') or ''
        elif vtype == 'number':
            v = prop.get('number')
            return str(v) if v is not None else ''
        elif vtype == 'date':
            d = prop.get('date') or {}
            return d.get('start', '')
        elif vtype == 'people':
            return ', '.join(p.get('name', '') for p in prop.get('people', []))
        elif vtype == 'files':
            files = prop.get('files', [])
            return ', '.join(f.get('name', '') for f in files)
        elif vtype == 'relation':
            return f'[{len(prop.get("relation", []))} items]'
        elif vtype == 'formula':
            fval = prop.get('formula', {})
            ftype = fval.get('type', '')
            return str(fval.get(ftype, ''))
        return ''

    lines = []
    if title:
        lines.append(f'**{title}**')
        lines.append('')
    lines.append('| ' + ' | '.join(cols) + ' |')
    lines.append('| ' + ' | '.join(['---'] * len(cols)) + ' |')
    for row in rows_raw:
        props = row.get('properties', {})
        cells = [cell_value(props.get(c, {})).replace('|', '\\|') for c in cols]
        lines.append('| ' + ' | '.join(cells) + ' |')

    return '\n'.join(lines)


def patch_unsupported_blocks(md_content, page_id, article_name, assets_base_dir, page_id_map):
    """Replace <!-- Unsupported block type: xxx --> markers with actual content via API.

    Handles: table, table_row, file, pdf, link_preview, bookmark, child_page, embed.
    Does NOT make API calls for child_page (already handled by recursive export).
    """
    # Find all unsupported block markers — need the page's block list to get IDs
    unsupported_types = re.findall(
        r'<!--\s*Unsupported block type:\s*(\w+)\s*-->',
        md_content
    )
    if not unsupported_types:
        return md_content

    # Fetch all blocks for this page to get IDs in order
    result = subprocess.run(
        ['notion', 'api', 'get', f'blocks/{page_id}/children'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        # Can't get block IDs — remove markers
        return re.sub(r'<!--\s*Unsupported block type:\s*\w+\s*-->\n?', '', md_content)

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return re.sub(r'<!--\s*Unsupported block type:\s*\w+\s*-->\n?', '', md_content)

    # Build ordered list of unsupported blocks with their IDs
    unsupported_blocks = []
    for block in data.get('results', []):
        btype = block.get('type', '')
        if btype in ('table', 'file', 'pdf', 'video', 'audio',
                     'link_preview', 'bookmark', 'embed', 'child_page',
                     'child_database'):
            unsupported_blocks.append({'id': block.get('id', ''), 'type': btype, 'data': block})

    # Replace each marker in order
    def replace_marker(match):
        marker_type = match.group(1)

        # Skip markers handled elsewhere or not meaningful in Obsidian
        if marker_type in ('child_page', 'table_row', 'table_of_contents'):
            return ''

        # Find matching block by type
        for i, ub in enumerate(unsupported_blocks):
            if ub['type'] == marker_type:
                block_id = ub['id']
                btype = ub['type']

                # Remove from list to avoid re-matching
                unsupported_blocks.pop(i)

                if btype == 'table':
                    table_md = fetch_table_as_markdown(block_id)
                    if table_md:
                        return '\n' + table_md + '\n'

                elif btype == 'child_database':
                    # Inline database → query all rows → Markdown table
                    db_title = ub['data'].get('child_database', {}).get('title', '')
                    table_md = fetch_child_database_as_markdown(block_id, db_title)
                    if table_md:
                        return '\n' + table_md + '\n'

                elif btype in ('file', 'pdf', 'video', 'audio'):
                    file_md = fetch_file_block_as_markdown(block_id, article_name, assets_base_dir)
                    if file_md:
                        return file_md

                elif btype in ('link_preview', 'bookmark', 'embed'):
                    block_data = ub['data'].get(btype, {})
                    url = block_data.get('url', '')
                    caption = _rich_text_to_plain(block_data.get('caption', []))
                    if url:
                        label = caption or url
                        return f'[{label}]({url})'

                break

        return ''  # Remove unmatched markers

    return re.sub(r'<!--\s*Unsupported block type:\s*(\w+)\s*-->', replace_marker, md_content)


def get_child_pages(page_id):
    """Get child pages of a Notion page via block children API."""
    children = []
    has_more = True
    start_cursor = None

    while has_more:
        # Use notion api to get block children (more reliable than page get --content)
        endpoint = f'blocks/{page_id}/children'
        if start_cursor:
            endpoint += f'?start_cursor={start_cursor}'
        result = subprocess.run(
            ['notion', 'api', 'get', endpoint],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            # Fallback: try notion page get --content --json
            result2 = subprocess.run(
                ['notion', 'page', 'get', page_id, '--content', '--json'],
                capture_output=True, text=True
            )
            if result2.returncode == 0:
                try:
                    data = json.loads(result2.stdout)
                    blocks = data.get('children', data.get('results', []))
                    if isinstance(blocks, list):
                        for block in blocks:
                            if isinstance(block, dict) and block.get('type') == 'child_page':
                                child_info = block.get('child_page', {})
                                children.append({
                                    'id': block.get('id', ''),
                                    'title': child_info.get('title', 'Untitled')
                                })
                except json.JSONDecodeError:
                    pass
            break

        try:
            data = json.loads(result.stdout)
            blocks = data.get('results', [])
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get('type', '')
                if btype == 'child_page':
                    child_info = block.get('child_page', {})
                    children.append({
                        'id': block.get('id', ''),
                        'title': child_info.get('title', 'Untitled')
                    })
            has_more = data.get('has_more', False)
            start_cursor = data.get('next_cursor')
        except json.JSONDecodeError:
            break

    return children


def get_page_title(page_id):
    """Get the title of a Notion page."""
    result = subprocess.run(
        ['notion', 'page', 'get', page_id, '--json'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
        props = data.get('properties', {})
        for prop_val in props.values():
            if isinstance(prop_val, dict) and prop_val.get('type') == 'title':
                title_arr = prop_val.get('title', [])
                if title_arr:
                    return ''.join(t.get('plain_text', '') for t in title_arr)
        return None
    except json.JSONDecodeError:
        return None


def get_page_markdown(page_id):
    """Get page content as markdown via CLI."""
    result = subprocess.run(
        ['notion', 'page', 'read', page_id],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    return result.stdout


def discover_page_tree(root_page_id, depth=0, max_depth=3):
    """Recursively discover page tree structure.
    Returns list of {'id', 'title', 'depth', 'children': [...]}"""
    children = get_child_pages(root_page_id)
    result = []
    for child in children:
        node = {
            'id': child['id'],
            'title': child['title'],
            'depth': depth,
            'children': []
        }
        if depth < max_depth:
            node['children'] = discover_page_tree(child['id'], depth + 1, max_depth)
        result.append(node)
    return result


def flatten_page_tree(tree, parent_group=''):
    """Flatten page tree into list of ALL pages with their group path.
    Every page is exported as .md. Pages with children also create directories."""
    result = []
    for node in tree:
        current_group = parent_group

        if node['children']:
            # This page has children — it becomes a directory AND gets exported as .md
            group_path = os.path.join(parent_group, node['title']) if parent_group else node['title']

            # Export this page itself (it may have its own content)
            result.append({
                'id': node['id'],
                'title': node['title'],
                'group': group_path,  # Goes inside its own directory
                'is_index': True  # Flag: this is a parent page with children
            })

            # Recurse into children with the nested group path
            result.extend(flatten_page_tree(node['children'], group_path))
        else:
            # Leaf page — just an article
            result.append({
                'id': node['id'],
                'title': node['title'],
                'group': parent_group,
                'is_index': False
            })
    return result


# ─── Database grouping (Feature 1) ─────────────────────────────────

_DB_CONFIG_PATH = os.path.expanduser(
    '~/.claude/skills/notion-to-obsidian/db_config.json'
)
_GROUPING_FIELD_BLOCKLIST = {
    '状态', 'status', '进度', 'progress', 'priority', '优先级',
    '难度', 'difficulty', '来源', 'source', '类型', 'type',
}


def load_db_config():
    """Load database grouping config from disk."""
    try:
        with open(_DB_CONFIG_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
            if isinstance(data, dict) and 'databases' in data:
                return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {'version': 1, 'databases': {}}


def save_db_config(config):
    """Persist database grouping config to disk."""
    os.makedirs(os.path.dirname(_DB_CONFIG_PATH), exist_ok=True)
    with open(_DB_CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def analyze_database_schema(db_id):
    """Fetch database schema via Notion API. Returns schema dict or None."""
    result = subprocess.run(
        ['notion', 'api', 'get', f'databases/{db_id}'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def _detect_grouping_fields_from_page_props(props_list):
    """Infer grouping field candidates from a list of actual page property dicts.

    Used when the database schema API returns 0 properties (linked database views).
    Collects unique values per select field across all pages to estimate cardinality.
    """
    # Aggregate unique values per select field
    field_values = {}  # name → set of values
    for props in props_list:
        for name, prop in props.items():
            if prop.get('type') != 'select':
                continue
            if name.lower() in _GROUPING_FIELD_BLOCKLIST:
                continue
            val = (prop.get('select') or {}).get('name', '')
            if val:
                field_values.setdefault(name, set()).add(val)

    candidates = []
    for name, vals in field_values.items():
        if 0 < len(vals) < 20:
            candidates.append((name, list(vals)))

    # Sort: prefer fields with "分类" in the name, then by cardinality descending
    def sort_key(item):
        name, vals = item
        priority = 0 if '分类' in name or 'category' in name.lower() else 1
        return (priority, -len(vals))

    candidates.sort(key=sort_key)
    return [name for name, _ in candidates]


def detect_grouping_fields(schema):
    """Return candidate select field names for directory grouping.

    Rules:
    - Only 'select' type (not multi_select, which maps one entry to multiple dirs)
    - < 20 unique options  (schema path) or any non-empty value (props path)
    - Name not in blocklist (status/priority/difficulty fields)
    - Sorted by option count descending (schema) or by name (props fallback)

    schema can be either:
    - A Notion database schema dict (has 'properties' key with 'select.options')
    - A list of actual page property dicts from get_page_metadata() (fallback)
    """
    if not schema:
        return []

    # Detect if schema is actually a list of page-properties dicts (fallback path)
    if isinstance(schema, list):
        return _detect_grouping_fields_from_page_props(schema)

    properties = schema.get('properties', {})

    # Linked database views return 0 properties — fall through to empty
    if not properties:
        return []

    candidates = []
    for name, prop in properties.items():
        if prop.get('type') != 'select':
            continue
        if name.lower() in _GROUPING_FIELD_BLOCKLIST:
            continue
        options = prop.get('select', {}).get('options', [])
        if 0 < len(options) < 20:
            candidates.append((name, options))
    # Sort by option count descending
    candidates.sort(key=lambda x: len(x[1]), reverse=True)
    return [name for name, _ in candidates]


def _sanitize_path_component(value):
    """Remove filesystem-unsafe characters from a directory name."""
    return re.sub(r'[/\\:*?"<>|]', '_', value).strip() or '_'


def build_group_path(properties, grouping_fields):
    """Build directory group path from page properties and chosen fields.

    Returns '' for flat export, 'val1' for 1-level, 'val1/val2' for 2-level.
    Entries with no value for a field go into '_未分类'.
    """
    if not grouping_fields:
        return ''
    parts = []
    for field in grouping_fields[:2]:  # max 2 levels
        prop = properties.get(field, {})
        select_val = prop.get('select') or {}
        name = select_val.get('name', '').strip() if select_val else ''
        parts.append(_sanitize_path_component(name) if name else '_未分类')
    return os.path.join(*parts) if parts else ''


def prompt_grouping_fields(candidates, schema):
    """Interactive stdin menu to choose grouping fields.

    Returns list of 0, 1, or 2 field names.
    """
    # Build display with option samples (schema may be a list of page-props in fallback mode)
    props = schema.get('properties', {}) if (schema and isinstance(schema, dict)) else {}
    print('\n  Multiple grouping field candidates found:')
    print('    0. No grouping (flat export)')
    for i, name in enumerate(candidates[:4], start=1):
        opts = [o['name'] for o in props.get(name, {}).get('select', {}).get('options', [])]
        sample = ', '.join(opts[:3])
        if len(opts) > 3:
            sample += ', ...'
        print(f'    {i}. {name} ({len(opts)} options: {sample})')
    if len(candidates) >= 2:
        print(f'    {len(candidates) + 1}. {candidates[0]} + {candidates[1]} (2-level hierarchy)')

    choices_count = min(len(candidates), 4)
    max_choice = choices_count + (1 if len(candidates) >= 2 else 0)

    try:
        raw = input(f'  Enter choice [0-{max_choice}]: ').strip()
        choice = int(raw)
    except (ValueError, EOFError):
        print('  Invalid input, defaulting to flat export.')
        return []

    if choice == 0:
        return []
    elif 1 <= choice <= choices_count:
        return [candidates[choice - 1]]
    elif choice == max_choice and len(candidates) >= 2:
        return [candidates[0], candidates[1]]
    else:
        print('  Invalid choice, defaulting to flat export.')
        return []


def get_grouping_for_database(db_id, schema):
    """Determine grouping fields for a database.

    Uses cached config if available, otherwise detects and asks user.
    Returns list of field names (empty = flat).
    """
    config = load_db_config()
    db_entry = config['databases'].get(db_id)

    if db_entry is not None:
        # Already configured — return cached choice
        fields = db_entry.get('grouping_fields', [])
        if fields:
            print(f'  Using saved grouping: {" / ".join(fields)}')
        return fields

    # New database — detect candidates
    candidates = detect_grouping_fields(schema)

    if len(candidates) == 0:
        grouping_fields = []
    elif len(candidates) == 1:
        grouping_fields = [candidates[0]]
        print(f'  Auto-grouping by: {candidates[0]}')
    else:
        grouping_fields = prompt_grouping_fields(candidates, schema)

    # Persist choice
    config['databases'][db_id] = {
        'grouping_fields': grouping_fields,
        'configured_at': datetime.datetime.utcnow().isoformat() + 'Z',
    }
    save_db_config(config)
    return grouping_fields


# ─── Page metadata + incremental sync cache (Feature 2) ─────────────

def get_page_metadata(page_id):
    """Fetch page metadata (last_edited_time, properties) via Notion API.

    Returns dict with at least {'last_edited_time': str, 'properties': dict}
    or None on failure.
    """
    result = subprocess.run(
        ['notion', 'api', 'get', f'pages/{page_id}'],
        capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
        return {
            'last_edited_time': data.get('last_edited_time', ''),
            'properties': data.get('properties', {}),
        }
    except json.JSONDecodeError:
        return None


def load_sync_cache(output_dir):
    """Load incremental sync cache for the given output directory."""
    cache_path = os.path.join(output_dir, '.notion_sync_cache.json')
    try:
        with open(cache_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            if isinstance(data, dict) and 'pages' in data:
                return data
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {'version': 1, 'pages': {}}


def save_sync_cache(output_dir, cache):
    """Atomically write sync cache to disk."""
    cache_path = os.path.join(output_dir, '.notion_sync_cache.json')
    tmp_path = cache_path + '.tmp'
    os.makedirs(output_dir, exist_ok=True)
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, cache_path)


def is_cache_valid(cache_entry, last_edited_time, output_dir):
    """Return True if cached entry is up-to-date and output file exists."""
    return (
        cache_entry.get('last_edited_time') == last_edited_time
        and bool(last_edited_time)
        and os.path.exists(os.path.join(output_dir, cache_entry.get('output_path', '')))
    )


def run_cache_info(args):
    """Show sync cache statistics for a given vault folder."""
    output_dir = os.path.join(os.path.expanduser(args.vault), args.folder)
    cache = load_sync_cache(output_dir)
    pages = cache.get('pages', {})
    if not pages:
        print('No sync cache found.')
        return
    print(f'Cached pages: {len(pages)}')
    latest = max((e.get('synced_at', '') for e in pages.values()), default='')
    if latest:
        print(f'Last sync:    {latest}')
    stale = sum(
        1 for e in pages.values()
        if not os.path.exists(os.path.join(output_dir, e.get('output_path', '')))
    )
    if stale:
        print(f'Stale entries (file missing): {stale}')


def run_cli_mode(args):
    """Execute CLI export mode — supports both databases and page trees."""
    vault_path = os.path.expanduser(args.vault)
    folder = args.folder
    target = args.db  # Can be a page name, page ID, or database name

    print(f'Notion → Obsidian Sync (CLI Mode)')
    print(f'  Target: {target}')
    print(f'  Vault:  {vault_path}')
    print(f'  Folder: {folder}')
    print()

    output_dir = os.path.join(vault_path, folder)
    assets_dir = os.path.join(output_dir, 'assets')
    stats = {'pages': 0, 'images': 0, 'tools': 0, 'docs': 0, 'links_converted': 0}

    # Step 1: Resolve the target — find the root page/database
    print('Phase 1: Finding target page...')
    root_id = None

    # Check if target is already a UUID
    if re.match(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', target):
        root_id = target
    else:
        # Search by name
        result = subprocess.run(
            ['notion', 'search', target, '--limit', '10', '--llm'],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            for line in result.stdout.strip().split('\n'):
                m = re.match(r'\[(\w+)\]\s+([0-9a-f-]+)\s+(.*)', line.strip())
                if m and m.group(3).strip() == target:
                    root_id = m.group(2)
                    print(f'  Found: [{m.group(1)}] {root_id} {target}')
                    break
            if not root_id:
                # Try partial match
                for line in result.stdout.strip().split('\n'):
                    m = re.match(r'\[(\w+)\]\s+([0-9a-f-]+)\s+(.*)', line.strip())
                    if m and target in m.group(3):
                        root_id = m.group(2)
                        print(f'  Found: [{m.group(1)}] {root_id} {m.group(3).strip()}')
                        break

    if not root_id:
        print(f'Error: Could not find "{target}" in Notion')
        sys.exit(1)

    # Step 2: Discover page tree (or query database entries)
    print('Phase 2: Discovering page tree...')
    tree = discover_page_tree(root_id)
    pages = flatten_page_tree(tree)

    if not pages:
        # Try treating root as a database — query its entries
        db_result = subprocess.run(
            ['notion', 'database', 'query', root_id, '--llm'],
            capture_output=True, text=True
        )
        if db_result.returncode == 0 and db_result.stdout.strip():
            raw_entries = []
            for line in db_result.stdout.strip().split('\n'):
                m = re.match(r'([0-9a-f-]{36})\s+(.*)', line.strip())
                if m:
                    raw_entries.append((m.group(1), m.group(2).strip()))

            if raw_entries:
                # Fetch metadata per entry first (needed for both grouping and cache)
                db_pages_meta = []
                for entry_id, entry_title in raw_entries:
                    meta = get_page_metadata(entry_id)
                    db_pages_meta.append((entry_id, entry_title, meta))

                # Feature 1: determine grouping fields for this database
                explicit_grouping = getattr(args, 'grouping', '')
                if explicit_grouping:
                    # User specified grouping fields via CLI arg — use directly
                    grouping_fields = [f.strip() for f in explicit_grouping.split(',') if f.strip()]
                    print(f'  Grouping by: {" / ".join(grouping_fields)}')
                    # Persist choice so next run doesn't re-ask
                    cfg = load_db_config()
                    cfg['databases'][root_id] = {
                        'grouping_fields': grouping_fields,
                        'configured_at': datetime.datetime.utcnow().isoformat() + 'Z',
                    }
                    save_db_config(cfg)
                else:
                    schema = analyze_database_schema(root_id)
                    schema_props = (schema or {}).get('properties', {})
                    if not schema_props:
                        # Linked view or inaccessible schema — infer from actual page properties
                        all_props = [meta['properties'] for _, _, meta in db_pages_meta if meta]
                        schema_fallback = all_props
                    else:
                        schema_fallback = schema
                    grouping_fields = get_grouping_for_database(root_id, schema_fallback)

                db_pages = []
                for entry_id, entry_title, meta in db_pages_meta:
                    props = meta['properties'] if meta else {}
                    group = build_group_path(props, grouping_fields)
                    db_pages.append({
                        'id': entry_id,
                        'title': entry_title,
                        'group': group,
                        'is_index': False,
                        '_last_edited_time': meta['last_edited_time'] if meta else None,
                    })

                pages = db_pages
                print(f'  Found database with {len(pages)} entries')

    if not pages:
        print('  No child pages found. Trying to export as single page...')
        title = get_page_title(root_id) or target
        pages = [{'id': root_id, 'title': title, 'group': ''}]

    # Build page_id → title mapping for link conversion
    page_id_map = {}
    for p in pages:
        page_id_map[p['id']] = p['title']
        page_id_map[p['id'].replace('-', '')] = p['title']

    print(f'  Found {len(pages)} pages')
    groups = set(p['group'] for p in pages if p['group'])
    if groups:
        print(f'  Groups: {", ".join(sorted(groups))}')

    # Step 3: Export each page
    print('Phase 3: Exporting pages and downloading assets...')

    # Feature 2: load incremental sync cache
    cache = load_sync_cache(output_dir)
    cache_hits = 0
    force = getattr(args, 'force', False)

    for p in pages:
        article_name = p['title']
        group = p['group']
        page_id = p['id']

        # Determine output directory and final file path
        md_dir = os.path.join(output_dir, group) if group else output_dir
        os.makedirs(md_dir, exist_ok=True)
        md_path = os.path.join(md_dir, f'{article_name}.md')
        relative_output = os.path.relpath(md_path, output_dir)

        # Feature 2: get last_edited_time for cache check
        last_edited = p.get('_last_edited_time')
        if last_edited is None and not force:
            # page-tree path: fetch lazily
            meta = get_page_metadata(page_id)
            last_edited = meta['last_edited_time'] if meta else None

        # Feature 2: cache hit check
        if not force and last_edited:
            cached = cache.get('pages', {}).get(page_id)
            if cached and is_cache_valid(cached, last_edited, output_dir):
                print(f'  Skipping (unchanged): {group + "/" if group else ""}{article_name}')
                cache_hits += 1
                continue

        print(f'  Exporting: {group + "/" if group else ""}{article_name}')

        # Get markdown content
        md_content = get_page_markdown(page_id)
        if not md_content:
            print(f'    Warning: Failed to get content, skipping')
            continue

        # Skip pages that are essentially empty (only child_page markers)
        content_without_markers = re.sub(
            r'<!--.*?-->|^\s*$', '', md_content, flags=re.MULTILINE
        ).strip()
        content_without_markers = re.sub(r'^#\s+.*$', '', content_without_markers, count=1, flags=re.MULTILINE).strip()
        if not content_without_markers and p.get('is_index'):
            print(f'    Skipping (index page with no content)')
            continue

        # Patch unsupported blocks (tables, files, links) via API before other processing
        if re.search(r'<!--\s*Unsupported block type:', md_content):
            md_content = patch_unsupported_blocks(
                md_content, page_id, article_name, assets_dir, page_id_map
            )

        # Download images/files from S3 URLs in markdown and rewrite to local paths
        md_content, asset_stats = download_and_rewrite_md_assets(
            md_content, article_name, assets_dir
        )
        for k, v in asset_stats.items():
            stats[k] += v

        # Convert Notion links to wikilinks
        def convert_link(match):
            text = match.group(1)
            href = match.group(2)
            notion_match = re.match(
                r'https?://(?:www\.)?notion\.so/(?:[^/]+/)?(?:.*?)([0-9a-f]{32})(?:\?.*)?$',
                href
            )
            if notion_match:
                pid = notion_match.group(1)
                fid = f'{pid[:8]}-{pid[8:12]}-{pid[12:16]}-{pid[16:20]}-{pid[20:]}'
                title = page_id_map.get(fid) or page_id_map.get(pid)
                if title:
                    stats['links_converted'] += 1
                    if text and text != href:
                        return f'[[{title}|{text}]]'
                    return f'[[{title}]]'
            return match.group(0)

        md_content = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', convert_link, md_content)

        # Fix markdown (strip CLI leading spaces, remove unsupported block markers)
        md_content = fix_markdown(md_content, strip_leading_spaces=True)

        # Write to vault
        with open(md_path, 'w', encoding='utf-8') as fh:
            fh.write(md_content)
        stats['pages'] += 1

        # Feature 2: update cache entry
        cache.setdefault('pages', {})[page_id] = {
            'last_edited_time': last_edited or '',
            'output_path': relative_output,
            'synced_at': datetime.datetime.utcnow().isoformat() + 'Z',
        }

    # Feature 2: persist cache
    save_sync_cache(output_dir, cache)

    print()
    print('Done!')
    print(f'  Pages exported:   {stats["pages"]}')
    if cache_hits:
        print(f'  Skipped (cached): {cache_hits}')
    print(f'  Images downloaded: {stats["images"]}')
    print(f'  Tools downloaded:  {stats["tools"]}')
    print(f'  Docs downloaded:   {stats["docs"]}')
    print(f'  Links converted:   {stats["links_converted"]}')


# ─── Main ───────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description='Notion → Obsidian Sync Tool',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    subparsers = parser.add_subparsers(dest='mode', required=True)

    # Zip mode
    zip_parser = subparsers.add_parser('zip', help='Import from Notion desktop export zip')
    zip_parser.add_argument('--input', '-i', required=True, help='Path to Notion export zip')
    zip_parser.add_argument('--vault', '-v', required=True, help='Obsidian vault path')
    zip_parser.add_argument('--folder', '-f', required=True, help='Target folder name in vault')

    # CLI mode
    cli_parser = subparsers.add_parser('cli', help='Export via notion CLI API')
    cli_parser.add_argument('--db', '-d', required=True, help='Page or database name/ID to export')
    cli_parser.add_argument('--vault', '-v', required=True, help='Obsidian vault path')
    cli_parser.add_argument('--folder', '-f', required=True, help='Target folder name in vault')
    cli_parser.add_argument('--force', '-F', action='store_true',
                            help='Bypass cache and re-sync all pages')
    cli_parser.add_argument('--grouping', '-g', default='',
                            help='Comma-separated field names to use as directory grouping, '
                                 'e.g. "一级分类,二级分类". Overrides db_config.json.')

    # List mode
    subparsers.add_parser('list', help='List available Notion pages and databases')

    # Cache info mode
    cache_parser = subparsers.add_parser('cache-info', help='Show sync cache statistics')
    cache_parser.add_argument('--vault', '-v', required=True, help='Obsidian vault path')
    cache_parser.add_argument('--folder', '-f', required=True, help='Target folder name in vault')

    args = parser.parse_args()

    if args.mode == 'zip':
        run_zip_mode(args)
    elif args.mode == 'cli':
        run_cli_mode(args)
    elif args.mode == 'cache-info':
        run_cache_info(args)
    elif args.mode == 'list':
        items = run_cli_list()
        if items:
            print(f'Notion 工作区顶层页面 ({len(items)} 个):')
            print()
            for i, item in enumerate(items, 1):
                if isinstance(item, dict):
                    tag = item.get('type', '?')
                    title = item.get('title', '?')
                    pid = item.get('id', '?')
                    print(f'  {i:3d}. [{tag:4s}] {title}')
                else:
                    print(f'  {i:3d}. {item}')
            print()
            print('同步方法:')
            print('  单个: python3 sync.py cli --db "培训项目" --vault <vault> --folder "培训项目"')
            print('  多个: python3 sync.py cli --db "培训项目" --db "笔记" --vault <vault> --folder "notion"')
        else:
            print('未找到页面。请检查 NOTION_TOKEN 配置。')


if __name__ == '__main__':
    main()
