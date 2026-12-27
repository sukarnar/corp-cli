#!/usr/bin/env python3
"""Audit an Oracle APEX SQL export before a Universal Theme migration, build a menu from its
tabs, or compare two exports.

  apex_audit.py audit   EXPORT --out DIR
  apex_audit.py menu    EXPORT --app-id COPY_ID --out DIR
  apex_audit.py compare BEFORE AFTER --out DIR

EXPORT is a single f100.sql, a split-export directory, or a zip. Read-only; standard library only.
"""
import argparse, csv, os, re, secrets, sys, zipfile
from collections import Counter, defaultdict

CALL = re.compile(r"\bwwv_flow_(?:api|imp|imp_shared|imp_page)\s*\.\s*(create_\w+)\s*\(", re.I)
# create call -> (type, name parameter)
TEMPLATES = {
    "create_template": ("page", "p_name"),
    "create_plug_template": ("region", "p_page_plug_template_name"),
    "create_row_template": ("report", "p_row_template_name"),
    "create_list_template": ("list", "p_list_template_name"),
    "create_field_template": ("label", "p_template_name"),
    "create_button_templates": ("button", "p_template_name"),
    "create_menu_template": ("breadcrumb", "p_name"),
    "create_calendar_template": ("calendar", "p_cal_template_name"),
}
# parameter on a page component -> template type
REFS = {"p_step_template": "page", "p_plug_template": "region", "p_query_row_template": "report",
        "p_list_template_id": "list", "p_field_template": "label", "p_button_template_id": "button",
        "p_menu_template_id": "breadcrumb"}
COMPONENTS = {"create_page_plug": ("region", "p_plug_name"), "create_report_region": ("region", "p_name"),
              "create_page_button": ("button", "p_button_name"), "create_page_item": ("item", "p_name"),
              "create_page_process": ("process", "p_process_name"),
              "create_page_da_event": ("dynamic action", "p_name"),
              "create_page_validation": ("validation", "p_validation_name"),
              "create_page_branch": ("branch", "p_branch_name"),
              "create_page_computation": ("computation", "p_computation_item")}
# type -> [(regex on old name, UT template, options, confidence)]; first match wins
RULES = {
 "page": [(r"login", "Login", "", "high"), (r"(both|left and right)", "Left and Right Side Columns", "", "medium"),
  (r"left.*(side|bar|col)|(side|bar).*left", "Left Side Column", "", "medium"),
  (r"right.*(side|bar|col)|(side|bar).*right", "Right Side Column", "", "medium"),
  (r"popup|dialog|modal", "Modal Dialog", "set Page Mode to Modal", "medium"),
  (r"print", "Minimal (No Navigation)", "", "medium"),
  (r"tab|sidebar|standard|default", "Standard", "", "medium")],
 "region": [(r"hide.*show|collaps|expand", "Collapsible", "choose default state", "high"),
  (r"breadcrumb", "Title Bar", "Breadcrumb Bar position", "high"),
  (r"wizard", "Wizard Container", "", "medium"), (r"alert|warning|message", "Alert", "choose alert type", "medium"),
  (r"modal|dialog|popup", "Inline Dialog", "check opening JavaScript", "medium"),
  (r"interactive|\bir\b", "Interactive Report", "", "high"),
  (r"(without|no).*button.*title|div|attributes|static id|blank", "Blank with Attributes", "", "medium"),
  (r"(without|no) title", "Standard", "Header: Hidden but accessible", "medium"),
  (r"borderless|no border", "Standard", "Remove UI Decoration", "medium"),
  (r"button region|buttons?$", "Buttons Container", "", "medium"),
  (r"report|form|chart|list|sidebar|region|standard|content", "Standard", "", "medium")],
 "report": [(r"value attribute|unordered", "Value Attribute Pairs - Column", "or - Row", "medium"),
  (r"search", "Search Results", "", "medium"),
  (r"standard|altern|border|row|column|report", "Standard", "striping and border options", "medium")],
 "label": [(r"no label|hidden", "Hidden", "", "high"), (r"required.*above", "Required - Above", "", "high"),
  (r"optional.*above", "Optional - Above", "", "high"), (r"required", "Required", "", "high"),
  (r"optional", "Optional", "", "high"), (r"label", "Optional", "", "low")],
 "button": [(r"icon.*(text|label)|(text|label).*icon", "Text with Icon", "", "medium"),
  (r"icon.*only|^icon$", "Icon", "", "medium"),
  (r"hot|primary", "Text", "turn on Hot", "high"), (r"button", "Text", "", "medium")],
 "list": [(r"wizard|progress", "Wizard Progress", "", "high"), (r"tab", "Tabs", "", "medium"),
  (r"pull ?down|menu|tree", "Menu Bar", "or Menu Popup", "low"), (r"image|card", "Cards", "or Media List", "low"),
  (r"nav.*bar", "Navigation Bar", "", "medium"), (r"button", "Links List", "", "low"),
  (r"vertical|horizontal|list|link|bullet", "Links List", "", "medium")],
 "breadcrumb": [(r".", "Breadcrumb", "", "high")], "calendar": [(r".", "", "convert to current Calendar region", "none")]}
