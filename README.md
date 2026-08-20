# PDF → Obsidian Knowledge Base

Convert a PDF book (or manual/report) into a self-contained Obsidian vault
folder — automatically.

Given a PDF, this tool produces:

- **Chapter notes** — full text per chapter with clean headings, fenced code
  blocks, sidebar boxes as blockquotes, figure captions, and the book's images
  embedded inline, plus YAML frontmatter and prev/next/up wikilink navigation.
- **Concept notes** — a curated term list is scanned across all chapters; each
  concept gets its own note linking back to the chapters that explain it, with
  a context snippet from the first occurrence.
- **Home / Map of Content** — hub note with metadata, chapter list, concept
  index, and code index.
- **Code** — optional: copy the book's official example scripts (from its
  GitHub repo) into `Code/chNN/` and link them from the chapter notes.
- **Figures** — every embedded image extracted (deduped by content hash) into
  `Assets/`.
- **Verification & packaging** — every wikilink checked (Obsidian basename
  semantics), and the whole folder zipped for transfer to another device.

## Why font-based extraction?

PDF text layers are inconsistent: justified prose splits words into separate
spans, spaces are sometimes explicit spans and sometimes only implied by glyph
positions, code uses a monospace font, headings use larger bold fonts. The
script classifies every text line by its **dominant font** (code vs prose vs
heading vs sidebar box vs caption), then reconstructs text from span geometry
instead of trusting raw text extraction. See
[`docs/pymupdf-extraction-quirks.md`](docs/pymupdf-extraction-quirks.md) for
the exact evidence and failure modes this defends against.

## Requirements

- Python 3.9+
- [`pymupdf`](https://pypi.org/project/PyMuPDF/) (`pip install pymupdf`)
- On PEP 668 systems (Debian/Ubuntu/Raspberry Pi OS): use a venv:

  ```bash
  python3 -m venv .venv && .venv/bin/pip install pymupdf
  ```

## Usage

```bash
python pdf_to_obsidian.py --pdf BOOK.pdf \
    --vault "~/Documents/Obsidian Vault" \
    --code-dir /path/to/official/code   # optional
```

| Option | Meaning |
|---|---|
| `--pdf PATH` | PDF to convert (required) |
| `--vault PATH` | Obsidian vault root (default `~/Documents/Obsidian Vault`) |
| `--name NAME` | Book folder name inside the vault (default: PDF basename) |
| `--code-dir PATH` | Dir with official example code in `ch01/`, `ch02/`, … subdirs; copied and linked into the vault |
| `--concepts PATH` | JSON file `[{"name": "...", "terms": ["..."]}, ...]` overriding the default concept list |
| `--pages "A-B,C-D"` | Manual chapter page ranges (0-indexed PDF pages) when the PDF has no `Chapter N` title pages |
| `--no-zip` | Skip creating the transfer zip |

### Example

```bash
.venv/bin/python pdf_to_obsidian.py \
    --pdf "your-book.pdf" \
    --vault "~/Documents/Obsidian Vault" \
    --code-dir ~/src/your-book-repo/code
```

Output:

```
detected 10 chapters
  ch1: 94 elements
  ...
concepts: 20
code: 30 files copied
OK: all 302 wikilinks resolve
zip -> your-book_Obsidian.zip (10.9 MB)
vault folder: ~/Documents/Obsidian Vault/your-book
```

Then open the folder in Obsidian ("Open folder as vault"), or unzip the zip on
another device — Markdown is Obsidian's native format, so no import step exists.

## How it works

1. **Find chapter boundaries**: scan for pages whose first line is exactly
   `Chapter N` (title spreads). Chapter content = pages after the title spread
   up to the last non-blank page before the next title spread. (Running-footer
   parsing is unreliable — opener spreads have no footer, and last-chapter
   footers change format.)
2. **Extract & classify**: `pymupdf` `get_text("dict")` gives spans with font
   names, sizes, and bboxes. Each line is classified:
   - code font ≥ 85% of chars → fenced code block (indent reconstructed from x0)
   - 0–85% code chars → prose with inline `backticks`
   - bold body font, size thresholds → headings
   - small regular font → sidebar box → blockquote
   - small bold/regular near page edges → header/footer → skipped
3. **Reconstruct text from spans**: concatenate span text as-is (spaces live in
   the spans), collapse whitespace; for code lines additionally insert spaces
   where bbox gaps imply them; de-hyphenate across visual lines.
4. **Extract images**: write `block["image"]` (raw bytes) to `Assets/`,
   deduped by md5.
5. **Assemble**: chapter notes → concept notes → Home → Code Index → verify
   all wikilinks (basename semantics) → zip.

## License

MIT. The tool is generic; note that the *content* of any PDF you convert may
carry its own license (e.g. CC BY-NC-SA) — keep derived notes personal or
respect the source license.
