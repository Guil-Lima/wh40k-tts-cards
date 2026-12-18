#!/usr/bin/env python3
"""
codex_vault.py - gera as cartas do "40K Codex Vault - Army Rules & Stratagems" para o TTS.

Fluxo:
  1. fetch   : baixa as paginas de faccao do Wahapedia (cache em ./cache)
  2. parse   : extrai army rules, detachments, enhancements e stratagems -> ./data/<faccao>.json
  3. render  : HTML/CSS -> PNG com Playwright (Chromium)
  4. sheets  : monta os sheets de deck (stratagems) e os versos
  5. publish : atualiza versions.json / .manifest.json / updater.lua no repo
               (o updater.lua dentro das mesas usa o versions.json para trocar as URLs sozinho)

Uso:
  pip install playwright beautifulsoup4 requests pillow
  python -m playwright install chromium

  (de dentro do repo wh40k-tts-cards; o --repo padrao e a pasta acima de generator/)
  python generator/codex_vault.py                      # todas as faccoes
  python generator/codex_vault.py adeptus_custodes     # so uma
  python generator/codex_vault.py --from-json          # pula fetch/parse, usa generator/data
  python generator/codex_vault.py --refetch            # baixa o Wahapedia de novo (use apos Update Log)
  python generator/codex_vault.py --force              # re-renderiza tudo
  python generator/codex_vault.py --tts                # gera tambem o objeto salvo do TTS

Depois: git add -A && git commit && git push no repo.

Arquivos que o script mantem no repo:
  versions.json  - versao de cada imagem (o updater.lua das mesas le isso e troca as URLs)
  .manifest.json - hash do conteudo de cada carta (so re-renderiza o que mudou)
  .order.json    - ordem das cartas em cada sheet (nao pode mudar: as mesas guardam o deck por posicao)
Os .py e o errata.json ficam juntos em generator/ dentro do repo dos cards.
"""
from __future__ import annotations

import argparse
import hashlib
import html as htmllib
import json
import math
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

from PIL import Image

import errata                      # erratas oficiais por cima do Wahapedia (errata.json)

# --------------------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------------------
GITHUB_USER = "Guil-Lima"
GITHUB_REPO = "wh40k-tts-cards"
GITHUB_REF = "main"
RAW_BASE = f"https://raw.githubusercontent.com/{GITHUB_USER}/{GITHUB_REPO}/"
HERE = Path(__file__).resolve().parent   # pasta generator/ (data/, cache/ e errata.json ficam aqui)

WAHA_BASE = "https://wahapedia.ru/wh40k11ed/factions/"
RENDER_VERSION = "v3"          # mude para forcar re-render de tudo (ex.: mudou o CSS)
DSF = 2                        # device scale factor do Chromium (PNG = CSS px * 2)

# Escalas que o updater aplica no Transform do objeto no TTS (iguais as do repo)
SCALE = {"army": 3.5, "det": 3.0, "sheet": 0.75, "primarch": 2.1}
# Sufixo da versao no versions.json (mantido igual ao formato antigo)
SUFFIX = {"army": "x0.5", "det": "x0.5", "sheet": "x0.5", "back": "x0.5", "primarch": "x0.5p0.6"}

# pasta no repo -> (slug do Wahapedia, nome, cor da faccao)
FACTIONS = {
    "adepta_sororitas":    ("adepta-sororitas",    "Adepta Sororitas",    "#5c0f0f"),
    "adeptus_custodes":    ("adeptus-custodes",    "Adeptus Custodes",    "#8a6a1e"),
    "adeptus_mechanicus":  ("adeptus-mechanicus",  "Adeptus Mechanicus",  "#7a1912"),
    "aeldari":             ("aeldari",             "Aeldari",             "#1e4f5a"),
    "astra_militarum":     ("astra-militarum",     "Astra Militarum",     "#4b5a29"),
    "chaos_daemons":       ("chaos-daemons",       "Chaos Daemons",       "#5a0f30"),
    "chaos_knights":       ("chaos-knights",       "Chaos Knights",       "#3a1919"),
    "chaos_space_marines": ("chaos-space-marines", "Chaos Space Marines", "#1c3c78"),
    "death_guard":         ("death-guard",         "Death Guard",         "#4f5a1e"),
    "drukhari":            ("drukhari",            "Drukhari",            "#1e3a35"),
    "emperors_children":   ("emperor-s-children",  "Emperor's Children",  "#5a1c78"),
    "genestealer_cults":   ("genestealer-cults",   "Genestealer Cults",   "#3f295a"),
    "grey_knights":        ("grey-knights",        "Grey Knights",        "#5b6671"),
    "imperial_agents":     ("imperial-agents",     "Imperial Agents",     "#3a3f4a"),
    "imperial_knights":    ("imperial-knights",    "Imperial Knights",    "#1e3f6b"),
    "leagues_of_votann":   ("leagues-of-votann",   "Leagues of Votann",   "#6b4a19"),
    "necrons":             ("necrons",             "Necrons",             "#1e5a29"),
    "orks":                ("orks",                "Orks",                "#2f5a19"),
    "space_marines":       ("space-marines",       "Space Marines",       "#1c3c78"),
    "tau_empire":          ("t-au-empire",         "T'au Empire",         "#7a4a14"),
    "thousand_sons":       ("thousand-sons",       "Thousand Sons",       "#136b6b"),
    "tyranids":            ("tyranids",            "Tyranids",            "#4a1e5a"),
    "world_eaters":        ("world-eaters",        "World Eaters",        "#6e0d0d"),
}