RISKS = [
 ("jquery-mobile", 5, r"JQM_|jquery\.?mobile"),
 ("flash-chart", 4, r"FLASH_CHART|create_flash_chart"),
 ("old-calendar", 3, r"create_calendar\s*\("),
 ("legacy-class", 3, r"\bu(?:Region|Button|Report|Form|Hot|Hidden|Page|List|Label|Alert|Nav)[A-Za-z]*\b|\bt\d{1,2}[A-Z]\w+|\brounded-corner-region\w*|\brc-(?:content|title|body)\w*"),
 ("tabular-form", 3, r"apex_item\.|UPDATABLE_SQL_QUERY|NATIVE_TABFORM|htmldb_item\."),
 ("old-js", 3, r"\.live\(|\.size\(\)|\bhtmldb_\w+|\$x_\w+"),
 ("layout-table", 2, r"<table\b"),
 ("page-header-html", 2, r"p_html_page_(?:header|onload)\s*=>\s*(?!null)"),
 ("region-position", 1, r"'REGION_POSITION_\d+'"),
 ("old-html", 1, r"<(?:font|center)\b|\bbgcolor\s*="),
 ("inline-style", 1, r"\bstyle\s*=\s*\\?\""),
 ("dom-js", 1, r"(?:\$|jQuery)\(\s*(?:''|\")\s*[.#]"),
 ("plugin", 1, r"'PLUGIN_[\w.]+'"),
 ("tabs", 2, r"p_tab_set\s*=>\s*'"),
]
RISKS = [(c, w, re.compile(p, re.I if c not in ("legacy-class",) else 0)) for c, w, p in RISKS]


def load(path):
    """Yield (name, text) for each SQL file; never extracts archives to disk."""
    dec = lambda b: b.decode("utf-8-sig", "replace")
    if os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d != "theme-audit")  # our own script is not part of the export
            for f in sorted(files):
                if f.lower().endswith(".sql"):
                    p = os.path.join(root, f)
                    with open(p, "rb") as h:
                        yield os.path.relpath(p, path), dec(h.read())
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            for n in sorted(z.namelist()):
                if n.lower().endswith(".sql"):
                    yield n, dec(z.read(n))
    else:
        with open(path, "rb") as h:
            yield os.path.basename(path), dec(h.read())


def args_at(text, i):
    """Parse 'p_x=>value, ...' from just after '('. Returns ({param: raw}, end)."""
    depth, start, parts, n = 1, i, [], len(text)
    while i < n:
        c = text[i]
        if c == "'":
            i += 1
            while i < n:
                if text[i] == "'":
                    if text[i + 1:i + 2] == "'":
                        i += 2
                        continue
                    break
                i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if not depth:
                parts.append(text[start:i])
                break
        elif c == "," and depth == 1:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    out = {}
    for p in parts:
        k, sep, v = p.partition("=>")
        if sep:
            out[k.strip().lower()] = v.strip()
    return out, i


