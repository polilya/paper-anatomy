#!/usr/bin/env python3
"""
kb.py — engine of the paper-anatomy skill: a literature knowledge base built from PDFs.

Source of truth : <kb>/records/<ID>.yaml  (one card per paper) + <kb>/relations_manual.csv
Configuration   : <kb>/project.yaml (your project) + <kb>/domain.yaml (vocabularies of your field)
Generated       : <kb>/notes/** (Obsidian), <kb>/tables/*.csv, <kb>/knowledge_base.xlsx, <kb>/notes/plots/*.png

Commands
    kb.py init <dir> [--domain NAME]   create a new knowledge base (domain template: see templates/domains)
    kb.py survey <pdf|folder>...       first look at the seed papers before a base exists: abstract, figure captions,
                                       method headings per paper + terms and units shared across the set
    kb.py ingest                       find PDFs that have no card yet; extract text + DOI
    kb.py stub <sha> [--id ID]         create a brief card with bibliography filled from OpenAlex/Crossref
    kb.py peek <sha|ID> <what>         read cached text: head | page:N | grep:REGEX | nums
    kb.py triage                       table of brief cards -> to ask the user which ones to analyse deeply
    kb.py candidates                   hub pages with enough evidence for a written synthesis (analysis/*.md)
    kb.py figures [--force]            thumbnails of Fig. 1 -> figures/<ID>.png
    kb.py journals [--offline]         fetch journal metadata (OpenAlex) and build the journal analysis
    kb.py check                        validate cards; NEW-VOCAB lines = terms not yet in domain.yaml
    kb.py build [--no-plots]           relations + tables + xlsx + plots + Obsidian notes (--no-plots: keep existing plots)
    kb.py graph                        colour groups and filter for the Obsidian graph view (.obsidian/graph.json)
    kb.py status                       counts
    kb.py all                          ingest + figures + build

The knowledge base folder is found from --kb, else the current folder or its parents (a folder with project.yaml
and domain.yaml), else ./paperkb.  Requirements: pymupdf pyyaml openpyxl matplotlib.
"""
import argparse, csv, datetime, hashlib, json, re, shutil, sys, time, unicodedata, urllib.parse, urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

import yaml

import plots

SKILL_DIR = Path(__file__).resolve().parent.parent
MARK = "<!-- MY NOTES: everything below this line is kept when the note is rebuilt -->"
VERSION = "0.5.0"

# ----------------------------------------------------------------------------- core vocabulary (same for every field)
STATUSES = ["brief", "verified"]
RELEVANCE = ["high", "medium", "low"]
LINK_CLASSES = ["mechanical", "covalent", "non-covalent", "adhesive", "thermal", "electrical", "fluidic",
                "biological", "other"]
OUTCOMES = ["works", "partial", "fails", "not tested"]
ELEMENT_KINDS = ["structural", "functional", "both"]
VALUE_TYPES = ["measured", "bound", "spec", "cited"]   # metric value: measured here / an upper or lower bound / datasheet / quoted from another paper
CATCH_ALL = {"other", "none", "unknown", "not-reported", "not reported"}

KEYS = {  # allowed keys of list items; check() warns about anything else
    "elements": {"id", "name", "role", "kind", "parent", "principle", "material", "geometry", "props", "preparation", "note", "page"},
    "preparation": {"method", "key", "steps", "parameters", "page"},
    "functions": {"id", "function", "performed_by", "metric", "outcome", "note", "page"},
    "links": {"a", "b", "class", "method", "transmits", "preparation", "tested", "outcome", "numbers", "note", "page"},
    "interactions": {"element", "entity", "type", "requirement", "tested", "result", "note", "page"},
    "tests": {"name", "level", "type", "target", "object", "method", "conditions", "result", "page"},
    "metrics": {"quantity", "value", "unit", "condition", "from_figure", "function", "value_type", "n", "sd", "page",
                "sample", "element", "factors"},
    "protocols": {"quantity", "name", "measures", "reference_state", "sample", "preparation", "environment",
                  "instrument", "procedure", "analysis", "result", "pitfalls", "missing", "our_setup", "pages"},
    "design_rules": {"variable", "range", "effect", "points", "page"},
    "process_window": {"parameter", "window", "failure", "page"},
    "builds_on": {"id", "what"},
}
PROTO_REQUIRED = ["measures", "sample", "environment", "instrument", "analysis", "result", "pages"]
REVIEW_KEYS = {"taxonomy", "tables", "consensus", "open_questions", "refs_to_add"}
TRANSFER_KEYS = {"applies", "caveats"}
TOP_KEYS = {"id", "status", "file", "sha", "also_at", "supplementary", "doi", "title", "year", "journal", "authors",
            "corresponding", "lab", "institution", "country", "category", "object_type", "topics", "summary", "focus",
            "relevance", "use_for", "key_findings", "limitations", "object", "elements", "functions", "links",
            "interactions", "tests", "metrics", "protocols", "design_rules", "process_window", "lab_compat",
            "review_map", "transfer", "bio", "builds_on", "lineage_name", "figure", "notes"}


# ----------------------------------------------------------------------------- small helpers
def sha10(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()[:10]


def slug(s) -> str:
    """File-name-safe tag (Obsidian forbids : / \\ ? * < > | " # ^ [ ])."""
    s = unicodedata.normalize("NFC", str(s))
    return re.sub(r"[:/\\?*<>|\"#^\[\]]", "-", s).strip()


def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", s)


def author_key(a: str) -> str:
    if "," in a:
        sur, given = a.split(",", 1)
    else:
        parts = a.split()
        sur, given = (parts[-1], " ".join(parts[:-1])) if parts else ("", "")
    return norm(sur) + "|" + norm(given)


def as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def cell(x) -> str:
    """One-line text for a table cell."""
    if x is None:
        return ""
    if isinstance(x, list):
        x = "; ".join(cell(i) for i in x)
    elif isinstance(x, dict):
        x = "; ".join(f"{k}: {cell(v)}" for k, v in x.items())
    return re.sub(r"\s+", " ", str(x)).replace("|", "\\|").strip()


def mdtable(head, rows) -> str:
    if not rows:
        return "_none_\n"
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(cell(c) for c in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def num(v):
    """Float from a metric value ('1.2e3', '35', '~40') or None for text / ranges."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    m = re.fullmatch(r"\s*[~≈]?\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*", str(v or ""))
    return float(m.group(1)) if m else None


def http_json(url, email=""):
    ua = "paper-anatomy/" + VERSION + (f" (mailto:{email})" if email else "")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(1.5 * (attempt + 1))
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return None


# ----------------------------------------------------------------------------- knowledge base object
class KB:
    def __init__(self, d: Path):
        self.dir = d.resolve()
        self.project = yaml.safe_load((d / "project.yaml").read_text()) or {}
        self.domain = yaml.safe_load((d / "domain.yaml").read_text()) or {}
        self.root = (self.dir / str(self.project.get("root", ".."))).resolve()
        self.rec = d / "records"
        self.txt = d / "_cache" / "text"
        self.oa = d / "_cache" / "openalex"
        self.fig = d / "figures"
        self.notes = d / "notes"
        self.tab = d / "tables"
        self.email = self.project.get("contact_email", "")
        self.no_plots = False   # build --no-plots: keep the PNGs already drawn, draw nothing new
        self.drawn = set()      # PNGs used by the notes of this build; the others are stale

    # ---- domain vocabularies (all optional; missing = no check)
    def vocab(self, key):
        """Flat set of terms; a dict of lists (e.g. tags grouped by kind) is merged."""
        v = self.domain.get(key)
        if isinstance(v, dict):
            out = set()
            for x in v.values():
                out |= set(x) if isinstance(x, dict) else set(as_list(x))
            return out
        return set(as_list(v))

    def quantities(self):
        return self.domain.get("quantities") or {}

    def factors(self):
        """Comparison factors of THIS base (`domain.yaml -> factors`): what must agree before two numbers are compared.
        They are found in the user's papers; the engine has no built-in ones.
        {name: {"values": {label: [words found in `condition`]}, "bins": [..], "unit": str, "quantities": {..}}}"""
        out = {}
        for name, f in (self.domain.get("factors") or {}).items():
            f = f if isinstance(f, dict) else {"values": f}
            v = f.get("values") or {}
            v = {str(k): [str(k), *map(str, as_list(w))] for k, w in v.items()} if isinstance(v, dict) else {str(k): [str(k)] for k in as_list(v)}
            bins, unit = sorted(b for b in map(num, as_list(f.get("bins"))) if b is not None), str(f.get("unit") or "")
            if bins:     # a numeric factor becomes ranges: bins [2, 4], unit mm -> "< 2 mm", "2–4 mm", "≥ 4 mm"
                v = {f"{lab} {unit}".strip(): [] for lab in
                     [f"< {bins[0]:g}", *(f"{a:g}–{b:g}" for a, b in zip(bins, bins[1:])), f"≥ {bins[-1]:g}"]}
            out[str(name)] = {"values": v, "bins": bins, "unit": unit, "quantities": set(map(str, as_list(f.get("quantities"))))}
        return out

    def target(self, q):
        """(min, max) the user needs for a quantity (`project.yaml -> targets`); None = no target."""
        t = (self.project.get("targets") or {}).get(q)
        lo, hi = (num(t.get("min")), num(t.get("max"))) if isinstance(t, dict) else (None, None)
        return None if lo is None and hi is None else (lo, hi)

    def is_log(self, q):
        return q in as_list(self.domain.get("log_quantities"))

    def records(self):
        recs = {}
        for f in sorted(self.rec.glob("*.yaml")):
            try:
                r = yaml.safe_load(f.read_text()) or {}
            except yaml.YAMLError as e:  # one broken card must not stop the build
                print(f"SKIP {f.name}: YAML error — {str(e).splitlines()[0]}")
                continue
            r.setdefault("id", f.stem)
            recs[r["id"]] = r
        return recs

    def text(self, sha) -> str:
        p = self.txt / f"{sha}.txt"
        return p.read_text(errors="ignore") if p.exists() else ""

    def pdf_dirs(self):
        """Folders to scan (relative to root); none listed = the inbox of this base."""
        dirs = as_list(self.project.get("pdf_dirs"))
        return [self.root / p if not Path(p).is_absolute() else Path(p) for p in dirs] or [self.dir / "inbox"]


def find_kb(arg):
    if arg:
        return Path(arg)
    here = Path.cwd()
    for p in [here, *here.parents]:
        if (p / "project.yaml").exists() and (p / "domain.yaml").exists():
            return p
    if (here / "paperkb" / "project.yaml").exists():
        return here / "paperkb"
    sys.exit("No knowledge base found. Run `kb.py init <dir>` or pass --kb <dir>.")


# ----------------------------------------------------------------------------- init
def cmd_init(target: Path, domain: str):
    target.mkdir(parents=True, exist_ok=True)
    tpl = SKILL_DIR / "templates"
    dom = tpl / "domains" / f"{domain}.yaml"
    if not dom.exists():
        names = ", ".join(p.stem for p in (tpl / "domains").glob("*.yaml"))
        sys.exit(f"Unknown domain template '{domain}'. Available: {names}")
    for sub in ("records", "inbox", "figures", "notes", "tables", "_cache/text", "_cache/openalex"):
        (target / sub).mkdir(parents=True, exist_ok=True)
    for src, dst in ((tpl / "project.yaml", target / "project.yaml"), (dom, target / "domain.yaml")):
        if dst.exists():
            print(f"keep existing {dst.name}")
        else:
            shutil.copy(src, dst)
            print(f"created {dst}")
    man = target / "relations_manual.csv"
    if not man.exists():
        man.write_text("a,b,type,note\n")
    gi = target / ".gitignore"
    if not gi.exists():
        gi.write_text("_cache/\ninbox/*.pdf\n")
    print(f"\nKnowledge base ready in {target}. Put PDFs into {target / 'inbox'} (or list folders in project.yaml → pdf_dirs).")


# ----------------------------------------------------------------------------- ingest + text
def extract_text(kb, pdf: Path, sha: str) -> str:
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    kb.txt.mkdir(parents=True, exist_ok=True)
    out = kb.txt / f"{sha}.txt"
    if not out.exists():
        doc = pymupdf.open(pdf)
        out.write_text("\n".join(f"\n=== page {i + 1} ===\n" + pg.get_text() for i, pg in enumerate(doc)))
    return out.read_text(errors="ignore")


def find_doi(text: str) -> str:
    """The paper's own DOI is normally the first one on pages 1–2."""
    head = text[: text.find("=== page 3 ===")] if "=== page 3 ===" in text else text[:20000]
    for m in re.finditer(r"10\.\d{4,9}/[^\s\"<>,;]+", head):
        d = m.group(0).rstrip(".)]")
        if "x0xx" not in d:
            return d
    return ""


def cmd_ingest(kb):
    recs = kb.records()
    known = {r.get("sha") for r in recs.values()}
    known |= {x.get("sha") for r in recs.values() for x in as_list(r.get("supplementary")) if isinstance(x, dict)}
    known_paths = {p for r in recs.values() for p in as_list(r.get("also_at")) if isinstance(p, str)}
    new, seen = [], set()
    for d in kb.pdf_dirs():
        if not d.exists():
            print(f"(folder not found: {d})")
            continue
        for pdf in sorted(d.rglob("*.pdf")):
            rel = str(pdf.relative_to(kb.root)) if pdf.is_relative_to(kb.root) else str(pdf)
            if rel in known_paths:
                continue
            h = sha10(pdf)
            if h in known or h in seen:
                continue
            seen.add(h)
            try:
                t = extract_text(kb, pdf, h)
            except Exception as e:
                print(f"ERR  {rel}: {e}")
                continue
            words = len(t.split())
            new.append({"sha": h, "file": rel, "doi": find_doi(t), "pages": t.count("=== page "),
                        "text_layer": "ok" if words > 200 else "MISSING (scan? needs OCR)",
                        "head": re.sub(r"\s+", " ", t[:300])})
    (kb.dir / "_cache" / "new_pdfs.json").write_text(json.dumps(new, indent=1, ensure_ascii=False))
    print(f"{len(new)} new PDF(s)")
    for n in new:
        print(f"- {n['sha']}  {n['file']}  doi={n['doi'] or '—'}  pages={n['pages']}  text={n['text_layer']}")
    if new:
        print("\nNext: `kb.py stub <sha>` for each (bibliography from OpenAlex), then fill the brief fields.")
    return new


def cmd_peek(kb, key, what):
    recs = kb.records()
    sha = recs[key]["sha"] if key in recs else key
    t = kb.text(sha)
    if not t:
        sys.exit(f"No cached text for {key}. Run ingest first.")
    if what == "head":
        print(t[:4000])
    elif what.startswith("page:"):
        n = int(what[5:])
        m = re.search(rf"=== page {n} ===(.*?)(?:\n=== page {n + 1} ===|\Z)", t, re.S)
        print(m.group(1) if m else "no such page")
    elif what.startswith("grep:"):
        rx = re.compile(what[5:], re.I)
        page = 0
        for line in t.splitlines():
            m = re.match(r"=== page (\d+) ===", line)
            if m:
                page = int(m.group(1))
            elif rx.search(line):
                print(f"p{page}: {line.strip()[:220]}")
    elif what == "nums":  # lines with a number followed by a unit-like token
        page = 0
        rx = NUM_RX
        for line in t.splitlines():
            m = re.match(r"=== page (\d+) ===", line)
            if m:
                page = int(m.group(1))
            elif rx.search(line):
                print(f"p{page}: {line.strip()[:220]}")
    else:
        sys.exit("what = head | page:N | grep:REGEX | nums")


# ----------------------------------------------------------------------------- survey (seed papers, before a base exists)
NUM_RX = re.compile(r"\d[\d.,]*\s?([µumnkMG]?(?:Pa|m|S|Ω|ohm|F|V|A|g|L|s|Hz|N|J|W)\b|%|°C?|deg\b|rpm\b|mmHg\b|bar\b|wt|mol|mg|mL)")
SECTION_RX = re.compile(r"^\s*(?:\d{1,2}\.?\s+)?(experimental(?: section| procedures)?|methods?|materials and methods|"
                        r"methods and materials|results|discussion|results and discussion|conclusions?|references|"
                        r"acknowledge?ments?)\s*$", re.I)
STOP = set("""about above after again also among an and any are as at based be been before being between both but by can
could did does done due during each either et etc for from further had has have here how however if in into is it its
may more most much must not now of on only or other our out over per same several shown shows should since so some such
than that the their them then there these they this those through thus to too two under up upon use used using very via
was we were what when where which while who with within without would fig figure figures table al one three high low
different respectively compared obtained performed showed show new results result study work paper all article org www
doi http https image images schematic representative mean data supplementary scale bar page manuscript author authors
available license published open access creative commons elsevier wiley nature springer copyright rights reserved
analysis statistical engineering""".split())


def survey_one(pdf: Path):
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    doc = pymupdf.open(pdf)
    pages = [pg.get_text() for pg in doc]
    text = "".join(f"\n=== page {i + 1} ===\n{t}" for i, t in enumerate(pages))
    flat = re.sub(r"\s+", " ", " ".join(pages[:2]))
    title = (doc.metadata or {}).get("title") or ""
    if len(title) < 15:  # no usable metadata: the longest of the first lines on page 1
        title = max((l.strip() for l in pages[0].splitlines()[:25] if len(l.split()) > 3), key=len, default=pdf.stem) if pages else pdf.stem
    m = re.search(r"\ba ?b ?s ?t ?r ?a ?c ?t\b[\s:.—-]*(.{200,2500}?)(?=\b(?:keywords?|introduction|1\.?\s+introduction)\b)", flat, re.I)
    abstract = (m.group(1) if m else flat[:1500]).strip()
    captions, seen = [], set()
    lines = text.splitlines()
    for i, l in enumerate(lines):
        c = re.match(r"^\s*Fig(?:ure|\.)?\s*(\d+)\s*[.:|]\s*(.*)", l)
        if c and c.group(1) not in seen:
            seen.add(c.group(1))
            captions.append(f"Fig. {c.group(1)}: " + re.sub(r"\s+", " ", (c.group(2) + " " + (lines[i + 1] if i + 1 < len(lines) else "")))[:170])
    heads, in_methods = [], False  # sub-headings of the methods section: what was made and measured
    for l in lines:
        s = SECTION_RX.match(l)
        if s:
            in_methods = bool(re.match(r"(experimental|method|materials)", s.group(1), re.I))
            continue
        l = l.strip()
        run_in = re.match(r"^([A-Z][^.]{3,60})\.\s", l)  # "Adhesion tests. Samples were …" (heading run into the text)
        if run_in and len(run_in.group(1).split()) <= 7:
            l = run_in.group(1)
        if re.match(r"^(page \d+|author manuscript)", l, re.I):
            continue
        if in_methods and 3 < len(l) < 70 and l[0].isupper() and not l.endswith((".", ",", ";")) \
                and sum(ch.isdigit() for ch in l) < 4 and len(l.split()) <= 9 and l not in heads:
            heads.append(l)
    kind = "possible REVIEW" if re.search(r"\b(review|perspective|progress report|overview|tutorial)\b",
                                          title + " " + abstract[:300], re.I) else "original?"
    units = {u.replace("ohm", "Ω") for u in NUM_RX.findall(text)}
    words = [w for w in re.findall(r"[a-zA-Z][a-zA-Z\-:]{2,}", " ".join([title, abstract, *captions, *heads]).lower())]
    grams = {w for w in words if w not in STOP} | {f"{a} {b}" for a, b in zip(words, words[1:]) if a != b and a not in STOP and b not in STOP}
    return {"file": pdf.name, "title": re.sub(r"\s+", " ", title), "pages": len(pages), "doi": find_doi(text),
            "kind": kind, "text_ok": len(text.split()) > 200, "abstract": abstract[:1300], "captions": captions[:10],
            "methods": heads[:25], "units": units, "grams": grams}


def cmd_survey(paths):
    pdfs = []
    for a in paths:
        p = Path(a)
        if not p.exists():
            print(f"not found: {p}")
        pdfs += sorted(p.rglob("*.pdf")) if p.is_dir() else [p] if p.exists() else []
    if not pdfs:
        sys.exit("usage: kb.py survey <pdf or folder>...")
    S = []
    for p in pdfs:
        try:
            S.append(survey_one(p))
        except Exception as e:
            print(f"ERR {p.name}: {e}")
    if not S:
        sys.exit("No readable PDFs.")
    for i, d in enumerate(S, 1):
        print(f"\n## {i}. {d['title']}\n{d['file']} · {d['pages']} p · doi {d['doi'] or '—'} · {d['kind']}"
              + ("" if d["text_ok"] else " · NO TEXT LAYER (scan, needs OCR)"))
        print(f"Abstract: {d['abstract']}")
        if d["captions"]:
            print("Figures:\n" + "\n".join(f"- {c}" for c in d["captions"]))
        if d["methods"]:
            print("Methods headings: " + " · ".join(d["methods"]))
    n = len(S)
    need = max(2, round(n * 0.3))  # "shared" = in at least 30 % of the papers
    print(f"\n## Across the {n} papers (counted once per paper; shared = in ≥ {need})")
    rows = (("Shared phrases", "grams", 30, lambda x: " " in x), ("Shared words", "grams", 30, lambda x: " " not in x),
            ("Units of reported numbers", "units", 15, lambda x: True))
    for label, key, top, keep in rows:  # phrases and words from title, abstract, captions and method headings
        c = Counter(x for d in S for x in d[key] if keep(x))
        common = [f"{x} {k}" for x, k in c.most_common() if k >= need][:top]
        print(f"{label}: " + (", ".join(common) or "—"))
    rev = [d["file"] for d in S if d["kind"].startswith("possible")]
    if rev:
        print(f"Possible reviews (ask the user: replace with original papers, or keep as context): {', '.join(rev)}")
    print("\nNext: write the portrait of the set (setup.md step 2), then ask the focus questions ONE at a time (step 3).")


# ----------------------------------------------------------------------------- stub (bibliography from OpenAlex)
def openalex_work(kb, doi):
    cache = kb.oa / "works.json"
    data = json.loads(cache.read_text()) if cache.exists() else {}
    key = doi.lower()
    if key not in data:
        url = ("https://api.openalex.org/works/https://doi.org/" + urllib.parse.quote(doi, safe="/")
               + ("?mailto=" + kb.email if kb.email else ""))
        data[key] = http_json(url, kb.email)
        kb.oa.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data, ensure_ascii=False))
    return data[key]


