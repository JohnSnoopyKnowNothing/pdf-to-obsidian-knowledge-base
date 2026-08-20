#!/usr/bin/env python3
"""Convert a PDF book into an Obsidian knowledge base.

Usage:
    python3 pdf_to_obsidian.py --pdf BOOK.pdf [options]

Options:
    --pdf PATH        PDF to convert (required)
    --vault PATH      Obsidian vault root (default: ~/Documents/Obsidian Vault)
    --name NAME       Book folder name inside the vault (default: PDF basename)
    --code-dir PATH   Optional dir with official example code (subdirs per chapter,
                      e.g. ch01/...). When given, files are copied and linked.
    --concepts PATH   Optional JSON file: [{"name": ..., "terms": [...]}, ...]
                      (default: built-in Pygame-flavoured concept list)
    --no-zip          Skip creating the transfer zip
    --pages A-B,C-D   Optional manual chapter page ranges (PDF page numbers,
                      0-indexed) overriding auto-detection: "12-25,28-39,..."

Requires: pymupdf (pip install pymupdf). Use a venv on PEP 668 systems.
"""
import os, re, sys, json, argparse, hashlib, zipfile, subprocess, shutil
import pymupdf

CHAR_W = 4.95      # code font advance width, for indent reconstruction
GAP_SPACE = 1.5    # pt gap between code spans that implies a space

DEFAULT_CONCEPTS = [
    ("Pygame", ["pygame"]),
    ("Game loop", ["game loop"]),
    ("Frame rate", ["frame rate", "fps", "clock.tick"]),
    ("Surface", ["surface"]),
    ("Sprites", ["sprite"]),
    ("Events", ["event"]),
    ("Collision detection", ["collid", "collision"]),
    ("Vectors", ["vector"]),
    ("Velocity and acceleration", ["velocity", "accelerat"]),
    ("Gravity", ["gravity"]),
    ("Keyboard input", ["keyboard"]),
    ("Mouse input", ["mouse"]),
    ("Gamepad and joystick", ["gamepad", "joystick"]),
    ("Sound and music", ["sound", "music", "mixer"]),
    ("Rectangles", ["rect"]),
    ("Drawing shapes", ["draw.rect", "draw.circle", "draw.line"]),
    ("Images", ["image.load", "pygame.image"]),
    ("Random numbers", ["random"]),
    ("Tuples", ["tuple"]),
    ("Colours", ["colour", "color", "rgb"]),
]


