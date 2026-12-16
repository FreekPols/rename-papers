#!/usr/bin/env python3
"""
rename_papers V5 - give a folder of scientific PDFs consistent names such as
    Castillo-Salazar_2026_Scaffolding_Quantum_Entanglement_Secondary.pdf
(first author, year, condensed title).

Three ways to work:
  1. rename the files in place;
  2. rename and COPY them to another folder (the originals stay);
  3. rename and MOVE (cut) them to another folder.
PDFs that do not look like scientific papers (invoices, manuals, slides, scans without text) are skipped.
Large batches are read in parallel, and results are remembered, so a second scan is fast.
Successful operations also update papers.bib and papers.md in the destination (or source root
for in-place renames). Already correctly named selected PDFs are indexed in in-place mode.
Keep the .rename_papers_index.json file with these generated exports. Edit keywords in the GUI,
not in the generated files. All extraction and export is local.

Stand-alone: this one file is all you need.
Needs:  pip install pdfminer.six        (the window uses tkinter, which ships with Python)

Window:    python rename_papers.py   (or double-click the file)
Headless:  python rename_papers.py FOLDER [-r] [--copy-to OUT | --move-to OUT] [--apply] [--include-all]
           Without --apply only the plan is printed and no file is touched.
"""
import argparse, collections, concurrent.futures, csv, datetime, difflib, hashlib, json, multiprocessing, os, queue, re, shutil, subprocess, sys, threading, unicodedata

import tempfile
from urllib.parse import quote
from html import escape as html_escape

def fail(msg, title="Rename papers"):
    """Show a problem in a window: a double-clicked program's console closes before it can be read."""
    print(msg, file=sys.stderr)
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(title, msg)
        r.destroy()
    except Exception:
        pass
    sys.exit(1)


try:
    from pdfminer.converter import PDFPageAggregator
    from pdfminer.layout import LAParams, LTChar, LTTextContainer, LTTextLine
    from pdfminer.pdfdocument import PDFDocument
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser
    from pdfminer.pdftypes import resolve1
except ImportError:
    fail("This program needs the package pdfminer.six.\n\nInstall it by typing this in a terminal:\n    pip install pdfminer.six")

SEP = "#" * 10
MAXW = 450  # longest abstract accepted, in words
THIS_YEAR = datetime.date.today().year

# ----------------------------------------------------------------------------------------
# Reading the PDF
# ----------------------------------------------------------------------------------------

class Line:
    def __init__(s, t, size, bold, x0, y0, x1, y1, blk, pg, H):
        s.t, s.size, s.bold, s.x0, s.y0, s.x1, s.y1, s.blk, s.pg = t, size, bold, x0, y0, x1, y1, blk, pg
        s.margin = y0 < 0.05 * H or y1 > 0.95 * H  # running headers, footers, page numbers


class Paper:
    def __init__(s, path):
        s.path, s.file = path, os.path.basename(path)
        s.title = s.authors = s.year = s.abstract = s.keywords = ""
        s.warn, s.use = [], True
        s.sci, s.nonsci = None, False  # score for "is this a scientific paper", and the verdict


def pdf_str(v):
    v = resolve1(v)
    if isinstance(v, bytes):
        if v.startswith(b"\xfe\xff"):
            return v.decode("utf-16", "ignore")
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.decode("latin-1")
    return str(v)


COVER_RE = re.compile(
    r"see discussions, stats, and author profiles|researchgate\.net/publication|all content following this page was uploaded by|"
    r"the user has requested enhancement of the downloaded file|view publication stats|academia\.edu|download free pdf|"
    r"your use of the jstor archive|this work is downloaded from delft university|green open access added to|taverne|"
    r"citation for published version|link to publication|copyright and moral rights for the publications made accessible|"
    r"take down policy|to cite this publication, please use the final published version|institutional repository|"
    r"articles you may be interested in|view table of contents|view online:", re.I)


def is_cover(page_lines):
    """A cover sheet added by ResearchGate, a repository, JSTOR etc.: short, and no abstract on it."""
    text = " ".join(l.t for l in page_lines)
    if len(text) > 2500 or any(ABS_RE.match(l.t) for l in page_lines):
        return False
    return bool(COVER_RE.search(text))


def layout_lines(layout, pg):
    H, out = layout.height, []
    for bi, box in enumerate(layout):
        if not isinstance(box, LTTextContainer):
            continue
        for ln in box:
            if not isinstance(ln, LTTextLine):
                continue
            chars = [c for c in ln if isinstance(c, LTChar) and c.get_text().strip()]
            text = ln.get_text().strip()
            if not chars or len(text) < 2 or sum(c.upright for c in chars) < 0.8 * len(chars):
                continue  # empty, or rotated margin text such as the arXiv stamp
            size = collections.Counter(round(c.size * 2) / 2 for c in chars).most_common(1)[0][0]
            bold = sum(bool(re.search(r"bold|black|heavy|semibold|[-.,]b$", c.fontname, re.I)) for c in chars) > 0.5 * len(chars)
            out.append(Line(text, size, bold, ln.x0, H - ln.y1, ln.x1, H - ln.y0, (pg, bi), pg, H))
    return out


def read_pdf(path, maxpages=1, force_skip=False):
    """Return (lines of the first `maxpages` article pages in reading order, metadata, info). The file is parsed once.
    Cover sheets in front of the article are left out and do not count as pages (force_skip: treat page 1 as a cover)."""
    lines, meta, info = [], {}, {"covers": 0}
    with open(path, "rb") as f:
        doc = PDFDocument(PDFParser(f))
        try:
            meta = {k.lower(): pdf_str(v) for k, v in (doc.info[0] if doc.info else {}).items()}
        except Exception:
            pass
        try:
            info["npages"] = int(resolve1(resolve1(doc.catalog["Pages"])["Count"]))
        except Exception:
            info["npages"] = None
        rsrc = PDFResourceManager()
        dev = PDFPageAggregator(rsrc, laparams=LAParams())
        interp = PDFPageInterpreter(rsrc, dev)
        out = 0  # number of article pages read so far
        for seen, page in enumerate(PDFPage.create_pages(doc)):
            if out >= maxpages or seen >= maxpages + 2:  # at most two cover sheets
                break
            interp.process_page(page)
            layout = dev.get_result()
            page_lines = layout_lines(layout, out)
            if out == 0 and info["covers"] < 2 and ((force_skip and info["covers"] == 0) or is_cover(page_lines)):
                info["covers"] += 1
                info.setdefault("cover_lines", []).extend(page_lines)
                continue
            if out == 0:
                info["w"], info["h"] = layout.width, layout.height
            lines += page_lines
            out += 1
    if info["npages"]:
        info["npages"] -= info["covers"]
    return lines, meta, info


# ----------------------------------------------------------------------------------------
# Text helpers
# ----------------------------------------------------------------------------------------

def clean(s):
    s = re.sub(r"\(cid:\d+\)", "", s)
    s = unicodedata.normalize("NFKC", s)  # also turns ligatures (fi, fl) into plain letters
    s = re.sub(r"[\u00ad\u200b-\u200f\u2060\ufeff]", "", s)
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


KEEP_HYPHEN = set("""term based level free like wise specific related induced dependent driven scale type time rate size fold
order class day year hour cell load mediated controlled associated centered oriented fit wide line way art care risk
to of the and by on for in out up off effects effect analysis""".split())


def join_lines(texts):
    """Join lines into one string; rejoin words hyphenated at the end of a line."""
    out = ""
    for t in texts:
        t = t.strip()
        if not t:
            continue
        if not out:
            out = t
        elif out.endswith("\u00ad"):
            out = out[:-1] + t
        elif re.search(r"[A-Za-z]{2}-$", out) and t[:1].islower():
            nxt = re.sub(r"[^a-z]", "", t.split()[0].lower())
            out = out + t if nxt in KEEP_HYPHEN else out[:-1] + t
        else:
            out += " " + t
    return clean(out)


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", clean(s).lower()).strip()


def body_size(lines, pg=0):
    c = collections.Counter()
    for l in lines:
        if l.pg == pg:
            c[l.size] += len(l.t)
    return c.most_common(1)[0][0] if c else 10


# ----------------------------------------------------------------------------------------
# Abstract
# ----------------------------------------------------------------------------------------

ABS_RE = re.compile(r"^\s*(a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|summary)\b\s*([:.\-\u2013\u2014]?)\s*(.*)$", re.I)
END_RE = re.compile(
    r"^\s*(?:(?:key\s?words?|index\s+terms|mesh\s+terms|abbreviations?|highlights|graphical\s+abstract|"
    r"author\s+summary|article\s+(?:history|info)|copyright|correspondence|corresponding\s+author|e-?mail|"
    r"published\s+(?:by|online)|available\s+online|doi)\b|(?:received|accepted|published)\s*[:\d]|"
    r"\u00a9|\(c\)\s*\d|https?://|www\.)", re.I)
INTRO_RE = re.compile(r"^\s*(?:(?:\d{1,2}|[IVX]{1,4})\s*[.)]?\s*)?introduction\s*[:.]?\s*$|"
                      r"^\s*(?:\d{1,2}|[IVX]{1,4})\s*[.)]?\s+introduction\b", re.I)
NUMHEAD_RE = re.compile(r"^\s*(?:\d{1,2}|[IVX]{1,4})\s*[.)]?\s+[A-Z][A-Za-z\- ]{2,40}\s*$")
AFFIL_RE = re.compile(
    r"(universit|department|dept\.|institut|school|elementary|polytechnic|museum|library|clinic|observatory|ministry|council|"
    r"college|hospital|laborator|\bcentre\b|\bcenter\b|faculty|"
    r"academy|foundation|corporation|\binc\b|\bltd\b|gmbh|@|e-?mail|"
    r"\b(?:usa|uk|china|germany|france|japan|india|italy|spain|united kingdom|united states|netherlands|canada|"
    r"australia|brazil|korea|sweden|switzerland|denmark|norway|finland|belgium|austria|poland|russia|algeria|"
    r"zimbabwe|turkey|iran|egypt|mexico|argentina|portugal|greece|ireland|israel|singapore|taiwan)\b|"
    r"\d{4,}|address|received|accepted|keywords?|abstract|\bdoi\b|https?://|www\.|corresponding)", re.I)