def new_id(kb, surname, year):
    base = re.sub(r"[^A-Za-z]", "", unicodedata.normalize("NFKD", surname).encode("ascii", "ignore").decode())
    base = (base[:1].upper() + base[1:]) or "Paper"
    rid = f"{base}{year or ''}"
    if not (kb.rec / f"{rid}.yaml").exists():
        return rid
    for s in "abcdefghijklmnopqrstuvwxyz":
        if not (kb.rec / f"{rid}{s}.yaml").exists():
            return rid + s
    return rid + "_x"


def cmd_stub(kb, sha, rid=None):
    newp = json.loads((kb.dir / "_cache" / "new_pdfs.json").read_text()) if (kb.dir / "_cache" / "new_pdfs.json").exists() else []
    entry = next((n for n in newp if n["sha"] == sha), None)
    if not entry:
        sys.exit(f"{sha} is not in the last ingest list.")
    w = openalex_work(kb, entry["doi"]) if entry["doi"] else None
    rec = {"id": None, "status": "brief", "file": entry["file"], "sha": sha, "doi": entry["doi"] or "not found"}
    if w:
        auth = []
        for a in w.get("authorships") or []:
            nm = (a.get("author") or {}).get("display_name") or ""
            parts = nm.split()
            auth.append(f"{parts[-1]}, {' '.join(parts[:-1])}" if len(parts) > 1 else nm)
        corr = [auth[i] for i, a in enumerate(w.get("authorships") or []) if a.get("is_corresponding") and i < len(auth)]
        src = ((w.get("primary_location") or {}).get("source") or {})
        inst = next(((a.get("institutions") or [{}])[0] for a in (w.get("authorships") or [])
                     if a.get("is_corresponding") and a.get("institutions")), {})
        rec.update({"title": w.get("title") or w.get("display_name"), "year": w.get("publication_year"),
                    "journal": src.get("display_name") or "", "authors": auth, "corresponding": corr,
                    "institution": inst.get("display_name", ""), "country": inst.get("country_code", "")})
        surname = auth[0].split(",")[0] if auth else "Paper"
    else:
        rec.update({"title": "", "year": None, "journal": "", "authors": [], "corresponding": []})
        surname = "Paper"
        print("No OpenAlex record — fill the bibliography from page 1 of the PDF.")
    # no bibliography -> placeholder ID; rename the file to Surname<Year>.yaml once page 1 is read
    rec["id"] = rid or (new_id(kb, surname, rec.get("year")) if w else f"New_{sha}")
    rec.update({"lab": "", "category": "", "object_type": "", "topics": [], "summary": "",
                "focus": {"text": ""}, "relevance": "", "key_findings": []})
    kb.rec.mkdir(exist_ok=True)
    out = kb.rec / f"{rec['id']}.yaml"
    if out.exists():
        sys.exit(f"{out.name} already exists — pass --id.")
    out.write_text(yaml.safe_dump(rec, sort_keys=False, allow_unicode=True, width=120))
    print(f"created {out.relative_to(kb.dir)}  ({rec.get('title') or 'no title'})")


# ----------------------------------------------------------------------------- figures
def _graphics_union(pg, y_max=None):
    import pymupdf
    H = pg.rect.height
    rects = [pymupdf.Rect(x["bbox"]) for x in pg.get_image_info()]
    rects += [d["rect"] for d in pg.get_drawings() if d["rect"].width > 3 and d["rect"].height > 3]
    rects = [q for q in rects if q.y0 > 0.05 * H and q.y1 < 0.97 * H and 50 < q.get_area() < 0.95 * pg.rect.get_area()
             and (y_max is None or q.y1 <= y_max + 3)]
    if not rects:
        return None
    u = pymupdf.Rect(rects[0])
    for q in rects[1:]:
        u |= q
    return u


def fig_path(kb, rid):
    """A hand-made figures/<ID>_manual.png always wins over the automatic thumbnail."""
    for ext in ("png", "jpg", "jpeg"):
        m = kb.fig / f"{rid}_manual.{ext}"
        if m.exists():
            return m
    return kb.fig / f"{rid}.png"


def make_thumb(kb, r, force=False):
    """Thumbnail of Fig. 1 (graphics above its caption) -> figures/<ID>.png, 900 px wide."""
    import pymupdf
    kb.fig.mkdir(exist_ok=True)
    if fig_path(kb, r["id"]).name != f"{r['id']}.png":
        return fig_path(kb, r["id"])
    out = kb.fig / f"{r['id']}.png"
    fcfg = r.get("figure") or {}
    if out.exists() and (fcfg.get("locked") or not force):
        return out
    pdf = kb.root / str(r.get("file", ""))
    if not r.get("file") or not pdf.exists():
        return None
    doc = pymupdf.open(pdf)
    page = clip = None
    if fcfg.get("page"):
        page = doc[int(fcfg["page"]) - 1]
        clip = pymupdf.Rect(fcfg["clip"]) if fcfg.get("clip") else page.rect
    else:
        for i in range(min(8, len(doc))):
            pg = doc[i]
            cap = next((pymupdf.Rect(b[:4]) for b in pg.get_text("blocks")
                        if re.match(r"\s*(fig\.?|figure)\s*1(?![0-9])\s*[.:|,\s]", b[4], re.I) and len(b[4]) > 25), None)
            if not cap:
                continue
            for u in (_graphics_union(pg, y_max=cap.y0), _graphics_union(pg)):
                if u is not None and u.get_area() > 0.10 * pg.rect.get_area():
                    page, clip = pg, u
                    break
            if page is not None:
                break
        if page is None:
            best = (0, None, None)
            for i in range(min(4, len(doc))):
                u = _graphics_union(doc[i])
                if u is not None and u.get_area() > max(best[0], 0.10 * doc[i].rect.get_area()):
                    best = (u.get_area(), doc[i], u)
            page, clip = best[1], best[2]
        if page is None:
            page = doc[0]
            clip = pymupdf.Rect(0, 0, page.rect.width, page.rect.height / 2)
    zoom = 900 / max(clip.width, 1)
    out.write_bytes(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False).tobytes("png"))
    return out


def cmd_figures(kb, force=False):
    for r in kb.records().values():
        try:
            print(("ok   " if make_thumb(kb, r, force) else "MISS ") + r["id"])
        except Exception as e:  # never stop the batch for one bad PDF
            print("ERR ", r["id"], e)