TURN_COLOR = {"your": "#3aa84a", "opp": "#c0392b", "either": "#d4ad3c"}
# Force Dispositions (cores das cartas antigas)
FD_COLOR = {"purge the foe": ("#bc4039", "#851c16"), "priority assets": ("#e4c14b", "#9c7f1d"),
            "take and hold": ("#4fa05c", "#21642b"), "reconnaissance": ("#74c3eb", "#40809f"),
            "disruption": ("#42589f", "#162864")}


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------
def sha1(s: str | bytes) -> str:
    if isinstance(s, str):
        s = s.encode("utf-8")
    return hashlib.sha1(s).hexdigest()


def deaccent(s: str) -> str:
    """BRËKKEKNOTS -> BREKKEKNOTS, Needgaârd -> Needgaard (os arquivos antigos foram gerados sem acento)."""
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def key_of(name: str) -> str:
    """Chave so com letras/numeros, para casar nomes com arquivos ja existentes."""
    return re.sub(r"[^a-z0-9]", "", deaccent(name).lower())


def slugify(name: str) -> str:
    s = deaccent(name).lower().replace("’", "'")
    s = s.replace("'", "")
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s


class SlugBook:
    """Reaproveita o nome de arquivo que ja existe no repo para o mesmo nome de carta.
    Isso e importante: as mesas no TTS apontam para esses caminhos, entao o caminho
    de uma carta existente nunca pode mudar."""

    def __init__(self, names: list[str]):
        self.by_key: dict[str, str] = {}
        for n in names:
            self.by_key.setdefault(key_of(n.replace("_", "")), n)

    def get(self, display_name: str) -> str:
        return self.by_key.get(key_of(display_name), slugify(display_name))


def mix(hex_color: str, other: str, t: float) -> str:
    a = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(other[i:i + 2], 16) for i in (1, 3, 5)]
    c = [round(x + (y - x) * t) for x, y in zip(a, b)]
    return "#" + "".join(f"{v:02x}" for v in c)


def esc(s: str) -> str:
    return htmllib.escape(s or "", quote=False)


# --------------------------------------------------------------------------------------
# CSS / templates
# --------------------------------------------------------------------------------------
BASE_CSS = r"""
@import url('https://fonts.googleapis.com/css2?family=Roboto:ital,wght@0,400;0,500;0,700;1,400;1,500&display=block');
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { background: transparent; }
body { font-family: 'Roboto', Arial, sans-serif; color: #e8e2d4; -webkit-font-smoothing: antialiased; }
b, strong, .kw { color: #f1dfb5; font-weight: 700; }
.kw { text-transform: uppercase; }
i, em { font-style: italic; }
ul { margin: 2px 0 2px 22px; }
li { margin: 1px 0; }
p + p { margin-top: 0.75em; }

/* moldura externa de todas as cartas */
.frame { background: #141820; border: 2px solid #6e5a2e; border-radius: 10px;
         box-shadow: inset 0 0 0 2px #0b0d12; padding: 20px; }

/* cabecalho dourado / da faccao */
.hdr { position: relative; border: 1.5px solid #d9a845; border-radius: 8px; text-align: center;
       background: linear-gradient(180deg, var(--hdr-top), var(--hdr-bot)); padding: 14px 90px 11px; }
.hdr .t { color: #f6c76a; font-weight: 700; text-transform: uppercase; line-height: 1.05; }
.hdr .s { color: #e9d3a7; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; margin-top: 2px; }
.badge { background: #d4ad3c; color: #1a1a1a; font-weight: 500; border-radius: 5px; padding: 1px 6px; display: inline-block; }
.hdr .badge { position: absolute; right: 14px; top: 50%; transform: translateY(-50%); font-size: 20px; padding: 3px 10px; }

.fd { display: flex; margin-top: 10px; border: 1.5px solid #d9a845; border-radius: 6px; overflow: hidden; }
.fd .l { background: #14171e; color: #e2b24f; font-weight: 700; font-size: 14px; letter-spacing: 1.5px;
         padding: 9px 14px; border-right: 1.5px solid #d9a845; white-space: nowrap; }
.fd .r { flex: 1; background: linear-gradient(180deg, var(--a), var(--b)); color: #fff; text-align: center; text-shadow: 0 1px 2px rgba(0,0,0,.55);
         font: 700 22px 'Times New Roman', Georgia, serif; letter-spacing: 3px; text-transform: uppercase; padding: 7px; }

.sect { margin-top: 16px; background: #262c38; border: 1px solid #3a4252; border-radius: 4px;
        color: #f0e6cf; font-weight: 700; font-size: 22px; text-transform: uppercase; padding: 5px 10px; }
.rname { margin-top: 6px; color: #e3b25a; font-weight: 700; font-size: 19px; padding: 5px 10px;
         background: linear-gradient(90deg, var(--fc) 0%, rgba(32,33,37,0.25) 100%); }
.sp { height: 0.75em; }
.tag { display: inline-block; font-size: 12px; font-weight: 700; text-transform: uppercase; border-radius: 9px; padding: 0 7px; margin: 0 4px 5px 0; border: 1.5px solid #9fc3e6; color: #9fc3e6; }
.tag.aura { border-color: #d4ad3c; color: #f1d27a; background: #2c2412; }
.rbox { margin-top: 6px; background: #1b202a; border: 1px solid #39404d; border-radius: 4px;
        padding: 11px 12px; font-size: 15.5px; line-height: 1.42; }
.rname + .rbox { margin-top: 0; border-top-left-radius: 0; border-top-right-radius: 0; }

.enh-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 8px; align-items: start; }
.enh { background: #241d15; border: 1px solid #6e5a2e; border-radius: 5px; padding: 9px 11px 10px; font-size: 15px; line-height: 1.38; }
.enh .h { display: flex; justify-content: space-between; font-weight: 700; font-size: 17px; color: #f0e2c4;
          border-bottom: 1px solid #5a4a30; padding-bottom: 6px; margin-bottom: 6px; }
.enh .h .p { color: #e2b24f; }
.enh .lg { color: #b9a988; font-style: italic; }

/* stratagem / habilidade com WHEN-TARGET-EFFECT */
.st { background: #1b2531; border: 1px solid #3d4a5c; border-left: 5px solid var(--tc); border-radius: 6px; overflow: hidden; }
.st .sh { background: #263446; display: flex; justify-content: space-between; align-items: flex-start; padding: 8px 10px 7px 10px; gap: 8px; }
.st .nm { color: #fff; font-weight: 700; text-transform: uppercase; line-height: 1.1; }
.st .sub { color: #9aa6b6; font-weight: 500; margin-top: 3px; }
.st .cpcol { text-align: center; flex: none; }
.st .ic { color: var(--tc); line-height: 0.9; margin-top: 3px; }
.st .sb { padding: 8px 12px 10px 12px; line-height: 1.35; }
.st .lbl { color: #dca94a; font-weight: 700; text-transform: uppercase; }
.st .tx { padding-left: 6px; margin-bottom: 5px; }
.st .ft { margin: 6px 0 0; background: #10141a; color: #e2b24f; font-weight: 700; text-transform: uppercase;
          font-size: 11px; letter-spacing: 0.4px; padding: 5px 10px; border-radius: 3px; }

.st.small .nm { font-size: 19px; } .st.small .sub { font-size: 12.5px; } .st.small .badge { font-size: 17px; }
.st.small .ic { font-size: 13px; } .st.small .lbl { font-size: 13.5px; } .st.small .tx { font-size: 15px; }

.st-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 8px; align-items: start; }
.ab-grid { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; margin-top: 10px; align-items: start; }

.note { margin-top: 12px; background: #1e232b; border-left: 3px solid #c9a227; padding: 9px 12px; }
.note .nt { color: #e2b24f; font-weight: 500; text-transform: uppercase; font-size: 13px; margin-bottom: 3px; }
.subrule { margin: 8px 0; background: #161a22; border-left: 3px solid #c9a227; padding: 6px 12px; }
.subrule .sn { color: #e3b25a; font-weight: 700; text-transform: uppercase; font-size: 15px; margin-bottom: 2px; }
.army .rbox ul { list-style: none; margin-left: 4px; }
.army .rbox li::before { content: '\25C6'; color: #c9a227; font-size: 0.65em; margin-right: 8px; vertical-align: 2px; }
.wt { border-collapse: collapse; width: 100%; margin-top: 6px; font-size: 13px; }
.wt th { background: #3a3020; color: #e2b24f; font-weight: 700; padding: 3px 5px; text-align: center; }
.wt th:first-child, .wt td:first-child { text-align: left; }
.wt td { border-bottom: 1px solid #4a3d28; padding: 3px 5px; text-align: center; }
.wt .wk { color: #9fc3e6; font-weight: 700; font-size: 11px; }
.fd .r + .r { border-left: 1.5px solid #d9a845; }
.example { margin-top: 10px; background: #14181f; border-left: 3px solid #555c66; padding: 6px 10px; font-size: 13.5px; }
"""


