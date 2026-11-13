#!/usr/bin/env python3
"""
obsidian_export.py — mirror workout plans + body composition into an Obsidian vault as
searchable markdown notes. Obsidian (incl. its "cloud"/Sync vaults) is local-first: we
write into the vault's LOCAL folder and Obsidian Sync/iCloud carries it to the cloud and
other devices. No Obsidian API involved.

Vault path is read from profile/.obsidian_vault (one line). Notes go under:
  <vault>/Fitness/Workouts/<date>-<slug>.md     one note per session
  <vault>/Fitness/Training Log.md               index of all sessions (regenerated)
  <vault>/Fitness/Body Composition.md           weight/bodyfat/lean/muscle (regenerated)

Each new plan is written automatically (build_workout.py calls --html on the file it just
rendered). Backfill converts the existing HTML plans in workouts/.

CLI:
  python3 obsidian_export.py --set-vault "/path/to/vault"
  python3 obsidian_export.py --backfill        # convert every workouts/*.html
  python3 obsidian_export.py --html FILE.html  # export one rendered plan
  python3 obsidian_export.py --spec FILE.json  # export from a spec (cleanest)
  python3 obsidian_export.py --body-comp       # (re)write Body Composition.md
  python3 obsidian_export.py --index           # (re)write Training Log.md
  python3 obsidian_export.py --all             # backfill + body-comp + index
"""

import argparse
import glob
import html as htmllib
import json
import os
import re
import sys
from datetime import date, datetime
from html.parser import HTMLParser

SKILL = os.path.expanduser("~/.claude/skills/fitness-copilot")
VAULT_FILE = os.path.join(SKILL, "profile/.obsidian_vault")
WORKOUTS_HTML = os.path.join(SKILL, "workouts")
SUBDIR = "Fitness/Workouts"
HEALTH = os.path.join(SKILL, "profile/health_metrics.json")


# ---------- vault plumbing ----------

def vault_path():
    if not os.path.exists(VAULT_FILE):
        return None
    p = open(VAULT_FILE).read().rstrip("\r\n")   # keep trailing spaces in folder names
    return p or None


def fitness_dir():
    v = vault_path()
    if not v:
        sys.exit("ERROR: no vault set. Run --set-vault \"/path/to/vault\" first.")
    d = os.path.join(v, "Fitness", "Workouts")
    os.makedirs(d, exist_ok=True)
    return os.path.dirname(d)  # <vault>/Fitness


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def slug_from_html(path):
    return os.path.splitext(os.path.basename(path))[0]


def date_from_slug(slug):
    m = re.match(r"(\d{4}-\d{2}-\d{2})", slug)
    return m.group(1) if m else ""


# ---------- HTML -> markdown (for backfill of already-rendered plans) ----------

class _PlanParser(HTMLParser):
    """Turn a rendered plan page into readable markdown, keying off the template's
    classes (exercise / ex-head / presc / meta / block-note / why) and heading tags."""
    def __init__(self):
        super().__init__()
        self.out = []
        self.stack = []          # class stack for divs
        self.cur_tag = None
        self.buf = []
        self.skip = 0            # >0 while inside style/script/head

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip += 1
            return
        if self.skip:
            return
        cls = dict(attrs).get("class", "")
        if tag in ("h1", "h2", "h3"):
            self._flush()
            self.cur_tag = tag
        elif tag == "li":
            self._flush(); self.cur_tag = "li"
        elif tag == "a":
            self._href = dict(attrs).get("href")
        elif tag == "div":
            self.stack.append(cls)
            if any(c in cls for c in ("exercise", "why", "block-note", "presc", "ex-head", "meta")):
                self._flush(); self.cur_tag = "div:" + cls

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "li") or (tag == "div" and self.cur_tag and self.cur_tag.startswith("div:")):
            self._flush()
        if tag == "div" and self.stack:
            self.stack.pop()
        if tag == "a":
            self._href = None

    def handle_data(self, data):
        if self.skip:
            return
        t = data.strip()
        if not t:
            return
        if getattr(self, "_href", None):
            self.buf.append(f"[{t}]({self._href})")
        else:
            self.buf.append(t)

    def _flush(self):
        if not self.buf:
            self.cur_tag = None
            return
        text = htmllib.unescape(" ".join(self.buf)).strip()
        self.buf = []
        tag, self.cur_tag = self.cur_tag, None
        if not text:
            return
        if tag == "h1":
            self.out.append(f"# {text}\n")
        elif tag == "h2":
            self.out.append(f"\n## {text}\n")
        elif tag == "h3":
            self.out.append(f"\n### {text}\n")
        elif tag == "li":
            self.out.append(f"- {text}")
        elif tag and tag.startswith("div:"):
            cls = tag[4:]
            if "ex-head" in cls:
                self.out.append(f"\n**{text}**")
            elif "presc" in cls:
                self.out.append(f"{text}")
            elif "block-note" in cls or "why" in cls:
                self.out.append(f"\n> {text}\n")
            else:
                self.out.append(text)
        else:
            self.out.append(text)

    def markdown(self):
        self._flush()
        md = "\n".join(self.out)
        return re.sub(r"\n{3,}", "\n\n", md).strip()