# ----------------------------------------------------------------------------- check
def cmd_check(kb, quiet=False):
    recs = kb.records()
    warn, newv = [], []
    cats = set(kb.domain.get("categories") or [])
    tags = kb.vocab("tags")
    qty = kb.quantities()
    roles, ents = kb.vocab("element_roles"), kb.vocab("environment_entities")
    lmeth = set(kb.domain.get("link_methods") or {})
    funcs = kb.vocab("functions")
    pmeth = kb.vocab("preparation_methods")
    levels, ttypes = set(kb.domain.get("test_levels") or []), set(kb.domain.get("test_types") or [])
    otypes = set(kb.domain.get("object_types") or {})
    lens = kb.domain.get("lenses") or {}
    dois = defaultdict(list)

    def W(rid, msg):
        warn.append(f"{rid}: {msg}")

    def NV(rid, kind, term):
        newv.append((kind, str(term), rid))

    def items(r, sec):
        out = []
        for i, x in enumerate(as_list(r.get(sec))):
            if not isinstance(x, dict):
                W(r["id"], f"{sec}[{i}] is not a mapping")
                continue
            extra = set(x) - KEYS[sec]
            if extra:
                W(r["id"], f"{sec}[{i}] unknown keys {sorted(extra)}")
            out.append(x)
        return out

    for rid, r in recs.items():
        if set(r) - TOP_KEYS:
            W(rid, f"unknown top-level fields {sorted(set(r) - TOP_KEYS)} (allowed, but not rendered)")
        st = r.get("status")
        if st not in STATUSES:
            W(rid, f"status '{st}' not in {STATUSES}")
        for k in ("title", "year", "category", "summary", "relevance"):
            if not r.get(k):
                W(rid, f"missing {k}")
        if r.get("doi") and r["doi"] != "not found":
            dois[str(r["doi"]).lower()].append(rid)
        if cats and r.get("category") and r["category"] not in cats:
            NV(rid, "category", r["category"])
        if otypes and r.get("object_type") and r["object_type"] not in otypes:
            NV(rid, "object_type", r["object_type"])
        if r.get("relevance") and r["relevance"] not in RELEVANCE:
            W(rid, f"relevance '{r['relevance']}' not in {RELEVANCE}")
        for t in as_list(r.get("topics")):
            if tags and t not in tags:
                NV(rid, "tag", t)
        if r.get("file") and not (kb.root / str(r["file"])).exists():
            W(rid, f"PDF not found: {r['file']}")
        # ---- object deconstruction
        els = items(r, "elements")
        eids = [e.get("id") for e in els]
        if len(eids) != len(set(eids)):
            W(rid, "duplicate element ids")
        for e in els:
            if not e.get("id") or not e.get("name"):
                W(rid, "element without id or name")
            if e.get("parent") and e["parent"] not in eids:
                W(rid, f"element {e.get('id')}: parent '{e['parent']}' not found")
            if e.get("kind") and e["kind"] not in ELEMENT_KINDS:
                W(rid, f"element {e.get('id')}: kind '{e['kind']}' not in {ELEMENT_KINDS}")
            if roles and e.get("role") and e["role"] not in roles:
                NV(rid, "element_role", e["role"])
            p = e.get("preparation")
            if isinstance(p, dict):
                if set(p) - KEYS["preparation"]:
                    W(rid, f"element {e.get('id')}: preparation unknown keys {sorted(set(p) - KEYS['preparation'])}")
                if p.get("key") and pmeth and p.get("method") and p["method"] not in pmeth:
                    NV(rid, "preparation_method", p["method"])
                if p.get("key") and not p.get("page"):
                    W(rid, f"element {e.get('id')}: key preparation without page")
        dec = kb.project.get("deconstruction") or {}
        core, expand = set(as_list(dec.get("core"))), set(dec.get("expand") or {})
        if core:   # coarse first: only the core parts, sub-parts only inside parts the user chose to expand
            by_id = {e.get("id"): e for e in els}
            for e in els:
                par = by_id.get(e.get("parent")) or {}
                if e.get("role") not in core | expand and par.get("role") not in expand:
                    W(rid, f"element {e.get('id')} ({e.get('role')}): finer than the core — fold it into the note of its core part, "
                           "or ask the user to add it to project.yaml → deconstruction")
        for f in items(r, "functions"):
            if funcs and f.get("function") and f["function"] not in funcs:
                NV(rid, "function", f["function"])
            if f.get("outcome") and f["outcome"] not in OUTCOMES:
                W(rid, f"function '{f.get('function')}': outcome '{f['outcome']}' not in {OUTCOMES}")
            for pb in as_list(f.get("performed_by")):
                if pb not in eids:
                    W(rid, f"function '{f.get('function')}': performed_by '{pb}' not an element id")
        for l in items(r, "links"):
            for end in ("a", "b"):
                if l.get(end) not in eids:
                    W(rid, f"link {l.get('a')}–{l.get('b')}: '{l.get(end)}' not an element id")
            if l.get("class") not in LINK_CLASSES:
                W(rid, f"link {l.get('a')}–{l.get('b')}: class '{l.get('class')}' not in {LINK_CLASSES}")
            if lmeth and l.get("method") and l["method"] not in lmeth:
                NV(rid, "link_method", l["method"])
            if l.get("outcome") and l["outcome"] not in OUTCOMES:
                W(rid, f"link outcome '{l['outcome']}' not in {OUTCOMES}")
        for it in items(r, "interactions"):
            if it.get("element") and it["element"] not in eids:
                W(rid, f"interaction: element '{it['element']}' not found")
            if ents and it.get("entity") and it["entity"] not in ents:
                NV(rid, "environment_entity", it["entity"])
        # ---- tests, metrics, protocols, lenses
        tests = items(r, "tests")
        for t in tests:
            if levels and t.get("level") not in levels:
                W(rid, f"test '{t.get('name')}': level '{t.get('level')}' not in {sorted(levels)}")
            if ttypes and t.get("type") and t["type"] not in ttypes:
                NV(rid, "test_type", t["type"])
        for m in items(r, "metrics"):
            q = m.get("quantity")
            if qty and q not in qty:
                NV(rid, "quantity", q)
            elif qty and qty[q] != "text" and m.get("unit") != qty[q]:
                W(rid, f"metric {q}: unit '{m.get('unit')}' should be '{qty[q]}' (convert)")
            if not m.get("page"):
                W(rid, f"metric {q}: no page")
            if m.get("function") and not fn_of(r, m["function"]):
                W(rid, f"metric {q}: function '{m['function']}' is neither a function id nor a function of this card")
            if m.get("element") and m["element"] not in eids:
                W(rid, f"metric {q}: element '{m['element']}' not an element id")
            for k, v in (m.get("factors") or {}).items() if isinstance(m.get("factors"), dict) else []:
                f = kb.factors().get(str(k))
                if not f:
                    NV(rid, "factor", k)
                elif f["bins"] and num(v) is None:
                    W(rid, f"metric {q}: factor {k} has bins, value '{v}' is not a number")
                elif not f["bins"] and str(v) not in f["values"]:
                    NV(rid, f"value of factor {k}", v)
            if m.get("value_type") and m["value_type"] not in VALUE_TYPES:
                W(rid, f"metric {q}: value_type '{m['value_type']}' not in {VALUE_TYPES}")
        for pair in as_list(kb.domain.get("plot_pairs")):
            if isinstance(pair, list) and len(pair) == 2:
                why = pair_samples(kb, r, *pair)[1]
                if why and "no common" in why:
                    W(rid, f"property map {pair[0]} / {pair[1]}: {why}; add `sample` to these metrics")
        for p in items(r, "protocols"):
            miss = [k for k in PROTO_REQUIRED if not p.get(k)]
            if miss:
                W(rid, f"protocol '{p.get('name')}': missing {miss}")
        items(r, "design_rules"); items(r, "process_window"); items(r, "builds_on")
        if isinstance(r.get("review_map"), dict) and set(r["review_map"]) - REVIEW_KEYS:
            W(rid, f"review_map unknown keys {sorted(set(r['review_map']) - REVIEW_KEYS)}")
        if isinstance(r.get("transfer"), dict) and set(r["transfer"]) - TRANSFER_KEYS:
            W(rid, f"transfer unknown keys {sorted(set(r['transfer']) - TRANSFER_KEYS)}")
        if st == "verified":
            if not r.get("key_findings"):
                W(rid, "verified card without key_findings")
            if not tests and r.get("category") not in ("review",):
                W(rid, "verified card without tests")
            want = lens.get(r.get("category"))
            if want and not r.get(want):
                W(rid, f"verified {r.get('category')} card without its lens '{want}'")
            if r.get("object_type") and not els and r.get("category") not in ("review",):
                W(rid, "verified card with object_type but no elements (object deconstruction)")
    for q, t in (kb.project.get("targets") or {}).items():
        if q not in qty or not kb.target(q):
            warn.append(f"project.yaml → targets: '{q}' must be a quantity of domain.yaml with a numeric min and / or max")
    for d, ids in dois.items():
        if len(ids) > 1:
            warn.append(f"DUPLICATE DOI {d}: {ids}")
    grouped = defaultdict(set)   # (kind, term) -> cards using it
    for kind, term, rid in newv:
        grouped[(kind, term)].add(rid)
    nv = [f"NEW-VOCAB {k}: '{t}' — {len(ids)} card(s): {', '.join(sorted(ids)[:6])}{' …' if len(ids) > 6 else ''}"
          for (k, t), ids in sorted(grouped.items(), key=lambda x: (x[0][0], -len(x[1]), x[0][1]))]
    if not quiet:
        for w in warn + nv + suggestions(kb, recs):
            print(w)
        print(f"\n{len(recs)} cards · {len(warn)} warnings · {len(nv)} new vocabulary terms")
        if nv:
            print("NEW-VOCAB: ask the user before adding these terms to domain.yaml (or rename them to existing terms).")
        print("FACTOR? / PAIR? / UNUSED: propose the change to the user (references/factors.md).") if suggestions(kb, recs) else None
    return warn, nv


# ----------------------------------------------------------------------------- relations
def suggestions(kb, recs):
    """What the cards themselves say about the configuration: numbers that differ for a reason no factor names,
    quantities reported together, vocabulary nobody uses. Lines for Claude to discuss with the user, not warnings."""
    out, met, together = [], defaultdict(list), Counter()
    for rid, r in recs.items():
        own = set()
        for m in as_list(r.get("metrics")):
            if isinstance(m, dict) and (m.get("value_type") or "measured") == "measured" and plot_value(kb, m)[0] is not None \
                    and str(m["quantity"]).lower() not in CATCH_ALL:
                met[m["quantity"]].append((rid, m))
                own.add(m["quantity"])
        together.update((a, b) for a in own for b in own if a < b)
    for q, xs in sorted(met.items(), key=lambda x: -len(x[1])):
        f = split_factor(kb, [m for _, m in xs])
        if f and sum(f in factor_values(kb, m) for _, m in xs) >= len(xs) / 2:
            continue
        by = defaultdict(list)
        for rid, m in xs:
            by[metric_solution(kb, recs[rid], m)].append((num(m["value"]), cell(m.get("condition"))))
        for sol, vs in sorted(by.items(), key=lambda x: -len(x[1])):
            lo, hi = min(v for v, _ in vs), max(v for v, _ in vs)
            conds = list(dict.fromkeys(c for _, c in vs if c))
            if sol != "?" and len(vs) >= 3 and len(conds) >= 2 and lo > 0 and hi / lo >= 2:
                out.append(f"FACTOR? {q}: '{sol}' spans {lo:g}–{hi:g} {kb.quantities()[q]} in {len(vs)} values and no factor separates most of them; "
                           "conditions on the cards: " + " | ".join(c[:60] for c in conds[:6]))
                break
    have = {frozenset(map(str, p)) for p in as_list(kb.domain.get("plot_pairs")) if isinstance(p, list)}
    out += [f"PAIR? {a} / {b}: reported together in {n} papers — a property map may show the trade-off"
            for (a, b), n in together.most_common() if n >= 4 and frozenset((a, b)) not in have][:3]
    if sum(r.get("status") == "verified" for r in recs.values()) >= 5:
        used = {m.get("quantity") for r in recs.values() for m in as_list(r.get("metrics")) if isinstance(m, dict)}
        idle = [q for q in kb.quantities() if q not in used and q not in CATCH_ALL]
        if idle:
            out.append("UNUSED quantities (no card reports them): " + ", ".join(idle))
        seen = {k for xs in met.values() for _, m in xs for k in factor_values(kb, m)}
        if set(kb.factors()) - seen:
            out.append("UNUSED factors: " + ", ".join(sorted(set(kb.factors()) - seen)))
    return out


def compute_relations(kb, recs):
    ids = sorted(recs)
    texts = {i: kb.text(recs[i].get("sha", "")).lower() for i in ids}
    ntexts = {i: norm(t) for i, t in texts.items()}
    rows = []
    for ai, a in enumerate(ids):
        A = recs[a]
        for b in ids[ai + 1:]:
            B = recs[b]
            if A.get("lab") and A.get("lab") == B.get("lab"):
                rows.append((a, b, "same_lab", A["lab"]))
            common = {author_key(x) for x in as_list(A.get("authors"))} & {author_key(x) for x in as_list(B.get("authors"))}
            if common:
                rows.append((a, b, "shared_author", "; ".join(x for x in as_list(B.get("authors")) if author_key(x) in common)))
        for b in ids:
            if b == a:
                continue
            doi = str(recs[b].get("doi") or "").lower()
            tn = norm(recs[b].get("title"))[:60]
            if (len(doi) > 8 and doi in texts[a] and doi != str(A.get("doi") or "").lower()) or (len(tn) >= 40 and tn in ntexts[a]):
                rows.append((a, b, "cites", ""))
    for b in ids:
        for x in as_list(recs[b].get("builds_on")):
            if isinstance(x, dict) and x.get("id") in recs:
                rows.append((x["id"], b, "follow_up", x.get("what", "")))
    man = kb.dir / "relations_manual.csv"
    if man.exists():
        for row in csv.DictReader(man.open()):
            if row.get("a") in recs and row.get("b") in recs:
                rows.append((row["a"], row["b"], row.get("type") or "manual", row.get("note") or ""))
    return rows


# ----------------------------------------------------------------------------- focus sources (for journals and overviews)
def focus_of(kb, r):
    """Paper focus from three sources: auto (card), folder (where the PDF lies), keywords (project.yaml)."""
    auto = r.get("category") or ""
    if r.get("object_type"):
        auto += f" / {r['object_type']}"
    folder = ""
    if r.get("file"):
        parent = Path(str(r["file"])).parent.name
        ignore = set(as_list(kb.project.get("folder_focus_ignore") or ["inbox"]))
        if parent and parent not in ignore:
            folder = (kb.project.get("folder_focus") or {}).get(parent, parent)
    hay = " ".join(str(x) for x in [r.get("title"), r.get("summary"), *as_list(r.get("topics"))]).lower()
    kws = [label for label, words in (kb.project.get("focus_keywords") or {}).items()
           if any(str(w).lower() in hay for w in as_list(words))]
    return auto, folder, kws


# ----------------------------------------------------------------------------- journals
def norm_issn(s):
    return re.sub(r"[^0-9X]", "", str(s or "").upper())


def load_ranks(kb):
    """Optional rank files in the kb folder: journal_ranks.csv (journal/issn, quartile, impact_factor, note)
    and/or a Scimago export scimagojr*.csv. Returns {key: {...}} keyed by ISSN and lower-case title."""
    ranks = {}
    p = kb.dir / "journal_ranks.csv"
    if p.exists():
        for row in csv.DictReader(p.open(encoding="utf-8-sig")):
            for k in [norm_issn(x) for x in str(row.get("issn", "")).split(",") if x.strip()] + [norm(row.get("journal"))]:
                if k:
                    ranks.setdefault(k, {}).update({x: row[x] for x in ("quartile", "impact_factor", "note") if row.get(x)})
    for sj in kb.dir.glob("scimagojr*.csv"):
        for row in csv.DictReader(sj.open(encoding="utf-8-sig"), delimiter=";"):
            info = {"quartile": row.get("SJR Best Quartile", ""), "sjr": row.get("SJR", "")}
            for k in [norm_issn(x) for x in str(row.get("Issn", "")).split(",")] + [norm(row.get("Title"))]:
                if k:
                    ranks.setdefault(k, {}).update({a: b for a, b in info.items() if b})
    return ranks


def journal_table(kb, recs, fetch=True):
    """One row per journal: papers in the base, years, focus, status (OA/DOAJ/APC), rank (OpenAlex, SJR, IF)."""
    srcache_p = kb.oa / "sources.json"
    srcache = json.loads(srcache_p.read_text()) if srcache_p.exists() else {}
    works = {}
    wc = kb.oa / "works.json"
    wcache = json.loads(wc.read_text()) if (wc.exists() and not fetch) else {}
    for r in recs.values():
        doi = str(r.get("doi") or "")
        if doi.startswith("10."):
            works[r["id"]] = openalex_work(kb, doi) if fetch else wcache.get(doi.lower())
    for w in works.values():
        sid = (((w or {}).get("primary_location") or {}).get("source") or {}).get("id")
        if sid and fetch and sid not in srcache:
            short = sid.rsplit("/", 1)[-1]
            srcache[sid] = http_json(f"https://api.openalex.org/sources/{short}" + (f"?mailto={kb.email}" if kb.email else ""), kb.email)
    kb.oa.mkdir(parents=True, exist_ok=True)
    srcache_p.write_text(json.dumps(srcache, ensure_ascii=False))
    ranks = load_ranks(kb)
    J = {}
    this_year = datetime.date.today().year
    recent = int(kb.project.get("recent_years", 3))
    for rid, r in recs.items():
        w = works.get(rid) or {}
        src = ((w.get("primary_location") or {}).get("source") or {})
        s = srcache.get(src.get("id")) or {}
        name = s.get("display_name") or src.get("display_name") or str(r.get("journal") or "").strip() or "(unknown)"
        j = J.setdefault(norm(name), {"journal": name, "papers": [], "years": [], "high": 0, "recent": 0,
                                      "auto": Counter(), "folder": Counter(), "keywords": Counter(), "cited": [],
                                      "src": s, "retracted": []})
        j["papers"].append(rid)
        if r.get("year"):
            j["years"].append(int(r["year"]))
            if int(r["year"]) >= this_year - recent + 1:
                j["recent"] += 1
        j["high"] += r.get("relevance") == "high"
        a, f, k = focus_of(kb, r)
        j["auto"][a or "?"] += 1
        if f:
            j["folder"][f] += 1
        for x in k:
            j["keywords"][x] += 1
        if w.get("cited_by_count") is not None:
            j["cited"].append(w["cited_by_count"])
        if w.get("is_retracted"):
            j["retracted"].append(rid)
    rows = []
    for j in J.values():
        s = j["src"]
        ss = s.get("summary_stats") or {}
        rk = {}
        for k in [norm_issn(x) for x in as_list(s.get("issn"))] + [norm(j["journal"])]:
            if k in ranks:
                rk = {**ranks[k], **rk}
        if s.get("type") == "repository":
            status = "preprint server / repository"
        elif s.get("is_in_doaj") or s.get("is_oa"):
            status = "fully open access" + (" (DOAJ)" if s.get("is_in_doaj") else "")
        elif s:
            status = "subscription or hybrid"
        else:
            status = "unknown (no DOI / not in OpenAlex)"
        ys = sorted(j["years"])
        rows.append({
            "journal": j["journal"], "n_papers": len(j["papers"]), "high_relevance": j["high"],
            "recent": j["recent"], "first_year": ys[0] if ys else "", "last_year": ys[-1] if ys else "",
            "years": ", ".join(f"{y}×{c}" if c > 1 else str(y) for y, c in sorted(Counter(ys).items())),
            "focus_auto": ", ".join(f"{k} ({v})" for k, v in j["auto"].most_common()),
            "focus_folder": ", ".join(f"{k} ({v})" for k, v in j["folder"].most_common()),
            "focus_keywords": ", ".join(f"{k} ({v})" for k, v in j["keywords"].most_common()),
            "publisher": s.get("host_organization_name") or "", "status": status,
            "apc_usd": s.get("apc_usd") or "", "issn_l": s.get("issn_l") or "",
            "openalex_2yr_mean_citedness": round(ss.get("2yr_mean_citedness"), 2) if ss.get("2yr_mean_citedness") else "",
            "openalex_h_index": ss.get("h_index") or "",
            "sjr_quartile": rk.get("quartile", ""), "sjr": rk.get("sjr", ""), "impact_factor": rk.get("impact_factor", ""),
            "median_citations_of_these_papers": sorted(j["cited"])[len(j["cited"]) // 2] if j["cited"] else "",
            "retracted_papers": ", ".join(j["retracted"]), "papers": ", ".join(sorted(j["papers"])),
        })
    rows.sort(key=lambda x: (-x["n_papers"], x["journal"]))
    return rows


def cmd_journals(kb, fetch=True):
    recs = kb.records()
    rows = journal_table(kb, recs, fetch)
    kb.tab.mkdir(exist_ok=True)
    write_csv(kb.tab / "journals.csv", rows)
    print(f"{len(rows)} journals from {len(recs)} cards → tables/journals.csv (notes/Journals.md on next build)")
    for r in rows[:15]:
        print(f"{r['n_papers']:>3}  {r['journal'][:50]:50}  {r['status'][:28]:28}  2yr={r['openalex_2yr_mean_citedness']}  Q={r['sjr_quartile']}")
    return rows


# ----------------------------------------------------------------------------- tables
def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("")
        return
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: cell(v).replace("\\|", "|") if isinstance(v, (list, dict)) else v for k, v in r.items()})