def is_end(t, words):
    return bool(END_RE.match(t) or INTRO_RE.match(t) or (words >= 40 and NUMHEAD_RE.match(t) and not t.rstrip().endswith(".")))


def tidy_abstract(t):
    t = re.sub(r"\b(?:key\s?words?|index terms)\s*[:\-\u2013\u2014].*$", "", t, flags=re.I)
    t = re.sub(r"\s*(?:\u00a9|\(c\)\s*\d{4}|\bVC\s*(?:19|20)\d\d\b).*$", "", t, flags=re.I)
    t = re.sub(r"\s*\[?\s*https?://\S+\s*\]?\s*$", "", t)
    t = re.sub(r"^(?:a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|summary)\s*[:.\-\u2013\u2014]?\s*", "", t, flags=re.I)
    return t.strip()


def cut_words(t, n):
    w = t.split()
    if len(w) <= n:
        return t, False
    cut = " ".join(w[:n])
    return (cut[: cut.rfind(". ") + 1] if ". " in cut else cut), True


def collect_spatial(lines, head):
    """Lines below the heading in the same column, for layouts where reading order is scrambled."""
    below = sorted((l for l in lines if l.pg == head.pg and not l.margin and l.y0 > head.y0), key=lambda l: (l.y0, l.x0))
    anchor = next((l for l in below if len(l.t.split()) >= 5 and l.x0 < head.x1 + 30 and l.x1 > head.x0 - 30), None)
    if anchor is None:
        return []
    col = [l for l in below if abs(l.x0 - anchor.x0) <= 20 and l.x1 <= anchor.x1 + 30 and l.y0 >= anchor.y0 - 1]
    return [anchor] + [l for l in col if l is not anchor]


def find_abstract(lines, flag=None):
    """Return (text, heading_line, how) with how in 'heading', 'guess', ''. flag['out'] is set if the text ran off the last page read."""
    for i, l in enumerate(lines):
        if l.pg > 1 or l.margin:
            continue
        m = ABS_RE.match(l.t)
        if not m:
            continue
        word, punct, rest = m.group(1), m.group(2), m.group(3).strip()
        if not (punct or not rest or l.bold or word.replace(" ", "").isupper() or " " in word.strip()):
            continue  # an ordinary sentence that happens to start with the word
        for seq in (lines[i + 1:], collect_spatial(lines, l)):  # reading order first, then by position
            f = {}
            text = abstract_from(seq, rest, f)
            if len(text.split()) >= 15:
                if flag is not None:
                    flag.update(f)
                return text, l, "heading"
    return "", None, ""


def abstract_from(seq, rest, flag=None):
    parts, words, ref = ([rest] if rest else []), len(rest.split()), None
    for k in seq:
        if k.margin:
            continue
        if is_end(k.t, words):
            break
        if ref is None and len(k.t.split()) >= 5:
            ref = k.size
        if ref and k.size < 0.8 * ref:
            continue  # footnote-sized text
        parts.append(k.t)
        words += len(k.t.split())
        if words > MAXW:
            break
    else:
        if flag is not None:
            flag["out"] = True  # no end marker before the pages ran out
    return cut_words(tidy_abstract(join_lines(parts)), MAXW)[0]


KEYW_RE = re.compile(r"^\s*(?:key\s?words?|index\s+terms)\b", re.I)
AFFIL_STRONG = re.compile(r"(universit|department|institut|hospital|@|e-?mail|received|accepted|keywords?|https?://|www\.|"
                          r"corresponding|copyright|\u00a9)", re.I)


def affil_like(txt):
    return len(AFFIL_STRONG.findall(txt)) >= 2 or bool(AFFIL_STRONG.search(txt[:60]))


KEYWORD_HEADER = re.compile(
    r"^\s*(?P<label>key\s*[\- ]?words?|index\s+terms|mesh\s+terms|trefwoorden|sleutelwoorden|"
    r"schlagwörter|mots[ -]clés|palabras clave)\b\s*(?P<punct>[:.\-–—]?)\s*(?P<rest>.*)$", re.I)


def normalize_keywords(text):
    """Keep author-supplied terms, including multi-word terms; do not generate guesses."""
    out, seen = [], set()
    for part in re.split(r"[,;•·|]", clean(text)):
        part = part.strip(" .:;–—")
        if part and part.casefold() not in seen:
            out.append(part)
            seen.add(part.casefold())
    return "; ".join(out)


def find_keywords(lines, meta):
    """Read an explicit keyword block on an article page, falling back to PDF metadata."""
    for head in lines:
        if head.margin or head.pg > 1:
            continue
        m = KEYWORD_HEADER.match(head.t)
        if not m:
            continue
        rest = m.group("rest").strip()
        if rest and not (m.group("punct") or head.bold or m.group("label").isupper()):
            continue
        # Nearby lines in the same column, allowing a heading on a line of its own.
        below = sorted((l for l in lines if l.pg == head.pg and not l.margin
                        and l.y0 > head.y0 + 1 and abs(l.x0 - head.x0) <= 35),
                       key=lambda l: (l.y0, l.x0))
        parts = [rest] if rest else []
        prev, ref = head, head.size if rest else None
        for line in below[:8]:
            t = line.t.strip()
            if line.y0 - prev.y1 > 1.4 * max(prev.size, line.size):
                break
            if (END_RE.match(t) or ABS_RE.match(t) or INTRO_RE.match(t) or NUMHEAD_RE.match(t)
                    or KEYWORD_HEADER.match(t) or re.match(r"^(?:references|methods|results|discussion|"
                    r"introduction|background|conclusions?|article information)\b", t, re.I)):
                break
            if ref and abs(line.size - ref) > max(1, ref * .18):
                break
            if parts and (len(t.split()) > 12 or (line.bold and not prev.t.rstrip().endswith((",", ";")))):
                break
            # A new prose paragraph is unlikely to be a keyword continuation.
            if len(t.split()) > 18 or (len(t.split()) > 7 and t.endswith(".")):
                break
            if parts and prev.t.endswith("."):
                break
            parts.append(t)
            prev, ref = line, ref or line.size
        value = normalize_keywords(join_lines(parts))
        if value and len(value.split()) <= 60:
            return value
    return normalize_keywords(meta.get("keywords", "") or meta.get("keyword", ""))


def abstract_above_keywords(lines):
    """No 'Abstract' heading: the abstract is the block of same-sized text in the same column just above 'Keywords'."""
    kw = next((l for l in lines if l.pg <= 1 and not l.margin and KEYW_RE.match(l.t)), None)
    if kw is None:
        return ""
    above = sorted((l for l in lines if l.pg == kw.pg and not l.margin and l.y1 <= kw.y0 + 2 and abs(l.x0 - kw.x0) <= 25),
                   key=lambda l: -l.y0)
    run, ref, top, first = [], None, kw.y0, True
    for l in above:
        ref = ref or l.size
        if abs(l.size - ref) > 0.1 * ref or top - l.y1 > (4 if first else 1.5) * ref:
            break  # different font size (authors, affiliations) or a large gap
        run.append(l)
        top, first = l.y0, False
    text, _ = cut_words(tidy_abstract(join_lines([l.t for l in reversed(run)])), MAXW)
    return text if len(text.split()) >= 40 and not affil_like(text) else ""


RECEIVED_RE = re.compile(r"^\W*received\b.*\baccepted\b", re.I)


def abstract_after_received(lines):
    """Unlabelled abstract directly below '(Received ...; accepted ...)', as in AJP and many other journals."""
    for r in lines:
        if r.pg > 1 or not RECEIVED_RE.match(r.t):
            continue
        below = sorted((l for l in lines if l.pg == r.pg and not l.margin and l.y0 >= r.y1 - 1 and abs(l.x0 - r.x0) <= 30),
                       key=lambda l: l.y0)
        run, ref, top, first = [], None, r.y1, True
        for l in below:
            ref = ref or l.size
            if ((abs(l.size - ref) > 0.18 * ref and (not run or l.blk != run[-1].blk)) or l.y0 - top > (4 if first else 1.8) * ref
                    or INTRO_RE.match(l.t)
                    or re.match(r"^\W*(?:[IVX]+\.|\d+\.?)\s+[A-Z]{3}", l.t)):
                break
            run.append(l)
            top, first = l.y1, False
        text, _ = cut_words(tidy_abstract(join_lines([l.t for l in run])), MAXW)
        if len(text.split()) >= 40:
            return text
    return ""


def guess_abstract(lines, title_y1, bs):
    """No heading and no anchor: take the first paragraph below the title, column by column. A paragraph that the PDF
    split into several text boxes is put back together."""
    page = [l for l in lines if l.pg == 0 and not l.margin]
    if not page:
        return ""
    W = max(l.x1 for l in page)
    blocks = collections.OrderedDict()
    for l in page:
        blocks.setdefault(l.blk, []).append(l)
    col = lambda b: 0 if b[0].x0 < 0.45 * W else 1
    ordered = [b for b in sorted(blocks.values(), key=lambda b: (col(b), b[0].y0))
               if (title_y1 is None or b[0].y0 >= title_y1) and bs * 0.9 <= min(l.size for l in b) and max(l.size for l in b) <= bs * 1.1]
    words = lambda ts: sum(len(t.split()) for t in ts)
    for i, b in enumerate(ordered):
        texts, prev, j = [join_lines([l.t for l in b])], b, i + 1
        while j < len(ordered) and words(texts) < MAXW:
            nb = ordered[j]
            if words(texts) >= 60 and re.search(r"[.?!][\u201d\"')\]]?\d*$", texts[-1].rstrip()):
                break
            if col(nb) != col(b) or nb[0].y0 - prev[-1].y1 > 2.5 * bs:
                break
            texts.append(join_lines([l.t for l in nb]))
            prev, j = nb, j + 1
        txt = " ".join(texts)
        if 60 <= words(texts) <= MAXW and not affil_like(txt):
            return tidy_abstract(txt)
    return ""


