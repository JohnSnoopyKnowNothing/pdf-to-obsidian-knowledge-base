# PyMuPDF font-extraction quirks — worked example

Evidence and debugging path from converting *Make Games with Python, 2nd Edition*
(Raspberry Pi Press, 2025, 167 pp, produced by Prince XML) into an Obsidian vault.
Reproduce the probes with `/tmp/kbenv/bin/python` after `pip install pymupdf`.

## Font map for that book (page 14 sample)

| Font | Size | Meaning |
|---|---|---|
| `Consolas-Bold` | 9.0 | code (blocks AND inline mentions) |
| `RobotoSerif-Light` | 8.5 | body prose |
| `RobotoSerif-Light` | 9.0 | inline code mention in prose (NOT Consolas — stays plain text) |
| `Roboto-Bold` | 15.0 | section heading (h2) |
| `Roboto-Bold` | 12.0 | sub-heading (h3) |
| `Roboto-Bold` | 10.0 | sidebar-box title (e.g. "TUPLE") — h4 unless box content follows |
| `Roboto-Regular` | 8.0 | sidebar box content |
| `Roboto-Bold` / `Roboto-Regular` | 7.0 | figure caption label / continuation (y < 45 or y > page_h−45 → it's header/footer, skip) |
| `Roboto-Black` | 24.0 | decorative "?" icon artifact → skip |

Chapter title spreads: first line exactly `Chapter N`. Content pages between spreads
carry running footers `N · Chapter X · Title` (Roboto-Bold 7 at bottom).

## Span structure — why naive joins fail

- Page with explicit spaces: `'On'|' '|'macOS,'|' '|'Linux,'...` — the space chars ARE
  separate spans. Filtering with `s["text"].strip()` deletes them → "OnmacOS,Linux".
  Fix: keep whitespace spans; join with `''`; collapse `[ \t]+` to single space.
- Code line: `'window.fill(('|'0'|','|'0'|','|'0'|'))'` — spaces after commas are
  POSITIONAL (bbox gaps ≈ 2.5pt), absent from span text. Fix for code: insert a space
  when `next.bbox[0] - prev.bbox[1] > 1.5`, then collapse. Prose must NOT use gap
  insertion (justified text gaps are inconsistent and cause "hello.py :" artifacts).

## Mixed-line skip bug (silent text loss)

Line "Replace the green_square_x and green_square_y lines above while" — inline code
tokens `green_square_x/y` are the longest spans → dominant font = Consolas → every
branch misses → returns "skip" → SENTENCE VANISHES from output. Fix: compute
`cons_chars / total_chars`; `>= 0.85` → code line; `> 0` → prose with inline
backticks; only then fall back to dominant-font classification.

Inline backtick runs: merge consecutive Consolas spans (whitespace-only spans between
them allowed); `strip()` the merged run — span texts often carry leading/trailing
spaces (`' Pygame'`) that otherwise land inside the backticks.

## Image blocks: bytes, not xref (PyMuPDF ≥ 1.28)

Block keys: `['type','number','bbox','width','height','ext','colorspace','xres',
'yres','bpc','transform','size','image','mask']` — `b['image']` is the raw PNG/JPEG
BYTES (`b'\x89PNG\r\n...'`), not an xref int as in older versions. `doc.extract_image(
bytes)` raises TypeError; a bare `except: assets[xref] = None` swallows it and the
per-chapter "N assets" counter still increments (dict keys, including None values).
Fix: write `b["image"]` directly, name `fig_<md5(data)[:12]>.{b['ext']}`, dedupe by
filename. Cross-check with `page.get_image_info(xrefs=True)` if a real xref is needed.

## Chapter boundary detection

Footer regex `^(\d+)\s*·\s*Chapter\s+(\d+)` mis-assigns opener spreads: content
between footer'd runs includes 1–2 blank pages + a title page with NO footer, and the
last chapter's final pages switch to header-style footers (no "Chapter N" text).
Use title-page scan instead: content_N = (title_N + 1) .. last non-blank page before
title_{N+1}. Last-chapter tail: the promo/back-matter page ("While millions of us...")
is non-blank and gets included — trim by inspecting the last pages manually.

## Wikilink verification

Obsidian resolves `[[a/b/name.py]]` by basename. Verifier:
`base = os.path.splitext(os.path.basename(target))[0]`; compare against note keys
built the same way from every file in the vault (md + py + image extensions).
Path-exact comparison reports ~100 false "broken links" for `[[Code/ch01/hello.py]]`
style links. Keep path-qualified targets when two files share a basename
(`ch09/aliens.py`, `ch10/aliens.py`).