def ename(r, eid):
    e = next((x for x in as_list(r.get("elements")) if isinstance(x, dict) and x.get("id") == eid), {})
    return e.get("name") or eid or ""


def build_tables(kb, recs):
    T = defaultdict(list)
    for rid, r in sorted(recs.items()):
        a, f, k = focus_of(kb, r)
        T["papers"].append({"id": rid, "status": r.get("status"), "year": r.get("year"), "journal": r.get("journal"),
                            "category": r.get("category"), "object_type": r.get("object_type"),
                            "relevance": r.get("relevance"), "topics": as_list(r.get("topics")), "lab": r.get("lab"),
                            "title": r.get("title"), "summary": r.get("summary"), "doi": r.get("doi"),
                            "focus_folder": f, "focus_keywords": k, "file": r.get("file")})
        for sec in ("tests", "metrics", "protocols", "design_rules", "process_window", "functions", "interactions"):
            for x in as_list(r.get(sec)):
                if isinstance(x, dict):
                    T[sec].append({"paper": rid, "year": r.get("year"), **x})
        for e in as_list(r.get("elements")):
            if isinstance(e, dict):
                p = e.get("preparation") or {}
                T["elements"].append({"paper": rid, **{k2: v for k2, v in e.items() if k2 != "preparation"},
                                      "prep_method": p.get("method") if isinstance(p, dict) else p,
                                      "prep_key": p.get("key") if isinstance(p, dict) else "",
                                      "prep_parameters": p.get("parameters") if isinstance(p, dict) else ""})
        for l in as_list(r.get("links")):
            if isinstance(l, dict):
                T["links"].append({"paper": rid, "a_name": ename(r, l.get("a")), "b_name": ename(r, l.get("b")), **l})
    T["relations"] = [{"a": a, "b": b, "type": t, "note": n} for a, b, t, n in compute_relations(kb, recs)]
    for name, rows in T.items():
        write_csv(kb.tab / f"{name}.csv", rows)
    return T


def build_xlsx(kb, T, journals):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
    except ImportError:
        print("(openpyxl missing — no xlsx)")
        return
    wb = Workbook()
    wb.remove(wb.active)
    sheets = [("Papers", T.get("papers")), ("Journals", journals), ("Elements", T.get("elements")),
              ("Functions", T.get("functions")), ("Links", T.get("links")), ("Interactions", T.get("interactions")),
              ("Tests", T.get("tests")), ("Metrics", T.get("metrics")), ("Protocols", T.get("protocols")),
              ("Design rules", T.get("design_rules")), ("Process windows", T.get("process_window")),
              ("Relations", T.get("relations"))]
    for title, rows in sheets:
        if not rows:
            continue
        ws = wb.create_sheet(title)
        keys = list(dict.fromkeys(k for r in rows for k in r))
        ws.append(keys)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([cell(r.get(k)).replace("\\|", "|") if isinstance(r.get(k), (list, dict)) else r.get(k) for k in keys])
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        for col in ws.columns:
            width = min(60, max(10, max(len(str(c.value or "")) for c in col[:200]) + 2))
            ws.column_dimensions[col[0].column_letter].width = width
            for c in col[1:]:
                c.alignment = Alignment(wrap_text=width >= 60, vertical="top")
    if wb.sheetnames:  # an empty base has nothing to write
        wb.save(kb.dir / "knowledge_base.xlsx")


# ----------------------------------------------------------------------------- plots (drawing itself: plots.py)
def draw(kb, name, fn, *args, **kw):
    """Draw notes/plots/<name> with a function of plots.py; the file name when the picture exists, else None."""
    name = name.replace(" ", "_")
    path = kb.notes / "plots" / name
    if not (path.exists() if kb.no_plots else fn(path, *args, **kw)):
        return None
    kb.drawn.add(name)
    return name


def drop_stale_plots(kb):
    """notes/plots is generated: remove pictures that no note uses any more (renamed terms, retired plot types)."""
    if kb.no_plots or not plots.pyplot():
        return
    for p in (kb.notes / "plots").glob("plot_*.png"):
        if p.name not in kb.drawn:
            p.unlink()


def factor_values(kb, m):
    """{factor: (value, inferred)} of a metric: its `factors`, else the only value whose words occur in `condition`.
    A condition that names two values of one factor is not guessed. Factors limited to other quantities are left out."""
    out, own, c = {}, m.get("factors") if isinstance(m.get("factors"), dict) else {}, str(m.get("condition") or "")
    for name, f in kb.factors().items():
        if f["quantities"] and m.get("quantity") not in f["quantities"]:
            continue
        labels = list(f["values"])
        if own.get(name) not in (None, ""):
            v = num(own[name]) if f["bins"] else None
            out[name] = (labels[sum(v >= b for b in f["bins"])] if v is not None else str(own[name]), False)
            continue
        hit = [k for k, words in f["values"].items()
               if any(re.search(rf"(?<!\w)(?<!not )(?<!non-){re.escape(w)}(?![\w-])", c, re.I) for w in words)]
        if len(hit) == 1:
            out[name] = (hit[0], True)
    return out


def shown_factors(kb, m):
    return "; ".join(f"{k}: {v}" + (" (from condition)" if inferred else "") for k, (v, inferred) in factor_values(kb, m).items())


def split_factor(kb, metrics):
    """The factor that separates these numbers in a plot or table: one declared for this very quantity first, then the
    one stated for most values; it must take at least two values here. None = nothing to separate."""
    best, vals = None, [factor_values(kb, m) for m in metrics]
    for name, f in kb.factors().items():
        got = [v[name][0] for v in vals if name in v]
        if len(set(got)) >= 2 and (best is None or (bool(f["quantities"]), len(got)) > best[0]):
            best = ((bool(f["quantities"]), len(got)), name)
    return best[1] if best else None


def level_of(kb, m, factor):
    return factor_values(kb, m).get(factor, (plots.UNSTATED, 0))[0] if factor else ""


def levels_of(kb, factor):
    return list(kb.factors()[factor]["values"]) if factor else []


def material_tag(kb, text):
    nm = norm(text)
    tags = sorted(as_list((kb.domain.get("tags") or {}).get("materials")), key=lambda t: -len(norm(t)))
    return next((t for t in tags if len(norm(t)) > 2 and norm(t) in nm), None)


def metric_solution(kb, r, m):
    """Which solution a number belongs to: its `element`, else the elements performing its `function`, else a material
    tag in its `sample`, else the only element or the only material tag of the card. '?' = cannot be told."""
    if m.get("element") and elem(r, m["element"]):
        return variant(kb, elem(r, m["element"]))
    f = fn_of(r, m["function"]) if m.get("function") else {}
    vs = sorted({variant(kb, elem(r, x)) for x in as_list(f.get("performed_by")) if elem(r, x)})
    if vs:
        return " + ".join(vs)
    tag = material_tag(kb, m.get("sample") or "")
    if tag:
        return tag
    els = [e for e in as_list(r.get("elements")) if isinstance(e, dict)]
    if len(els) == 1:
        return variant(kb, els[0])
    mats = set(as_list((kb.domain.get("tags") or {}).get("materials"))) & set(as_list(r.get("topics")))
    return mats.pop() if len(mats) == 1 and not els else "?"


def plot_value(kb, m):
    """(number, None) or (None, reason) — why a metric cannot be drawn."""
    unit, v = kb.quantities().get(m.get("quantity")), num(m.get("value"))
    if v is None:
        return None, f"value '{m.get('value')}' is not a single number"
    if m.get("unit") != unit:
        return None, f"unit {m.get('unit')} ≠ {unit}"
    return v, None


def strip_rows(kb, recs, pairs):
    """[(paper, metric)] -> rows for plots.strip, [(paper, reason)] of what could not be drawn, the separating factor."""
    rows, skipped, factor = [], [], split_factor(kb, [m for _, m in pairs])
    for rid, m in pairs:
        v, why = plot_value(kb, m)
        if why:
            skipped.append((rid, why))
        else:
            rows.append({"solution": metric_solution(kb, recs[rid], m), "value": v, "level": level_of(kb, m, factor), "paper": rid,
                         "measured": (m.get("value_type") or "measured") == "measured"})
    return rows, skipped, factor


def pair_samples(kb, r, x, y):
    """Points (x, y) of one card, only from the SAME sample and never across different values of a comparison factor.
    Metrics are matched by `sample`. Without it a pair is accepted only when the card has exactly one measured value of
    each quantity, in total or for one set of factor values (marked as assumed); anything else is reported, never
    guessed. Returns (points, reason or None)."""
    ms = [m for m in as_list(r.get("metrics")) if isinstance(m, dict) and (m.get("value_type") or "measured") == "measured"
          and m.get("quantity") in (x, y) and plot_value(kb, m)[0] is not None]
    X, Y = ([m for m in ms if m["quantity"] == q] for q in (x, y))
    if not X or not Y:
        return [], None
    fv = lambda m: {k: v[0] for k, v in factor_values(kb, m).items()}
    shared = {k for k, f in kb.factors().items() if not f["quantities"] or {x, y} <= f["quantities"]}   # factors that apply to both
    by = defaultdict(lambda: ([], []))
    for i, side in enumerate((X, Y)):
        for m in side:
            if m.get("sample"):
                by[norm(m["sample"])][i].append(m)
    groups = [(a, b, False) for a, b in by.values() if a and b]
    if not groups and not any(m.get("sample") for m in X + Y):     # older cards: one value of each per set of factor values
        keyed = [defaultdict(list), defaultdict(list)]
        for i, side in enumerate((X, Y)):
            for m in side:
                keyed[i][tuple(sorted((k, v) for k, v in fv(m).items() if k in shared))].append(m)
        groups = [(keyed[0][k], keyed[1][k], True) for k in sorted(set(keyed[0]) & set(keyed[1])) if k and len(keyed[0][k]) == len(keyed[1][k]) == 1]
    if not groups:
        if len(X) > 1 or len(Y) > 1:
            return [], f"{len(X)} × {len(Y)} values, no common `sample` — which belong together is unknown"
        if X[0].get("sample") and Y[0].get("sample"):
            return [], "measured on different samples"
        groups = [(X, Y, True)]
    pts, why = [], None
    for a, b, assumed in groups:
        cells, clash = defaultdict(lambda: ([], [], [False])), None
        for mx in a:
            for my in b:
                fx, fy = fv(mx), fv(my)
                bad = next((k for k in fx if k in fy and fx[k] != fy[k]), None)
                if bad:
                    clash = f"{bad} differs: {x} at '{fx[bad]}', {y} at '{fy[bad]}'"
                    continue
                c = cells[tuple(sorted({**fx, **fy}.items()))]
                c[0].append(mx) if not any(m is mx for m in c[0]) else None
                c[1].append(my) if not any(m is my for m in c[1]) else None
                c[2][0] |= any((k in fx) != (k in fy) for k in shared)     # stated for one of the two only
        why = why or (clash if not cells else None)
        for key, (va, vb, half) in cells.items():
            sol = next((v for v in (metric_solution(kb, r, m) for m in va + vb) if v != "?"), "?")
            pts.append({"x": median(num(m["value"]) for m in va), "y": median(num(m["value"]) for m in vb), "paper": r["id"],
                        "sample": next((m["sample"] for m in va + vb if m.get("sample")), ""), "solution": sol,
                        "factors": "; ".join(f"{k}: {v}" for k, v in key), "assumed": assumed or half[0],
                        "pages": ", ".join(dict.fromkeys(str(m["page"]) for m in va + vb if m.get("page")))})
    return pts, why


def map_section(kb, recs, x, y):
    qty, pts, skipped = kb.quantities(), [], []
    for rid, r in sorted(recs.items()):
        p, why = pair_samples(kb, r, x, y)
        pts += p
        if why:
            skipped.append((rid, why))
    if not pts and not skipped:
        return []
    out = [f"## {y} vs {x}", ""]
    if len(pts) >= 2:
        lab = lambda q: f"{str(q).replace('_', ' ')} ({qty.get(q)})"
        pic = draw(kb, f"plot_map_{slug(x)}_vs_{slug(y)}.png", plots.prop_map, f"{y.replace('_', ' ')} vs {x.replace('_', ' ')}".capitalize(),
                   lab(x), lab(y), pts, logx=kb.is_log(x), logy=kb.is_log(y), tx=kb.target(x), ty=kb.target(y))
        out += [f"![[{pic}]]", ""] if pic else []
    if pts:
        out += [full_table("Every sample", ["paper", "sample", "solution", f"{x} ({qty.get(x)})", f"{y} ({qty.get(y)})", "factors", "pairing", "page"],
                           [[f"[[{p['paper']}]]", p["sample"], p["solution"], f"{p['x']:g}", f"{p['y']:g}", p["factors"],
                             "assumed" if p["assumed"] else "same sample", p["pages"]] for p in pts])]
    if skipped:
        out += ["**Not drawn** — a common `sample` (and matching `factors`) is needed on these metrics:", "", mdtable(["paper", "reason"], [[f"[[{a}]]", b] for a, b in skipped])]
    return out