# ----------------------------------------------------------------------------------------
# Title
# ----------------------------------------------------------------------------------------

BAD_TITLE = re.compile(r"(https?://|www\.|doi\.org|\u00a9|\bdoi:|contents lists|sciencedirect|arxiv:|\bvol\.|\bissn\b|"
                       r"downloaded from|all rights reserved|creative commons|received:|accepted:)", re.I)
LABEL = re.compile(r"^\W*(?:(?:original|research|review|brief|short|regular|full|technical|invited|special|open access|"
                   r"case|data)\s+)*(?:article|paper|report|communication|letter|note|study|research)s?\W*$", re.I)
BANNER = re.compile(r"^(the\s+)?(international\s+)?(journal|proceedings|transactions|annals|archives|bulletin|letters|"
                    r"reviews?|nature|science|plos|ieee|acm|elsevier|springer|wiley|biomed|frontiers)\b", re.I)


def title_ok(txt, min_words):
    w = len(txt.split())
    if w < min_words or len(txt) > 400 or BAD_TITLE.search(txt) or LABEL.match(txt):
        return False
    if BANNER.match(txt) and w <= 7:
        return False
    return sum(c.isalpha() for c in txt) > 0.5 * len(txt)


def find_title(lines, bs, abs_y, pg=0):
    big = collections.OrderedDict()
    for l in lines:
        if l.pg == pg and l.size >= bs * 1.12 and (abs_y is None or l.y0 < abs_y):
            big.setdefault(l.blk, []).append(l)
    runs = []
    for b in big.values():  # one text box can hold the title and the first author line: split where the font size changes
        b = sorted(b, key=lambda l: (l.y0, l.x0))
        run = [b[0]]
        for l in b[1:]:
            if abs(l.size - run[-1].size) > 0.1 * l.size:
                runs.append(run)
                run = [l]
            else:
                run.append(l)
        runs.append(run)
    blocks = sorted(runs, key=lambda b: b[0].y0)
    merged = []
    for b in blocks:  # a long title may be split over several text boxes
        if merged:
            p = merged[-1]
            if (abs(b[0].size - p[-1].size) <= 0.1 * b[0].size and 0 <= b[0].y0 - p[-1].y1 <= b[0].size
                    and b[0].x0 < p[-1].x1 and b[0].x1 > p[-1].x0):
                p.extend(b)
                continue
        merged.append(list(b))
    for min_words in (3, 1):
        cands = [(max(l.size for l in b), -b[0].y0, b) for b in merged if title_ok(join_lines([l.t for l in b]), min_words)]
        if cands:
            b = max(cands, key=lambda c: c[:2])[2]
            return (join_lines([l.t for l in b]), b[-1].y1, b[0].size,
                    (b[0].y0, b[-1].y1, min(l.x0 for l in b), max(l.x1 for l in b), b[0].size))
    return "", None, None, None


def plausible_meta_title(t):
    t = clean(t)
    return len(t) >= 15 and not re.search(r"(microsoft word|untitled|\.docx?|\.pdf|\.tex|^pii|^doi|^arxiv)", t, re.I)


# ----------------------------------------------------------------------------------------
# Authors and year
# ----------------------------------------------------------------------------------------

NAME_STOP = set("""open access article articles research review paper original full short report reports journal letter letters
abstract summary background keywords introduction received accepted published corresponding author authors email contents
available online check updates citation editor editorial reviewed edited copyright license licensed special issue supplementary
data information history proceedings transactions annals international society association press publisher publishers education
science sciences technology engineering physics chemistry studies applied advances communications forum conference symposium
volume regular""".split())
PARTICLES = set("and van von der den de del della di da dos das du la le bin ibn al el y e ter ten het zu".split())


def scrub(t):
    """Remove everything that is not part of a name: affiliation marks like 1, *, (a), a), [1], stray symbols;
    turn 'and', '&' and '/' into commas."""
    t = " " + re.sub(r"\(cid:\d+\)", "", t) + " "  # glyphs the PDF could not map (accented letters)
    t = re.sub(r"(?<=[A-Za-z])[a-z]\)(?=[\s,;]|$)", "", t)  # marker glued to a name: 'Inceraa)' = Incera + a)
    t = re.sub(r"\(\s*[A-Za-z0-9]{1,2}(?:\s*[,;]\s*[A-Za-z0-9]{1,2})*\s*\)", " ", t)
    t = re.sub(r"\[\s*\d+(?:\s*[,\u2013\-]\s*\d+)*\s*\]", " ", t)
    t = re.sub(r"(?<![\w)])[a-z]\)", " ", t)
    t = re.sub(r"[\u20ac\u00a8\u00b4]", "", t)  # a lone diacritic glued in by the PDF: 'D\u20acur' is 'D\u00fcr'
    t = re.sub(r"[\d*\u2020\u2021\u00a7\u00b6\u2217#\u00ae\u00a9]+", " ", t)
    t = re.sub(r"\bet\s+al\.?", " ", t, flags=re.I)
    t = re.sub(r"\s(?:and|und)\s|\s&\s|/", ", ", t)
    t = re.sub(r"(?<![\w.'\u2019-])[a-z](?![\w.'\u2019-])", " ", t)  # affiliation letters after names
    t = re.sub(r"(?<!\S)[^\w\s,;]+(?!\S)", " ", t)
    t = re.sub(r"\s+([,;])", r"\1", t)
    return re.sub(r"\s+", " ", t).strip()


def name_tokens(t):
    return [x for x in re.split(r"[\s,;]+", scrub(t)) if x]


def token_ok(x):
    return bool(x[0].isupper() or x.lower() in PARTICLES or re.fullmatch(r"[A-Za-z]\.?", x) or re.match(r"[dDlL][\u2019'][A-Z]", x))


def is_name_line(t, first=True):
    """Does this line look like a list of person names? Later lines of a list may hold a single (wrapped) word."""
    if AFFIL_RE.search(t):
        return False
    toks = name_tokens(t)
    if len(toks) < (2 if first else 1) or len(toks) > 40:
        return False
    if any(x.lower().strip(".") in NAME_STOP for x in toks):
        return False
    return sum(token_ok(x) for x in toks) >= 0.9 * len(toks)


def name_ok(n):
    toks = n.split()
    return len(toks) >= 2 and not any(x.lower().strip(".") in NAME_STOP for x in toks) and all(token_ok(x) for x in toks)


def tidy_names(names):
    out = []
    for n in names:
        n = re.sub(r"\s+[a-z](?=\s|$)", "", clean(n))
        if n.isupper():
            n = n.title()  # JOHN SMITH -> John Smith
        if len(n) >= 3 and name_ok(n) and re.search(r"[^\W\d_]", n) and n.lower() not in PARTICLES and n not in out:
            out.append(n)
    return out


def split_author_string(s):
    """'A. Smith, B. Jones' or 'Smith, A., Jones, B.' -> ['A. Smith', 'B. Jones']"""
    parts = [x.strip() for x in re.split(r"[,;]", s) if x.strip()]
    inits = lambda x: re.fullmatch(r"(?:[A-Z]\.?\s?){1,3}", x) is not None
    if len(parts) >= 2 and sum(inits(x) for x in parts) >= len(parts) // 2:  # surname-first lists
        merged, i = [], 0
        while i < len(parts):
            if i + 1 < len(parts) and inits(parts[i + 1]) and not inits(parts[i]):
                merged.append(parts[i + 1] + " " + parts[i])
                i += 2
            else:
                merged.append(parts[i])
                i += 1
        parts = merged
    return tidy_names(parts)


def join_author_lines(texts):
    """Join wrapped lines of one author list; a line ending in an initial or followed by a single word continues the name."""
    out = ""
    for t in texts:
        s = scrub(t)
        if not s:
            continue
        if not out:
            out = s
        elif re.search(r"[,;]$", out):
            out += " " + s
        elif len(s.split()) == 1 or re.fullmatch(r"[A-Z]\.?", out.split()[-1]):
            out += " " + s
        else:
            out += ", " + s
    return out


def cite_names(text):
    """Authors from a citation line: 'To cite this article: A. Smith, B. Jones (2020) Title...'"""
    m = re.search(r"(?:to cite this article|how to cite|cite this article as|cite as|citation)\s*:?\s*([^()]{8,500}?)\(\s*(?:19|20)\d\d\s*\)", text, re.I)
    return split_author_string(scrub(m.group(1))) if m else []


def cover_first_author(info):
    """ResearchGate-style cover sheets list the authors ('8 authors, including:'): the first name is the first author."""
    ls = sorted(info.get("cover_lines", []), key=lambda l: (round(l.y0 / 3), l.x0))
    for i, l in enumerate(ls):
        if re.search(r"\d+\s+authors?\b", l.t, re.I):
            for k in ls[i + 1:i + 8]:
                n = split_author_string(scrub(k.t)) if is_name_line(k.t) else []
                if n:
                    return n[:1]
    return []