def clean_text(t):
    t = t.replace("\u2019", "'").replace("\u2018", "'")
    t = t.replace("\u201c", '"').replace("\u201d", '"')
    t = t.replace("\u2013", "-").replace("\u2014", "-")
    t = t.replace("\u00a0", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def line_text(spans, code=False):
    """Reconstruct a line's text from spans. Prose: space chars live in the
    spans themselves. Code: some spaces are implied by span bbox gaps."""
    parts = []
    prev_x1 = None
    for s in sorted(spans, key=lambda s: s["bbox"][0]):
        txt = s["text"].replace("\u00a0", " ")
        if code and prev_x1 is not None and s["bbox"][0] - prev_x1 > GAP_SPACE:
            parts.append(" ")
        parts.append(txt)
        prev_x1 = max(prev_x1 or 0, s["bbox"][1])
    text = "".join(parts)
    text = re.sub(r"[ \t]+", " ", text).strip()
    if not code:
        text = re.sub(r"\s+([,.;:!?%])", r"\1", text)
    return text


def inline_code_text(spans):
    """Prose line with code-font runs wrapped in backticks; consecutive code
    spans (whitespace-only spans between them) merge into one run."""
    out, run = [], []

    def flush_run():
        t = "".join(run).strip()
        if t:
            out.append("`" + t + "`")
        run.clear()

    for s in sorted(spans, key=lambda s: s["bbox"][0]):
        txt = s["text"].replace("\u00a0", " ")
        if s["font"].startswith("Consolas") or (not txt.strip() and run):
            run.append(txt)
        else:
            flush_run()
            out.append(txt)
    flush_run()
    text = re.sub(r"[ \t]+", " ", "".join(out)).strip()
    text = re.sub(r"\s+([,.;:!?%])", r"\1", text)
    return clean_text(text)


def classify_line(spans, y0, page_h, code_fonts=("Consolas", "Courier", "Mono")):
    """Return (kind, payload). kind in:
    code | prose | h2 | h3 | h4 | box | cap | skip"""
    total = sum(len(s["text"]) for s in spans)
    cons = sum(len(s["text"]) for s in spans
               if s["font"].startswith(code_fonts))
    if all(s["font"] == "Roboto-Black" for s in spans):  # icon artifact
        return ("skip", None)
    if cons and cons / max(total, 1) >= 0.85:
        return ("code", None)
    if cons:  # mixed line: prose with inline code
        return ("prose", inline_code_text(spans))
    dom = max(spans, key=lambda s: len(s["text"]))
    f, sz = dom["font"], dom["size"]
    if f.endswith("Bold") or "-Bold" in f:
        if sz >= 14:
            return ("h2", clean_text(line_text(spans)))
        if sz >= 11:
            return ("h3", clean_text(line_text(spans)))
        if sz >= 9:
            return ("h4", clean_text(line_text(spans)))  # may become a box title
        if y0 < 45 or y0 > page_h - 45:
            return ("skip", None)  # running header/footer
        return ("cap", line_text(spans))
    if sz <= 7.5:
        if y0 < 45 or y0 > page_h - 45:
            return ("skip", None)
        return ("cap", line_text(spans))  # small caption text
    if sz <= 8.2 and not f.startswith(("RobotoSerif", "Roboto")):
        return ("box", line_text(spans))  # sidebar box content
    if f.startswith("RobotoSerif") or f.startswith("Roboto"):
        return ("prose", clean_text(line_text(spans)))
    return ("skip", None)


def detect_chapters(doc, page_ranges=None):
    """Find chapter title pages (first non-empty line == 'Chapter N').
    Returns {n: (title, (start_pdf_page, end_pdf_page))} with content ranges
    spanning from after the title spread to before the next title spread."""
    pages = []
    for pno in range(doc.page_count):
        lines = [l.strip() for l in doc[pno].get_text("text").splitlines() if l.strip()]
        if lines and re.match(r"^Chapter \d+$", lines[0]):
            pages.append((int(lines[0].split()[1]), pno))

    def last_nonblank_before(end):
        j = end - 1
        while j > 0 and not doc[j].get_text("text").strip():
            j -= 1
        return j

    chapters = {}
    for n, t in pages:
        nxt = min([v for k, v in pages if v > t], default=doc.page_count)
        start = t + 1
        end = last_nonblank_before(nxt)
        # title = large-font lines (>= 14pt) in the title block (vertically
        # contiguous), excluding the 'Chapter N' heading itself
        big = []
        for b in doc[t].get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                spans = [s for s in l["spans"] if s["text"].strip()]
                if not spans:
                    continue
                dom = max(spans, key=lambda s: len(s["text"]))
                if dom["size"] >= 14:
                    big.append((l["bbox"][1], "".join(s["text"] for s in spans).strip()))
        big.sort()
        if big:
            first_y = big[0][0]
            group = [(y, txt) for y, txt in big if y - first_y < 150]
            title = clean_text(" ".join(t for _, t in group[1:]))
        else:
            title = f"Chapter {n}"
        chapters[n] = (title or f"Chapter {n}", (start, end))
    return chapters


def extract_chapter(doc, ch, title, rng, assets, out_assets):
    """Return element list: ('h2'|'h3'|'h4', text) | ('p', text) |
    ('code', [lines]) | ('box', title, [lines]) | ('img', wikilink) | ('cap', [lines])"""
    start, end = rng
    elems = []
    page_h = doc[start].rect.height
    code_buf, prose_buf, box_buf, cap_buf = [], [], [], []
    box_title = None

    def flush_prose():
        nonlocal prose_buf
        if not prose_buf:
            return
        text = ""
        for ln in prose_buf:
            if not text:
                text = ln
            elif text.endswith("-") and ln[:1].islower():
                text = text[:-1] + ln
            else:
                text += " " + ln
        text = clean_text(text)
        if text:
            elems.append(("p", text))
        prose_buf = []

    def flush_code():
        nonlocal code_buf
        if code_buf:
            elems.append(("code", code_buf))
        code_buf = []

    def flush_box():
        nonlocal box_buf, box_title
        if box_buf:
            text = ""
            for ln in box_buf:
                if not text:
                    text = ln
                elif text.endswith("-") and ln[:1].islower():
                    text = text[:-1] + ln
                else:
                    text += " " + ln
            elems.append(("box", box_title, [clean_text(text)]))
        box_buf, box_title = [], None

    def flush_cap():
        nonlocal cap_buf
        if cap_buf:
            elems.append(("cap", cap_buf))
        cap_buf = []

    for pno in range(start, end + 1):
        page = doc[pno]
        d = page.get_text("dict")
        prose_x0 = [s["bbox"][0] for b in d["blocks"] if b["type"] == 0
                    for l in b.get("lines", []) for s in l["spans"]
                    if s["text"].strip()]
        margin = min(prose_x0) if prose_x0 else 45.0
        prev_block = None
        for b in d["blocks"]:
            if b["type"] == 1:  # image: b['image'] is the raw bytes (pymupdf >= 1.25)
                flush_prose(); flush_code(); flush_box(); flush_cap()
                data = b.get("image")
                if data:
                    h = hashlib.md5(data).hexdigest()[:12]
                    fn = f"fig_{h}.{b.get('ext', 'png')}"
                    if fn not in assets:
                        with open(os.path.join(out_assets, fn), "wb") as f:
                            f.write(data)
                        assets[fn] = True
                    elems.append(("img", f"![[{fn}]]"))
                continue
            for l in b.get("lines", []):
                spans = [s for s in l["spans"] if s["text"] != ""]
                if not spans:
                    continue
                kind, payload = classify_line(spans, l["bbox"][1], page_h)
                if kind == "skip":
                    continue
                if kind == "code":
                    flush_prose(); flush_box(); flush_cap()
                    x0 = min(s["bbox"][0] for s in spans)
                    indent = max(0, round((x0 - margin) / CHAR_W))
                    code_buf.append(" " * indent + line_text(spans, code=True))
                elif kind == "prose":
                    flush_code(); flush_box(); flush_cap()
                    if prev_block is not None and b["number"] != prev_block:
                        flush_prose()
                    elif re.match(r"^\d+\.\s", payload) or payload.startswith("\u2022"):
                        flush_prose()
                    prose_buf.append(payload)
                elif kind in ("h2", "h3", "h4"):
                    flush_prose(); flush_code(); flush_box(); flush_cap()
                    elems.append((kind, payload))
                elif kind == "box":
                    flush_prose(); flush_code(); flush_cap()
                    box_buf.append(payload)
                elif kind == "cap":
                    flush_prose(); flush_code(); flush_box()
                    cap_buf.append(payload)
                prev_block = b["number"]
        flush_prose(); flush_code(); flush_box(); flush_cap()
    # h4 followed by box content -> sidebar box with title
    out, i = [], 0
    while i < len(elems):
        e = elems[i]
        if e[0] == "h4" and i + 1 < len(elems) and elems[i + 1][0] == "box" and elems[i + 1][1] is None:
            out.append(("box", e[1], elems[i + 1][2]))
            i += 2
            continue
        if e[0] == "h4":
            out.append(("h3", e[1]))
        else:
            out.append(e)
        i += 1
    return out


def render_chapter_md(n, title, desc, rng, elems):
    lines = ["---", f'title: "{n}. {title}"', f"chapter: {n}",
             "tags: [book, python, knowledge-base]",
             'up: "[[Home]]"',
             f'source: "pdf pages {rng[0]}-{rng[1]}"']
    lines += ["---", "", f"# {n}. {title}", ""]
    if desc:
        lines += [f"> {desc}", ""]
    for e in elems:
        if e[0] == "h2":
            lines.append(f"## {e[1]}")
        elif e[0] == "h3":
            lines.append(f"### {e[1]}")
        elif e[0] == "p":
            lines.append(e[1])
        elif e[0] == "code":
            lines += ["```python"] + e[1] + ["```"]
        elif e[0] == "box":
            lines.append("> **" + (e[1] or "Note") + "**")
            lines += [f"> {bl}" for bl in e[2]]
        elif e[0] == "img":
            lines.append(e[1])
        elif e[0] == "cap":
            lines += ["", f"*{' '.join(e[1])}*", ""]
        lines.append("")
    return "\n".join(lines)


def build_concepts(chapter_texts, chapter_titles, concepts, out_dir):
    idx = []
    for name, terms in concepts:
        hits = []
        for ch, text in chapter_texts.items():
            low = text.lower()
            for term in terms:
                pos = low.find(term.lower())
                if pos >= 0:
                    s = max(0, pos - 60)
                    snippet = re.sub(r"\s+", " ", text[s:pos + 160]).strip()
                    hits.append((ch, snippet))
                    break
        if not hits:
            continue
        fn = re.sub(r"[^a-z0-9 -]", "", name.lower()).replace(" ", "-") + ".md"
        lines = ["---", f'title: "{name}"', "tags: [concept, knowledge-base]",
                 'up: "[[Home]]"', "---", "", f"# {name}", "", "## Mentioned in", ""]
        for ch, snip in hits:
            lines.append(f"- [[{ch:02d} - {chapter_titles[ch]}]] — \"{snip}…\"")
            lines.append("")
        with open(os.path.join(out_dir, fn), "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        idx.append((name, fn))
    return idx


def build_home(book_name, chapters, concepts, code_files, has_code):
    lines = ["---", f'title: "{book_name}"', "tags: [book, knowledge-base]", "---", "",
             f"# {book_name}", "", "## Chapters", ""]
    for n, (title, _) in chapters.items():
        lines.append(f"- [[{n:02d} - {title}]]")
    lines += ["", "## Concepts", ""]
    for name, fn in concepts:
        lines.append(f"- [[{fn[:-3]}|{name}]]")
    if has_code:
        lines += ["", "## Code", "", f"- [[Code Index]] — official example scripts ({len(code_files)})"]
    lines.append("")
    return "\n".join(lines)


def build_code_index(book_name, chapters, code_dir, out_dir):
    lines = ["---", 'title: "Code Index"', "tags: [code, index, knowledge-base]",
             'up: "[[Home]]"', "---", "", "# Code Index", "",
             "Official example scripts by chapter.", ""]
    for ch in sorted(chapters):
        d = os.path.join(code_dir, f"ch{ch:02d}")
        if not os.path.isdir(d):
            continue
        lines.append(f"## {ch}. {chapters[ch][0]}")
        lines.append("")
        for f in sorted(os.listdir(d)):
            if f.endswith((".py", ".js", ".c", ".cpp")):
                lines.append(f"- [[Code/ch{ch:02d}/{f}|{f}]]")
        lines.append("")
    with open(os.path.join(out_dir, "Code Index.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def verify_links(book_dir):
    notes = set()
    for root, _, files in os.walk(book_dir):
        for f in files:
            notes.add(os.path.splitext(f)[0])
    broken, checked = [], 0
    for root, _, files in os.walk(book_dir):
        for f in files:
            if not f.endswith(".md"):
                continue
            txt = open(os.path.join(root, f), encoding="utf-8").read()
            for m in re.finditer(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]", txt):
                checked += 1
                base = os.path.splitext(os.path.basename(m.group(1).strip()))[0]
                if base not in notes:
                    broken.append((os.path.relpath(os.path.join(root, f), book_dir), m.group(1)))
    return broken, checked


def zip_book(book_dir, zpath):
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(book_dir):
            for f in files:
                full = os.path.join(root, f)
                arc = os.path.join(os.path.basename(book_dir), os.path.relpath(full, book_dir))
                z.write(full, arc)
    return os.path.getsize(zpath) / 1e6


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--vault", default=os.path.expanduser("~/Documents/Obsidian Vault"))
    ap.add_argument("--name", default=None)
    ap.add_argument("--code-dir", default=None)
    ap.add_argument("--concepts", default=None)
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--pages", default=None)
    args = ap.parse_args()

    book_name = args.name or os.path.splitext(os.path.basename(args.pdf))[0]
    book_dir = os.path.join(args.vault, book_name)
    ch_dir = os.path.join(book_dir, "Chapters")
    con_dir = os.path.join(book_dir, "Concepts")
    code_dir = os.path.join(book_dir, "Code")
    asset_dir = os.path.join(book_dir, "Assets")
    for d in (ch_dir, con_dir, code_dir, asset_dir):
        os.makedirs(d, exist_ok=True)

    doc = pymupdf.open(args.pdf)
    chapters = detect_chapters(doc)
    if args.pages:
        chapters = {}
        for i, rng in enumerate(args.pages.split(","), 1):
            a, b = map(int, rng.split("-"))
            chapters[i] = (f"Chapter {i}", (a, b))
    if not chapters:
        print("ERROR: no 'Chapter N' title pages found; pass --pages 'A-B,C-D'")
        sys.exit(1)
    print(f"detected {len(chapters)} chapters")

    concepts = DEFAULT_CONCEPTS
    if args.concepts:
        raw = json.load(open(args.concepts))
        concepts = [(c["name"], c["terms"]) for c in raw]

    assets = {}
    chapter_texts, chapter_titles = {}, {}
    for n in sorted(chapters):
        title, rng = chapters[n]
        chapter_titles[n] = title
        elems = extract_chapter(doc, n, title, rng, assets, asset_dir)
        with open(os.path.join(ch_dir, f"{n:02d} - {title}.md"), "w", encoding="utf-8") as f:
            f.write(render_chapter_md(n, title, None, rng, elems))
        txt = "\n".join(
            e[1] if e[0] in ("p", "h2", "h3") else
            ("\n".join(e[1]) if e[0] == "code" else
             (" ".join(e[1]) if e[0] == "cap" else "")) for e in elems)
        chapter_texts[n] = txt
        print(f"  ch{n}: {len(elems)} elements")
    doc.close()

    idx = build_concepts(chapter_texts, chapter_titles, concepts, con_dir)
    print(f"concepts: {len(idx)}")

    code_files = []
    if args.code_dir:
        for ch in sorted(chapters):
            src = os.path.join(args.code_dir, f"ch{ch:02d}")
            if not os.path.isdir(src):
                continue
            dst = os.path.join(code_dir, f"ch{ch:02d}")
            os.makedirs(dst, exist_ok=True)
            for f in sorted(os.listdir(src)):
                if f.endswith(".py"):
                    shutil.copy2(os.path.join(src, f), os.path.join(dst, f))
                    code_files.append(f)
        # append code sections to chapter notes
        for ch in sorted(chapters):
            d = os.path.join(code_dir, f"ch{ch:02d}")
            if not os.path.isdir(d):
                continue
            files = sorted(f for f in os.listdir(d) if f.endswith(".py"))
            if not files:
                continue
            md = os.path.join(ch_dir, f"{ch:02d} - {chapters[ch][0]}.md")
            content = open(md, encoding="utf-8").read()
            if "## Code from this chapter" not in content:
                lines = ["", "## Code from this chapter", ""]
                for f in files:
                    lines.append(f"- [[Code/ch{ch:02d}/{f}|{f}]]")
                with open(md, "w", encoding="utf-8") as f:
                    f.write(content + "\n".join(lines))
        build_code_index(book_name, chapters, code_dir, book_dir)
        print(f"code: {len(code_files)} files copied")

    with open(os.path.join(book_dir, "Home.md"), "w", encoding="utf-8") as f:
        f.write(build_home(book_name, chapters, idx, code_files, bool(args.code_dir)))

    broken, checked = verify_links(book_dir)
    if broken:
        print(f"WARNING: {len(broken)} broken links of {checked} checked:")
        for src, tgt in broken[:20]:
            print(f"  {src} -> {tgt}")
    else:
        print(f"OK: all {checked} wikilinks resolve")

    if not args.no_zip:
        zpath = os.path.join(os.path.dirname(args.pdf),
                             os.path.splitext(os.path.basename(args.pdf))[0] + "_Obsidian.zip")
        size = zip_book(book_dir, zpath)
        print(f"zip -> {zpath} ({size:.1f} MB)")
    print(f"vault folder: {book_dir}")


if __name__ == "__main__":
    main()