def lit(raw):
    t = text_of(raw)
    return (t if t is not None else "".join(x.replace("''", "'") for x in re.findall(r"'((?:[^']|'')*)'", raw or ""))).strip()


TOKEN = re.compile(r"'((?:[^']|'')*)'|\bchr\s*\(\s*(\d+)\s*\)|(\bunistr\s*\()|"
                   r"wwv_flow_string\.join\s*\(\s*wwv_flow_t_varchar2\s*(\()|\bnull\b|\|\||[,)\s]", re.I)


def text_of(raw):
    """The value of a text expression as APEX exports write it, or None if it holds anything else."""
    raw, out, pos, uni, items = (raw or "").strip(), [], 0, False, False
    while pos < len(raw):
        m = TOKEN.match(raw, pos)
        if not m:
            return None
        pos = m.end()
        if m[1] is not None:
            t = m[1].replace("''", "'")
            if uni:
                t = re.sub(r"\\(?:([0-9A-Fa-f]{4})|\\)", lambda h: chr(int(h[1], 16)) if h[1] else "\\", t)
                t = t.encode("utf-16", "surrogatepass").decode("utf-16", "replace")  # emoji are two codes
            out.append(t)
        elif m[2]:
            out.append(chr(int(m[2])))
        elif m[3]:
            uni = True
        elif m[4]:
            items = True
        elif m[0] == ")":
            uni = False
        elif m[0] == ",":
            if not items:
                return None
            out.append("\n")
    return "".join(out)


def ident(raw):
    m = re.search(r"\bid\s*\(\s*(\d+)", raw or "") or re.match(r"\s*(\d+)", raw or "")
    return m.group(1) if m and m.group(1) != "0" else None


def target_page(url):
    """The page number in an f?p link, or None."""
    m = re.match(r"f\?p=[^:]*:(\d+)\b", url or "", re.I)
    return int(m.group(1)) if m else None


def parse(path):
    app = dict(themes={}, current=None, templates={}, pages={}, uses=[], comps=[], risks=[], files=0,
               id=None, begin=None, parents=[], tabs=[], lists=[], page_tabs={})
    for fname, text in load(path):
        app["files"] += 1
        page = None
        # Blocks end with a lone "/". Template and plug-in definition blocks are left out of the risk scan.
        for block in re.split(r"(?m)^/[ \t]*\r?$", text):
            if re.search(r"(?m)^prompt\s+--application/(shared_components|deployment|end_)", block):
                page = None
            calls, pos = [], 0
            while True:
                m = CALL.search(block, pos)
                if not m:
                    break
                a, pos = args_at(block, m.end())
                calls.append((m.group(1).lower(), a))
            names = {c for c, _ in calls}
            m = re.search(r"\b(wwv_flow_(?:api|imp))\s*\.\s*import_begin\s*\(", block, re.I)
            if m and not app["begin"]:
                a, _ = args_at(block, m.end())
                app["begin"], app["id"] = (m.group(1).lower(), a), ident(a.get("p_default_application_id"))
            for call, a in calls:
                if call == "create_toplevel_tab":
                    app["parents"].append(a)
                elif call == "create_tab":
                    app["tabs"].append(a)
                elif call == "create_list":
                    app["lists"].append((text_of(a.get("p_name")), []))
                elif call == "create_list_item" and app["lists"]:
                    app["lists"][-1][1].append(target_page(text_of(a.get("p_list_item_link_target"))))
                if call == "create_theme":
                    app["themes"][ident(a.get("p_theme_id"))] = lit(a.get("p_theme_name"))
                elif call == "create_user_interface":
                    app["current"] = ident(a.get("p_theme_id")) or app["current"]
                elif call in ("create_flow", "create_application"):
                    app["current"] = app["current"] or ident(a.get("p_theme_id"))
                elif call == "create_page":
                    page = int(ident(a.get("p_id")) or 0)
                    app["pages"][page] = lit(a.get("p_name"))
                    app["page_tabs"][page] = lit(a.get("p_tab_set"))
                if call in TEMPLATES:
                    kind, np = TEMPLATES[call]
                    app["templates"][ident(a.get("p_id"))] = (
                        kind, lit(a.get(np)) or "(unnamed)", ident(a.get("p_theme_id")))
                    continue
                name = lit(a.get("p_name"))
                if call in COMPONENTS:
                    kind, np = COMPONENTS[call]
                    name = lit(a.get(np)) or "(unnamed)"
                    app["comps"].append((page, kind, name))
                if call == "create_page" or call in COMPONENTS:
                    for p, kind in REFS.items():
                        t = ident(a.get(p))
                        if t:
                            app["uses"].append((page, call[7:], name, kind, t))
            if any(c in TEMPLATES or c.startswith("create_plugin") or c in
                   ("create_theme", "create_template_option", "create_theme_style") for c in names):
                continue
            for code, w, rx in RISKS:
                hits = list(rx.finditer(block))
                if hits:
                    s = hits[0].start()
                    snip = " ".join(block[max(0, s - 30):s + 70].split())
                    app["risks"].append((page, code, w, len(hits), fname, snip))
    if app["current"] is None and len(app["themes"]) == 1:
        app["current"] = next(iter(app["themes"]))
    return app