def html_to_markdown(path):
    p = _PlanParser()
    p.feed(open(path, encoding="utf-8").read())
    return p.markdown()


# ---------- spec -> markdown (cleanest; used for new plans) ----------

def _context_markdown(c):
    """Render the plan's captured data snapshot (Oura/Withings/injuries/notes/etc.)."""
    if not c:
        return ""
    L = [f"## Context this session was built from", "",
         f"*Your data as of {c.get('as_of','')} — the inputs that shaped this plan.*", ""]
    if c.get("recovery"):
        L.append("**Recovery (Oura):** " + " · ".join(f"{a} {b} ({d})" for a, b, d in c["recovery"]))
    if c.get("body"):
        L.append("**Body comp (Withings):** " + " · ".join(f"{a} {b} ({d})" for a, b, d in c["body"]))
    if c.get("mesocycle"):
        L.append(f"**Periodization:** {c['mesocycle']}")
    inj = c.get("injuries")
    L.append("**Active injuries/illness:** " + ("; ".join(inj) if inj else "none active"))
    if c.get("notes"):
        L.append("\n**What you told me + recent notes (7d):**")
        for n in c["notes"]:
            L.append(f"- {n.get('date','')} {'🚩 ' if n.get('red') else ''}{n.get('text','')}")
    if c.get("recent"):
        L.append("\n**Recent training:**")
        for r in c["recent"]:
            L.append(f"- {r.get('date','')} — {r.get('title','')}")
    L.append("")
    return "\n".join(L)


def spec_to_markdown(spec):
    L = []
    if spec.get("focus"):
        L.append(f"_{spec['focus']}_\n")
    if spec.get("why"):
        L.append(f"> {spec['why']}\n")
    if spec.get("_context"):
        L.append(_context_markdown(spec["_context"]))
    meta = []
    for k in ("duration_min", "location"):
        if spec.get(k):
            meta.append(f"{k.replace('_min',' min').replace('_',' ')}: {spec[k]}")
    if meta:
        L.append(" · ".join(meta) + "\n")
    if spec.get("warmup"):
        L.append("## Warm-up")
        for w in spec["warmup"]:
            L.append(f"- **{w.get('name','')}** — {w.get('detail','')}")
    for b in spec.get("blocks", []):
        L.append(f"\n## {b.get('label','Block')}")
        if b.get("note"):
            L.append(f"> {b['note']}\n")
        for ex in b.get("exercises", []):
            presc = " · ".join(str(x) for x in [
                f"{ex.get('sets')}×{ex.get('reps')}" if ex.get('sets') else None,
                ex.get("load"), (f"rest {ex['rest_sec']}s" if ex.get("rest_sec") else None),
            ] if x)
            L.append(f"\n**{ex.get('name','')}** — {presc}")
            if ex.get("target"):
                L.append(f"- target: {ex['target']}")
            for c in ex.get("cues", []):
                L.append(f"- {c}")
            if ex.get("video"):
                L.append(f"- [demo video]({ex['video']})")
    if spec.get("cooldown"):
        L.append("\n## Cool-down")
        for c in spec["cooldown"]:
            L.append(f"- **{c.get('name','')}** — {c.get('detail','')}")
    if spec.get("core_finisher"):
        y = spec["core_finisher"]
        dur = f" (~{y['duration_min']} min)" if y.get("duration_min") else ""
        L.append(f"\n## Core finisher{dur}")
        if y.get("focus") or y.get("note"):
            L.append("> " + " · ".join(x for x in (y.get("focus"), y.get("note")) if x) + "\n")
        for mv in (y.get("exercises") or y.get("poses") or []):
            L.append(f"- **{mv.get('name','')}** — {mv.get('detail','')}")
    for key, head in (("coaching_cues", "Coaching cues"), ("watch_outs", "Watch-outs")):
        if spec.get(key):
            L.append(f"\n## {head}")
            for c in spec[key]:
                L.append(f"- {c}")
    if spec.get("progression_rule"):
        L.append(f"\n## Progression\n{spec['progression_rule']}")
    return "\n".join(L).strip()


