"""Split scrape_alumni.py into four files. Run ONCE from the repo root: python split_scraper.py
Code is moved, not rewritten; import lines are generated."""
import ast, re
from pathlib import Path

SOURCE = Path("scrape_alumni.py")
NEW = ["scraper_common", "scraper_fetch", "alumni_filters"]

text = SOURCE.read_text(encoding="utf-8")
if "from scraper_common import" in text:
    raise SystemExit("Already split.")
lines = text.splitlines(keepends=True)
tree = ast.parse(text)

def names_of(node):
    if isinstance(node, ast.Try):   # optional imports: try: import requests
        return [a.asname or a.name for n in node.body
                if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names]
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign):
        return [node.target.id]
    return []

def first_line(name):
    for n in tree.body:
        if name in names_of(n):
            i = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])]) - 1
            while i and lines[i - 1].startswith("#"):   # keep the comment above it
                i -= 1
            return i
    raise SystemExit(f"Cannot find {name}; the file has changed.")

a = first_line("BASE_DIR")            # settings and small helpers start here
b = first_line("PROMPT")              # fetching pages and asking Gemini
c = first_line("_STAFF_ROLE_WORDS")   # deciding who is really an alumnus
d = first_line("_link_key")           # X-Ray search, saving, jobs, command line

header = "".join(lines[:a])
imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
setup = [n for n in tree.body if n.lineno <= a and not isinstance(n, (ast.Import, ast.ImportFrom))
         and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
setup_src = "".join("".join(lines[n.lineno - 1:n.end_lineno]) for n in setup)

bodies = {"scraper_common": setup_src + "".join(lines[a:b]),
          "scraper_fetch": "".join(lines[b:c]),
          "alumni_filters": "".join(lines[c:d]),
          "scrape_alumni": "".join(lines[d:])}
defined = {m: [x for n in ast.parse(src).body for x in names_of(n)] for m, src in bodies.items()}

def build(module, src):
    used = {n.id for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Name)}
    out = []
    for n in imports:
        keep = [x for x in n.names if (x.asname or x.name.split(".")[0]) in used]
        if keep:
            n2 = ast.Import(keep) if isinstance(n, ast.Import) else ast.ImportFrom(n.module, keep, n.level)
            out.append(ast.unparse(n2))
    for other in NEW:
        if other != module:
            need = [x for x in defined[other] if x in used]
            if module == "scrape_alumni":   # other files still import these from here
                need += [x for x in ("_plain_name", "clean_record", "JOBS_SCHEMA")
                         if x in defined[other] and x not in need]
            if need:
                out.append(f"from {other} import (" + ", ".join(need) + ")")
    top = header if module == "scrape_alumni" else f'"""Part of the alumni scraper (moved out of scrape_alumni.py)."""\n'
    if module == "scrape_alumni":
        doc = ast.get_docstring(tree)
        top = f'"""{doc}"""\n' if doc else ""
    return top + "\n".join(out) + "\n\n\n" + src

for module, src in bodies.items():
    result = build(module, src)
    compile(result, module, "exec")
    Path(f"{module}.py").write_text(result, encoding="utf-8")
    print(f"{module}.py: {result.count(chr(10))} lines")