# --- menu from tabs ---

MENU = "Migrated Navigation Menu"
# What the menu script understands. Anything else that holds a value is reported, never dropped silently.
KNOWN = {"p_id", "p_flow_id", "p_tab_set", "p_tab_sequence", "p_tab_name", "p_tab_text", "p_tab_step", "p_tab_target",
         "p_tab_also_current_for_pages", "p_tab_parent_tabset", "p_current_on_tabset", "p_tab_comment",
         "p_display_condition_type", "p_tab_plsql_condition", "p_tab_disp_cond_text", "p_security_scheme",
         "p_required_patch"}
ID = re.compile(r"-?\s*(?:wwv_flow_(?:api|imp)\.id\s*\(\s*\d+\s*\)|\d+\s*\+\s*wwv_flow_api\.g_id_offset)$", re.I)
NO_ID = re.compile(r"(?:null(?:\s*\+\s*wwv_flow_api\.g_id_offset)?|'')?$", re.I)


def tab_groups(app):
    """[(parent or None, [tabs])] in the order shown. One lone parent tab with tabs is a single level."""
    key = lambda a: int(ident(a.get("p_tab_sequence")) or 0)
    sets = defaultdict(list)
    for t in app["tabs"]:
        sets[lit(t.get("p_tab_set"))].append(t)
    out, done = [], set()
    for p in sorted(app["parents"], key=key):
        name = lit(p.get("p_current_on_tabset"))
        out.append((p, [] if name in done else sorted(sets.get(name, []), key=key), name))
        done.add(name)
    for name, tabs in sets.items():
        if name not in done:
            out.append((None, sorted(tabs, key=key), name))
    return out


def two_levels(app):
    return len(app["parents"]) > 1 and any(tabs for p, tabs, _ in tab_groups(app) if p)