# linhas de tabela de D6 (ex.: Dread abilities). Fica fora do BASE_CSS para que mudar
# este estilo so re-renderize as cartas que usam ele.
DICE_CSS = """
.drow { display: flex; align-items: center; gap: 12px; padding: 6px 4px; border-bottom: 1px solid #39404d; }
.drow:first-child, .sp + .drow { margin-top: 4px; }
.drow:last-child { border-bottom: none; }
.drow .dl { flex: 1; }
.drow .dn { color: #e3b25a; font-weight: 700; text-transform: uppercase; }
.drow .dd { flex: none; min-width: 30px; text-align: center; border: 2px solid #d9a845; color: #f6e6bf; background: #2c2012;
            border-radius: 6px; font-weight: 700; font-size: 17px; line-height: 1.25; padding: 1px 6px; }
.drow .dreq { flex: none; display: flex; align-items: center; gap: 4px; }
.drow .die { width: 26px; height: 26px; display: inline-flex; align-items: center; justify-content: center; border: 2px solid #d9a845;
             color: #f6e6bf; background: #2c2012; border-radius: 5px; font-weight: 700; font-size: 16px; }
.drow .dplus { color: #e3b25a; font-weight: 700; font-size: 20px; margin-left: -1px; }
.drow .dor { color: #9aa3b2; font-weight: 700; font-size: 13px; text-transform: uppercase; margin: 0 6px; }
"""

# tabelas de dados do Wahapedia (customTable: D6, battle size, deeds...) e titulos de item (impact18).
# Fora do BASE_CSS pelo mesmo motivo do DICE_CSS.
TABLE_CSS = """
.ctw { margin: 10px 0 6px; }
.ctt { color: #e3b25a; font-weight: 700; text-transform: uppercase; letter-spacing: 0.5px; padding: 0 2px 4px;
       border-bottom: 2px solid #8a6d2f; }
.ct { border-collapse: collapse; width: 100%; }
.ct th { background: #2a313d; color: #f0e2c4; font-weight: 700; text-transform: uppercase; font-size: 0.86em;
         letter-spacing: 0.4px; text-align: left; padding: 5px 8px; }
.ct td { padding: 6px 8px; border-bottom: 1px dotted #4a5262; vertical-align: middle; }
.ct tr:last-child td { border-bottom: none; }
.ct td.n { white-space: nowrap; width: 1%; }
.ct td b:only-child { color: #f0e2c4; }
.ct .fl { display: block; color: #e3b25a; font-weight: 700; }
.ct td > ul { margin: 2px 0 0; }
.die { display: inline-flex; width: 24px; height: 24px; align-items: center; justify-content: center; border: 2px solid #d9a845;
       color: #f6e6bf; background: #2c2012; border-radius: 5px; font-weight: 700; font-size: 15px; margin: 1px 2px; vertical-align: middle; }
.dplus { color: #e3b25a; font-weight: 700; margin: 0 2px; }
.stat { display: inline-flex; align-items: center; gap: 6px; border: 1.5px solid #8a6d2f; border-radius: 5px; background: #2c2012;
        color: #f6e6bf; font-weight: 700; padding: 1px 8px; margin: 2px 8px 2px 0; }
.stat .sn { color: #e3b25a; font-size: 0.8em; letter-spacing: 0.4px; }
b.hc { color: #e3b25a; }
.subh { color: #e3b25a; font-weight: 700; text-transform: uppercase; margin: 12px 0 2px; padding-top: 8px;
        border-top: 1px solid #39404d; }
"""