# ---------- note writing ----------

def _tags_for(title, body):
    t = ["workout"]
    low = (title + " " + body).lower()
    for kw, tag in [("core", "core"), ("zone 2", "zone2"), ("hiit", "hiit"),
                    ("fat-loss", "fat-loss"), ("hinge", "lower"), ("squat", "lower"),
                    ("push", "push"), ("pull", "pull"), ("run", "cardio")]:
        if kw in low and tag not in t:
            t.append(tag)
    return t


def write_plan_note(slug, title, body_md, src_html=None):
    fdir = fitness_dir()
    d = date_from_slug(slug)
    tags = _tags_for(title, body_md)
    fm = ["---", f"date: {d}", f'title: "{title}"',
          "tags: [" + ", ".join(tags) + "]", "type: workout-plan", "---", ""]
    header = f"# {title}\n"
    link = f"\n\n---\n*Source: [[{slug}]] · full rendered page: `workouts/{slug}.html`*\n" if src_html else ""
    out = "\n".join(fm) + header + "\n" + body_md + link + "\n"
    path = os.path.join(fdir, "Workouts", f"{slug}.md")
    _write(path, out)
    return path


def title_from_html(path):
    m = re.search(r"<h1[^>]*>(.*?)</h1>", open(path, encoding="utf-8").read(), re.S)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(1)).strip()) if m else slug_from_html(path)


def export_html_file(path):
    slug = slug_from_html(path)
    # prefer a sibling spec for clean output
    spec_sib = os.path.join(os.path.dirname(path), slug + ".spec.json")
    if os.path.exists(spec_sib):
        spec = json.load(open(spec_sib))
        title = spec.get("title", slug)
        body = spec_to_markdown(spec)
    else:
        title = title_from_html(path)
        body = html_to_markdown(path)
    return write_plan_note(slug, title, body, src_html=path)


def backfill():
    files = sorted(glob.glob(os.path.join(WORKOUTS_HTML, "*.html")))
    n = 0
    for f in files:
        try:
            export_html_file(f); n += 1
        except Exception as e:
            print(f"  ! skipped {os.path.basename(f)}: {e}")
    print(f"✓ backfilled {n} plan note(s) into {SUBDIR}/")
    return n


# ---------- body composition note ----------

def _series(m, key):
    out = {}
    for e in m.get(key, []):
        try:
            out[e["date"]] = float(e["value"])
        except (TypeError, ValueError):
            pass
    return out