def build_menu(app):
    """Menu entries from the tabs, and notes on what a person must check."""
    entries, notes = [], []

    def entry(a, level, parent=None):
        label = text_of(a.get("p_tab_text"))
        where = f"{label or lit(a.get('p_tab_name'))}"
        step = ident(a.get("p_tab_step"))
        target = text_of(a.get("p_tab_target")) if level_is_parent(a) else None
        if not target and step:
            target = f"f?p=&APP_ID.:{step}:&SESSION.::&DEBUG.:::"
        e = dict(level=level, parent=parent, label=label, target=target, pages=[], notes=[], where=where,
                 cond=text_of(a.get("p_display_condition_type")), expr1=text_of(a.get("p_tab_plsql_condition")),
                 expr2=text_of(a.get("p_tab_disp_cond_text")), auth=None, patch=None)
        for k in ("p_display_condition_type", "p_tab_plsql_condition", "p_tab_disp_cond_text"):
            if a.get(k) and text_of(a[k]) is None:
                sys.exit(f"ERROR: cannot read {k} of tab {where!r}. Create the menu by hand from the App Builder tabs page.")
        if not label or not target:
            sys.exit(f"ERROR: tab {where!r} has no readable label or target. Create the menu by hand.")
        for k, name in (("p_security_scheme", "auth"), ("p_required_patch", "patch")):
            raw = (a.get(k) or "").strip()
            if NO_ID.match(raw):
                continue
            fixed = text_of(raw)
            if ID.match(raw) or (name == "auth" and fixed and re.fullmatch(r"[A-Z_]+", fixed)):
                e[name] = raw
            else:  # never create an entry with weaker access than its tab had
                sys.exit(f"ERROR: cannot read {k} of tab {where!r}: {raw}")
        step_page = target_page(target)
        if step_page is not None:
            e["pages"] = [step_page]
        extra = [k for k, v in a.items() if k not in KNOWN and v.lower() not in ("null", "''", "")]
        if extra:
            e["notes"].append("not carried over: " + ", ".join(f"{k}={a[k]}" for k in extra))
        if "CURRENT_PAGE" in (e["cond"] or "") or "CURRENT_TAB" in (e["cond"] or ""):
            e["notes"].append("condition depends on the current page; the entry will come and go in a menu")
        entries.append(e)
        return e

    def level_is_parent(a):
        return "p_tab_target" in a

    def child(t, level, parent=None):
        e = entry(t, level, parent)
        e["pages"] += [int(n) for n in re.findall(r"\d+", text_of(t.get("p_tab_also_current_for_pages")) or "")]
        return e

    groups = tab_groups(app)
    flat = len(app["parents"]) == 1
    if flat and groups[0][1]:
        notes.append(f"The only parent tab, {lit(app['parents'][0].get('p_tab_text'))!r}, was left out; its tabs are at the top level.")
    seen = Counter(lit(p.get("p_current_on_tabset")) for p in app["parents"])
    for p, tabs, name in groups:
        if seen[name] > 1:
            notes.append(f"{seen[name]} parent tabs show tab set {name!r}. Its tabs are under the first one only.")
        members = [n for n, s in app["page_tabs"].items() if s == name]
        if p is None or (flat and tabs):
            covered = set()
            for t in tabs:
                covered |= set(child(t, 1)["pages"])
        else:
            top = entry(p, 1)
            if not tabs:
                top["pages"] += members
                continue
            plain = not any((tabs[0].get(k) or "").strip("' ") for k in
                            ("p_display_condition_type", "p_security_scheme", "p_required_patch"))
            if len(tabs) == 1 and plain and target_page(top["target"]) == int(ident(tabs[0].get("p_tab_step")) or -1):
                top["pages"] += members + [int(n) for n in re.findall(
                    r"\d+", text_of(tabs[0].get("p_tab_also_current_for_pages")) or "")]
                top["notes"].append(f"its only tab, {lit(tabs[0].get('p_tab_text'))!r}, opens the same page and was merged")
                continue
            covered = set()
            for t in tabs:
                e = child(t, 2, top)
                covered |= set(e["pages"])
                if top["auth"] and not e["auth"]:
                    e["auth"] = top["auth"]
                    e["notes"].append("authorization taken from the parent tab")
                if top["cond"] and not e["cond"]:
                    e["notes"].append("the parent has a condition and this entry has none")
            if target_page(top["target"]) not in covered:
                top["notes"].append("no entry below it opens its page; check that people can still get there")
        if lost := sorted(set(members) - covered):
            notes.append(f"Pages in tab set {name!r} that no entry is current for: {', '.join(map(str, lost))}")
    for e in entries:
        e["pages"] = list(dict.fromkeys(e["pages"]))
    return entries, notes


def quote(text):
    """A PL/SQL text literal in ASCII, in short lines."""
    parts = []
    for piece in re.findall(r"[ -~]{1,200}|[^ -~]", text):
        if " " <= piece[0] <= "~":
            parts.append("'" + piece.replace("'", "''") + "'")
        elif ord(piece) < 128:
            parts.append(f"chr({ord(piece)})")
        else:
            units = piece.encode("utf-16-be").hex().upper()
            parts.append("unistr('" + "".join("\\" + units[i:i + 4] for i in range(0, len(units), 4)) + "')")
    return "\n||".join(parts) or "null"