def page(body: str, width: int, extra_css: str = "", vars_: dict | None = None) -> str:
    if "class='drow'" in body:
        extra_css += DICE_CSS
    if any(f"class='{k}'" in body for k in ("ctw", "subh", "stat", "hc")):
        extra_css += TABLE_CSS
    v = "".join(f"--{k}:{val};" for k, val in (vars_ or {}).items())
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{BASE_CSS}{extra_css}</style></head>"
            f"<body><div id='card' style='width:{width}px;{v}'>{body}</div></body></html>")


def faction_vars(color: str) -> dict:
    return {"hdr-top": mix(color, "#ffffff", 0.30), "hdr-bot": mix(color, "#ffffff", 0.04), "fc": mix(color, "#ffffff", 0.06)}


def turn_icon(turn: str) -> str:
    return {"your": "&#9660;", "opp": "&#9650;", "either": "&#9650;<br>&#9660;"}.get(turn, "")


def strat_html(s: dict, det_name: str, cls: str = "small", icon: bool = True) -> str:
    """s = {name, cp?, sub?, turn: your|opp|either, fields: [[LABEL, html], ...], footer?}"""
    sub = s.get("sub") or (f"{det_name} Stratagem" if det_name else "")
    fields = s.get("fields") or [[k.upper(), s[k]] for k in ("when", "target", "effect", "restrictions") if s.get(k)]
    cp = f"<span class='badge'>{esc(s['cp'])}</span>" if s.get("cp") else ""
    rows = "".join((f"<div class='lbl'>{esc(k)}:</div>" if k else "") + f"<div class='tx'>{h}</div>" for k, h in fields)
    ft = f"<div class='ft'>{esc(s['footer'])}</div>" if s.get("footer") else ""
    ic = turn_icon(s.get("turn")) if icon else ""
    side = f"<div class='cpcol'>{cp}<div class='ic'>{ic}</div></div>" if (cp or ic) else ""
    return (f"<div class='st {cls}' style='--tc:{TURN_COLOR.get(s.get('turn'), TURN_COLOR['either'])}'>"
            f"<div class='sh'><div><div class='nm'>{esc(s['name'])}</div>"
            f"{f'<div class=sub>{esc(sub)}</div>' if sub else ''}</div>{side}</div>"
            f"<div class='sb'>{rows}{ft}</div></div>")


def html_army(f: dict, color: str) -> str:
    """f = {name, army_rules: [{name, html, wide?, note?, cards?: [...]}], subtitle?}"""
    narrow, out, wides = [], [], []

    def flush():
        if narrow:
            out.append("<div style='column-count:2;column-gap:12px;margin-top:2px'>"
                       + "".join(f"<div style='break-inside:avoid;padding-top:8px'>{x}</div>" for x in narrow)
                       + "</div>")
            narrow.clear()

    for r in f["army_rules"]:
        body = r.get("html", "")
        if r.get("note"):
            body += f"<div class='note'><div class='nt'>{esc(r['note'].get('title', ''))}</div>{r['note']['html']}</div>"
        if r.get("example"):
            body += f"<div class='example'>{r['example']}</div>"
        block = f"<div class='rname'>{esc(r['name'])}</div><div class='rbox'>{body}</div>"
        cards = ""
        if r.get("cards"):
            cards = "<div class='ab-grid'>" + "".join(strat_html(c, "", "small", icon=False) for c in r["cards"]) + "</div>"
        wide = r.get("wide") or bool(r.get("cards")) or len(re.sub("<[^>]+>", "", body)) > 700
        if wide:
            wides.append(f"<div style='margin-top:8px'>{block}{cards}</div>")
        else:
            narrow.append(block)
    flush()                       # regras curtas em 2 colunas primeiro, depois as largas (igual as cartas antigas)
    out += wides
    hdr = (f"<div class='hdr'><div class='t' style='font-size:38px'>{esc(f['name'])}</div>"
           f"<div class='s' style='font-size:13px'>{esc(f.get('subtitle', 'Army Rules'))}</div></div>")
    return page(f"<div class='frame army'>{hdr}{''.join(out)}</div>", 1600, vars_=faction_vars(color))