def running_head_names(lines):
    """Page headers/footers often repeat the authors: 'K. MANUNURE ET AL.' or 'A. Lopez-Incera and W. Dur'."""
    for l in lines:
        if not l.margin:
            continue
        t = re.sub(r"[\u20ac\u00a8\u00b4`]+", "", clean(l.t))
        name = r"((?:[A-Z]\.\s*){1,3}[^\W\d_][\w'\u2019\-]+)"
        m = re.search(name + r"\s+(?:and|&)\s+" + name, t)
        if m:
            return [m.group(1).strip(), m.group(2).strip()]
        m = re.search(r"((?:[A-Z]\.\s*){0,3}[^\W\d_][\w'\u2019\-]+)\s+(?:et|ET|Et)\s+(?:al|AL|Al)\.?", t)
        if m:
            n = m.group(1).strip()
            return [n.title() if n.isupper() else n]
    return []


STOP_LINE = re.compile(r"^\W*(?:received|accepted|abstract|summary|keywords?|key words|introduction)\b", re.I)


def author_text(t, first=True):
    """The part of a line that holds author names ('' if none). Also handles 'Name, Affiliation, Country' lines."""
    if is_name_line(t, first):
        return t
    if "," not in t:
        return ""
    segs = [x.strip() for x in t.split(",")]
    keep = []
    for x in segs:
        if x and not AFFIL_RE.search(x) and is_name_line(x, True):
            keep.append(x)
        else:
            break
    rest = segs[len(keep):]
    return ", ".join(keep) if keep and rest and AFFIL_RE.search(rest[0]) else ""


def layout_names(lines, geom, abs_y, bs, pg=0):
    """Author names on one page: groups of name lines, which may be interrupted by affiliation and e-mail lines."""
    cand = [l for l in lines if l.pg == pg and not l.margin and (abs_y is None or l.y0 < abs_y) and l.size >= bs * 0.8]
    if geom:
        ty0, ty1, tx0, tx1, ts = geom
        cand = [l for l in cand if not (l.y0 >= ty0 - 2 and l.y1 <= ty1 + 2) and l.size <= ts
                and l.x1 > tx0 - 15 and l.x0 < tx1 + 15]
    cand.sort(key=lambda l: (round(l.y0 / 3), l.x0))
    groups, cur, prev_name = [], None, False
    for l in cand:
        t = author_text(l.t, first=not prev_name)
        if t:
            if cur is None:
                cur = {"texts": [], "y0": l.y0, "y1": l.y1, "partial": False}
            cur["texts"].append(t)
            cur["partial"] = cur["partial"] or bool(re.search(r"\bet\s+al\b", l.t, re.I))
            cur["y1"], prev_name = l.y1, True
            continue
        prev_name = False
        glue = (cur is not None and not STOP_LINE.match(l.t) and len(l.t.split()) <= 25 and (AFFIL_RE.search(l.t) or "@" in l.t))
        if cur is not None and not glue:
            groups.append(cur)
            cur = None
    if cur is not None:
        groups.append(cur)
    scored = []
    for g in groups:
        names = split_author_string(join_author_lines(g["texts"]))
        if names:
            scored.append((min(abs(g["y0"] - ty1), abs(ty0 - g["y1"])) if geom else 0, names, g["partial"]))
    near = ([x for x in scored if x[0] <= 120] or scored) if geom else scored
    if not near:
        return [], False
    best = max(near, key=lambda x: (len(x[1]), -x[0]))
    return best[1], best[2]


def find_authors(lines, geom, abs_y, bs, meta, page_text, info):
    """Return (author string, how). Authors are looked for above and below the title, in its column, with layered fallbacks:
    layout -> citation line -> PDF author field -> cover sheet -> running page header."""
    names, partial = layout_names(lines, geom, abs_y, bs, 0)
    if not names and any(l.pg == 1 for l in lines):  # the real first page may be the second one (an unrecognised cover sheet)
        bs1 = body_size(lines, 1)
        names, partial = layout_names(lines, find_title(lines, bs1, None, 1)[3], None, bs1, 1)
    how = ("partial" if partial else "layout") if names else ""

    cite = cite_names(page_text)
    if len(cite) > len(names):
        names, how = cite, "cite"
    m = clean(meta.get("author", ""))  # the PDF's own author field: used when more complete and verifiable on the page
    if m and not re.search(r"microsoft|adobe|latex|admin|unknown|\buser\b", m, re.I):
        mn = tidy_names(re.split(r"[;,]| and |&", m))
        pt = page_text.lower()
        if len(mn) > len(names) and mn and sum(n.split()[-1].lower() in pt for n in mn) >= 0.6 * len(mn):
            names, how = mn, "meta"
    if not names:
        names, how = cover_first_author(info), "cover"
    if not names:
        names, how = running_head_names(lines), "header"
    return "; ".join(names), (how if names else "")


def find_year(lines, meta):
    text = " ".join(l.t for l in lines if l.pg == 0)
    best = (0, 0)
    for m in re.finditer(r"(?<!\d)(19[5-9]\d|20[0-3]\d)(?!\d|\.\d{4})", text):
        y = int(m.group(1))
        if y > THIS_YEAR + 1:
            continue
        ctx, after = text[max(0, m.start() - 60): m.start()].lower(), text[m.end(): m.end() + 6]
        if re.search(r"(published|available online|online|epub|first published|publication date)[^.;]{0,50}$", ctx):
            w = 5
        elif re.search(r"(\u00a9|copyright|\(c\)|\bvc)\s*$", ctx[-25:]):
            w = 4
        elif re.match(r"\s*;\s*\d", after):
            w = 3.5
        elif "accepted" in ctx[-50:]:
            w = 3
        elif re.search(r"(received|revised|submitted)[^.;]{0,50}$", ctx):
            w = 1.5
        elif ctx.endswith("(") and after.startswith(")"):
            w = 1
        else:
            w = 0.5
        best = max(best, (w, y))
    cm = re.search(r"(?:to cite this article|how to cite|cite as|citation)[^()]{0,400}?\(\s*((?:19|20)\d\d)\s*\)", text, re.I)
    if cm and int(cm.group(1)) <= THIS_YEAR + 1:  # the year printed in the paper's own citation line
        best = max(best, (6, int(cm.group(1))))
    if best[0] >= 1:
        return str(best[1]), True
    ax = re.search(r"arxiv:(\d{2})\d{2}\.\d{4,5}", text, re.I)
    if ax:
        return str(2000 + int(ax.group(1))), True
    if best[1]:
        return str(best[1]), False
    md = re.search(r"(?:19|20)\d{2}", meta.get("creationdate", ""))
    return (md.group(0), False) if md else ("", False)


# ----------------------------------------------------------------------------------------
# One paper
# ----------------------------------------------------------------------------------------

NONSCI_PHRASES = ["invoice", "receipt", "purchase order", "amount due", "total due", "bill to", "packing slip",
                  "curriculum vitae", "dear sir", "dear madam", "user manual", "instruction manual", "installation guide",
                  "quick start guide", "data sheet", "datasheet", "terms and conditions", "privacy policy",
                  "order confirmation", "boarding pass", "payslip", "syllabus", "meeting minutes", "agenda"]


def science_score(text, how, has_authors, npages, aspect):
    """Rough score for 'this is a scientific paper'. >= 3 yes, 1.5-3 unsure, < 1.5 no. Returns (score, matched phrases)."""
    t = text.lower()
    s = {"heading": 3.0, "keywords": 2.0, "received": 2.0}.get(how, 0.0)
    if re.search(r"10\.\d{4,9}/\S+", t):
        s += 2  # DOI
    if re.search(r"arxiv:\s*\d{4}\.\d{4,5}", t):
        s += 2
    if re.search(r"\b(key\s?words?|index terms)\b", t):
        s += 1.5
    if re.search(r"\b(received|accepted)\s*[:\d]", t):
        s += 1
    if len(re.findall(r"universit|department|institut|hospital|laborator|college", t)) >= 2:
        s += 1
    if has_authors:
        s += 1
    if re.search(r"\b(journal|proceedings|transactions|conference|symposium|preprint|manuscript)\b", t):
        s += 0.5
    if len(re.findall(r"\[\d+(?:\s*[,\u2013\-]\s*\d+)*\]|\([A-Z][^()]{2,40}?,? (?:19|20)\d\d[a-z]?\)", text)) >= 2:
        s += 1  # citations
    hits = [ph for ph in NONSCI_PHRASES if re.search(r"\b" + ph + r"\b", t)]
    s -= min(4.5, 1.5 * len(hits))
    if npages and npages > 150:
        s -= 2  # book, manual, thesis
    if aspect > 1.3 and len(text.split()) < 150:
        s -= 2  # slides, posters
    if len(text) > 200 and sum(c.isdigit() for c in text) / len(text) > 0.3:
        s -= 1.5  # tables, spreadsheets
    return s, hits