def menu_sql(app, entries):
    prefix, begin = app["begin"]
    shared = "wwv_flow_imp_shared" if prefix == "wwv_flow_imp" else prefix
    # On one line each: SQLcl would take a line such as "." or "/" inside a text as the end of the block.
    fixed = {k: v for k, v in begin.items() if re.fullmatch(r"p_\w+", k) and re.fullmatch(r"'[^'\r\n]*'|\d+", v)}
    if len(fixed) != len(begin) or "p_default_workspace_id" not in fixed:
        sys.exit("ERROR: cannot read import_begin in this export.")
    # Random high numbers, as APEX itself uses, so that they do not meet existing components.
    base = secrets.randbelow(8 * 10**18) + 10**18
    new_id = lambda n: f"{prefix}.id({base + n})"
    same_id = lambda raw: ("-" if raw.startswith("-") else "") + f"{prefix}.id({re.search(r'[0-9]+', raw)[0]})" if ID.match(raw) else raw
    out = [f"""prompt Creating the list "{MENU}" in application {app['id']}
-- Generated from the tabs of an APEX export, in the form of an APEX component export.
-- Oracle does not support scripts that APEX did not write itself. Use it only on a COPY of the application.
-- Run it in SQLcl or SQL*Plus as the parsing schema of the application.
set define off verify off feedback off
whenever sqlerror exit sql.sqlcode rollback
declare
  l_count number;
begin
  if nvl(apex_application_install.get_application_id, {app['id']}) <> {app['id']} then
    raise_application_error(-20001, 'apex_application_install points at another application. Start a new session.');
  end if;
  select count(*) into l_count from apex_applications where application_id = {app['id']};
  if l_count = 0 then
    raise_application_error(-20002, 'Application {app['id']} was not found. Connect as its parsing schema.');
  end if;
  select count(*) into l_count from apex_application_lists
   where application_id = {app['id']} and list_name = '{MENU}';
  if l_count > 0 then
    raise_application_error(-20003, 'The list exists already. Delete it first to create it again.');
  end if;
end;
/
begin
{prefix}.import_begin (
 """ + "\n,".join(f"{k}=>{v}" for k, v in begin.items()) + f"""
);
end;
/
begin
{shared}.create_list(
 p_id=>{new_id(0)}
,p_name=>'{MENU}'
,p_list_status=>'PUBLIC'
);"""]
    for n, e in enumerate(entries, 1):
        e["n"] = n
        a = [("p_id", new_id(n)), ("p_list_item_display_sequence", str(n * 10)),
             ("p_list_item_link_text", quote(e["label"])), ("p_list_item_link_target", quote(e["target"]))]
        for param, k in (("p_list_item_disp_cond_type", "cond"), ("p_list_item_disp_condition", "expr1"),
                         ("p_list_item_disp_condition2", "expr2")):
            if e[k]:
                a.append((param, quote(e[k])))
        if e["parent"]:
            a.append(("p_parent_list_item_id", new_id(e["parent"]["n"])))
        if e["patch"]:
            a.append(("p_required_patch", same_id(e["patch"])))
        if e["auth"]:
            a.append(("p_security_scheme", same_id(e["auth"])))
        if len(e["pages"]) > 1:
            a += [("p_list_item_current_type", "'COLON_DELIMITED_PAGE_LIST'"),
                  ("p_list_item_current_for_pages", quote(",".join(map(str, e["pages"]))))]
        else:
            a.append(("p_list_item_current_type", "'TARGET_PAGE'"))
        out.append(f"{shared}.create_list_item(\n " + "\n,".join(f"{k}=>{v}" for k, v in a) + "\n);")
    out.append(f"""end;
/
begin
{prefix}.import_end(p_auto_install_sup_obj => false{", p_is_component_import => true" if prefix == "wwv_flow_api" else ""});
commit;
end;
/
set verify on feedback on define on
prompt Created {len(entries)} entries. Check them in Shared Components > Lists.""")
    return "\n".join(out) + "\n"