def html_detachment(f: dict, d: dict, color: str) -> str:
    """d = {name, dp?, force_disposition?, rule: {name, html}, enhancements: [{name, pts, legend?, html}], stratagems: [...]}"""
    badge = f"<span class='badge'>{esc(d['dp'])}</span>" if d.get("dp") else ""
    hdr = (f"<div class='hdr'><div class='t' style='font-size:36px'>{esc(d['name'])}</div>"
           f"<div class='s' style='font-size:15px'>{esc(f['name'])} &mdash; Detachment</div>{badge}</div>")
    fd = ""
    if d.get("force_disposition"):
        segs = ""
        for x in [y.strip() for y in d["force_disposition"].split("/") if y.strip()]:
            a, b = FD_COLOR.get(x.lower(), ("#6b6f78", "#3a3d44"))
            segs += f"<div class='r' style='--a:{a};--b:{b}'>{esc(x)}</div>"
        fd = f"<div class='fd'><div class='l'>FORCE DISPOSITION</div>{segs}</div>"
    parts = [hdr, fd]
    rules = d.get("rules") or ([d["rule"]] if d.get("rule") else [])
    if rules:
        parts.append("<div class='sect'>Detachment Rule</div>")
        for r in rules:
            parts.append(f"<div class='rname'>{esc(r['name'])}</div><div class='rbox'>{r['html']}</div>")
    if d.get("enhancements"):
        parts.append("<div class='sect'>Enhancements</div><div class='enh-grid'>")
        for e in d["enhancements"]:
            lg = f"<div class='lg'>{e['legend']}</div>" if e.get("legend") else ""
            tg = "".join(f" <span class='tag aura' style='margin:0 0 0 6px;vertical-align:2px'>{esc(t)}</span>" for t in e.get("tags", []))
            parts.append(f"<div class='enh'><div class='h'><span>{esc(e['name'])}{tg}</span><span class='p'>{esc(e.get('pts', ''))}</span></div>{lg}{e['html']}</div>")
        parts.append("</div>")
    if d.get("stratagems"):
        parts.append("<div class='sect'>Stratagems</div><div class='st-grid'>")
        parts += [strat_html(s, d["name"], "small") for s in d["stratagems"]]
        parts.append("</div>")
    return page(f"<div class='frame'>{''.join(parts)}</div>", 1000, vars_=faction_vars(color))


STRAT_CARD_CSS = """
#card { height: 1050px; }
.frame.sc { height: 100%; padding: 0; border-radius: 10px; overflow: hidden; background: #1b2531; }
.frame.sc .st { height: 100%; border: none; border-left: 7px solid var(--tc); border-radius: 0; }
.frame.sc .sh { padding: 18px 20px 14px 22px; }
.frame.sc .nm { font-size: var(--nmsize, 40px); }
.frame.sc .sub { font-size: 19.5px; margin-top: 6px; }
.frame.sc .badge { font-size: 31px; padding: 1px 9px; }
.frame.sc .ic { font-size: 21px; margin-top: 6px; }
.frame.sc .sb { padding: 18px 22px; line-height: 1.38; }
.frame.sc .lbl { font-size: 23px; margin-top: 6px; }
.frame.sc .tx { font-size: 27.5px; padding-left: 10px; margin-bottom: 12px; }
"""


def html_strat_card(s: dict, det_name: str) -> str:
    n = len(s["name"])
    size = 40 if n <= 26 else max(26, int(40 * 26 / n))
    body = f"<div class='frame sc' style='--nmsize:{size}px'>{strat_html(s, det_name, 'big')}</div>"
    return page(body, 750, STRAT_CARD_CSS)


BACK_CSS = """
#card { height: 1050px; }
.back { height: 100%; border: 7px solid #c9a227; border-radius: 14px; box-shadow: inset 0 0 0 2px #0b0d12; display: flex; flex-direction: column;
        justify-content: center; align-items: center; text-align: center; padding: 30px;
        background: linear-gradient(160deg, var(--c) 0%, #0e0f14 100%); }
.back .t { color: #f6c76a; font-weight: 500; font-size: var(--ts, 62px); text-transform: uppercase; line-height: 1.1; }
.back .s { color: #e8dcc0; font-size: 28px; letter-spacing: 5px; text-transform: uppercase; margin-top: 22px; }
"""


def html_back(f: dict, color: str) -> str:
    return page(f"<div class='back'><div class='t'>{esc(f['name'])}</div><div class='s'>Stratagem</div></div>",
                750, BACK_CSS, {"c": color, "ts": f"{62 if len(f['name']) <= 18 else 54}px"})


PRIMARCH_CSS = """
.pm-top { display: flex; gap: 14px; margin-top: 12px; }
.pm-use { flex: none; width: 190px; border: 1.5px solid #d9a845; border-radius: 8px; text-align: center; padding: 10px 6px;
          background: linear-gradient(180deg, #3a2a10, #14110c); }
.pm-use .u { color: #f6c76a; font-size: 28px; font-weight: 700; }
.pm-use .o { color: #e9d3a7; font-size: 13px; font-weight: 700; letter-spacing: 0.6px; text-transform: uppercase; }
.pm-lead { flex: 1; background: #1b2531; border: 1px solid #3d4a5c; border-radius: 6px; padding: 10px 14px; font-size: 18px; }
.pm-lead .n { color: #e3b25a; font-weight: 700; font-size: 20px; }
.pm-grid { display: grid; grid-template-columns: repeat(var(--cols), 1fr); gap: 14px; margin-top: 14px; }
.pm-ab { background: #1b2531; border: 1px solid #3d4a5c; border-top: 4px solid var(--hdr-bot); border-radius: 6px; padding: 12px 14px; font-size: 16px; line-height: 1.34; }
.pm-ab .n { color: #fff; font-weight: 700; font-size: 22px; text-transform: uppercase; margin-bottom: 4px; }
"""