# ----------------------------------------------------------------------------- Obsidian notes
def write_note(path: Path, body: str):
    """Write a generated note; text below MARK in the old version (the user's notes) is preserved."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tail = "\n## 📝 My notes\n\n"
    if path.exists():
        old = path.read_text()
        if MARK in old:
            tail = old.split(MARK, 1)[1]
    path.write_text(body.rstrip() + "\n\n" + MARK + tail)


def L(kind, name):
    """Wiki link to a hub note, e.g. L('Topic', 'PDMS') -> [[Topic - PDMS|PDMS]]. Catch-all values ('other', 'none')
    stay plain text: a hub that collects everything unrelated would only add noise to the graph view."""
    if not name:
        return ""
    if str(name).strip().lower() in CATCH_ALL:
        return str(name)
    return f"[[{kind} - {slug(name)}|{name}]]"


# ----------------------------------------------------------------------------- hub pages as documents
FOLD_ROWS = 8   # longer tables go into a collapsed callout under the summary


def fold(title, text, collapsed=True):
    """Obsidian callout that hides a long table until clicked."""
    body = "\n".join("> " + x if x else ">" for x in text.rstrip().split("\n"))
    return f"> [!note]{'-' if collapsed else '+'} {title}\n{body}\n"


def full_table(title, head, rows):
    t = mdtable(head, rows)
    return fold(f"{title} ({len(rows)})", t) if len(rows) > FOLD_ROWS else t


def drop_empty(head, rows, keep):
    """Remove columns that are empty in every row, except the ones named in `keep`."""
    idx = [i for i, h in enumerate(head) if h in keep or any(cell(r[i]) for r in rows)]
    return [head[i] for i in idx], [[r[i] for i in idx] for r in rows]


def digest(recs, ids):
    """A few template sentences about a set of papers (written by the script, no model tokens):
    how many, which groups and years, at which level they were tested, which lines of work continue each other."""
    ids = sorted(i for i in set(ids) if i in recs)
    if not ids:
        return []
    years = sorted(int(recs[i]["year"]) for i in ids if recs[i].get("year"))
    labs = Counter(recs[i]["lab"] for i in ids if recs[i].get("lab"))
    high = sum(recs[i].get("relevance") == "high" for i in ids)
    s = (f"**{len(ids)} paper(s)**" + (f" from {len(labs)} group(s)" if labs else "")
         + (f", {years[0]}–{years[-1]}" if len(set(years)) > 1 else (f", {years[0]}" if years else ""))
         + (f"; {high} of high relevance" if high else "") + ".")
    top = [f"{L('Lab', k)} ({v})" for k, v in labs.most_common(3) if v > 1]
    if top:
        s += " Most papers: " + ", ".join(top) + "."
    out = [s]
    lv = Counter(t.get("level") for i in ids for t in as_list(recs[i].get("tests")) if isinstance(t, dict) and t.get("level"))
    ty = Counter(t.get("type") for i in ids for t in as_list(recs[i].get("tests")) if isinstance(t, dict) and t.get("type"))
    if lv:
        out.append("Tests: " + " · ".join(f"{k} {v}" for k, v in lv.most_common())
                   + (" — by type: " + ", ".join(f"{k} {v}" for k, v in ty.most_common(5)) if ty else "") + ".")
    else:
        out.append("No tests recorded on these cards (brief cards carry none).")
    chains = [f"[[{x['id']}]] → [[{i}]]" for i in ids for x in as_list(recs[i].get("builds_on"))
              if isinstance(x, dict) and x.get("id") in ids]
    if chains:
        out.append("Continues earlier work in this set: " + ", ".join(chains[:6]) + (" …" if len(chains) > 6 else "") + ".")
    return out


def key_numbers(kb, recs, ids, quantities=None, pairs=None):
    """Per quantity: n, minimum, median, maximum (with paper and page) over measured values; bounds, datasheet and
    cited values are counted apart because they are not the same kind of evidence. `pairs` = [(id, metric)] overrides."""
    qty = kb.quantities()
    if pairs is None:
        pairs = [(i, m) for i in ids for m in as_list(recs[i].get("metrics")) if isinstance(m, dict)]
    P, other = defaultdict(list), defaultdict(Counter)
    for i, m in pairs:
        q = m.get("quantity")
        if not q or (quantities and q not in quantities) or qty.get(q) == "text" or str(q).lower() in CATCH_ALL:
            continue
        v = num(m.get("value"))
        if v is None or m.get("unit") != qty.get(q):
            continue
        vt = m.get("value_type") or "measured"
        if vt == "measured":
            P[q].append((v, i, m.get("page")))
        else:
            other[q][vt] += 1
    rows = []
    for q in sorted(set(P) | set(other), key=lambda x: -len(P.get(x, []))):
        xs = sorted(P.get(q, []))
        ref = lambda x: f"{x[0]:g} ([[{x[1]}]] {x[2] or ''})".replace(" )", ")")
        rows.append([L("Quantity", q), qty.get(q), len({x[1] for x in xs}), ref(xs[0]) if xs else "",
                     f"{xs[len(xs) // 2][0]:g}" if xs else "", ref(xs[-1]) if xs else "",
                     ", ".join(f"{k} {v}" for k, v in other[q].items())])
    if not rows:
        return ""
    return mdtable(["quantity", "unit", "papers", "min", "median", "max", "not measured here"], rows)


def element_cells(kb, r, e):
    """Every element field that can be a column, as shown in a table."""
    p = e.get("preparation")
    if isinstance(p, dict) and p.get("key"):
        prep = "**" + L("Prep", p.get("method")) + "** (key) — " + cell(p.get("parameters"))
    else:
        prep = cell(p.get("method") if isinstance(p, dict) else p)
    fns = [f for f in as_list(r.get("functions")) if isinstance(f, dict) and e.get("id") in as_list(f.get("performed_by"))]
    keys = {f.get("id") for f in fns} | {f.get("function") for f in fns}
    nums = [f"{m.get('quantity')} {m.get('value')} {m.get('unit') or ''} ({m.get('page') or ''})".replace(" ()", "")
            for m in as_list(r.get("metrics")) if isinstance(m, dict) and m.get("function") in keys - {None}]
    return {"principle": e.get("principle"), "material": e.get("material"), "geometry": e.get("geometry"),
            "preparation": prep, "props": e.get("props"), "note": e.get("note"),
            "functions": ", ".join(L("Function", f.get("function")) for f in fns), "numbers": "; ".join(nums)}


def parts_section(kb, recs, xs, roles):
    """Summary, solutions, key numbers, gaps and the element table for a set of parts [(paper id, element)]."""
    ids = sorted({rid for rid, _ in xs})
    cols = element_columns(kb, roles)
    head = ["paper", "year", "element"] + [ELEMENT_HEAD.get(c, c) for c in cols] + ["page"]
    rows = [[f"[[{rid}]]", recs[rid].get("year"), e.get("name"),
             *[element_cells(kb, recs[rid], e).get(c, e.get(c)) for c in cols], e.get("page")]
            for rid, e in sorted(xs, key=lambda x: (-(recs[x[0]].get("year") or 0), x[0]))]
    head2, rows2 = drop_empty(head, rows, {"paper", "year", "element", "page"})
    var = Counter(variant(kb, e) for _, e in xs)
    eids = {(rid, e.get("id")) for rid, e in xs}
    fkeys = {(rid, k) for rid, e in xs for f in as_list(recs[rid].get("functions"))
             if isinstance(f, dict) and e.get("id") in as_list(f.get("performed_by")) for k in (f.get("id"), f.get("function")) if k}
    pairs = [(rid, m) for rid in ids for m in as_list(recs[rid].get("metrics")) if isinstance(m, dict) and (rid, m.get("function")) in fkeys]
    tested = Counter(t.get("type") or "?" for rid in ids for t in as_list(recs[rid].get("tests"))
                     if isinstance(t, dict) and (rid, t.get("target")) in eids)
    out = digest(recs, ids) + [""]
    shared = [(k, v) for k, v in var.most_common() if v > 1 and k not in roles]
    single = sum(v == 1 for k, v in var.items() if k not in roles)
    if shared or single:
        out += ["**Solutions:** " + ", ".join(f"{k} ({v})" for k, v in shared)
                + (("; " if shared else "") + f"{single} part(s) with a principle of their own (see the table)" if single else ""), ""]
    if tested:
        out += ["**Tested directly:** " + ", ".join(f"{k} {v}" for k, v in tested.most_common()), ""]
    nums = key_numbers(kb, recs, ids, pairs=pairs)
    if nums:
        out += ["## Key numbers", "Values tied to the functions these parts perform (`metrics → function` on the cards).", "", nums]
    empty = [h for h in head[3:-1] if h not in head2 and h != "numbers"]
    gaps = [f"not reported by any paper: {', '.join(empty)}"] if empty else []
    if not tested:
        gaps.append("no test targets these parts directly")
    if not pairs:
        gaps.append("no numbers tied to them yet (`function:` on the metrics)")
    if gaps:
        out += ["**Gaps:** " + "; ".join(gaps) + ".", ""]
    return out + [full_table("Every element", head2, rows2)]


def function_results(kb, recs):
    """Numbers tied to a function (`metrics → function`), labelled with the solution variant of the elements that
    perform it: {function: {quantity: [row]}}; also tables/function_results.csv (long format, ready for plots)."""
    out, flat = defaultdict(lambda: defaultdict(list)), []
    for rid, r in sorted(recs.items()):
        for m in as_list(r.get("metrics")):
            if not isinstance(m, dict) or not m.get("function") or not m.get("quantity"):
                continue
            f = fn_of(r, m["function"])
            if not f.get("function"):
                continue
            row = {"function": f["function"], "quantity": m["quantity"], "variant": metric_solution(kb, r, m), "paper": rid,
                   "year": r.get("year"), "value": m.get("value"), "unit": m.get("unit"),
                   "value_type": m.get("value_type") or "measured",
                   "sample": m.get("sample"), "factors": shown_factors(kb, m), "metric": m, "n": m.get("n"), "sd": m.get("sd"),
                   "condition": m.get("condition"), "page": m.get("page")}
            out[f["function"]][m["quantity"]].append(row)
            flat.append(row)
    write_csv(kb.tab / "function_results.csv", [{k: v for k, v in x.items() if k != "metric"} for x in flat])
    return out


def result_rows(kb, fn, q, R, picture=True):
    """One quantity of one function: a row per solution variant (and value of the separating factor), best first, and the strip plot."""
    qty = kb.quantities()
    low = q in set(as_list(kb.domain.get("lower_is_better")))
    ok = lambda x: num(x["value"]) is not None and x["unit"] == qty.get(q)
    factor, by = split_factor(kb, [x["metric"] for x in R]), defaultdict(list)
    lev = lambda x: level_of(kb, x["metric"], factor)
    for x in R:
        by[(x["variant"], lev(x))].append(x)
    pts = [{"solution": x["variant"], "value": num(x["value"]), "level": lev(x), "paper": x["paper"],
            "measured": x["value_type"] == "measured"} for x in R if ok(x)]
    ref, order = plots.rank(pts, levels_of(kb, factor), low)
    order += [v for v in dict.fromkeys(x["variant"] for x in R) if v not in order]
    rows = []
    for v, st in sorted(by, key=lambda k: (order.index(k[0]), k[1] != ref, k[1])):
        xs = by[(v, st)]
        m = sorted(num(x["value"]) for x in xs if ok(x) and x["value_type"] == "measured")
        rows.append([v, *([st] if factor else []), " ".join(f"[[{p}]]" for p in sorted({x["paper"] for x in xs})), len(m), f"{median(m):g}" if m else "",
                     f"{m[0]:g}" if m else "", f"{m[-1]:g}" if m else "",
                     ", ".join(f"{k} {c}" for k, c in Counter(x["value_type"] for x in xs if x["value_type"] != "measured").items())])
    out = [("Lower is better" if low else "Higher first (list the quantity in `domain.yaml → lower_is_better` if lower is better)")
           + (f"; ordered within {factor}: {ref}" if factor else "") + f"; unit {qty.get(q, '?')}; statistics over measured values only.", "",
           mdtable(["solution", *([factor] if factor else []), "papers", "measured", "median", "min", "max", "other values"], rows)]
    pic = picture and draw(kb, f"plot_result_{slug(fn)}_{slug(q)}.png", plots.strip, f"{fn}: {q.replace('_', ' ')} by solution",
                           f"{q.replace('_', ' ')} ({qty.get(q)})", pts, factor, levels_of(kb, factor), low=low, log=kb.is_log(q), target=kb.target(q))
    return out + ([f"![[{pic}]]"] if pic else []) + [""]


def result_section(kb, D, fn):
    if not D:
        return []
    out = ["## Results by solution"]
    for q, R in sorted(D.items()):
        out += [f"### {L('Quantity', q)}", *result_rows(kb, fn, q, R)]
    return out


ELEMENT_HEAD = {"preparation": "made by", "props": "properties"}
DEFAULT_ELEMENT_COLUMNS = ["principle", "material", "geometry", "preparation", "props"]


def element_columns(kb, roles):
    """Columns for elements of these roles: `domain.yaml → element_columns` per role, else its `default`, else all of
    DEFAULT_ELEMENT_COLUMNS. Columns that stay empty in every row are dropped afterwards."""
    cfg = kb.domain.get("element_columns") or {}
    out = []
    for role in roles or [None]:
        for c in as_list(cfg.get(role) or cfg.get("default") or DEFAULT_ELEMENT_COLUMNS):
            if c not in out:
                out.append(c)
    return out


def mermaid(r):
    els = [e for e in as_list(r.get("elements")) if isinstance(e, dict) and e.get("id")]
    if not els:
        return ""
    sid = {e["id"]: f"e{i}" for i, e in enumerate(els)}

    def lab(s):
        return str(s).replace('"', "'").replace("\n", " ")[:80]

    out = ["```mermaid", "graph TD"]
    for e in els:
        mat = f"<br/><i>{lab(e['material'])}</i>" if e.get("material") and norm(e["material"]) not in norm(e.get("name")) else ""
        shape = ("([", "])") if e.get("kind") == "functional" else ("[", "]")
        out.append(f'  {sid[e["id"]]}{shape[0]}"{lab(e.get("name"))}{mat}"{shape[1]}')
    for e in els:
        if e.get("parent") in sid:
            out.append(f'  {sid[e["parent"]]} -.- {sid[e["id"]]}')
    for l in as_list(r.get("links")):
        if isinstance(l, dict) and l.get("a") in sid and l.get("b") in sid:
            out.append(f'  {sid[l["a"]]} ---|"{lab(l.get("method") or l.get("class"))}"| {sid[l["b"]]}')
    ents = {}
    for it in as_list(r.get("interactions")):
        if isinstance(it, dict) and it.get("entity"):
            n = ents.setdefault(it["entity"], f"x{len(ents)}")
            src = sid.get(it.get("element"))
            if src:
                out.append(f'  {src} -.->|"{lab(it.get("type") or "")}"| {n}')
    for name, n in ents.items():
        out.append(f'  {n}(("{lab(name)}"))')
    out.append("```")
    return "\n".join(out)


def paper_note(kb, r, rel_by):
    rid = r["id"]
    fp = fig_path(kb, rid)
    auth = as_list(r.get("authors"))
    a_txt = ", ".join(auth[:6]) + (" et al." if len(auth) > 6 else "")
    doi = str(r.get("doi") or "")
    tags = [slug(t).replace(" ", "-") for t in as_list(r.get("topics"))]
    fm = {"id": rid, "year": r.get("year"), "journal": r.get("journal"), "category": r.get("category"),
          "object_type": r.get("object_type"), "status": r.get("status"), "relevance": r.get("relevance"), "tags": tags}
    s = ["---", yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip(), "---",
         f"# {r.get('title') or rid}", ""]
    if fp.exists():
        s += [f"![[{fp.name}|600]]", ""]
    s += [f"**Authors:** {a_txt}  ",
          f"**Journal:** {L('Journal', r.get('journal'))} ({r.get('year')})" + (f" · [doi:{doi}](https://doi.org/{doi})" if doi.startswith("10.") else ""),
          f"**Lab:** {L('Lab', r.get('lab'))}  " if r.get("lab") else "",
          f"**Category:** {L('Category', r.get('category'))} · **Object:** {L('Object', r.get('object_type'))} · "
          f"**Status:** {r.get('status')} · **Relevance:** {r.get('relevance')}",
          "**Topics:** " + ", ".join(L("Topic", t) for t in as_list(r.get("topics"))), ""]
    if r.get("file"):
        s += [f"PDF: `{r['file']}`", ""]
    s += ["## Summary", str(r.get("summary") or ""), ""]
    fo = r.get("focus")
    if fo:
        s += ["## Focus", (", ".join(as_list(fo.get("axes"))) + " — " if isinstance(fo, dict) and fo.get("axes") else "")
              + (fo.get("text", "") if isinstance(fo, dict) else str(fo)), ""]
    if r.get("use_for"):
        s += [f"**Use for:** {r['use_for']}", ""]
    if r.get("key_findings"):
        s += ["## Key findings", *[f"- {x}" for x in as_list(r["key_findings"])], ""]
    if r.get("elements"):
        ob = r.get("object") or {}
        s += ["## Object deconstruction"]
        if ob:
            s += [f"**{ob.get('name', '')}** — {ob.get('purpose', '')}" + (f" (scale: {ob['scale']})" if ob.get("scale") else ""), ""]
        els = [e for e in as_list(r["elements"]) if isinstance(e, dict)]
        cols = element_columns(kb, [e.get("role") for e in els])
        head = ["id", "element", "role", "kind"] + [ELEMENT_HEAD.get(c, c) for c in cols] + ["page"]
        rows = [[e.get("id"), e.get("name"), L("Element", e.get("role")), e.get("kind"),
                 *[element_cells(kb, r, e).get(c, e.get(c)) for c in cols], e.get("page")] for e in els]
        s += [mermaid(r), "", "### Elements", mdtable(*drop_empty(head, rows, {"id", "element", "role", "page"}))]
        if r.get("functions"):
            s += ["### Functions", mdtable(["function", "performed by", "metric", "outcome", "page"],
                                           [[L("Function", f.get("function")), ", ".join(ename(r, x) for x in as_list(f.get("performed_by"))),
                                             f.get("metric"), f.get("outcome"), f.get("page")] for f in as_list(r["functions"]) if isinstance(f, dict)])]
        if r.get("links"):
            s += ["### Links between elements", mdtable(["between", "class", "method", "transmits", "outcome", "numbers", "page"],
                                                         [[f"{ename(r, l.get('a'))} — {ename(r, l.get('b'))}", l.get("class"),
                                                           L("Link", l.get("method")), l.get("transmits"), l.get("outcome"),
                                                           l.get("numbers"), l.get("page")] for l in as_list(r["links"]) if isinstance(l, dict)])]
        if r.get("interactions"):
            s += ["### Interactions with the environment", mdtable(["element", "with", "type", "requirement", "result", "page"],
                                                                   [[ename(r, i.get("element")), L("Environment", i.get("entity")), i.get("type"),
                                                                     i.get("requirement"), i.get("result"), i.get("page")]
                                                                    for i in as_list(r["interactions"]) if isinstance(i, dict)])]
    if r.get("tests"):
        s += ["## Tests performed", mdtable(["level", "type", "test", "target", "method", "conditions", "result", "page"],
                                            [[t.get("level"), t.get("type"), t.get("name"), t.get("target"), t.get("method"),
                                              t.get("conditions"), t.get("result"), t.get("page")] for t in as_list(r["tests"]) if isinstance(t, dict)])]
    if r.get("metrics"):
        s += ["## Metrics", mdtable(["quantity", "value", "unit", "condition", "page"],
                                    [[L("Quantity", m.get("quantity")), m.get("value"), m.get("unit"),
                                      (m.get("condition") or "") + (" (read from figure)" if m.get("from_figure") else ""), m.get("page")]
                                     for m in as_list(r["metrics"]) if isinstance(m, dict)])]
    for p in as_list(r.get("protocols")):
        if isinstance(p, dict):
            s += [f"## Protocol — {p.get('name')} ({L('Protocols', p.get('quantity'))})"]
            for k in ("measures", "reference_state", "sample", "preparation", "environment", "instrument", "procedure",
                      "analysis", "result", "pitfalls", "missing", "our_setup", "pages"):
                if p.get(k):
                    v = p[k]
                    s += [f"**{k.replace('_', ' ')}:**"] + ([f"1. {x}" for x in v] if isinstance(v, list) else [str(v)]) + [""]
    if r.get("design_rules"):
        s += ["## Design rules", mdtable(["variable", "range", "effect", "page"],
                                         [[L("Design rule", d.get("variable")), d.get("range"), d.get("effect"), d.get("page")]
                                          for d in as_list(r["design_rules"]) if isinstance(d, dict)])]
    if r.get("process_window"):
        s += ["## Process window", mdtable(["parameter", "window", "failure outside", "page"],
                                           [[d.get("parameter"), d.get("window"), d.get("failure"), d.get("page")]
                                            for d in as_list(r["process_window"]) if isinstance(d, dict)])]
        if r.get("lab_compat"):
            s += [f"**Lab compatibility:** {r['lab_compat']}", ""]
    if isinstance(r.get("review_map"), dict):
        s += ["## Review map"] + [f"**{k}:** {cell(v)}" for k, v in r["review_map"].items()] + [""]
    if isinstance(r.get("transfer"), dict):
        s += ["## What transfers to my project"] + [f"**{k}:** {cell(v)}" for k, v in r["transfer"].items()] + [""]
    if isinstance(r.get("bio"), dict):
        s += ["## Biology"] + [f"**{k}:** {cell(v)}" for k, v in r["bio"].items()] + [""]
    if r.get("limitations"):
        s += ["## Limitations", *[f"- {x}" for x in as_list(r["limitations"])], ""]
    rel = rel_by.get(rid) or []
    if rel:
        s += ["## Related papers", *[f"- [[{o}]] — {t}" + (f": {n}" if n else "") for o, t, n in rel], ""]
    return "\n".join(x for x in s if x is not None)


def papers_table(recs, ids):
    return full_table("All papers", ["paper", "year", "category", "relevance", "summary"],
                      [[f"[[{i}]]", recs[i].get("year"), recs[i].get("category"), recs[i].get("relevance"), recs[i].get("summary")]
                       for i in sorted(ids, key=lambda x: (-(recs[x].get("year") or 0), x))])


def elem(r, eid):
    return next((e for e in as_list(r.get("elements")) if isinstance(e, dict) and e.get("id") == eid), {})


def fn_of(r, key):
    """Function item of a card by its id (F1) or its name; a metric's `function` may use either."""
    return next((f for f in as_list(r.get("functions")) if isinstance(f, dict) and key in (f.get("id"), f.get("function"))), {})