def _analyse(path, maxpages, force_skip=False):
    p = Paper(path)
    stem = os.path.splitext(p.file)[0]
    lines, meta, info = read_pdf(path, maxpages, force_skip)
    p.keywords = find_keywords(lines, meta)
    cover_only = False
    if sum(len(l.t) for l in lines if l.pg == 0) < 80 and sum(len(l.t) for l in info.get("cover_lines", [])) >= 80:
        lines, cover_only = info["cover_lines"], True  # the article pages are scans: use what the cover sheet says
    if sum(len(l.t) for l in lines if l.pg == 0) < 80:
        p.title = stem
        p.nonsci = True  # nothing to read: treated like a non-paper (skipped unless the user insists)
        p.warn.append("no text found: probably a scanned PDF (OCR needed)")
        # almost no text on page 1: a scan, or a nearly empty cover sheet. Page 2 may still hold the article
        return p, False, not info["covers"] and not force_skip and (info.get("npages") or 2) > 1
    if sum(l.t.count("(cid:") for l in lines) > 5:
        p.warn.append("unreadable characters in this PDF's fonts")
    bs = body_size(lines)
    flag = {}
    abstract, head, how = find_abstract(lines, flag)
    abs_y = head.y0 if head is not None and head.pg == 0 else None
    title, title_y1, title_size, geom = find_title(lines, bs, abs_y)
    page_text = " ".join(l.t for l in lines if l.pg == 0)

    mt = clean(meta.get("title", ""))  # the PDF's title field, trusted only if it appears on page 1
    if plausible_meta_title(mt) and len(mt.split()) >= 4 and norm(mt) in norm(page_text):
        if not title or difflib.SequenceMatcher(None, norm(title), norm(mt)).ratio() < 0.85:
            title = mt
    if not title:
        title = stem
        p.warn.append("title not found, file name used")
    elif len(title.split()) <= 2:
        p.warn.append("very short title, check it")
    p.title = title

    if not abstract:
        abstract = abstract_above_keywords(lines)
        how = "keywords" if abstract else ""
    if not abstract:
        abstract = abstract_after_received(lines)
        how = "received" if abstract else ""
    if not abstract:
        abstract = guess_abstract(lines, title_y1, bs)
        how = "guess" if abstract else ""
    if how == "guess":
        p.warn.append("no 'Abstract' heading found: first paragraph used, check it")
    elif not abstract:
        p.warn.append("abstract not found")
    elif len(abstract.split()) < 25:
        p.warn.append("very short abstract, check it")
    elif len(abstract.split()) >= MAXW - 5:
        p.warn.append(f"abstract cut at {MAXW} words, check it")
    p.abstract = abstract

    p.authors, a_how = find_authors(lines, geom, abs_y, bs, meta, page_text, info)
    if not p.authors:
        p.warn.append("authors not found")
    elif a_how in ("cover", "header"):
        p.warn.append("authors taken from the cover sheet or page header, check them")
    elif a_how == "partial":
        p.warn.append("the author list is incomplete (et al.)")
    p.year, sure = find_year(lines, meta)
    if not p.year:
        p.warn.append("year not found")
    elif not sure:
        p.warn.append("year uncertain")

    npages = info.get("npages")
    score, hits = science_score(page_text, how, bool(p.authors), npages, info["w"] / info["h"] if info.get("h") else 1.0)
    p.sci = round(score, 1)
    if score < 1.5:
        p.nonsci = True
        p.warn = ["does not look like a scientific paper" + (f" (contains '{hits[0]}')" if hits else "")]
    elif score < 3:
        p.warn.append("may not be a scientific paper")
    if cover_only:
        p.warn = [w for w in p.warn if "abstract" not in w]
        p.warn.append("the article pages are scans: title, authors and year come from the cover sheet, no abstract")
        return p, False, False
    # page 2 is only worth reading when the abstract is missing or ran off the end of page 1
    more = maxpages == 1 and (npages or 2) > 1 and score >= 1.5 and (how not in ("heading", "keywords", "received") or bool(flag.get("out")) or not p.authors or not p.keywords)
    # no authors, no abstract and almost no text on page 1: probably a cover sheet we do not recognise
    skip = (not info["covers"] and not force_skip and not p.authors and how not in ("heading", "keywords", "received")
            and len(page_text) < 900 and (npages or 2) > 1 and score > -1)
    return p, more, skip


def extract(path):
    """Read one PDF; never raises. Page 1 only, unless the abstract is not on it. Cover sheets are skipped."""
    try:
        p, more, skip = _analyse(path, 1)
        if skip:  # start again from page 2, and keep that result if it found something
            q = _analyse(path, 2, force_skip=True)[0]
            return q if (q.authors or q.abstract) else p
        return _analyse(path, 2)[0] if more else p
    except Exception as e:
        p = Paper(path)
        p.title = os.path.splitext(p.file)[0]
        p.warn.append(f"could not read PDF ({type(e).__name__})")
        return p


# ----------------------------------------------------------------------------------------
# Folder and output
# ----------------------------------------------------------------------------------------

def list_pdfs(folder, recursive):
    out = []
    for root, dirs, files in os.walk(folder):
        out += [os.path.join(root, f) for f in files if f.lower().endswith(".pdf")]
        if not recursive:
            break
    key = lambda s: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]
    return sorted(out, key=key)


# Results are remembered between runs (keyed by file content), so re-scanning a folder is fast.
CACHE_FILE = os.path.join(os.path.expanduser("~"), ".pdf_paper_tools_cache.json")
CACHE_VERSION = 8  # change when the extraction rules change
FIELDS = ("title", "authors", "year", "abstract", "keywords", "warn", "sci", "nonsci")


def file_key(path):
    try:
        size = os.path.getsize(path)
        h = hashlib.sha1(str(size).encode())
        with open(path, "rb") as f:
            h.update(f.read(65536))
            if size > 131072:
                f.seek(-65536, 2)
                h.update(f.read(65536))
        return h.hexdigest()
    except OSError:
        return None


def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d["items"] if d.get("version") == CACHE_VERSION else {}
    except Exception:
        return {}


def save_cache(items):
    try:
        with open(CACHE_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"version": CACHE_VERSION, "items": items}, f)
        os.replace(CACHE_FILE + ".tmp", CACHE_FILE)
    except OSError:
        pass


def paper_from_record(path, rec):
    p = Paper(path)
    for k in FIELDS:
        setattr(p, k, rec.get(k, getattr(p, k)))
    p.warn = list(p.warn)
    return p


_POOLS = []


def shutdown_pools():
    """Cancel work that has not started yet (used by the Stop button and when the window is closed)."""
    for pool in list(_POOLS):
        pool.shutdown(wait=False, cancel_futures=True)


def scan_files(files, use_cache=True, stop=None):
    """Yield (paper, from_cache) in file order. Unchanged files come from the cache; the rest are read in parallel."""
    cache = load_cache() if use_cache else {}
    keys = [file_key(f) if use_cache else None for f in files]
    todo = [i for i, k in enumerate(keys) if not (k and k in cache)]
    todo_set, futs, pool, fresh = set(todo), {}, None, 0
    try:
        if len(todo) >= 6:  # a worker pool only pays off for larger batches
            try:
                pool = concurrent.futures.ProcessPoolExecutor(max_workers=min(os.cpu_count() or 2, 8),
                                                              mp_context=multiprocessing.get_context("spawn"))
                _POOLS.append(pool)
                futs = {i: pool.submit(extract, files[i]) for i in todo}
            except Exception:
                pool, futs = None, {}
        for i, f in enumerate(files):
            if stop is not None and stop.is_set():
                break
            if i not in todo_set:
                yield paper_from_record(f, cache[keys[i]]), True
                continue
            try:
                p = futs[i].result() if i in futs else extract(f)
            except concurrent.futures.CancelledError:
                break
            except Exception:
                p = extract(f)
            if keys[i] and not any(w.startswith("could not read") for w in p.warn):
                cache[keys[i]] = {k: getattr(p, k) for k in FIELDS}
                fresh += 1
                if use_cache and fresh % 200 == 0:
                    save_cache(cache)
            yield p, False
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
            if pool in _POOLS:
                _POOLS.remove(pool)
        if use_cache and fresh:
            save_cache(cache)


# ----------------------------------------------------------------------------------------
# Renaming
# ----------------------------------------------------------------------------------------

DEFAULTS = dict(pattern="{author}_{year}_{title}", words=4, join="_", ascii=True, etal=False, maxlen=100)
TITLE_STOP = set("""a an the of on in for and or with to from by at as via using use into toward towards is are be its
their our this that these those between among within across through under over about""".split())
NAME_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "phd", "md"}
LOG_NAME = "rename_log.csv"


# ----------------------------------------------------------------------------------------
# Building a name
# ----------------------------------------------------------------------------------------

def strip_accents(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def surname(authors):
    """Family name of the first author: 'Peter van Dijk; ...' -> 'vanDijk'."""
    toks = [t for t in authors.split(";")[0].split() if t.strip(".,").lower() not in NAME_SUFFIX]
    if not toks:
        return ""
    if len(toks) > 1 and re.fullmatch(r"[A-Z]{1,3}\.?", toks[-1]):
        return toks[0].strip(".,")  # 'Smith JK'
    i, parts = len(toks) - 1, [toks[-1].strip(".,")]
    while i > 0 and toks[i - 1].lower() in PARTICLES and toks[i - 1].lower() not in ("and", "y", "e"):
        i -= 1
        parts.insert(0, toks[i].lower())
    return "".join(parts[:-1]) + parts[-1]


def title_words(title, n):
    words = re.findall(r"[^\W_]+(?:[-'\u2019][^\W_]+)*", title)
    return [w[0].upper() + w[1:] for w in [w for w in words if w.lower() not in TITLE_STOP][:n]]


def clean_stem(s, maxlen):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", s)
    s = re.sub(r"([_\- ])[_\- ]+", r"\1", s)
    return s.strip("_- .")[:maxlen].rstrip("_- .") or "paper"


def make_stem(p, o):
    author = surname(p.authors) or "Unknown"
    if o["etal"] and ";" in p.authors:
        author += "_etal"
    values = dict(author=author, year=(p.year or "").strip() or "nd", title=o["join"].join(title_words(p.title, o["words"])))
    try:
        stem = o["pattern"].format(**values)
    except (KeyError, IndexError, ValueError):
        stem = DEFAULTS["pattern"].format(**values)
    return clean_stem(strip_accents(stem) if o["ascii"] else stem, o["maxlen"])


def plan(papers, dest_dir=None):
    """Set p.target (final file name) for every paper; clashes get _2, _3, ... appended."""
    taken = {}
    for p in papers:
        p.target = p.file
        if not p.use:
            continue
        into = dest_dir if (dest_dir and not getattr(p, "moved", False)) else None  # moved files are already there
        d = into or os.path.dirname(p.path)
        if d not in taken:
            try:
                taken[d] = {n.lower() for n in os.listdir(d)}
            except OSError:
                taken[d] = set()
        used, own = taken[d], (None if into else p.file.lower())
        ext = os.path.splitext(p.file)[1] or ".pdf"
        cand, k = p.newname + ext, 1
        while cand.lower() in used and cand.lower() != own:
            k += 1
            cand = f"{p.newname}_{k}{ext}"
        p.target = cand
        used.add(cand.lower())


# The JSON index is the source of truth for the two generated exports.
BIB_NAME = "papers.bib"
MD_NAME = "papers.md"
INDEX_NAME = ".rename_papers_index.json"
BIB_HEADER = "% Generated by rename_papers V5. Do not edit; regenerated from the index."
MD_HEADER = "<!-- Generated by rename_papers V5. Do not edit; regenerated from the index. -->"


def bib_escape(text):
    """Escape literal bibliographic text for BibTeX/LaTeX, retaining UTF-8 accents."""
    special = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&",
               "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "~": r"\textasciitilde{}",
               "^": r"\textasciicircum{}"}
    return "".join(special.get(c, c) for c in clean(text))