def html_primarch(f: dict, p: dict, color: str) -> str:
    """p = {name, uses, uses_sub, lead: {name, html}, abilities: [{name, html}]}"""
    hdr = (f"<div class='hdr'><div class='t' style='font-size:36px'>{esc(p['name'])}</div>"
           f"<div class='s' style='font-size:15px'>{esc(p.get('chapter') or f['name'])} &mdash; Primarch</div></div>")
    top = (f"<div class='pm-top'><div class='pm-use'><div class='u'>{esc(p.get('uses', 'Use 1'))}</div>"
           f"<div class='o'>{esc(p.get('uses_sub', 'Once per turn'))}</div></div>"
           f"<div class='pm-lead'><div class='n'>{esc(p['lead']['name'])}</div>{p['lead']['html']}</div></div>")
    def tags(a):
        t = "".join(f"<span class='tag {x.lower()}'>{esc(x)}</span>" for x in a.get("tags", []))
        return f"<div>{t}</div>" if t else ""
    abil = "".join(f"<div class='pm-ab'><div class='n'>{esc(a['name'])}</div>{tags(a)}{a['html']}</div>" for a in p["abilities"])
    v = faction_vars(color)
    v["cols"] = str(min(3, max(1, len(p["abilities"]))))
    return page(f"<div class='frame'>{hdr}{top}<div class='pm-grid'>{abil}</div></div>", 1300, PRIMARCH_CSS, v)


# --------------------------------------------------------------------------------------
# Render
# --------------------------------------------------------------------------------------
class Renderer:
    def __init__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch()
        self.page = self.browser.new_page(device_scale_factor=DSF, viewport={"width": 1700, "height": 1200})

    def png(self, html: str, out: Path):
        out.parent.mkdir(parents=True, exist_ok=True)
        self.page.set_content(html, wait_until="networkidle")
        self.page.evaluate("document.fonts.ready")
        self.page.locator("#card").screenshot(path=str(out), omit_background=True)

    def close(self):
        self.browser.close()
        self._pw.stop()


def file_sha(p: Path) -> str | None:
    return hashlib.sha1(p.read_bytes()).hexdigest() if p.exists() else None