def menu(path, app_id, out):
    app = parse(path)
    if not app["tabs"] and not app["parents"]:
        sys.exit("ERROR: this export has no tabs, so there is no menu to build.")
    if not app["begin"]:
        sys.exit("ERROR: the export has no import_begin. Export the copy from the APEX instance where the theme "
                 "will be switched; exports of APEX 4 cannot be used directly.")
    if str(app_id) != app["id"]:
        sys.exit(f"ERROR: this is an export of application {app['id']}, not {app_id}. Copy the application first, then "
                 "export the copy: the script must hold the component IDs of the copy.")
    entries, notes = build_menu(app)
    sql = menu_sql(app, entries)
    os.makedirs(out, exist_ok=True)
    names = lambda raw: "" if not raw else ident(raw) or lit(raw)
    write_csv(f"{out}/navigation.csv", ["level", "parent", "label", "target", "current_for_pages", "condition", "expression1",
                                        "expression2", "authorization", "build_option", "check"],
              [[e["level"], e["parent"]["label"] if e["parent"] else "", e["label"], e["target"],
                " ".join(map(str, e["pages"])), e["cond"] or "", e["expr1"] or "", e["expr2"] or "",
                names(e["auth"]), names(e["patch"]), "; ".join(e["notes"])] for e in entries])
    with open(f"{out}/create_navigation_menu.sql", "w", encoding="ascii", newline="\n") as h:
        h.write(sql)
    print(f"Application {app['id']}: {len(app['parents'])} parent tabs and {len(app['tabs'])} standard tabs became "
          f"{len(entries)} menu entries.")
    for n in notes:
        print("CHECK:", n)
    for e in entries:
        print("  " * e["level"] + "- " + e["label"] + (f"  [{'; '.join(e['notes'])}]" if e["notes"] else ""))


def suggest(kind, name):
    for rx, ut, opt, conf in RULES.get(kind, []):
        if re.search(rx, name, re.I):
            return ut, opt, conf
    return "", "review the old template's HTML", "none"


def write_csv(path, head, rows):
    with open(path, "w", newline="", encoding="utf-8") as h:
        w = csv.writer(h)
        w.writerow(head)
        # Leading quote stops spreadsheets from running cell text as a formula.
        w.writerows([["'" + str(c) if str(c).startswith(("=", "+", "-", "@")) else c for c in r] for r in rows])


def plabel(p):
    return "shared" if p is None else p


def audit(path, out):
    app = parse(path)
    if not app["pages"] and not app["templates"]:
        sys.exit("ERROR: no APEX pages or templates found. Is this a SQL-format application export?")
    os.makedirs(out, exist_ok=True)
    counts, pages = Counter(), defaultdict(set)
    for page, _, _, kind, t in app["uses"]:
        counts[(kind, t)] += 1
        pages[(kind, t)].add(page)
    rows, unresolved = [], 0
    for (kind, t), n in counts.most_common():
        if t not in app["templates"]:
            unresolved += n
            rows.append([kind, f"unresolved id {t}", "", n, "", "check in App Builder", "none", ""])
            continue
        _, name, theme = app["templates"][t]
        ut, opt, conf = (name, "already Universal Theme", "done") if theme == "42" else suggest(kind, name)
        rows.append([kind, name, theme, n, ut, opt, conf,
                     " ".join(str(plabel(p)) for p in sorted(pages[(kind, t)], key=lambda x: (x is None, x or 0)))])
    write_csv(f"{out}/mapping.csv", ["type", "old_template", "old_theme", "uses", "ut_template", "options",
                                     "confidence", "pages"], rows)
    rk = sorted(app["risks"], key=lambda r: (-r[2], r[0] is None, r[0] or 0))
    write_csv(f"{out}/risks.csv", ["page", "code", "severity_1_to_5", "hits", "file", "snippet"],
              [[plabel(r[0]), *r[1:]] for r in rk])
    score, codes = Counter({p: 0 for p in app["pages"]}), defaultdict(set)
    for page, code, w, *_ in app["risks"]:
        if code not in codes[page]:
            codes[page].add(code)
            score[page] += w
    conf = Counter(r[6] for r in rows)
    L = ["# Universal Theme migration audit", "",
         f"- Current theme: {app['current'] or 'not found'} {app['themes'].get(app['current'], '')}".rstrip(),
         f"- Themes in export: {', '.join(f'{k} {v}'.strip() for k, v in app['themes'].items()) or 'none found'}",
         f"- Pages: {len(app['pages'])}; page components: {len(app['comps'])}; files read: {app['files']}",
         f"- Templates in use: {len(rows)} (" + ", ".join(f"{k}: {v}" for k, v in conf.items()) + ")",
         f"- Template uses that could not be resolved: {unresolved}",
         f"- Tabs: {len(app['parents'])} parent, {len(app['tabs'])} standard" + (
             ". **BLOCKER: two levels of tabs. APEX refuses the theme switch until the parent tabs are gone.**"
             if two_levels(app) else ""), "",
         "Pages with no template of their own use the theme default and are not in mapping.csv.",
         "The score adds the severity of each kind of issue found. It is a rough ordering, not an estimate of hours.",
         "", "| Page | Name | Score | Issues |", "|---|---|---|---|"]
    for p, s in sorted(score.items(), key=lambda x: (-x[1], x[0] is None, x[0] or 0)):
        nm = app["pages"].get(p, "Shared components").replace("|", "/")
        L.append(f"| {plabel(p)} | {nm} | {s} | {', '.join(sorted(codes[p])) or '-'} |")
    with open(f"{out}/summary.md", "w", encoding="utf-8") as h:
        h.write("\n".join(L) + "\n")
    print("\n".join(L[:10]))