def variant(kb, e):
    """Solution variant of an element: explicit `principle`, else a material tag of domain.yaml found in `material`,
    else the first word of the material, else its role."""
    if e.get("principle"):
        return str(e["principle"])
    mat = str(e.get("material") or "")
    if mat:
        if material_tag(kb, mat):
            return material_tag(kb, mat)
        return re.split(r"[\s,;/(]+", mat.strip())[0][:24] or "?"
    return str(e.get("role") or "?")


def build_notes(kb, recs, T, journals):
    N = kb.notes
    rel_by = defaultdict(list)
    for x in T["relations"]:
        rel_by[x["a"]].append((x["b"], x["type"], x["note"]))
        rel_by[x["b"]].append((x["a"], x["type"], x["note"]))
    for rid, r in recs.items():
        write_note(N / "papers" / f"{rid}.md", paper_note(kb, r, rel_by))
    hubs = defaultdict(lambda: defaultdict(set))   # kind -> name -> {ids}
    for rid, r in recs.items():
        for t in as_list(r.get("topics")):
            hubs["Topic"][t].add(rid)
        for k, kind in (("category", "Category"), ("lab", "Lab"), ("journal", "Journal"), ("object_type", "Object")):
            if r.get(k):
                hubs[kind][r[k]].add(rid)
    qty = kb.quantities()
    for kind, names in hubs.items():
        for name, ids in names.items():
            body = [f"# {kind}: {name}", "", *digest(recs, ids), ""]
            if kind == "Journal":
                j = next((x for x in journals if norm(x["journal"]) == norm(name)), None)
                if j:
                    body += [mdtable(["status", "publisher", "APC (USD)", "OpenAlex 2-yr mean citedness", "h-index", "SJR quartile", "IF"],
                                     [[j["status"], j["publisher"], j["apc_usd"], j["openalex_2yr_mean_citedness"],
                                       j["openalex_h_index"], j["sjr_quartile"], j["impact_factor"]]]), ""]
            nums = key_numbers(kb, recs, ids)
            if nums:
                body += ["## Key numbers", "Measured values reported by these papers. Conditions differ — open a quantity before comparing.", "", nums]
            body += ["## Papers", papers_table(recs, ids)]
            write_note(N / "hubs" / kind.lower() / f"{kind} - {slug(name)}.md", "\n".join(body))
    # deconstruction hubs: element role, link method, environment entity, key preparation method, function
    el_by, ln_by, env_by, prep_by, fn_by = (defaultdict(list) for _ in range(5))
    for rid, r in recs.items():
        for e in as_list(r.get("elements")):
            if not isinstance(e, dict):
                continue
            if e.get("role"):
                el_by[e["role"]].append((rid, e))
            p = e.get("preparation")
            if isinstance(p, dict) and p.get("key") and p.get("method"):
                prep_by[p["method"]].append((rid, e, p))
        for l in as_list(r.get("links")):
            if isinstance(l, dict) and (l.get("method") or l.get("class")):
                ln_by[l.get("method") or l.get("class")].append((rid, l))
        for it in as_list(r.get("interactions")):
            if isinstance(it, dict) and it.get("entity"):
                env_by[it["entity"]].append((rid, it))
        for f in as_list(r.get("functions")):
            if isinstance(f, dict) and f.get("function"):
                fn_by[f["function"]].append((rid, f))
    for role, xs in el_by.items():
        write_note(N / "hubs" / "element" / f"Element - {slug(role)}.md", "\n".join(
            [f"# Element role: {role}", "", f"How {len(xs)} element(s) in {len({x[0] for x in xs})} paper(s) implement this role.", ""]
            + parts_section(kb, recs, xs, [role])))
    for meth, xs in ln_by.items():
        oc = Counter(l.get("outcome") or "not stated" for _, l in xs)
        cls = Counter(l.get("class") for _, l in xs).most_common(1)[0][0]
        write_note(N / "hubs" / "link" / f"Link - {slug(meth)}.md", "\n".join([
            f"# Link method: {meth}", "", f"Class: **{cls}** · used {len(xs)}× · outcomes: " + ", ".join(f"{k} {v}" for k, v in oc.items()), "",
            *digest(recs, [x[0] for x in xs]), "",
            full_table("Every joint", ["paper", "joins", "materials", "transmits", "preparation", "outcome", "numbers", "page"],
                    [[f"[[{rid}]]", f"{ename(recs[rid], l.get('a'))} — {ename(recs[rid], l.get('b'))}",
                      " / ".join(str(next((e.get("material") for e in as_list(recs[rid].get("elements")) if isinstance(e, dict) and e.get("id") == k), "") or "")
                                 for k in (l.get("a"), l.get("b"))),
                      l.get("transmits"), l.get("preparation"), l.get("outcome"), l.get("numbers"), l.get("page")]
                     for rid, l in sorted(xs, key=lambda x: x[0])])]))
    for ent, xs in env_by.items():
        write_note(N / "hubs" / "environment" / f"Environment - {slug(ent)}.md", "\n".join([
            f"# Environment: {ent}", "", "What devices/materials in the base do with it, what is required and what was measured.", "",
            *digest(recs, [x[0] for x in xs]), "",
            full_table("Every interaction", ["paper", "element", "type", "requirement", "tested", "result", "page"],
                    [[f"[[{rid}]]", ename(recs[rid], it.get("element")), it.get("type"), it.get("requirement"),
                      it.get("tested"), it.get("result"), it.get("page")] for rid, it in sorted(xs, key=lambda x: x[0])])]))
    for meth, xs in prep_by.items():
        pw = [(rid, w) for rid in {x[0] for x in xs} for w in as_list(recs[rid].get("process_window")) if isinstance(w, dict)]
        write_note(N / "hubs" / "preparation" / f"Prep - {slug(meth)}.md", "\n".join([
            f"# Key preparation method: {meth}", "", "Only preparations marked `key: true` (non-obvious or the focus of the authors).", "",
            *digest(recs, [x[0] for x in xs]), "",
            full_table("Every preparation", ["paper", "element", "material", "parameters", "steps", "page"],
                    [[f"[[{rid}]]", e.get("name"), e.get("material"), p.get("parameters"), len(as_list(p.get("steps"))), p.get("page")]
                     for rid, e, p in sorted(xs, key=lambda x: x[0])]),
            "## Process windows reported by these papers",
            mdtable(["paper", "parameter", "window", "failure outside", "page"],
                    [[f"[[{rid}]]", w.get("parameter"), w.get("window"), w.get("failure"), w.get("page")] for rid, w in pw])]))
    results = function_results(kb, recs)
    for fn, xs in fn_by.items():
        var = Counter(variant(kb, elem(recs[rid], x)) for rid, f in xs for x in as_list(f.get("performed_by")))
        write_note(N / "hubs" / "function" / f"Function - {slug(fn)}.md", "\n".join([
            f"# Function: {fn}", "", *digest(recs, [x[0] for x in xs]), "",
            "**Solutions:** " + ", ".join(f"{k} ({v})" for k, v in var.most_common()), "",
            *result_section(kb, results.get(fn, {}), fn),
            full_table("Every paper", ["paper", "solution (element)", "role", "material", "metric", "page"],
                                            [[f"[[{rid}]]", ", ".join(ename(recs[rid], x) for x in as_list(f.get("performed_by"))),
                                              ", ".join(str(next((e.get("role") for e in as_list(recs[rid].get("elements")) if isinstance(e, dict) and e.get("id") == x), "")) for x in as_list(f.get("performed_by"))),
                                              ", ".join(str(next((e.get("material") for e in as_list(recs[rid].get("elements")) if isinstance(e, dict) and e.get("id") == x), "")) for x in as_list(f.get("performed_by"))),
                                              f.get("metric"), f.get("page")] for rid, f in sorted(xs, key=lambda x: x[0])])]))
    # morphological table: function × solution variant (principle / material class) → papers
    if fn_by:
        cells = defaultdict(lambda: defaultdict(set))   # function -> variant -> {ids}
        for fn, xs in fn_by.items():
            for rid, f in xs:
                for x in as_list(f.get("performed_by")):
                    cells[fn][variant(kb, elem(recs[rid], x))].add(rid)
        vcount = Counter(v for fn in cells for v, ids in cells[fn].items() for _ in ids)
        cols = [v for v, _ in vcount.most_common(14)]
        fns = sorted(cells, key=lambda f: -sum(len(i) for i in cells[f].values()))
        rows = []
        for fn in fns:
            row = [L("Function", fn)]
            for v in cols:
                ids = sorted(cells[fn].get(v, []))
                row.append(" ".join(f"[[{i}]]" for i in ids) if len(ids) <= 3 else f"**{len(ids)}** papers")
            other = [f"{v} ({len(i)})" for v, i in cells[fn].items() if v not in cols]
            rows.append(row + [", ".join(other)])
        # outcome per paper; two items of one paper for the same pair: the worse one counts
        severity, seen = {o: i for i, o in enumerate(("fails", "partial", "works", "not tested", plots.UNSTATED))}, {}
        for fn, xs in fn_by.items():
            for rid, f in xs:
                o = f.get("outcome") if f.get("outcome") in OUTCOMES else plots.UNSTATED
                for v in {variant(kb, elem(recs[rid], x)) for x in as_list(f.get("performed_by"))}:
                    seen[(fn, v, rid)] = min(o, seen.get((fn, v, rid), o), key=severity.get)
        tried = defaultdict(lambda: defaultdict(Counter))
        for (fn, v, _), o in seen.items():
            tried[fn][v][o] += 1
        heat = draw(kb, "plot_function_solution.png", plots.outcomes, "What was tried for each function, and did it work",
                    [(fn, sorted(tried[fn].items(), key=lambda x: (-sum(x[1].values()), x[0]))) for fn in fns if tried[fn]])
        write_note(N / "Function x solution.md", "\n".join([
            "# Function × solution (morphological table)", "",
            "Rows: what the objects must do. Columns: solution variants — the element's `principle` if given, otherwise the material "
            "class recognised from the tags of `domain.yaml`, otherwise the first word of the material. Cells: papers. "
            "The picture shows only combinations that exist, with their outcome. An **empty cell** in the table means that no paper in the base "
            "reports the combination: it may be a gap, or it may make no sense (glass does not conduct electrons).", ""]
            + ([f"![[{heat}]]", ""] if heat else []) + [mdtable(["function"] + cols + ["other variants"], rows)]))
    # interfaces: which parts are joined to which, by what, and did it hold (aggregated over all papers)
    pairs_role, pairs_var = defaultdict(list), defaultdict(list)
    for rid, r in recs.items():
        for l in as_list(r.get("links")):
            if not isinstance(l, dict):
                continue
            a, b = elem(r, l.get("a")), elem(r, l.get("b"))
            ra, rb = sorted([str(a.get("role") or "?"), str(b.get("role") or "?")])
            pairs_role[(ra, rb)].append((rid, l))
            va, vb = sorted([variant(kb, a), variant(kb, b)])
            pairs_var[(va, vb)].append((rid, l))
    if pairs_role:
        def summary(xs):
            m = Counter(str(l.get("method") or l.get("class")) for _, l in xs)
            o = Counter(str(l.get("outcome") or "not stated") for _, l in xs)
            return (", ".join(f"{L('Link', k)} ({v})" for k, v in m.most_common()),
                    ", ".join(f"{k} {v}" for k, v in o.most_common()),
                    " ".join(f"[[{i}]]" for i in sorted({x[0] for x in xs})))
        cellmap = {}
        for (a, b), xs in pairs_role.items():
            if {a.lower(), b.lower()} & (CATCH_ALL | {"?"}):
                continue
            pick = lambda k: Counter(str(l[k]) for _, l in xs if l.get(k) and str(l[k]).lower() not in CATCH_ALL).most_common(1)
            name = (pick("method") or pick("class") or [("method not recorded", 0)])[0][0]
            cellmap[(a, b)] = (name, Counter(l.get("outcome") if l.get("outcome") in OUTCOMES else plots.UNSTATED for _, l in xs))
        smap = draw(kb, "plot_structure_map.png", plots.joints, "What is joined to what, how, and does it hold", cellmap)
        write_note(N / "Interfaces.md", "\n".join([
            "# Interfaces — what is joined to what, and how", "",
            "Aggregated over all papers: every link between two elements. By role (which parts meet) and by material / principle "
            "(which materials meet). Open a link method for the per-paper details, preparation and numbers.", ""]
            + ([f"![[{smap}]]", ""] if smap else [])
            + ["## By element role", mdtable(["element A", "element B", "links", "methods (count)", "outcomes", "papers"],
                                             [[L("Element", a), L("Element", b), len(xs), *summary(xs)]
                                              for (a, b), xs in sorted(pairs_role.items(), key=lambda x: -len(x[1]))]),
               "## By material / principle", mdtable(["A", "B", "links", "methods (count)", "outcomes", "papers"],
                                                     [[a, b, len(xs), *summary(xs)]
                                                      for (a, b), xs in sorted(pairs_var.items(), key=lambda x: -len(x[1]))])]))
    # quantities: plot + table; protocols per quantity
    met_by = defaultdict(list)
    for rid, r in recs.items():
        for m in as_list(r.get("metrics")):
            if isinstance(m, dict) and m.get("quantity"):
                met_by[m["quantity"]].append((rid, m))
    for q, xs in met_by.items():
        body = [f"# Quantity: {q}", "", f"Unit in this base: **{qty.get(q, '?')}**", "", *digest(recs, [x[0] for x in xs]), ""]
        nums = key_numbers(kb, recs, [], pairs=xs)
        if nums:
            body += ["## Key numbers", nums]
        nocond = sorted({rid for rid, m in xs if not m.get("condition")})
        if nocond:
            body += [f"Values without a condition (hard to compare): " + " ".join(f"[[{i}]]" for i in nocond), ""]
        skipped = []
        if qty.get(q, "text") != "text":
            pts, skipped, factor = strip_rows(kb, recs, xs)
            pic = draw(kb, f"plot_metric_{slug(q)}.png", plots.strip, f"{q.replace('_', ' ')} by solution".capitalize(),
                       f"{q.replace('_', ' ')} ({qty[q]})", pts, factor, levels_of(kb, factor), low=q in as_list(kb.domain.get("lower_is_better")),
                       log=kb.is_log(q), target=kb.target(q))
            body += [f"![[{pic}]]", ""] if pic else []
        by_fn = [(fn, R) for fn, D in results.items() for qq, R in D.items() if qq == q]
        for fn, R in by_fn:
            body += [f"## By solution — {L('Function', fn)}", *result_rows(kb, fn, q, R, picture=False)]
        body += [full_table("Every value", ["paper", "year", "solution", "sample", "value", "unit", "type", "factors", "condition", "page"],
                            [[f"[[{rid}]]", recs[rid].get("year"), metric_solution(kb, recs[rid], m), m.get("sample"),
                              m.get("value"), m.get("unit"), m.get("value_type") or "", shown_factors(kb, m),
                              (m.get("condition") or "") + (" (from figure)" if m.get("from_figure") else ""), m.get("page")]
                             for rid, m in sorted(xs, key=lambda x: -(recs[x[0]].get("year") or 0))])]
        if skipped:
            body += ["## Not plotted", mdtable(["paper", "reason"], [[f"[[{a}]]", b] for a, b in skipped])]
        write_note(N / "hubs" / "quantity" / f"Quantity - {slug(q)}.md", "\n".join(body))
    pr_by = defaultdict(list)
    for rid, r in recs.items():
        for p in as_list(r.get("protocols")):
            if isinstance(p, dict) and p.get("quantity"):
                pr_by[p["quantity"]].append((rid, p))
    checklists = kb.domain.get("protocol_checklists") or {}
    for q in set(pr_by) | set(checklists):
        xs = pr_by.get(q, [])
        body = [f"# Protocols: {q}", "", "## What our own protocol must fix (checklist)",
                *[f"- [ ] {c}" for c in as_list(checklists.get(q))], "",
                "## Comparison", mdtable(["paper", "name", "measures", "reference state", "sample", "environment", "instrument", "result", "pitfalls"],
                                         [[f"[[{rid}]]", p.get("name"), p.get("measures"), p.get("reference_state"), p.get("sample"),
                                           p.get("environment"), p.get("instrument"), p.get("result"), p.get("pitfalls")] for rid, p in xs])]
        write_note(N / "hubs" / "protocols" / f"Protocols - {slug(q)}.md", "\n".join(body))
    # design rules, process windows, review map
    dr = defaultdict(list)
    for rid, r in recs.items():
        for d in as_list(r.get("design_rules")):
            if isinstance(d, dict) and d.get("variable"):
                dr[d["variable"]].append((rid, d))
    for v, xs in dr.items():
        write_note(N / "hubs" / "design_rule" / f"Design rule - {slug(v)}.md", "\n".join([
            f"# Design rule: {v}", "", *digest(recs, [x[0] for x in xs]), "",
            full_table("Every paper", ["paper", "range studied", "effect", "page"],
                                              [[f"[[{rid}]]", d.get("range"), d.get("effect"), d.get("page")] for rid, d in xs])]))
    write_note(N / "Design rules.md", "\n".join(["# Design rules", "", mdtable(["variable", "papers"],
               [[L("Design rule", v), " ".join(f"[[{rid}]]" for rid, _ in xs)] for v, xs in sorted(dr.items())])]))
    write_note(N / "Process windows.md", "\n".join(["# Process windows", "", mdtable(["paper", "parameter", "window", "failure outside", "page"],
               [[f"[[{rid}]]", w.get("parameter"), w.get("window"), w.get("failure"), w.get("page")]
                for rid, r in sorted(recs.items()) for w in as_list(r.get("process_window")) if isinstance(w, dict)])]))
    rv = [(rid, r["review_map"]) for rid, r in sorted(recs.items()) if isinstance(r.get("review_map"), dict)]
    write_note(N / "Review map.md", "\n".join(["# Review map", ""] + [
        f"## [[{rid}]]\n" + "\n".join(f"**{k}:** {cell(v)}" for k, v in m.items()) + "\n" for rid, m in rv]))
    maps = [ln for pair in as_list(kb.domain.get("plot_pairs")) if isinstance(pair, list) and len(pair) == 2
            for ln in map_section(kb, recs, *pair)]
    write_note(N / "Property map.md", "\n".join(["# Property maps", "",
               "One mark per **sample**: both values come from the same specimen (`sample`), never across different values of a comparison factor (`factors`). "
               "Hollow marks: the card has one value of each quantity but no `sample`, or a factor is stated for one of the two only, so the pairing is an assumption. "
               "Colour: solution. Pairs: `domain.yaml → plot_pairs`; the shaded zone: `project.yaml → targets`.", ""]
               + (maps or ["_No paper reports both quantities of a pair yet._"])))
    build_journal_note(kb, recs, journals)
    build_anatomy(kb, recs)
    H, syns = hub_evidence(recs), load_syntheses(kb)
    link_syntheses(kb, recs, H, syns)
    build_index(kb, recs, T, hubs, el_by, ln_by, env_by, prep_by, met_by, pr_by, synthesis_lines(H, syns))