def md_cell(text):
    text = html_escape(clean(text), quote=False)
    return re.sub(r"([\\|`*_[\]~])", r"\\\1", text)


def atomic_text(path, text):
    fd, temp = tempfile.mkstemp(prefix=".rename_papers_", dir=os.path.dirname(path), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


class Catalog:
    def __init__(self, directory):
        self.directory = os.path.abspath(directory)
        self.index = os.path.join(self.directory, INDEX_NAME)
        self.bib = os.path.join(self.directory, BIB_NAME)
        self.md = os.path.join(self.directory, MD_NAME)
        # Never overwrite an unrelated bibliography or Markdown document.
        for path, header in ((self.bib, BIB_HEADER), (self.md, MD_HEADER)):
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    if f.readline().rstrip() != header:
                        raise ValueError(f"{path} already exists and is not a V5 export; rename it first")
                if not os.path.exists(self.index):
                    raise ValueError(f"{INDEX_NAME} is missing; restore it before updating the exports")
        self.records = {}
        if os.path.exists(self.index):
            with open(self.index, encoding="utf-8") as f:
                self.records = json.load(f)
            if (not isinstance(self.records, dict) or
                    any(not isinstance(r, dict) or not all(isinstance(r.get(k), str) for k in
                        ("key", "authors", "title", "year", "keywords")) for r in self.records.values())):
                raise ValueError(f"invalid index: {self.index}")

    def path(self, file):
        try:
            return os.path.relpath(os.path.abspath(file), self.directory).replace(os.sep, "/")
        except ValueError:  # different Windows drive
            return os.path.abspath(file).replace(os.sep, "/")

    def add(self, paper, destination, old=None):
        path = self.path(destination)
        previous = {}
        if old is not None:
            old_path = self.path(old)
            if old_path != path:
                previous[old_path] = self.records.pop(old_path, None)
        previous[path] = self.records.get(path)
        existing = previous[path] or next((r for r in previous.values() if r), None)
        key = existing["key"] if existing else re.sub(r"[^a-zA-Z0-9_-]+", "_",
              strip_accents(os.path.splitext(os.path.basename(destination))[0])).strip("_-") or "paper"
        used = {r["key"] for p, r in self.records.items() if p != path}
        base, n = key, 1
        while key in used:
            n += 1
            key = f"{base}_{n}"
        self.records[path] = dict(key=key, authors=paper.authors, title=paper.title,
                                  year=paper.year, keywords=paper.keywords)
        return previous

    def save(self):
        bib = [BIB_HEADER, "% Entry type @misc: journal, volume and pages are not extracted.", ""]
        md = [MD_HEADER, "# Scientific papers", "",
              "| Author(s) | Title | File | Keywords |", "| --- | --- | --- | --- |"]
        for path, r in sorted(self.records.items(), key=lambda item: (item[1]["authors"].casefold(),
                                                                    item[1]["year"], item[1]["title"].casefold(),
                                                                    item[0])):
            authors = " and ".join(x.strip() for x in r["authors"].split(";") if x.strip())
            keywords = ", ".join(x.strip() for x in r["keywords"].split(";") if x.strip())
            fields = {"author": authors, "title": r["title"], "year": r["year"], "keywords": keywords}
            bib.append(f"@misc{{{r['key']},")
            for name, value in fields.items():
                if value:
                    escaped = bib_escape(value)
                    if name == "title":
                        escaped = "{" + escaped + "}"  # preserve significant title capitalization
                    bib.append(f"  {name} = {{{escaped}}},")
            # File is a verbatim field in BibLaTeX. Forward slashes make relative paths portable.
            file_value = path if not any(c in path for c in "{}\\") else bib_escape(path)
            bib.extend([f"  file = {{{file_value}}}", "}", ""])
            if os.path.isabs(path):
                from pathlib import Path
                link = Path(path).as_uri()
            else:
                link = quote(path, safe="/")
            md.append(f"| {md_cell(r['authors']) or '—'} | {md_cell(r['title']) or '—'} | "
                      f"[{md_cell(os.path.basename(path))}]({link}) | {md_cell(r['keywords']) or '—'} |")
        # Save the recoverable index first, then replace the derived exports individually.
        atomic_text(self.index, json.dumps(self.records, ensure_ascii=False, indent=2) + "\n")
        atomic_text(self.bib, "\n".join(bib) + "\n")
        atomic_text(self.md, "\n".join(md) + "\n")


def apply_plan(papers, log_dir, dest_dir=None, move=False):
    """Rename in place (dest_dir None), copy to dest_dir, or move to dest_dir (move=True).
    Returns (moves, errors); moves = [(paper, old_path, new_path, action)] with action rename, copy or move."""
    moves, errors = [], []
    try:
        if dest_dir:
            os.makedirs(dest_dir, exist_ok=True)
        catalog = Catalog(log_dir)
    except (OSError, ValueError) as e:
        return [], [f"Cannot open bibliography/index; no PDFs changed: {e}"]
    indexed = 0
    for p in papers:
        if not p.use:
            continue
        d = None if getattr(p, "moved", False) else dest_dir
        src = p.path
        dst = os.path.join(d or os.path.dirname(src), p.target)
        try:
            if d and not move:
                if os.path.exists(dst):
                    raise FileExistsError("target already exists")
                shutil.copy2(src, dst)
                action = "copy"
            else:
                if dst == src:
                    if os.path.isfile(src):
                        catalog.add(p, src)
                        indexed += 1
                    continue
                if os.path.exists(dst) and dst.lower() != src.lower():
                    raise FileExistsError("target already exists")
                shutil.move(src, dst)
                action = "move" if d else "rename"
        except OSError as e:
            errors.append(f"{p.file}: {e}")
            continue
        moves.append((p, src, dst, action))
        previous = catalog.add(p, dst, old=src if action != "copy" else None)
        p.catalog_undo = (catalog.directory, previous)
        indexed += 1
    if indexed:
        try:
            catalog.save()
        except (OSError, ValueError) as e:
            errors.append(f"PDF operations completed but bibliography export failed: {e}")
    if moves:
        try:
            new = not os.path.exists(os.path.join(log_dir, LOG_NAME))
            with open(os.path.join(log_dir, LOG_NAME), "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time", "action", "old_path", "new_path"])
                for p, a, b, act in moves:
                    w.writerow([f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}", act, a, b])
        except OSError:
            errors.append("the log file could not be written")
    for p, a, b, act in moves:
        if act != "copy":
            p.path, p.file = b, os.path.basename(b)
            p.moved = act == "move"
    return moves, errors


def undo_moves(moves, errors=None):
    """Undo renames/moves and their catalog changes; leave copies alone."""
    errors = errors if errors is not None else []
    n, catalogs = 0, {}
    for p, old, new, act in reversed(moves):
        if act == "copy":
            continue
        if not os.path.exists(new) or os.path.exists(old):
            errors.append(f"Cannot restore {old}: original path occupied or current file missing")
            continue
        try:
            shutil.move(new, old)
        except OSError as e:
            errors.append(f"Cannot restore {old}: {e}")
            continue
        p.path, p.file, p.moved = old, os.path.basename(old), False
        n += 1
        if hasattr(p, "catalog_undo"):
            directory, previous = p.catalog_undo
            try:
                if directory not in catalogs:
                    catalogs[directory] = Catalog(directory)
                for path, record in previous.items():
                    if record is None:
                        catalogs[directory].records.pop(path, None)
                    else:
                        catalogs[directory].records[path] = record
            except (OSError, ValueError) as e:
                errors.append(f"Cannot update bibliography after undo: {e}")
    for catalog in catalogs.values():
        try:
            catalog.save()
        except (OSError, ValueError) as e:
            errors.append(f"Cannot save bibliography after undo: {e}")
    return n


def prep_paper(p, o):
    """Add the naming fields to a paper read by the extractor."""
    p.warn = [w for w in p.warn if "abstract" not in w]  # not relevant for naming
    p.manual, p.moved, p.target = False, False, p.file
    p.newname = make_stem(p, o)
    return p


# ----------------------------------------------------------------------------------------
# Window
# ----------------------------------------------------------------------------------------

JOINS = {"underscore  _": "_", "hyphen  -": "-", "space": " ", "nothing (CamelCase)": ""}


def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("Rename scientific papers")
    import traceback
    root.report_callback_exception = lambda *e: messagebox.showerror("Error", "".join(traceback.format_exception(*e))[-1500:])
    root.geometry("1220x760")
    papers, cur, inbox, last = [], [None], queue.Queue(), []
    v_folder, v_out, v_rec, v_mode = tk.StringVar(), tk.StringVar(), tk.BooleanVar(value=False), tk.StringVar(value="copy")
    v_pat, v_words, v_join = tk.StringVar(value=DEFAULTS["pattern"]), tk.IntVar(value=4), tk.StringVar(value="underscore  _")
    v_ascii, v_etal, v_max = tk.BooleanVar(value=True), tk.BooleanVar(value=False), tk.IntVar(value=100)
    v_auth, v_year, v_title, v_name = tk.StringVar(), tk.StringVar(), tk.StringVar(), tk.StringVar()
    v_keywords = tk.StringVar()
    v_use, v_warn, v_only = tk.BooleanVar(value=True), tk.StringVar(), tk.BooleanVar(value=False)
    v_status = tk.StringVar(value="Choose a folder with PDF files and click Scan.")

    v_skip = tk.BooleanVar(value=True)
    run = {"stop": None, "cached": 0}
    top = ttk.Frame(root, padding=8)
    top.pack(fill="x")
    ttk.Label(top, text="PDF folder").grid(row=0, column=0, sticky="w")
    ttk.Entry(top, textvariable=v_folder).grid(row=0, column=1, sticky="ew", padx=6)
    b_browse = ttk.Button(top, text="Browse...")
    b_browse.grid(row=0, column=2)
    ttk.Checkbutton(top, text="Include subfolders", variable=v_rec).grid(row=0, column=3, padx=8)
    b_scan = ttk.Button(top, text="Scan PDFs")
    b_scan.grid(row=0, column=4)
    b_stop = ttk.Button(top, text="Stop", state="disabled")
    b_stop.grid(row=0, column=5, padx=(6, 0))
    modes = ttk.Frame(top)
    modes.grid(row=1, column=0, columnspan=6, sticky="w", pady=(6, 0))
    ttk.Radiobutton(modes, text="Rename in place", variable=v_mode, value="inplace").pack(side="left")
    ttk.Radiobutton(modes, text="Rename + copy to folder", variable=v_mode, value="copy").pack(side="left", padx=14)
    ttk.Radiobutton(modes, text="Rename + move (cut) to folder", variable=v_mode, value="move").pack(side="left")
    ttk.Checkbutton(modes, text="Skip PDFs that are not scientific papers", variable=v_skip,
                    command=lambda: apply_skip()).pack(side="left", padx=28)
    ttk.Label(top, text="Output folder").grid(row=2, column=0, sticky="w", pady=(4, 0))
    ttk.Entry(top, textvariable=v_out).grid(row=2, column=1, sticky="ew", padx=6, pady=(4, 0))
    b_out = ttk.Button(top, text="Browse...")
    b_out.grid(row=2, column=2, pady=(4, 0))
    top.columnconfigure(1, weight=1)

    opt = ttk.LabelFrame(root, text="Name format", padding=6)
    opt.pack(fill="x", padx=8)
    ttk.Label(opt, text="Pattern").grid(row=0, column=0, sticky="w")
    ttk.Entry(opt, textvariable=v_pat, width=30).grid(row=0, column=1, padx=6)
    ttk.Label(opt, text="Title words").grid(row=0, column=2)
    ttk.Spinbox(opt, from_=1, to=15, textvariable=v_words, width=4).grid(row=0, column=3, padx=6)
    ttk.Label(opt, text="Join title words with").grid(row=0, column=4)
    ttk.Combobox(opt, textvariable=v_join, values=list(JOINS), state="readonly", width=18).grid(row=0, column=5, padx=6)
    ttk.Label(opt, text="Max length").grid(row=0, column=6)
    ttk.Spinbox(opt, from_=20, to=200, textvariable=v_max, width=5).grid(row=0, column=7, padx=6)
    ttk.Checkbutton(opt, text="Plain ASCII letters (Diaz for Díaz)", variable=v_ascii).grid(row=1, column=1, columnspan=3, sticky="w")
    ttk.Checkbutton(opt, text="Add 'etal' when there are several authors", variable=v_etal).grid(row=1, column=4, columnspan=3, sticky="w")
    ttk.Label(opt, text="Placeholders: {author} {year} {title}", foreground="gray").grid(row=1, column=7, sticky="e")

    prog = ttk.Progressbar(root)
    prog.pack(fill="x", padx=8, pady=(6, 0))
    ttk.Label(root, textvariable=v_status).pack(anchor="w", padx=8, pady=(2, 6))

    pw = ttk.PanedWindow(root, orient="horizontal")
    pw.pack(fill="both", expand=True, padx=8)
    left, right = ttk.Frame(pw), ttk.Frame(pw, padding=(10, 0, 0, 0))
    pw.add(left, weight=4)
    pw.add(right, weight=3)
    ttk.Checkbutton(left, text="Only show papers with a warning", variable=v_only, command=lambda: refresh_tree()).pack(anchor="w", pady=(0, 4))
    tree = ttk.Treeview(left, columns=("use", "old", "new", "warn"), show="headings", selectmode="browse")
    for c, w, t in (("use", 36, "Use"), ("old", 260, "Current name"), ("new", 330, "New name"), ("warn", 30, "!")):
        tree.heading(c, text=t)
        tree.column(c, width=w, anchor="w", stretch=c in ("old", "new"))
    sb = ttk.Scrollbar(left, command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)

    entries = {}
    for r, (lab, var) in enumerate((("Authors", v_auth), ("Year", v_year), ("Title", v_title), ("Keywords", v_keywords), ("New file name", v_name))):
        ttk.Label(right, text=lab).grid(row=r, column=0, sticky="w", pady=2)
        entries[lab] = ttk.Entry(right, textvariable=var, width=8 if lab == "Year" else 55)
        entries[lab].grid(row=r, column=1, sticky="w" if lab == "Year" else "ew", pady=2)
    ttk.Label(right, text="(without .pdf; typing here fixes the name)", foreground="gray").grid(row=5, column=1, sticky="w")
    ttk.Checkbutton(right, text="Include this paper", variable=v_use).grid(row=6, column=1, sticky="w", pady=2)
    ttk.Label(right, textvariable=v_warn, foreground="#b45309", wraplength=480, justify="left").grid(row=7, column=0, columnspan=2, sticky="w")
    bar = ttk.Frame(right)
    bar.grid(row=8, column=0, columnspan=2, sticky="ew", pady=8)
    b_check, b_all = ttk.Button(bar, text="Mark as checked, go to next"), ttk.Button(bar, text="Mark all as checked")
    b_reset, b_open = ttk.Button(bar, text="Reset name"), ttk.Button(bar, text="Open PDF")
    b_check.pack(side="left"); b_all.pack(side="left", padx=6); b_reset.pack(side="left"); b_open.pack(side="right")
    right.columnconfigure(1, weight=1)

    bottom = ttk.Frame(root, padding=8)
    bottom.pack(fill="x")
    b_apply = ttk.Button(bottom, text="Rename files")
    b_apply.pack(side="right")
    b_undo = ttk.Button(bottom, text="Undo last change", state="disabled")
    b_undo.pack(side="right", padx=8)

    def opts():
        def num(var, default):
            try:
                return max(1, int(var.get()))
            except (tk.TclError, ValueError):
                return default
        return dict(pattern=v_pat.get() or DEFAULTS["pattern"], words=num(v_words, 4), join=JOINS.get(v_join.get(), "_"),
                    ascii=v_ascii.get(), etal=v_etal.get(), maxlen=num(v_max, 100))

    def copy_dir():
        """The output folder when copying or moving, else None (= rename in place)."""
        return (v_out.get().strip() or None) if v_mode.get() in ("copy", "move") else None

    def show_row(i):
        if not tree.exists(str(i)):
            return
        p = papers[i]
        new = (p.target if p.target != p.file else p.target + "  (unchanged)") if p.use else ""
        tree.item(str(i), values=("\u2713" if p.use else "", p.file, new, "\u26a0" if p.warn else ""))

    def recompute(form=True):
        o = opts()
        for p in papers:
            if not p.manual:
                p.newname = make_stem(p, o)
        plan(papers, copy_dir())
        for i in range(len(papers)):
            show_row(i)
        if form and cur[0] is not None:
            v_name.set(papers[cur[0]].newname)

    def commit():
        if cur[0] is not None:
            p = papers[cur[0]]
            p.authors, p.year, p.title, p.use = v_auth.get(), v_year.get(), v_title.get(), v_use.get()
            p.keywords = normalize_keywords(v_keywords.get())

    def edited_meta(_=None):
        if cur[0] is not None:
            commit()
            recompute()

    def edited_name(_=None):
        if cur[0] is not None:
            p = papers[cur[0]]
            p.newname, p.manual = clean_stem(v_name.get(), 200), True
            recompute(form=False)

    def reset_name():
        if cur[0] is not None:
            papers[cur[0]].manual = False
            recompute()

    def on_select(_=None):
        commit()
        sel = tree.selection()
        if not sel:
            return
        cur[0] = i = int(sel[0])
        p = papers[i]
        v_auth.set(p.authors); v_year.set(p.year); v_title.set(p.title); v_keywords.set(p.keywords); v_use.set(p.use); v_name.set(p.newname)
        v_warn.set("Check: " + "; ".join(p.warn) if p.warn else "")

    def add_row(i):
        if v_only.get() and not papers[i].warn:
            return
        tree.insert("", "end", iid=str(i), values=("",) * 4)
        show_row(i)

    def refresh_tree():
        commit()
        recompute(form=False)
        tree.delete(*tree.get_children())
        if cur[0] is not None and v_only.get() and not papers[cur[0]].warn:
            cur[0] = None
        for i in range(len(papers)):
            add_row(i)
        if cur[0] is not None and tree.exists(str(cur[0])):
            tree.selection_set(str(cur[0]))

    def update_status():
        n = sum(1 for p in papers if p.warn)
        skipped = sum(1 for p in papers if p.nonsci)
        v_status.set(f"{len(papers)} PDFs read" + (f", {skipped} look like non-scientific files" if skipped else "")
                     + f", {n} with a warning left. Check the names, then use the button at the bottom right.")

    def apply_skip():
        for p in papers:
            if p.nonsci:
                p.use = not v_skip.get()
        refresh_tree()
        if cur[0] is not None:
            v_use.set(papers[cur[0]].use)
        update_status()

    def stop_scan():
        if run["stop"] is not None:
            run["stop"].set()
            shutdown_pools()
            v_status.set("Stopping... the papers read so far are kept.")

    def on_close():
        stop_scan()
        root.destroy()

    def mark_checked():
        if cur[0] is None:
            return
        commit()
        i = cur[0]
        papers[i].warn = []
        v_warn.set("")
        nxt = next((j for j in range(i + 1, len(papers)) if papers[j].warn), i + 1 if i + 1 < len(papers) else None)
        refresh_tree()
        if nxt is not None and tree.exists(str(nxt)):
            tree.selection_set(str(nxt)); tree.see(str(nxt))
        update_status()

    def mark_all():
        if papers and messagebox.askyesno("Mark all as checked", "Clear the warnings on all papers? Do this only after checking them."):
            for p in papers:
                p.warn = []
            v_warn.set("")
            refresh_tree()
            update_status()

    def pick(var, dirs=True):
        d = filedialog.askdirectory()
        if d:
            var.set(d)

    def scan():
        folder = v_folder.get()
        if not os.path.isdir(folder):
            messagebox.showwarning("Folder", "Choose an existing folder first.")
            return
        files = list_pdfs(folder, v_rec.get())
        out = copy_dir()
        if out:  # never read the files we copied or moved there earlier
            ob = os.path.abspath(out) + os.sep
            files = [f for f in files if not os.path.abspath(f).startswith(ob)]
        if not files:
            messagebox.showinfo("No PDFs", "No PDF files were found in that folder.")
            return
        commit()
        cur[0] = None
        papers.clear()
        last.clear()
        b_undo.state(["disabled"])
        tree.delete(*tree.get_children())
        prog.config(maximum=len(files), value=0)
        b_scan.state(["disabled"])
        b_stop.state(["!disabled"])
        run["stop"], run["cached"] = threading.Event(), 0
        ev = run["stop"]

        def work():
            n = 0
            for p, cached in scan_files(files, True, ev):
                n += 1
                inbox.put(("paper", p, n, len(files), cached))
            inbox.put(("done",))
        threading.Thread(target=work, daemon=True).start()
        poll()

    def poll():
        try:
            while True:
                m = inbox.get_nowait()
                if m[0] == "paper":
                    p = prep_paper(m[1], opts())
                    p.use = not (p.nonsci and v_skip.get())
                    run["cached"] += 1 if m[4] else 0
                    papers.append(p)
                    add_row(len(papers) - 1)
                    prog.config(value=m[2])
                    v_status.set(f"Reading {m[2]} of {m[3]} ({run['cached']} from memory): {p.file}")
                else:
                    recompute()
                    update_status()
                    b_scan.state(["!disabled"])
                    b_stop.state(["disabled"])
                    return
        except queue.Empty:
            root.after(80, poll)

    def do_apply():
        commit()
        use = [p for p in papers if p.use]
        if not use:
            messagebox.showinfo("Nothing to do", "Scan a folder first.")
            return
        mode, cd = v_mode.get(), copy_dir()
        if mode != "inplace" and not cd:
            messagebox.showwarning("Output folder", "Choose the output folder first.")
            return
        recompute()
        if mode == "copy":
            ok = messagebox.askyesno("Copy files", f"Copy {len(use)} files with their new names to:\n{cd}\n\nThe originals stay untouched.")
        elif mode == "move":
            ok = messagebox.askyesno("Move files", f"Move {len(use)} files with their new names to:\n{cd}\n\nThe files disappear from their current folders. "
                                     f"A log ({LOG_NAME}) is written, and you can undo this with the Undo button.")
        else:
            n = sum(1 for p in use if p.target != p.file)
            ok = messagebox.askyesno("Rename in place", f"Rename {n} files in place?\n\nA log ({LOG_NAME}) is written to the folder, and you can undo this batch with the Undo button.")
        if not ok:
            return
        moves, errors = apply_plan(papers, cd or v_folder.get(), cd, move=(mode == "move"))
        last[:] = [m for m in moves if m[3] != "copy"]
        b_undo.state(["!disabled" if last else "disabled"])
        refresh_tree()
        msg = f"{ {'copy': 'Copied', 'move': 'Moved', 'inplace': 'Renamed'}[mode] } {len(moves)} files."
        if not errors:
            msg += "\nBibliography and Markdown overview updated for processed PDFs."
        v_status.set(msg)
        messagebox.showinfo("Done", msg + (("\n\nProblems:\n" + "\n".join(errors[:15])) if errors else ""))

    def do_undo():
        if last and messagebox.askyesno("Undo", f"Restore the original names and places of {len(last)} files?"):
            errors = []
            n = undo_moves(last, errors)
            last.clear()
            b_undo.state(["disabled"])
            refresh_tree()
            v_status.set(f"Restored {n} files.")
            if errors:
                messagebox.showwarning("Undo", "\n".join(errors[:15]))

    def open_pdf():
        if cur[0] is None:
            return
        path = papers[cur[0]].path
        if sys.platform.startswith("win"):
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])

    def mode_changed(*_):
        b_apply.config(text={"copy": "Rename + copy files", "move": "Rename + move files"}.get(v_mode.get(), "Rename files"))
        recompute(form=False)

    b_browse.config(command=lambda: pick(v_folder)); b_out.config(command=lambda: pick(v_out))
    b_scan.config(command=scan); b_apply.config(command=do_apply); b_undo.config(command=do_undo)
    b_check.config(command=mark_checked); b_all.config(command=mark_all); b_reset.config(command=reset_name); b_open.config(command=open_pdf)
    for var in (v_pat, v_words, v_join, v_ascii, v_etal, v_max, v_out):
        var.trace_add("write", lambda *a: recompute())
    v_mode.trace_add("write", mode_changed)
    v_use.trace_add("write", lambda *a: edited_meta())
    tree.bind("<<TreeviewSelect>>", on_select)
    for lab in ("Authors", "Year", "Title", "Keywords"):
        entries[lab].bind("<KeyRelease>", edited_meta)
    entries["New file name"].bind("<KeyRelease>", edited_name)
    b_stop.config(command=stop_scan)
    root.protocol("WM_DELETE_WINDOW", on_close)
    mode_changed()
    root.mainloop()