def compare(before, after, out):
    a, b = parse(before), parse(after)
    for label, x in (("before", a), ("after", b)):
        if not x["pages"]:
            sys.exit(f"ERROR: no pages found in the {label} export")
    os.makedirs(out, exist_ok=True)
    rows = []
    for p in sorted(set(a["pages"]) ^ set(b["pages"])):
        rows.append(["missing" if p in a["pages"] else "added", p, "page", a["pages"].get(p) or b["pages"].get(p), ""])
    ca, cb = Counter(a["comps"]), Counter(b["comps"])
    for sign, diff in (("missing", ca - cb), ("added", cb - ca)):
        for (p, kind, name), n in diff.items():
            rows.append([sign, plabel(p), kind, name, f"x{n}"])
    linked = {pg for _, items in b["lists"] for pg in items}
    for t in a["parents"] + a["tabs"]:
        pg = target_page(text_of(t.get("p_tab_target"))) if t.get("p_tab_target") else int(ident(t.get("p_tab_step")) or 0)
        if pg not in linked:
            rows.append(["missing-menu-entry", "app", "tab", lit(t.get("p_tab_text")), f"no list entry opens page {pg}"])
    if b["current"] != "42":
        rows.append(["theme", "app", "theme", b["current"] or "not found", "current theme is not 42"])
    for p, _, name, kind, t in b["uses"]:
        tpl = b["templates"].get(t)
        if tpl is None:
            rows.append(["unresolved", plabel(p), kind, name, f"template id {t}"])
        elif tpl[2] != "42":
            rows.append(["old-template", plabel(p), kind, name, f"{tpl[1]} (theme {tpl[2]})"])
    write_csv(f"{out}/compare.csv", ["status", "page", "type", "name", "detail"], rows)
    print("Differences:", dict(Counter(r[0] for r in rows)) or "none")
    print("Component parity only; page layout still needs a visual check.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("audit"); x.add_argument("export"); x.add_argument("--out", default="audit")
    x = sp.add_parser("menu"); x.add_argument("export"); x.add_argument("--app-id", required=True); x.add_argument("--out", default="audit")
    x = sp.add_parser("compare"); x.add_argument("before"); x.add_argument("after"); x.add_argument("--out", default="verify")
    o = ap.parse_args()
    if o.cmd == "audit":
        audit(o.export, o.out)
    elif o.cmd == "menu":
        menu(o.export, o.app_id, o.out)
    else:
        compare(o.before, o.after, o.out)