def build_sheet(strat_pngs: list[Path], out: Path, cell=(500, 700)):
    n = len(strat_pngs)
    cols = min(n, 10)
    rows = max(2, math.ceil(n / cols))      # TTS precisa de pelo menos 2 linhas no deck
    sheet = Image.new("RGBA", (cols * cell[0], rows * cell[1]), (0, 0, 0, 0))
    for i, p in enumerate(strat_pngs):
        im = Image.open(p).convert("RGBA").resize(cell, Image.LANCZOS)
        sheet.paste(im, ((i % cols) * cell[0], (i // cols) * cell[1]))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return cols, rows


def guess_sheet_order(sdir: Path, cell=(500, 700)) -> list[str] | None:
    """Descobre a ordem antiga comparando cada celula do _sheet.png com os PNGs individuais."""
    sheet_p = sdir / "_sheet.png"
    singles = [p for p in sdir.glob("*.png") if p.name != "_sheet.png"]
    if not sheet_p.exists() or not singles:
        return None
    sheet = Image.open(sheet_p).convert("RGB")
    cols = sheet.width // cell[0]
    rows = sheet.height // cell[1]
    small = (50, 70)
    cells = []
    for r in range(rows):
        for c in range(cols):
            im = sheet.crop((c * cell[0], r * cell[1], (c + 1) * cell[0], (r + 1) * cell[1])).resize(small)
            cells.append(list(im.getdata()))
    thumbs = {p.stem: list(Image.open(p).convert("RGB").resize(small).getdata()) for p in singles}

    def dist(a, b):
        return sum((x[0] - y[0]) ** 2 + (x[1] - y[1]) ** 2 + (x[2] - y[2]) ** 2 for x, y in zip(a, b))

    pairs = sorted((dist(cells[i], t), i, n) for i in range(len(cells)) for n, t in thumbs.items())
    used_c, used_n, pos = set(), set(), {}
    for d, i, n in pairs:
        if i in used_c or n in used_n:
            continue
        used_c.add(i)
        used_n.add(n)
        pos[n] = i
    return sorted(pos, key=pos.get)


# --------------------------------------------------------------------------------------
# Pipeline de uma faccao
# --------------------------------------------------------------------------------------
class Build:
    def __init__(self, repo: Path, force: bool):
        self.repo = repo
        self.force = force
        self.mpath = repo / ".manifest.json"
        self.manifest: dict = json.loads(self.mpath.read_text("utf-8")) if self.mpath.exists() else {}
        self.kinds: dict[str, str] = {}     # caminho -> tipo (para versions/scale)
        self.r: Renderer | None = None
        self.rendered = 0
        self.changed: set[str] = set()      # PNGs cujo conteudo mudou (so eles ganham versao nova)
        self.skipped = 0
        self.decks: dict[str, list] = {}    # faccao -> objetos para o TTS
        self.opath = repo / ".order.json"
        self.order: dict = json.loads(self.opath.read_text("utf-8")) if self.opath.exists() else {}

    def renderer(self) -> Renderer:
        if self.r is None:
            self.r = Renderer()
        return self.r

    def card(self, rel: str, html: str, kind: str | None):
        h = f"{RENDER_VERSION}:" + sha1(RENDER_VERSION + html)
        out = self.repo / rel
        if kind:
            self.kinds[rel] = kind
        if not self.force and self.manifest.get("cards/" + rel) == h and out.exists():
            self.skipped += 1
            return
        before = file_sha(out)
        self.renderer().png(html, out)
        if file_sha(out) != before:
            self.changed.add(rel)
        self.manifest["cards/" + rel] = h
        self.rendered += 1

    def faction(self, folder: str, f: dict):
        color = FACTIONS[folder][2]
        fdir = self.repo / folder
        existing = [p.stem for p in fdir.glob("*.png")] if fdir.exists() else []
        book = SlugBook(existing)
        tts = {"name": f["name"], "army": [], "dets": [], "primarchs": []}

        # army rules (pode haver mais de um: ex. Space Marines + capitulos)
        for ar in f.get("army_cards") or [{"slug": "army_rules"}]:
            rel = f"{folder}/{ar['slug']}.png"
            self.card(rel, html_army({**f, **ar}, ar.get("color") or color), "army")
            tts["army"].append(rel)

        self.card(f"{folder}/back.png", html_back(f, color), "back")

        for d in f.get("detachments", []):
            dslug = book.get("det_" + d["name"])
            if not dslug.startswith("det_"):
                dslug = "det_" + dslug
            rel = f"{folder}/{dslug}.png"
            self.card(rel, html_detachment(f, d, color), "det")
            det_entry = {"name": d["name"], "card": rel, "sheet": None, "n": 0}

            strats = d.get("stratagems", [])
            if strats:
                sdir_rel = f"{folder}/strats/{dslug[4:]}"
                sbook = SlugBook([p.stem for p in (self.repo / sdir_rel).glob("*.png")])
                strats = self.keep_order(sdir_rel, strats, sbook)
                pngs, hashes = [], []
                for s in strats:
                    srel = f"{sdir_rel}/{sbook.get(s.get('slug_name') or s['name'])}.png"
                    self.card(srel, html_strat_card(s, d["name"]), None)
                    pngs.append(self.repo / srel)
                    hashes.append(self.manifest["cards/" + srel])
                sheet_rel = f"{sdir_rel}/_sheet.png"
                sh = sha1("".join(hashes))
                if self.force or self.manifest.get("cards/" + sheet_rel) != sh or not (self.repo / sheet_rel).exists():
                    before = file_sha(self.repo / sheet_rel)
                    build_sheet(pngs, self.repo / sheet_rel)
                    if file_sha(self.repo / sheet_rel) != before:
                        self.changed.add(sheet_rel)
                    self.manifest["cards/" + sheet_rel] = sh
                self.kinds[sheet_rel] = "sheet"
                det_entry.update(sheet=sheet_rel, n=len(strats), names=[s["name"] for s in strats])
            tts["dets"].append(det_entry)

        for p in f.get("primarchs", []):
            rel = f"{folder}/{book.get('primarch_' + p['name'])}.png"
            self.card(rel, html_primarch(f, p, p.get("color") or color), "primarch")
            tts["primarchs"].append({"name": p["name"], "card": rel})

        self.decks[folder] = tts

    # ---------------------------------------------------------------- ordem das cartas no deck
    def keep_order(self, sdir_rel: str, strats: list, sbook: SlugBook) -> list:
        """Mantem a ordem antiga das cartas no sheet. As mesas guardam o deck por posicao
        (CardID 100, 101...), entao mudar a ordem trocaria as imagens das cartas ja nas mesas.
        A ordem fica em .order.json; na primeira vez ela e descoberta comparando o _sheet.png
        antigo com os PNGs individuais antigos."""
        old = self.order.get(sdir_rel)
        if old is None:
            old = guess_sheet_order(self.repo / sdir_rel)
        slugs = [sbook.get(s.get("slug_name") or s["name"]) for s in strats]
        pos = {x: i for i, x in enumerate(old or [])}
        idx = sorted(range(len(strats)), key=lambda i: (pos.get(slugs[i], 10_000), i))
        self.order[sdir_rel] = [slugs[i] for i in idx]
        return [strats[i] for i in idx]

    # ---------------------------------------------------------------- versions.json
    def write_versions(self):
        vpath = self.repo / "versions.json"
        old = json.loads(vpath.read_text("utf-8")) if vpath.exists() else {}
        files = {k: v for k, v in old.items() if not k.startswith("@")}
        scale = dict(old.get("@scale", {}))
        for rel, kind in self.kinds.items():
            # a versao so muda quando a imagem muda: re-render identico (ex.: CSS) nao
            # faz o TTS baixar tudo de novo
            if rel in self.changed or not str(files.get(rel, "")).endswith(SUFFIX[kind]):
                h = self.manifest["cards/" + rel].split(":")[-1]
                files[rel] = h[:8] + SUFFIX[kind]
            if kind in SCALE:
                scale[rel] = SCALE[kind]
        upd = self.repo / "updater.lua"
        lua_tag = None
        if upd.exists():
            m = re.match(r"--wh40k-autoupdate (\w+)", upd.read_text("utf-8"))
            lua_tag = m.group(1) if m else None
        body = dict(sorted(files.items()))
        rev = sha1(json.dumps([body, scale, lua_tag], sort_keys=True))[:8]
        out = {"@rev": rev, **body, "@scale": dict(sorted(scale.items()))}
        if lua_tag:
            out["@lua"] = lua_tag
        # mesmo formato do arquivo antigo: uma chave por linha
        lines = ["{"]
        items = list(out.items())
        for i, (k, v) in enumerate(items):
            comma = "," if i < len(items) - 1 else ""
            if isinstance(v, dict):
                lines.append(f'{json.dumps(k)}: {{')
                sub = list(v.items())
                for j, (k2, v2) in enumerate(sub):
                    lines.append(f'{json.dumps(k2)}: {json.dumps(v2)}' + ("," if j < len(sub) - 1 else ""))
                lines.append("}" + comma)
            else:
                lines.append(f"{json.dumps(k)}: {json.dumps(v)}{comma}")
        lines.append("}")
        vpath.write_text("\n".join(lines) + "\n", "utf-8")
        self.mpath.write_text(json.dumps(self.manifest, indent=0, ensure_ascii=False) + "\n", "utf-8")
        self.opath.write_text(json.dumps(self.order, indent=1, ensure_ascii=False, sort_keys=True) + "\n", "utf-8")
        return out

    # ---------------------------------------------------------------- objeto do TTS
    def write_tts(self, versions: dict, out_path: Path):
        lua = (self.repo / "updater.lua").read_text("utf-8") if (self.repo / "updater.lua").exists() else ""
        scale = versions.get("@scale", {})

        def url(rel):
            return f"{RAW_BASE}{GITHUB_REF}/{rel}?v={versions[rel]}"

        def tf(s=1.0):
            return {"posX": 0, "posY": 1, "posZ": 0, "rotX": 0, "rotY": 180, "rotZ": 0,
                    "scaleX": s, "scaleY": 1.0, "scaleZ": s}

        def tile(name, rel):
            return {"Name": "Custom_Tile", "Nickname": name, "Transform": tf(scale.get(rel, 1.0)),
                    "CustomImage": {"ImageURL": url(rel), "ImageSecondaryURL": "", "ImageScalar": 1.0, "WidthScale": 0.0,
                                    "CustomTile": {"Type": 0, "Thickness": 0.1, "Stackable": False, "Stretch": True}},
                    "LuaScript": ""}

        def deck(det, folder):
            n, rel = det["n"], det["sheet"]
            cols = min(n, 10)
            rows = max(2, math.ceil(n / cols))
            cd = {"FaceURL": url(rel), "BackURL": url(f"{folder}/back.png"), "NumWidth": cols, "NumHeight": rows,
                  "BackIsHidden": True, "UniqueBack": False, "Type": 0}
            cards = [{"Name": "Card", "Nickname": det["names"][i], "CardID": 100 + i, "Transform": tf(scale.get(rel, 1.0)),
                      "CustomDeck": {"1": cd}, "LuaScript": ""} for i in range(n)]
            if n == 1:
                return cards[0]
            return {"Name": "Deck", "Nickname": f"{det['name']} Stratagems", "Transform": tf(scale.get(rel, 1.0)),
                    "DeckIDs": [100 + i for i in range(n)], "CustomDeck": {"1": cd}, "ContainedObjects": cards, "LuaScript": ""}

        bags = []
        for folder, t in sorted(self.decks.items()):
            objs = [tile(f"{t['name']} - Army Rules", r) for r in t["army"]]
            objs += [tile(f"{p['name']} (Primarch)", p["card"]) for p in t["primarchs"]]
            for d in t["dets"]:
                det_bag = [tile(d["name"], d["card"])]
                if d["sheet"]:
                    det_bag.append(deck(d, folder))
                objs.append({"Name": "Bag", "Nickname": d["name"], "Transform": tf(), "ContainedObjects": det_bag, "LuaScript": ""})
            bags.append({"Name": "Bag", "Nickname": t["name"], "Transform": tf(), "ContainedObjects": objs, "LuaScript": ""})
        root = {"Name": "Bag", "Nickname": "40K Codex Vault", "Transform": tf(), "ContainedObjects": bags, "LuaScript": lua}
        save = {"SaveName": "", "GameMode": "", "Date": "", "Table": "", "Sky": "", "Note": "", "Rules": "",
                "XmlUI": "", "LuaScript": "", "ObjectStates": [root], "TabStates": {}, "VersionNumber": ""}
        out_path.write_text(json.dumps(save, indent=1, ensure_ascii=False), "utf-8")


# --------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Gera as cartas do 40K Codex Vault")
    ap.add_argument("factions", nargs="*", help="pastas das faccoes (padrao: todas)")
    ap.add_argument("--repo", type=Path, default=HERE.parent, help="clone local do wh40k-tts-cards (padrao: a pasta acima de generator/)")
    ap.add_argument("--data", type=Path, default=HERE / "data", help="pasta dos JSON intermediarios")
    ap.add_argument("--cache", type=Path, default=HERE / "cache", help="cache do HTML do Wahapedia")
    ap.add_argument("--from-json", action="store_true", help="nao baixa nem faz parse; usa --data")
    ap.add_argument("--refetch", action="store_true", help="ignora o cache e baixa de novo")
    ap.add_argument("--force", action="store_true", help="re-renderiza mesmo sem mudanca")
    ap.add_argument("--tts", action="store_true", help="gera 'Codex Vault.json' (objeto salvo do TTS)")
    a = ap.parse_args()

    folders = a.factions or list(FACTIONS)
    bad = [x for x in folders if x not in FACTIONS]
    if bad:
        sys.exit(f"faccao desconhecida: {bad}. Opcoes: {', '.join(FACTIONS)}")

    a.data.mkdir(exist_ok=True)
    b = Build(a.repo, a.force)
    report = errata.Report()
    try:
        for folder in folders:
            jpath = a.data / f"{folder}.json"
            if a.from_json:
                f = json.loads(jpath.read_text("utf-8"))
            else:
                import wahapedia_parser as wp   # parser separado (ver wahapedia_parser.py)
                f = wp.load_faction(folder, FACTIONS[folder], a.cache, refetch=a.refetch)
                jpath.write_text(json.dumps(f, indent=1, ensure_ascii=False), "utf-8")
            f.setdefault("name", FACTIONS[folder][1])
            f = errata.apply(folder, f, report)
            print(f"[{folder}] {len(f.get('detachments', []))} detachments")
            b.faction(folder, f)
    finally:
        if b.r:
            b.r.close()
    report.print()
    v = b.write_versions()
    print(f"renderizadas: {b.rendered} | sem mudanca: {b.skipped} | versions @rev {v['@rev']}")
    if a.tts:
        out = HERE / "Codex Vault.json"
        b.write_tts(v, out)
        print(f"objeto do TTS: {out.resolve()}  (copie para Documents/My Games/Tabletop Simulator/Saves/Saved Objects)")


if __name__ == "__main__":
    main()