# ----------------------------------------------------------------------------------------
# Command line
# ----------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Rename, copy or move scientific PDFs as Author_Year_Title.pdf")
    ap.add_argument("folder", nargs="?", help="folder with PDF files (omit to open the window)")
    ap.add_argument("-r", "--recursive", action="store_true", help="include subfolders")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--copy-to", metavar="OUTFOLDER", help="rename and copy the files into this folder (originals stay)")
    g.add_argument("--move-to", metavar="OUTFOLDER", help="rename and move (cut) the files into this folder")
    ap.add_argument("--apply", action="store_true", help="really do it (without this only the plan is shown)")
    ap.add_argument("--pattern", default=DEFAULTS["pattern"], help="default {author}_{year}_{title}")
    ap.add_argument("--words", type=int, default=DEFAULTS["words"], help="title words to keep (default 4)")
    ap.add_argument("--join", choices=["_", "-", "space", "none"], default="_", help="how title words are joined")
    ap.add_argument("--keep-accents", action="store_true")
    ap.add_argument("--etal", action="store_true", help="add _etal when there are several authors")
    ap.add_argument("--max-length", type=int, default=DEFAULTS["maxlen"])
    ap.add_argument("--include-all", action="store_true", help="also handle PDFs that do not look like scientific papers")
    ap.add_argument("--no-cache", action="store_true", help="do not remember results between runs")
    a = ap.parse_args()
    if not a.folder:
        return run_gui()
    o = dict(pattern=a.pattern, words=a.words, join={"space": " ", "none": ""}.get(a.join, a.join),
             ascii=not a.keep_accents, etal=a.etal, maxlen=a.max_length)
    dest = a.copy_to or a.move_to
    files = list_pdfs(a.folder, a.recursive)
    if dest:
        ob = os.path.abspath(dest) + os.sep
        files = [f for f in files if not os.path.abspath(f).startswith(ob)]
    if not files:
        sys.exit("No PDF files found.")
    papers = []
    for p, cached in scan_files(files, not a.no_cache):
        prep_paper(p, o)
        p.use = a.include_all or not p.nonsci
        papers.append(p)
    plan(papers, dest)
    for p in papers:
        if p.use:
            print(f"{p.file}\n   -> {p.target}" + (f"   !! {'; '.join(p.warn)}" if p.warn else ""))
        else:
            print(f"{p.file}\n   -> SKIPPED: {p.warn[0] if p.warn else 'not a scientific paper'}")
    verb = "move" if a.move_to else "copy" if a.copy_to else "rename"
    if not a.apply:
        print(f"\nPlan only. Add --apply to {verb} the files.")
        return
    moves, errors = apply_plan(papers, dest or a.folder, dest, move=bool(a.move_to))
    print(f"\n{ {'move': 'Moved', 'copy': 'Copied', 'rename': 'Renamed'}[verb] } {len(moves)} files. Log: {LOG_NAME}")
    if not errors:
        print(f"Bibliography and overview: {BIB_NAME}, {MD_NAME}")
    for e in errors:
        print("Problem:", e)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        fail("The program stopped with an error:\n\n" + traceback.format_exc()[-1500:], "Rename papers")