def write_body_comp():
    fdir = fitness_dir()
    d = json.load(open(HEALTH))["metrics"]
    w, bf, lean, mus = (_series(d, k) for k in ("weight", "bodyfat", "lean_mass", "muscle_mass"))
    alldates = sorted(set(w) | set(bf) | set(lean) | set(mus))
    if not alldates:
        print("no body-comp data yet."); return
    latest = alldates[-1]

    def g(s, dt):
        return f"{s[dt]:g}" if dt in s else "—"

    lines = ["---", "title: Body Composition", "tags: [fitness, body-composition, health]",
             "type: dashboard", f"updated: {latest}", "---", "",
             "# Body Composition", "",
             "> Auto-synced from Withings (weight, bodyfat %, lean & muscle mass) + scale/manual. "
             "Trust the **trend**, not any single reading — home-scale bodyfat is noisy.", "",
             "## Latest",
             f"- **Weight:** {g(w, latest)} lb  ({latest})",
             f"- **Bodyfat:** {g(bf, latest)} %",
             f"- **Lean mass:** {g(lean, latest)} lb",
             f"- **Muscle mass:** {g(mus, latest)} lb", ""]

    # weekly averages (last ~16 weeks) — the trend that actually matters
    from collections import defaultdict
    wk = defaultdict(lambda: defaultdict(list))
    for key, s in (("weight", w), ("bodyfat", bf), ("lean", lean)):
        for dt, val in s.items():
            try:
                iso = datetime.fromisoformat(dt).isocalendar()
                wk[f"{iso[0]}-W{iso[1]:02d}"][key].append(val)
            except ValueError:
                pass
    weeks = sorted(wk)[-16:]
    lines += ["## Weekly averages (recent)", "",
              "| Week | Weight (lb) | Bodyfat % | Lean (lb) |", "|---|---|---|---|"]
    for wlabel in weeks:
        row = wk[wlabel]
        def avg(k):
            v = row.get(k) or []
            return f"{sum(v)/len(v):.1f}" if v else "—"
        lines.append(f"| {wlabel} | {avg('weight')} | {avg('bodyfat')} | {avg('lean')} |")
    lines += ["", "## Recent daily readings", "",
              "| Date | Weight | Bodyfat % | Lean | Muscle |", "|---|---|---|---|---|"]
    for dt in alldates[-21:]:
        lines.append(f"| {dt} | {g(w,dt)} | {g(bf,dt)} | {g(lean,dt)} | {g(mus,dt)} |")
    lines += ["", "*Goal: drop bodyfat toward ~11–12% while lean mass holds — weight down + "
              "lean flat = fat loss (abs surface). Lean falling = tighten protein, ease the deficit.*", ""]
    path = os.path.join(fdir, "Body Composition.md")
    _write(path, "\n".join(lines))
    print(f"✓ wrote {path}")
    return path


# ---------- training log index ----------

def write_index():
    fdir = fitness_dir()
    notes = sorted(glob.glob(os.path.join(fdir, "Workouts", "*.md")), reverse=True)
    lines = ["---", "title: Training Log", "tags: [fitness, index]", "type: index", "---", "",
             "# Training Log", "",
             f"{len(notes)} session note(s). Newest first.", "",
             "| Date | Session |", "|---|---|"]
    for n in notes:
        slug = os.path.splitext(os.path.basename(n))[0]
        d = date_from_slug(slug)
        # pull title from frontmatter
        title = slug
        for line in open(n):
            mt = re.match(r'title:\s*"?(.*?)"?\s*$', line)
            if mt:
                title = mt.group(1); break
        lines.append(f"| {d} | [[{slug}\\|{title}]] |")
    lines += ["", "[[Body Composition]] · updated by the fitness-copilot skill.", ""]
    path = os.path.join(fdir, "Training Log.md")
    _write(path, "\n".join(lines))
    print(f"✓ wrote {path} ({len(notes)} sessions)")
    return path


def main():
    p = argparse.ArgumentParser(description="Export workout plans + body comp to Obsidian.")
    p.add_argument("--set-vault", metavar="PATH")
    p.add_argument("--backfill", action="store_true")
    p.add_argument("--html", metavar="FILE")
    p.add_argument("--spec", metavar="FILE")
    p.add_argument("--body-comp", action="store_true")
    p.add_argument("--index", action="store_true")
    p.add_argument("--all", action="store_true")
    args = p.parse_args()

    if args.set_vault:
        # Strip only the newline — NOT spaces. Some iCloud vault folder names end in a
        # trailing space, and stripping it points us at the wrong (duplicate) folder.
        _write(VAULT_FILE, args.set_vault.rstrip("\r\n") + "\n")
        os.chmod(VAULT_FILE, 0o600)
        print(f"✓ vault set: [{args.set_vault}]")
        return
    if args.html:
        print("✓ " + export_html_file(args.html));
    if args.spec:
        spec = json.load(open(args.spec))
        slug = os.path.splitext(os.path.basename(args.spec))[0]
        print("✓ " + write_plan_note(spec.get("date", slug) + "-" + re.sub(r"[^a-z0-9]+", "-", spec.get("title", "plan").lower()).strip("-"),
                                       spec.get("title", slug), spec_to_markdown(spec)))
    if args.backfill or args.all:
        backfill()
    if args.body_comp or args.all:
        write_body_comp()
    if args.index or args.all:
        write_index()
    if not any([args.html, args.spec, args.backfill, args.body_comp, args.index, args.all]):
        p.print_help()


if __name__ == "__main__":
    main()