def build_journal_note(kb, recs, journals):
    recent = int(kb.project.get("recent_years", 3))
    s = ["# Journals", "",
         f"{len(journals)} journals · {len(recs)} papers. Status and rank from OpenAlex (2-year mean citedness ≈ impact-factor-like; "
         "h-index of the journal). SJR quartile / impact factor only if you put `journal_ranks.csv` or a Scimago export into the knowledge base folder.",
         "", "Focus of the papers comes from three sources: **auto** = category / object type on the card; **folder** = folder of the PDF; "
         "**keywords** = `project.yaml → focus_keywords`.", ""]
    s += ["## All journals", mdtable(["journal", "papers", "high rel.", f"last {recent} y", "years", "status", "APC USD",
                                      "2-yr citedness", "h", "SJR Q", "IF", "focus (auto)", "focus (folder)", "focus (keywords)"],
                                     [[L("Journal", j["journal"]), j["n_papers"], j["high_relevance"], j["recent"], j["years"], j["status"],
                                       j["apc_usd"], j["openalex_2yr_mean_citedness"], j["openalex_h_index"], j["sjr_quartile"],
                                       j["impact_factor"], j["focus_auto"], j["focus_folder"], j["focus_keywords"]] for j in journals])]
    cand = [j for j in journals if (j["high_relevance"] or j["recent"]) and "preprint" not in j["status"] and j["journal"] != "(unknown)"]
    cand.sort(key=lambda j: (-j["high_relevance"], -j["recent"], -(float(j["openalex_2yr_mean_citedness"] or 0))))
    s += ["", "## Where to submit — shortlist",
          f"Journals that published **high-relevance** papers of this base or papers from the last {recent} years. "
          "Frequency reflects how *you* collected papers, not the whole market; read it as 'where my topic already appears'.", "",
          mdtable(["journal", "high rel.", "recent", "status", "APC USD", "2-yr citedness", "SJR Q", "main focus"],
                  [[L("Journal", j["journal"]), j["high_relevance"], j["recent"], j["status"], j["apc_usd"],
                    j["openalex_2yr_mean_citedness"], j["sjr_quartile"], j["focus_auto"].split(",")[0]] for j in cand[:20]])]
    retr = [j for j in journals if j["retracted_papers"]]
    if retr:
        s += ["", "## ⚠ Retracted papers in the base", *[f"- {j['retracted_papers']} ({j['journal']})" for j in retr]]
    write_note(kb.notes / "Journals.md", "\n".join(s))


def build_index(kb, recs, T, hubs, el_by, ln_by, env_by, prep_by, met_by, pr_by, syn_lines=()):
    st = Counter(r.get("status") for r in recs.values())
    s = [f"# {kb.project.get('title') or 'Knowledge base'}", "",
         str(kb.project.get("question") or ""), "",
         f"**{len(recs)} papers** · verified {st.get('verified', 0)} · brief {st.get('brief', 0)} · "
         f"{len(T.get('tests', []))} tests · {len(T.get('metrics', []))} numbers · {len(T.get('protocols', []))} protocols", "",
         *syn_lines,
         "## Overviews", "- [[Interfaces]] · [[Function x solution]] · [[Property map]] · [[Journals]] · [[Design rules]] · [[Process windows]] · [[Review map]]", ""]
    for title, kind, d in (("Categories", "Category", hubs.get("Category", {})), ("Object types", "Object", hubs.get("Object", {})),
                           ("Topics", "Topic", hubs.get("Topic", {})), ("Labs", "Lab", hubs.get("Lab", {}))):
        if d:
            s += [f"## {title}", " · ".join(f"{L(kind, k)} ({len(v)})" for k, v in sorted(d.items(), key=lambda x: (-len(x[1]), str(x[0])))), ""]
    for title, kind, d in (("Element roles", "Element", el_by), ("Link methods", "Link", ln_by), ("Environment", "Environment", env_by),
                           ("Key preparation methods", "Prep", prep_by), ("Quantities", "Quantity", met_by), ("Protocols", "Protocols", pr_by)):
        if d:
            s += [f"## {title}", " · ".join(f"{L(kind, k)} ({len(v)})" for k, v in sorted(d.items(), key=lambda x: (-len(x[1]), str(x[0])))), ""]
    s += ["## All papers", mdtable(["paper", "year", "journal", "category", "status", "relevance", "summary"],
                                   [[f"[[{rid}]]", r.get("year"), r.get("journal"), r.get("category"), r.get("status"),
                                     r.get("relevance"), r.get("summary")] for rid, r in sorted(recs.items(), key=lambda x: (-(x[1].get("year") or 0), x[0]))])]
    write_note(kb.notes / "Index.md", "\n".join(s))


# ----------------------------------------------------------------------------- anatomy: the object as a graph of parts
# `domain.yaml → anatomy` describes the studied object once: its parts (nodes), which part acts on which (edges) and
# optional names for solution variants. Build then writes notes/anatomy/: an overview page and three folders whose
# pages link to each other the way the object is built — parts ↔ parts, part → solutions → papers, method → parts.
# File names are short (`short:`), so the Obsidian graph stays readable; the full name is the page title.
ANATOMY_DIRS = {"node": "1 Parts", "solution": "2 Solutions", "method": "3 Methods"}


def anatomy_cfg(kb):
    a = kb.domain.get("anatomy") or {}
    nodes = []
    for n in as_list(a.get("nodes")):
        if isinstance(n, dict) and n.get("id"):
            nodes.append({**n, "short": str(n.get("short") or n.get("title") or n["id"])[:30]})
    return nodes, [tuple(e) for e in as_list(a.get("edges")) if isinstance(e, list) and len(e) == 2], a.get("solutions") or {}


def anatomy_names(nodes, sols, methods):
    """Short file names, unique across the three layers (Obsidian links by file name). sols = {key: label}."""
    used, out = {}, {}
    for layer, items in (("node", [(n["id"], n["short"]) for n in nodes]), ("solution", sols.items()), ("method", [(m, m) for m in methods])):
        for k, label in items:
            base = slug(label)
            name = base if base.lower() not in used else f"{base} ({layer})"
            if base.lower() in used:
                print(f"anatomy: '{base}' is used by a {used[base.lower()]} and a {layer} — the {layer} page is '{name}'")
            used.setdefault(base.lower(), layer)
            out[(layer, k)] = name
    return out


def build_anatomy(kb, recs):
    nodes, edges, sol_cfg = anatomy_cfg(kb)
    if not nodes:
        return False
    A = kb.notes / "anatomy"
    for p in A.rglob("*.md") if A.exists() else []:   # drop generated pages of renamed parts, unless the user wrote notes in them
        t = p.read_text()
        if MARK in t and not t.split(MARK, 1)[1].replace("## 📝 My notes", "").strip():
            p.unlink()
    requested = {str(x) for x in as_list(kb.project.get("focus_requested"))}
    ids_of = {n["id"]: set() for n in nodes}
    parts_of = {n["id"]: [] for n in nodes}
    sols = defaultdict(lambda: {"nodes": set(), "papers": set()})
    for rid, r in recs.items():
        topics = set(as_list(r.get("topics")))
        fn_names = {f.get("function") for f in as_list(r.get("functions")) if isinstance(f, dict)}
        for n in nodes:
            roles = set(as_list(n.get("roles")))
            els = [e for e in as_list(r.get("elements")) if isinstance(e, dict) and e.get("role") in roles]
            parts_of[n["id"]] += [(rid, e) for e in els]
            if els or topics & set(as_list(n.get("topics"))) or fn_names & set(as_list(n.get("functions"))):
                ids_of[n["id"]].add(rid)
            for e in els:   # a solution = the variant of a part (principle / material class), unless it is just the role
                v = variant(kb, e)
                if v != e.get("role"):
                    sols[v]["nodes"].add(n["id"])
                    sols[v]["papers"].add(rid)
        for t in topics:   # tags listed under anatomy.solutions are solutions too (classification facets)
            c = sol_cfg.get(t)
            if isinstance(c, dict):
                sols[t]["nodes"] |= set(as_list(c.get("nodes")))
                sols[t]["papers"].add(rid)
    # a principle written once as free text is a description, not a solution: keep variants shared by ≥ 2 papers
    sols = {k: v for k, v in sols.items() if v["papers"] and (k in sol_cfg or len(v["papers"]) >= 2)}
    tests_by = defaultdict(lambda: {"papers": set(), "nodes": Counter(), "levels": Counter()})
    role_node = {role: n["id"] for n in nodes for role in as_list(n.get("roles"))}
    for rid, r in recs.items():
        for t in as_list(r.get("tests")):
            if isinstance(t, dict) and t.get("type") and str(t["type"]).lower() not in CATCH_ALL:
                m = tests_by[t["type"]]
                m["papers"].add(rid)
                m["levels"][t.get("level") or "?"] += 1
                nid = role_node.get(elem(r, t.get("target")).get("role"))
                if nid:
                    m["nodes"][nid] += 1
    label = lambda k: (sol_cfg.get(k) or {}).get("short") if isinstance(sol_cfg.get(k), dict) else None
    names = anatomy_names(nodes, {k: label(k) or str(k)[:30] for k in sols}, list(tests_by))
    lk = lambda layer, k: f"[[{names[(layer, k)]}]]"
    title = {n["id"]: n.get("title") or n["short"] for n in nodes}
    nb = defaultdict(set)
    for a, b in edges:
        nb[a].add(b)
        nb[b].add(a)
    for n in nodes:
        nid = n["id"]
        mine = sorted((k for k, v in sols.items() if nid in v["nodes"]), key=lambda k: -len(sols[k]["papers"]))
        body = [f"# {title[nid]}", "", ("★ asked for by the user" if nid in requested else "◆ suggested from the papers") + f" · part of [[Anatomy]]", ""]
        if n.get("about"):
            body += [str(n["about"]), ""]
        if n.get("focus"):
            body += ["**What to look at:** " + "; ".join(as_list(n["focus"])) + ".", ""]
        if nb[nid]:
            body += ["**Connected parts:** " + " · ".join(lk("node", x) for x in sorted(nb[nid]) if ("node", x) in names), ""]
        if mine:
            body += ["**Solutions:** " + " · ".join(f"{lk('solution', k)} ({len(sols[k]['papers'])})" for k in mine), ""]
        meth = [(k, m["nodes"][nid]) for k, m in tests_by.items() if m["nodes"][nid]]
        if meth:
            body += ["**Tested by:** " + " · ".join(f"{lk('method', k)} ({c})" for k, c in sorted(meth, key=lambda x: -x[1])), ""]
        ids = sorted(ids_of[nid])
        if parts_of[nid]:
            body += parts_section(kb, recs, parts_of[nid], as_list(n.get("roles")))
        else:
            body += digest(recs, ids) + [""]
        nums = key_numbers(kb, recs, ids, quantities=set(as_list(n.get("quantities")))) if n.get("quantities") else ""
        if nums:
            body += ["## Numbers of this part (all papers that touch it)", nums]
        if ids:
            body += ["## Papers", papers_table(recs, ids)]
        write_note(A / ANATOMY_DIRS["node"] / f"{names[('node', nid)]}.md", "\n".join(body))
    for k, v in sols.items():
        ids = sorted(v["papers"])
        quant = {q for nid in v["nodes"] for n in nodes if n["id"] == nid for q in as_list(n.get("quantities"))}
        co = Counter(o for o, w in sols.items() if o != k for i in ids if i in w["papers"])
        body = [f"# {label(k) + ' — ' if label(k) else ''}{k}", "", "Solution for: " + " · ".join(lk("node", x) for x in sorted(v["nodes"]) if ("node", x) in names), "",
                *digest(recs, ids), ""]
        if co:
            body += ["**Used together with:** " + " · ".join(f"{lk('solution', o)} ({c})" for o, c in co.most_common(8)), ""]
        nums = key_numbers(kb, recs, ids, quantities=quant) if quant else ""
        if nums:
            body += ["## Numbers reported by these papers", "Not all of them describe this solution alone — open the paper before comparing.", "", nums]
        body += ["## Papers", papers_table(recs, ids)]
        write_note(A / ANATOMY_DIRS["solution"] / f"{names[('solution', k)]}.md", "\n".join(body))
    for k, m in tests_by.items():
        ids = sorted(m["papers"])
        body = [f"# Method: {k}", "", "Tests of this type on the cards (`tests → type`).", "",
                "**Parts tested:** " + (" · ".join(f"{lk('node', x)} ({c})" for x, c in m["nodes"].most_common() if ("node", x) in names) or "none linked"),
                "", "**Levels:** " + ", ".join(f"{a} {b}" for a, b in m["levels"].most_common()), "",
                *digest(recs, ids), "",
                full_table("Every test", ["paper", "test", "target", "method", "result", "page"],
                           [[f"[[{rid}]]", t.get("name"), ename(recs[rid], t.get("target")), t.get("method"), t.get("result"), t.get("page")]
                            for rid in ids for t in as_list(recs[rid].get("tests")) if isinstance(t, dict) and t.get("type") == k])]
        write_note(A / ANATOMY_DIRS["method"] / f"{names[('method', k)]}.md", "\n".join(body))
    sid = {n["id"]: f"n{i}" for i, n in enumerate(nodes)}
    chart = ["```mermaid", "graph LR"] + [f'  {sid[n["id"]]}["{"★" if n["id"] in requested else "◆"} {title[n["id"]]}"]' for n in nodes]
    chart += [f"  {sid[a]} --- {sid[b]}" for a, b in edges if a in sid and b in sid] + ["```"]
    rows = [["★" if n["id"] in requested else "◆", lk("node", n["id"]), len(ids_of[n["id"]]),
             ", ".join(f"{names[('solution', k)]} ({len(sols[k]['papers'])})" for k in
                       sorted((k for k, v in sols.items() if n["id"] in v["nodes"]), key=lambda k: -len(sols[k]["papers"]))[:4]),
             "; ".join(as_list(n.get("focus")))] for n in nodes]
    write_note(A / "Anatomy.md", "\n".join([
        f"# Anatomy — {(kb.domain.get('anatomy') or {}).get('object') or kb.project.get('title') or 'the studied object'}", "",
        "The object taken apart into its parts, how they connect, which solutions the papers use for each part and how the "
        "parts are tested. ★ = part you asked to focus on (`project.yaml → focus_requested`); ◆ = part suggested from the papers. "
        "Parts and connections are defined in `domain.yaml → anatomy`.", "", *chart, "",
        mdtable(["", "part", "papers", "main solutions", "what to look at"], rows),
        "## Methods", " · ".join(f"{lk('method', k)} ({len(m['papers'])})" for k, m in sorted(tests_by.items(), key=lambda x: -len(x[1]["papers"]))), "",
        "Graph view: run `kb.py graph` once to colour parts, solutions, methods and papers and to hide the navigation pages."]))
    return True


def cmd_graph(kb):
    """Colour groups + filter for Obsidian's graph view: parts / solutions / methods / papers, navigation pages hidden.
    Writes <vault>/.obsidian/graph.json (vault = nearest folder up from the base that has .obsidian, else the base)."""
    vault = next((p for p in [kb.dir, *kb.dir.parents] if (p / ".obsidian").is_dir()), kb.dir)
    rel = lambda p: str(p.relative_to(vault)).replace("\\", "/") if p != vault else ""
    A, P = kb.notes / "anatomy", kb.notes / "papers"
    q = lambda p: f'path:"{rel(p)}"'
    groups = [(A / ANATOMY_DIRS["node"], 0xE8590C), (A / ANATOMY_DIRS["solution"], 0xF59F00),
              (A / ANATOMY_DIRS["method"], 0x9C36B5), (P, 0x1C7ED6)]
    gp = vault / ".obsidian" / "graph.json"
    cfg = json.loads(gp.read_text()) if gp.exists() else {}
    if gp.exists():
        shutil.copy(gp, gp.with_suffix(".json.bak"))
    show = [q(p) for p, _ in groups if p.exists()]
    cfg.update({"search": " OR ".join(show), "showTags": False, "showAttachments": False, "hideUnresolved": True,
                "colorGroups": [{"query": q(p), "color": {"a": 1, "rgb": c}} for p, c in groups if p.exists()]})
    gp.parent.mkdir(parents=True, exist_ok=True)
    gp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    had = gp.with_suffix(".json.bak").exists()
    print(f"wrote {gp}" + (" (previous version: graph.json.bak)" if had else "") + ". Groups: parts orange, solutions yellow, methods purple, papers blue."
          + ("" if A.exists() else " No anatomy layer yet — add domain.yaml → anatomy and run build; only papers are shown now.")
          + " Reopen the graph view in Obsidian to see it.")


# ----------------------------------------------------------------------------- syntheses: hub pages → written answers
# A hub page is one of three levels: a LIST (topic, lab, journal… — cards only carry a tag there), a COMPARISON
# (element / link / quantity… — cards carry outcomes, numbers, conditions) and, on top of a comparison, a SYNTHESIS:
# a written answer to one question in analysis/*.md (frontmatter `type: synthesis`). See references/synthesis.md.
INDEX_KINDS = {"Topic", "Category", "Lab", "Journal", "Object"}
JUDGED = {"works", "partial", "fails"}


def hub_evidence(recs):
    """Every hub note → kind, papers, records, records with a judgement (outcome / result / props / effect), records with numbers."""
    H = {}
    hasnum = lambda x: bool(re.search(r"\d", str(x or "")))

    def add(kind, name, rid, judged=False, number=False):
        note = f"{kind} - {slug(name)}"
        h = H.setdefault(note, {"note": note, "kind": kind, "papers": set(), "records": 0, "judged": 0, "numbers": 0})
        h["papers"].add(rid)
        h["records"] += 1
        h["judged"] += bool(judged)
        h["numbers"] += bool(number)

    for rid, r in recs.items():
        for t in as_list(r.get("topics")):
            add("Topic", t, rid)
        for k, kind in (("category", "Category"), ("lab", "Lab"), ("journal", "Journal"), ("object_type", "Object")):
            if r.get(k):
                add(kind, r[k], rid)
        for e in as_list(r.get("elements")):
            if not isinstance(e, dict):
                continue
            if e.get("role"):
                add("Element", e["role"], rid, e.get("props"), hasnum(e.get("props")))
            p = e.get("preparation")
            if isinstance(p, dict) and p.get("key") and p.get("method"):
                add("Prep", p["method"], rid, p.get("parameters"), hasnum(p.get("parameters")))
        for l in as_list(r.get("links")):
            if isinstance(l, dict) and (l.get("method") or l.get("class")):
                add("Link", l.get("method") or l.get("class"), rid, l.get("outcome") in JUDGED, bool(l.get("numbers")))
        for it in as_list(r.get("interactions")):
            if isinstance(it, dict) and it.get("entity"):
                add("Environment", it["entity"], rid, it.get("result"), hasnum(it.get("result")))
        for f in as_list(r.get("functions")):
            if isinstance(f, dict) and f.get("function"):
                add("Function", f["function"], rid, f.get("metric"), hasnum(f.get("metric")))
        for m in as_list(r.get("metrics")):
            if isinstance(m, dict) and m.get("quantity"):
                add("Quantity", m["quantity"], rid, m.get("condition"), True)   # a value without its condition is not comparable
        for p in as_list(r.get("protocols")):
            if isinstance(p, dict) and p.get("quantity"):
                add("Protocols", p["quantity"], rid, p.get("result"), hasnum(p.get("result")))
        for d in as_list(r.get("design_rules")):
            if isinstance(d, dict) and d.get("variable"):
                add("Design rule", d["variable"], rid, d.get("effect"), hasnum(d.get("range")))
    return H


def load_syntheses(kb):
    """Written syntheses: analysis/**/*.md whose YAML frontmatter has `type: synthesis` and `hubs: [<hub note>, …]`."""
    out = []
    for f in sorted((kb.dir / "analysis").glob("**/*.md")):
        t = f.read_text(errors="ignore")
        if not t.startswith("---"):
            continue
        try:
            fm = yaml.safe_load(t.split("---", 2)[1]) or {}
        except (yaml.YAMLError, IndexError) as e:
            print(f"SKIP {f.name}: frontmatter — {str(e).splitlines()[0]}")
            continue
        if not isinstance(fm, dict) or fm.get("type") != "synthesis":
            continue
        h1 = re.search(r"^# (.+)$", t, re.M)
        out.append({"stem": f.stem, "title": h1.group(1).strip() if h1 else f.stem, "question": fm.get("question") or "",
                    "date": str(fm.get("date") or ""), "hubs": [str(h) for h in as_list(fm.get("hubs") or fm.get("hub"))],
                    "papers": {str(p) for p in as_list(fm.get("papers"))}})
    return out


def min_papers(kb):
    return int((kb.project.get("synthesis") or {}).get("min_papers", 4))


def is_candidate(kb, h):
    catch_all = h["note"].split(" - ", 1)[1].lower() in {"other", "none", "unknown", "not-reported"}
    return h["kind"] not in INDEX_KINDS and not catch_all and len(h["papers"]) >= min_papers(kb) and h["judged"] >= 2


def link_syntheses(kb, recs, H, syns):
    """Put a banner under the title of each hub note: its synthesis (and whether papers were added since), or a hint
    that the hub has enough evidence for one."""
    paths = {p.stem: p for p in kb.notes.rglob("*.md")}
    by_hub = defaultdict(list)
    for s in syns:
        for h in s["hubs"]:
            by_hub[h].append(s)
            if h not in paths:
                print(f"synthesis {s['stem']}: hub '{h}' not found among the notes (spelling? e.g. 'Link - silane')")
    for note, p in paths.items():
        h = H.get(note)
        lines = []
        for s in by_hub.get(note, []):
            new = sorted(h["papers"] - s["papers"]) if h else []
            lines.append(f"> [!summary] Synthesis: [[{s['stem']}|{s['title']}]]" + (f" — *{s['question']}*" if s["question"] else "")
                         + f" ({s['date']}, {len(s['papers'])} papers)")
            if new and s["papers"]:
                lines.append(f"> ⚠ {len(new)} paper(s) added to this hub since: " + " ".join(f"[[{i}]]" for i in new[:10]) + (" …" if len(new) > 10 else ""))
        if not lines and h and is_candidate(kb, h):
            lines.append(f"> [!tip] {len(h['papers'])} papers, {h['judged']} records with an outcome, result or condition, {h['numbers']} with numbers — "
                         f"enough for a written synthesis. Ask Claude a question about it, e.g. *\"write a synthesis for {note}: …?\"*")
        if lines:
            t = p.read_text().split("\n", 1)
            p.write_text(t[0] + "\n\n" + "\n".join(lines) + "\n" + (t[1] if len(t) > 1 else ""))


def synthesis_lines(H, syns):
    if not syns:
        return []
    rows = []
    for s in syns:
        new = set().union(*[H[h]["papers"] for h in s["hubs"] if h in H]) - s["papers"] if s["papers"] else set()
        rows.append([f"[[{s['stem']}|{s['title']}]]", s["question"], s["date"], " · ".join(f"[[{h}]]" for h in s["hubs"]),
                     len(s["papers"]), f"⚠ {len(new)} new paper(s)" if new else "up to date"])
    return ["## Syntheses — written answers", mdtable(["synthesis", "question", "date", "hubs", "papers", "status"], rows), ""]


def cmd_candidates(kb):
    recs = kb.records()
    H, syns = hub_evidence(recs), load_syntheses(kb)
    covered = defaultdict(list)
    for s in syns:
        for h in s["hubs"]:
            covered[h].append(s)
    rows = []
    for note, h in H.items():
        if not is_candidate(kb, h):
            continue
        high = sum(recs[i].get("relevance") == "high" for i in h["papers"])
        st = "none"
        if covered.get(note):
            new = h["papers"] - set().union(*[s["papers"] for s in covered[note]])
            st = f"{len(new)} new paper(s) since" if new else "up to date"
        rows.append({"hub": note, "kind": h["kind"], "papers": len(h["papers"]), "high_relevance": high,
                     "records": h["records"], "judged": h["judged"], "numbers": h["numbers"], "synthesis": st})
    rows.sort(key=lambda x: (x["synthesis"] == "up to date", -x["high_relevance"], -(x["judged"] + x["numbers"]), -x["papers"]))
    write_csv(kb.tab / "synthesis_candidates.csv", rows)
    print(mdtable(["#", "hub", "papers", "high rel.", "records", "judged", "numbers", "synthesis"],
                  [[i + 1, x["hub"], x["papers"], x["high_relevance"], x["records"], x["judged"], x["numbers"], x["synthesis"]]
                   for i, x in enumerate(rows)]))
    lists = sum(h["kind"] in INDEX_KINDS for h in H.values())
    print(f"{len(rows)} hub(s) with ≥ {min_papers(kb)} papers and ≥ 2 judged records. {lists} list hubs (topics, labs, journals…) "
          "are not candidates: they hold tags only. Propose at most 3 to the user, as questions tied to their project; "
          "write nothing without an answer (references/synthesis.md).")


def cmd_build(kb):
    recs = kb.records()
    T = build_tables(kb, recs)
    jp = kb.tab / "journals.csv"
    journals = journal_table(kb, recs, fetch=False) if recs else []
    if journals:
        write_csv(jp, journals)
    build_xlsx(kb, T, journals)
    build_notes(kb, recs, T, journals)
    drop_stale_plots(kb)
    if not plots.pyplot():
        print("(matplotlib missing — no plots)")
    warn, newv = cmd_check(kb, quiet=True)
    print(f"built {len(recs)} papers → notes/, tables/, knowledge_base.xlsx · check: {len(warn)} warnings, {len(newv)} new terms")


def cmd_triage(kb):
    recs = kb.records()
    rows = []
    for rid, r in recs.items():
        if r.get("status") != "brief":
            continue
        t = kb.text(r.get("sha", ""))
        rows.append({"id": rid, "year": r.get("year"), "journal": r.get("journal"), "category": r.get("category"),
                     "object_type": r.get("object_type"), "relevance": r.get("relevance"),
                     "pages": t.count("=== page ") or "?", "SI": "yes" if r.get("supplementary") else "no",
                     "summary": r.get("summary")})
    order = {"high": 0, "medium": 1, "low": 2}
    rows.sort(key=lambda x: (order.get(x["relevance"], 3), -(x["year"] or 0)))
    write_csv(kb.tab / "triage.csv", rows)
    print(mdtable(["#", "id", "year", "category", "relevance", "pages", "SI", "summary"],
                  [[i + 1, x["id"], x["year"], x["category"], x["relevance"], x["pages"], x["SI"], x["summary"]] for i, x in enumerate(rows)]))
    print(f"{len(rows)} brief card(s). Ask the user which ones to analyse in depth — do not start without an answer.")


def cmd_status(kb):
    recs = kb.records()
    st = Counter(r.get("status") for r in recs.values())
    print(f"{kb.dir}\n{len(recs)} cards: " + ", ".join(f"{k} {v}" for k, v in st.items()))
    print("categories: " + ", ".join(f"{k} {v}" for k, v in Counter(r.get("category") for r in recs.values()).most_common()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--kb")
    ap.add_argument("--domain", default="_template")
    ap.add_argument("--id")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--no-plots", action="store_true")
    a = ap.parse_args()
    if a.cmd == "survey":
        return cmd_survey(a.args)
    if a.cmd == "init":
        if not a.args:
            sys.exit("usage: kb.py init <dir> [--domain NAME]")
        return cmd_init(Path(a.args[0]), a.domain)
    kb = KB(find_kb(a.kb))
    if a.cmd == "ingest":
        cmd_ingest(kb)
    elif a.cmd == "stub":
        for s in a.args:
            cmd_stub(kb, s, a.id)
    elif a.cmd == "peek":
        cmd_peek(kb, a.args[0], a.args[1] if len(a.args) > 1 else "head")
    elif a.cmd == "triage":
        cmd_triage(kb)
    elif a.cmd == "candidates":
        cmd_candidates(kb)
    elif a.cmd == "figures":
        cmd_figures(kb, a.force)
    elif a.cmd == "journals":
        cmd_journals(kb, fetch=not a.offline)
    elif a.cmd == "check":
        warn, _ = cmd_check(kb)
        sys.exit(1 if warn else 0)
    elif a.cmd == "build":
        kb.no_plots = a.no_plots
        cmd_build(kb)
    elif a.cmd == "graph":
        cmd_graph(kb)
    elif a.cmd == "status":
        cmd_status(kb)
    elif a.cmd == "all":
        cmd_ingest(kb); cmd_figures(kb); cmd_build(kb)
    else:
        sys.exit(f"unknown command {a.cmd}\n\n{__doc__}")


if __name__ == "__main__":
    main()
