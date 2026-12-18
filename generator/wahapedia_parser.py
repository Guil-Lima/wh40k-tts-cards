"""
wahapedia_parser.py - le as paginas do Wahapedia (40K 11a edicao) e devolve os dados das cartas.

Usado pelo codex_vault.py. Formato devolvido (tambem salvo em data/<faccao>.json):
{
  "name": "Adeptus Custodes",
  "army_rules": [ {name, html, note?, cards?: [card]} ],
  "army_cards": [ {slug, subtitle, color?, army_rules: [...]} ]      # so quando ha sub-faccoes (ex.: capitulos)
  "detachments": [ {name, dp, force_disposition, rules: [{name, html}], enhancements: [...], stratagems: [card]} ],
  "primarchs":   [ {name, color?, chapter?, uses, uses_sub, lead: {name, html}, abilities: [{name, tags, html}]} ]
}
card = {name, cp?, sub?, turn: your|opp|either, fields: [[LABEL, html], ...], footer?}
"""
from __future__ import annotations

import html as htmllib
import re
import time
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

WAHA = "https://wahapedia.ru/wh40k11ed/factions/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

# Primarcas: pasta -> [(pagina do datasheet, sub-faccao para cor/titulo ou None)]
PRIMARCHS = {
    "death_guard": [("Mortarion", None)],
    "emperors_children": [("Fulgrim", None)],
    "thousand_sons": [("Magnus-The-Red", None)],
    "world_eaters": [("Angron", None)],
    "space_marines": [("Lion-El-jonson", "Dark Angels")],     # o Wahapedia usa 'jonson' minusculo
}
# Cores de sub-faccoes (cartas army_rules_<x> e primarcas de capitulo)
SUBFACTION_COLORS = {
    "Dark Angels": "#274f31", "Space Wolves": "#435f78", "Black Templars": "#303030",
    "Deathwatch": "#2d3139", "Blood Angels": "#6e1010",
}

SKIP_CLASSES = {"ShowFluff", "faq", "faqErrataStrat", "noprint", "tooltip_templates", "page_ads_wrapper",
                "page_breaker_ads", "legend", "legend2", "legend3", "str11Line", "strBg", "str11Bg", "dsModelBase2",
                "faqErrataSpoiler", "errata_H", "errata"}   # blocos "Errata" do proprio Wahapedia: nao sao texto da regra
LABEL_RE = re.compile(r"^[A-Z][A-Z0-9 \-’'/]+:$")


# --------------------------------------------------------------------------------------
# Download
# --------------------------------------------------------------------------------------
def fetch(url: str, cache: Path, refetch: bool = False) -> str:
    cache.mkdir(parents=True, exist_ok=True)
    f = cache / (re.sub(r"[^A-Za-z0-9]+", "_", url.split("/factions/")[-1]).strip("_") + ".html")
    if f.exists() and not refetch:
        return f.read_text("utf-8")
    import requests
    for attempt in range(3):
        r = requests.get(url, headers={"User-Agent": UA}, timeout=60)
        if r.status_code == 200:
            f.write_text(r.text, "utf-8")
            time.sleep(1.5)            # educado com o site
            return r.text
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"falha ao baixar {url}: HTTP {r.status_code}")


# imagens do Wahapedia que sao tabelas (texto transcrito da imagem): grupo -> (cabecalho, linhas)
IMG_TABLES = {
    "ContagionRange": (("Battle round", "Contagion Range"),
                       {"1": ("1st", '3"'), "2": ("2nd", '6"'), "3": ("3rd onwards", '9"')}),
}


def _img_tables(s: BeautifulSoup) -> None:
    for key, (head, rows) in IMG_TABLES.items():
        imgs = [i for i in s.find_all("img") if re.search(key + r"(\d)\.png$", i.get("src", ""))]
        if not imgs:
            continue
        groups: dict[int, list] = {}          # a pagina pode repetir o bloco: uma tabela por bloco
        for i in imgs:
            box = i.find_parent("div", class_="img-opa") or i
            groups.setdefault(id(box.parent), []).append((i, box))
        bg = "style='background-color:#000'"
        for items in groups.values():
            html = "<table class='customTable'><tr>" + "".join(f"<td {bg}>{h}</td>" for h in head) + "</tr>"
            for i, _ in items:
                n = re.search(key + r"(\d)\.png$", i["src"]).group(1)
                html += "<tr>" + "".join(f"<td>{c}</td>" for c in rows[n]) + "</tr>"
            items[0][1].replace_with(BeautifulSoup(html + "</table>", "html.parser"))
            for _, box in items[1:]:
                nxt = box.next_sibling
                if getattr(nxt, "name", None) == "br":
                    nxt.decompose()
                box.decompose()


def soup_of(text: str) -> BeautifulSoup:
    s = BeautifulSoup(text, "html.parser")
    for t in s.select("script, style"):
        t.decompose()
    # dentro de tabelas de dados o "fluff" e o nome da linha (ex.: Deeds dos Imperial Knights): fica
    _img_tables(s)
    for t in s.select("table.customTable .ShowFluff"):
        t.name = "div"
        t["class"] = ["ctfl"]
    for cls in SKIP_CLASSES:
        for t in s.select("." + cls):
            t.decompose()
    return s


# --------------------------------------------------------------------------------------
# HTML do Wahapedia -> HTML simples das cartas
# --------------------------------------------------------------------------------------
def title_case(t: str) -> str:
    return re.sub(r"[A-Za-z’']+", lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), t)


def classes(t: Tag) -> list[str]:
    return t.get("class") or []


def is_tooltip(t: Tag) -> bool:
    return t.name == "span" and any(c.startswith("tooltip") for c in classes(t))


def conv(node, bd: int = 0, tt: bool = False, kwtip: bool = False, link: bool = False) -> str:
    """Converte um no do Wahapedia. Regras de destaque (iguais as cartas antigas):
    - palavra-chave de faccao com tooltip (ADEPTUS CUSTODES) -> 'Adeptus Custodes' normal
    - palavra-chave solta (WARLORD)                           -> negrito em caixa alta
    - termo de regra com tooltip (fall-back move)             -> negrito
    - texto em <b>                                             -> negrito; links -> normal"""
    if isinstance(node, NavigableString):
        if node.__class__.__name__ in ("Comment", "Doctype", "Declaration"):
            return ""
        t = htmllib.escape(str(node), quote=False)
        if kwtip:
            return title_case(t)
        if tt:
            bold = bd != 1
        elif link:
            bold = bd >= 2
        else:
            bold = bd >= 1
        return f"<b>{t}</b>" if bold and t.strip() else t
    if not isinstance(node, Tag):
        return ""
    c = classes(node)
    if set(c) & SKIP_CLASSES or node.name in ("img", "input", "script", "style", "h2", "h3", "h4"):
        return ""

    def kids(**kw):
        a = dict(bd=bd, tt=tt, kwtip=kwtip, link=link)
        a.update(kw)
        return "".join(conv(ch, **a) for ch in node.children)

    n = node.name
    if n in ("b", "strong"):
        return kids(bd=bd + 1)
    if n == "a":
        return kids(link=True)
    if n == "s":
        return title_case(htmllib.escape(node.get_text(), quote=False))
    if is_tooltip(node):
        if node.select_one(".kwb, .kwbo"):
            return kids(kwtip=True)
        return kids(tt=True)
    if n == "span" and ("kwb" in c or "kwbo" in c):
        if kwtip:
            return kids()
        if node.find(is_tooltip) or node.find("a"):
            return kids()
        return f"<span class='kw'>{htmllib.escape(node.get_text(), quote=False)}</span>"
    if n == "span" and "kwn" in c:
        return f"<b>{htmllib.escape(node.get_text(), quote=False)}</b>"
    if n == "br":
        return "<br>"
    if n == "table" and "wTable" in c:
        return weapon_table(node)
    if n == "table" and node.select_one(".cruWEwrapAll"):
        return blessing_rows(node)
    if n == "table" and "customTable" in c:
        return custom_table(node)
    if n == "p" and "impact18" in c:        # titulo de item dentro de uma regra (ex.: Agile Manoeuvres)
        return f"<div class='subh'>{htmllib.escape(node.get_text(' ', strip=True), quote=False)}</div>"
    if n == "div" and ("dsCharWrap" in c or "cruWarpChargeWrap" in c):
        nm = node.select_one(".dsCharName, .cruWarpChargeName")
        vals = [v.get_text(" ", strip=True) for v in node.select(".dsCharValue, .cruWarpChargeTSNumber")]
        if nm:
            names = [x.get_text(" ", strip=True) for x in node.select(".dsCharName, .cruWarpChargeName")]
            if len(names) == len(vals):
                pairs = zip(names, vals)
            else:
                pairs = [(names[0], " ".join(vals))]
            return "".join(f"<span class='stat'><span class='sn'>{htmllib.escape(a)}</span>{htmllib.escape(b)}</span>"
                           for a, b in pairs)
    if n == "span" and "h_custom" in c:
        return f"<b class='hc'>{kids()}</b>"
    if n == "span" and "dplus" in c:
        return "<span class='dplus'>+</span>"
    if n == "span" and "die" in c:          # badge de dado criado por custom_table
        return f"<span class='die'>{htmllib.escape(node.get_text(), quote=False)}</span>"
    if n == "span" and "aeText" in c:
        return f"<b>{kids()}</b>"
    if n == "u":
        return kids()
    if n in ("ul", "li", "i", "em", "p"):
        return f"<{n}>{kids()}</{n}>"
    if n == "div":
        if "stratWrapper_CS" in c and node.select_one(".stratName_CS"):
            return dice_row(node)
        if "ctfl" in c:                     # nome da linha numa customTable (ver soup_of)
            return f"<i class='fl'>{kids()}</i>"
        if "redExample" in c:
            return f"<div class='example'>{kids()}</div>"
        if "frameBright" in c:
            title = node.select_one(".hi_custom")
            tt_ = title.get_text(strip=True) if title else ""
            if title:
                title.decompose()
            body = clean(kids())
            return f"<div class='note'><div class='nt'>{htmllib.escape(tt_)}</div>{body}</div>"
        return f"<div>{kids()}</div>"
    if n == "span" and "hi_custom" in c:
        return f"<b>{kids()}</b>"
    return kids()


def dice_row(w: Tag) -> str:
    """Linha de tabela de D6 do Wahapedia (ex.: Dread abilities dos Chaos Knights):
    nome + numero do dado (classe cruD1..cruD6; 'N/A' = ALWAYS) + texto."""
    nm = w.select_one(".stratName_CS")
    dice = nm.select_one(".cruD6wrap")
    num = ""
    if dice:
        m = re.search(r"cruD(\d)", " ".join(" ".join(classes(t)) for t in dice.find_all(True)))
        num = m.group(1) if m else ("ALWAYS" if "N/A" in dice.get_text() else "")
        dice.decompose()
    name = htmllib.escape(nm.get_text(" ", strip=True), quote=False)
    tx = w.select_one(".stratText_CS")
    body = clean(conv(tx)) if tx else ""
    badge = f"<span class='dd'>{num}</span>" if num else ""
    return f"<div class='drow'><div class='dl'><div class='dn'>{name}</div>{body}</div>{badge}</div>"


def blessing_rows(t: Tag) -> str:
    """Tabela de Blessings of Khorne (World Eaters): nome em p.impact18, dados requeridos em
    .cruWEwrap (cruD1w..cruD6w = um dado, cruPlusw = '+', cruORw = 'OR') + texto."""
    out = []
    for td in t.select("td"):
        nm = td.select_one(".impact18")
        wrap = td.select_one(".cruWEwrapAll")
        if not nm or not wrap:
            continue
        req = []
        for d in wrap.select(".cruWEwrap > div"):
            cl = " ".join(classes(d))
            m = re.search(r"cruD(\d)w", cl)
            if m:
                req.append(f"<span class='die'>{m.group(1)}</span>")
            elif "cruPlusw" in cl:
                req.append("<span class='dplus'>+</span>")
            elif "cruORw" in cl:
                req.append("<span class='dor'>or</span>")
        name = htmllib.escape(nm.get_text(" ", strip=True), quote=False)
        nm.decompose()
        wrap.decompose()
        body = clean("".join(conv(ch) for ch in td.children))
        body = re.sub(r"^<p>(.*)</p>$", r"\1", body.strip(), flags=re.S)
        out.append(f"<div class='drow'><div class='dl'><div class='dn'>{name}</div>{body}</div>"
                   f"<span class='dreq'>{''.join(req)}</span></div>")
    return "".join(out)


DIE_IMG_RE = re.compile(r"/d([1-6])\.png$")
BLANK_DIE_RE = re.compile(r"/d6[a-z]+\.png$")      # ex.: d6ts.png = um D6 qualquer (Psychic test)


def custom_table(t: Tag) -> str:
    """Tabela de dados do Wahapedia (table.customTable: D6, battle size, deeds...) -> tabela real.
    Ícones d1..d6.png viram badges de dado, plus*.png vira '+'; o texto de fluff da celula
    (ex.: nome do Deed dos Imperial Knights) fica em italico; uma 1a linha com uma so celula
    preenchida vira o titulo; linhas em caixa alta ou com fundo colorido viram cabecalho."""
    rows = []
    for tr in t.find_all("tr"):
        if tr.find_parent("table") is not t:
            continue
        cells = []
        for td in tr.find_all("td", recursive=False):
            for img in td.find_all("img"):
                src = img.get("src", "")
                m = DIE_IMG_RE.search(src)
                rep = (f"<span class='die'>{m.group(1)}</span>" if m else
                       "<span class='die'>D6</span>" if BLANK_DIE_RE.search(src) else
                       "<span class='dplus'>+</span>" if "plus" in src else "")
                img.replace_with(BeautifulSoup(rep, "html.parser") if rep else "")
            for d in td.find_all("div", style=re.compile(r"inline-block")):
                for inner in d.find_all("div"):
                    inner.unwrap()
                d.unwrap()
            html = clean(conv(td)).strip()
            span = int(td.get("colspan", 1) or 1)
            rspan = int(td.get("rowspan", 1) or 1)
            bg = "background-color" in (td.get("style") or "")
            cells.append((html, span, bg, td.get_text(" ", strip=True), rspan))
        if any(h for h, *_ in cells):
            rows.append(cells)
    if not rows:
        return ""
    ncol = max(sum(s for _, s, *_ in r) for r in rows)
    title, out, carry = "", [], {}
    first = rows[0]
    if len([c for c in first if c[0]]) == 1 and ncol > 1 and len(rows) > 1:
        title = next(c[0] for c in first if c[0])
        rows = rows[1:]
    def looks_head(r):
        txt = " ".join(c[3] for c in r)
        return any(c[2] for c in r) or bool(txt.upper() == txt and re.search(r"[A-Z]{3}", txt) and len(txt) < 80)
    flags = [looks_head(r) for r in rows]
    nhead = 0
    while nhead < len(rows) and flags[nhead]:
        nhead += 1
    if nhead == len(rows):
        nhead = 0
        while nhead < len(rows) and any(c[2] for c in rows[nhead]):
            nhead += 1
    for ri, r in enumerate(rows):
        head = ri < nhead
        tag = "th" if head else "td"
        used = sum(s for _, s, *_ in r) + carry.pop(ri, 0)
        tds = []
        for i, (h, s, _, _, rs) in enumerate(r):
            for k in range(1, rs):
                carry[ri + k] = carry.get(ri + k, 0) + s
            if i == len(r) - 1 and used < ncol:
                s += ncol - used
            if not h and i == len(r) - 1 and len(r) > 1 and tds:    # celula vazia de enfeite no fim
                prev = tds.pop()
                s += prev[1]
                h, rs = prev[0], prev[2]
            tds.append((h, s, rs))
        def cell(h, s, rs):
            short = len(re.sub(r"<[^>]+>", "", h)) <= 14      # coluna de numero/dado: nao quebra
            attrs = (f" colspan={s}" if s > 1 else "") + (f" rowspan={rs}" if rs > 1 else "") + \
                (" class='n'" if short and not head else "")
            return f"<{tag}{attrs}>{h}</{tag}>"
        out.append("<tr>" + "".join(cell(*t) for t in tds) + "</tr>")
    cap = f"<div class='ctt'>{title}</div>" if title else ""
    return f"<div class='ctw'>{cap}<table class='ct'>{''.join(out)}</table></div>"


def weapon_table(t: Tag) -> str:
    """Tabela de arma (ex.: enhancement que da uma arma) -> tabela compacta."""
    head = [d.get_text(" ", strip=True) for d in t.select("tr:first-child .dsHeader")]
    rows = []
    for tr in t.select("tr.dsWeaponRow"):
        tds = tr.find_all("td", recursive=False)
        nm = tds[0]
        wn = nm.select_one(".dsWeaponName")
        kws = [k.get_text(" ", strip=True) for k in nm.select(".kwbw")]
        name = (wn.get_text(" ", strip=True) if wn else nm.get_text(" ", strip=True))
        name = htmllib.escape(name) + "".join(f" <span class='wk'>[{htmllib.escape(k.upper())}]</span>" for k in kws)
        rows.append([name] + [htmllib.escape(d.get_text(" ", strip=True)) for d in tds[1:]])
    if not rows:
        return ""
    th = "".join(f"<th>{htmllib.escape(h)}</th>" for h in head)
    tb = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table class='wt'><tr>{th}</tr>{tb}</table>"


def clean(h: str) -> str:
    h = re.sub(r"</b>(\s*)<b>", r"\1", h)
    # o Wahapedia cola palavras-chave vizinhas (ADEPTUS|ASTARTES -> "ADEPTUSASTARTES")
    h = h.replace("</span><span class='kw'>", "</span> <span class='kw'>")
    h = re.sub(r"<div>\s*(<br>\s*)*</div>", "", h)
    h = re.sub(r"(<br>\s*){2,}", "<div class='sp'></div>", h)
    h = re.sub(r"<p>\s*</p>", "", h)
    h = re.sub(r"^(\s|<br>|<div class='sp'></div>)+|(\s|<br>|<div class='sp'></div>)+$", "", h)
    h = re.sub(r"<br>\s*(<ul>)", r"\1", h)
    h = re.sub(r"[ \t\r\n]+", " ", h)
    return h.strip()


def conv_nodes(nodes) -> str:
    return clean("".join(conv(n) for n in nodes))


# --------------------------------------------------------------------------------------
# Cartas WHEN / TARGET / EFFECT (stratagems, ka'tah, movimentos especiais)
# --------------------------------------------------------------------------------------
def turn_of(wrap: Tag, fields: list) -> str:
    cl = " ".join(" ".join(classes(t)) for t in wrap.find_all(True))
    if "str11ColorEnemy" in cl or "str11Enemy" in cl:
        return "opp"
    if "str11ColorYour" in cl or "str11Your" in cl:
        return "your"
    if "str11ColorEither" in cl or "str11Either" in cl:
        return "either"
    when = next((re.sub("<[^>]+>", "", h) for k, h in fields if k == "WHEN"), "")
    if when.startswith("Your opponent"):
        return "opp"
    if when.startswith("Your "):
        return "your"
    return "either"


def parse_card(wrap: Tag) -> dict:
    name_el = wrap.select_one(".str11Name")
    num = name_el.select_one(".h_number")
    numtxt = num.get_text(strip=True) if num else ""
    if num:
        num.extract()
    name = name_el.get_text(" ", strip=True) + (f" {numtxt}" if numtxt else "")
    cp = wrap.select_one(".str11CP")
    typ = wrap.select_one(".str11Type")
    text = wrap.select_one(".str11Text")
    if text and not any(isinstance(b, Tag) and LABEL_RE.match(b.get_text(strip=True)) for b in text.find_all("b")):
        for st in list(text.find_all(string=re.compile(r"(^|\n)\s*[A-Z]{4,}:\s"))):
            if st.parent is not text:
                continue
            parts = re.split(r"((?:^|(?<=\n))\s*[A-Z]{4,}:)", str(st))
            new = []
            for part in parts:
                if re.fullmatch(r"\s*[A-Z]{4,}:", part or ""):
                    b = text.parent and BeautifulSoup("", "html.parser").new_tag("b")
                    b.string = part.strip()
                    new.append(b)
                elif part:
                    new.append(NavigableString(part))
            for x in new:
                st.insert_before(x)
            st.extract()
    flat = []
    for ch in (text.children if text else []):
        if isinstance(ch, Tag) and "strGreyBg" in classes(ch):
            flat.extend(list(ch.children) + [NavigableString("\n")])
        else:
            flat.append(ch)
    fields, cur_label, cur = [], None, []
    for ch in flat:
        if isinstance(ch, Tag) and ch.name == "b" and LABEL_RE.match(ch.get_text(strip=True)) and not ch.find(["a", "span"]):
            if cur_label or conv_nodes(cur):
                fields.append([cur_label, conv_nodes(cur)])
            cur_label, cur = ch.get_text(strip=True)[:-1], []
        else:
            cur.append(ch)
    if cur_label or conv_nodes(cur):
        fields.append([cur_label, conv_nodes(cur)])
    card = {"name": name.upper(), "fields": fields}
    if cp:
        card["cp"] = cp.get_text(strip=True)
    if typ:
        card["sub"] = typ.get_text(" ", strip=True)
    card["turn"] = turn_of(wrap, fields)
    return card


# --------------------------------------------------------------------------------------
# Secoes de regras (army rules / detachment rules): h3/h4 + texto + notas + cartas
# --------------------------------------------------------------------------------------
CONTAINER_DIV = {"Columns2", "BreakInsideAvoid", "clFl"}


def walk(node):
    if isinstance(node, NavigableString):
        if str(node).strip():
            yield ("content", node)
        return
    if not isinstance(node, Tag):
        return
    c = set(classes(node))
    if c & SKIP_CLASSES:
        return
    if node.name == "h2":
        yield ("h2", node.get_text(" ", strip=True))
        return
    if node.name in ("h3", "h4"):
        yield ("head", node.get_text(" ", strip=True))
        return
    if "str11Wrap" in c:
        yield ("card", node)
        return
    if "frameBright" in c:
        if node.find("h4", recursive=False) or node.find("h3", recursive=False):
            for ch in node.children:
                yield from walk(ch)
        else:
            yield ("content", node)
        return
    if node.name == "a" and not node.get_text(strip=True):
        return
    if node.name == "table" and (node.select_one(".cruWEwrapAll") or "customTable" in c
                                 or node.select_one("table.customTable")):   # tabela inteira (Blessings, D6, battle size...)
        yield ("content", node)
        return
    # qualquer caixa com titulo dentro e aberta (ex.: Corner16_in do Freeblades), senao o titulo some
    # e o texto gruda na regra anterior
    if node.name == "div" and node.find(["h3", "h4", "h2"]) or \
            node.name == "div" and node.select_one(".str11Wrap") or node.name in ("table", "tbody", "tr", "td"):
        for ch in node.children:
            yield from walk(ch)
        return
    yield ("content", node)


def sections(nodes, stop_h2: set | None = None) -> list[dict]:
    out, cur, buf = [], None, []

    def close():
        nonlocal buf
        if cur is not None:
            extra = conv_nodes(buf)
            if extra:
                cur["html"] = clean(cur.get("html", "") + (" " if cur.get("html") else "") + extra)
        buf = []

    for n in nodes:
        for kind, x in walk(n):
            if kind in ("head", "h2"):     # h2 dentro das regras = regra propria (ex.: Harbingers of Dread)
                close()
                if x.lower() in ("errata", "faq"):
                    cur = None
                    continue
                cur = {"name": x, "html": ""}
                out.append(cur)
            elif kind == "card":
                if cur is None:
                    continue
                close()
                cur.setdefault("cards", []).append(parse_card(x))
            elif cur is not None:
                buf.append(x)
    close()
    return out


# --------------------------------------------------------------------------------------
# Pagina da faccao
# --------------------------------------------------------------------------------------
def parse_faction_page(text: str) -> dict:
    s = soup_of(text)
    h1 = s.find("h1")
    name = h1.get_text(strip=True) if h1 else ""
    data = {"name": name, "army_rules": [], "detachments": [], "subfactions": []}

    ar = s.find("h2", id="Army-Rules")
    if ar is not None:
        nodes, n = [], ar
        while True:
            n = n.find_next_sibling()
            if n is None or n.find("h2", class_="outline_header") or "outline_header" in classes(n):
                break
            nodes.append(n)
        data["army_rules"] = sections(nodes)

    for h in s.find_all("h2", class_="outline_header"):
        box = h.parent
        if "sShowBoardingActions" in classes(box) or h.get("id") in ("Army-Rules", "Boarding-Actions"):
            continue
        dp = h.select_one(".dpPts")
        if dp is None:
            # secao sem DP: regras de sub-faccao (ex.: capitulo) -> army_rules_<x>
            title = h.get_text(" ", strip=True)
            if title not in SUBFACTION_COLORS:      # Introduction, Crusade Rules, Drones... nao sao sub-faccoes
                continue
            secs = sections([x for x in box.children if x is not h])
            if secs:
                data["subfactions"].append({"name": title, "army_rules": secs})
            continue
        fds = [re.sub(r"^Force Disposition:\s*", "", i.get("title", "")) for i in dp.select("img.dpFD")]
        dp_txt = re.sub(r"(\d+)\s*DP", r"\1 DP", dp.get_text(" ", strip=True))
        dname = "".join(t for t in h.contents if isinstance(t, NavigableString)).strip()
        det = {"name": dname, "dp": dp_txt, "force_disposition": " / ".join(fds), "rules": [], "enhancements": [], "stratagems": []}

        # divide a caixa do detachment pelos h2 internos
        part, groups = None, {"rules": [], "enh": [], "strat": []}
        for kind, x in walk(box):
            if kind == "h2":
                low = x.lower()
                part = "rules" if "rule" in low else "enh" if "enhancement" in low else "strat" if "stratagem" in low else None
                continue
            if part:
                groups[part].append((kind, x))

        # regras
        cur, buf = None, []
        def close():
            if cur is not None:
                cur["html"] = conv_nodes(buf)
        for kind, x in groups["rules"]:
            if kind == "head":
                close()
                buf = []
                cur = None if x.lower() in ("errata", "faq") else {"name": x, "html": ""}
                if cur:
                    det["rules"].append(cur)
            elif kind == "content":
                buf.append(x)
        close()

        for td in box.select("td.td_w"):
            ul = td.select_one("ul.EnhancementsPts")
            if not ul:
                continue
            upg = [u.extract().get_text(strip=True) for u in ul.select(".EnhUpgrade")]
            spans = ul.select("li > span")
            ename = spans[0].get_text(" ", strip=True) if spans else ""
            pts = spans[1].get_text(strip=True) if len(spans) > 1 else ""
            ul.extract()
            body = conv_nodes(list(td.children))
            legend = ""
            m = re.match(r"^(?:<p>)?((?:(?!<br>|<ul>|<div|<p>).){0,200}?model only\.)\s*", body)
            if m:
                legend = m.group(1).strip()
                body = clean(body[m.end():])
                body = re.sub(r"^</p>", "", body)
            det["enhancements"].append({"name": ename, "pts": pts, "legend": legend, "html": body, "tags": upg})

        wraps = [x for k, x in groups["strat"] if k == "card"]
        if not wraps:
            # HTML malformado pode deixar os stratagems fora da caixa do detachment:
            # pega os que vem depois deste h2, ate o proximo detachment
            for el in h.find_all_next(lambda t: (t.name == "h2" and "outline_header" in classes(t))
                                      or "str11Wrap" in classes(t)):
                if el.name == "h2":
                    break
                wraps.append(el)
        det["stratagems"] = [parse_card(x) for x in wraps]
        data["detachments"].append(det)

    # "Favoured by" nas habilidades do army rule (ex.: ka'tah dos Custodes)
    fav = {}
    for d in data["detachments"]:
        for r in d["rules"]:
            m = re.search(r"Favoured [^:<]{1,20}:\s*(?:</b>)?\s*([A-Za-z’' ]+?)(?:<|$)", r["html"])
            if m:
                fav.setdefault(m.group(1).strip().upper(), []).append(d["name"])
    for sec in data["army_rules"]:
        for c in sec.get("cards", []):
            if c["name"] in fav:
                c["footer"] = "Favoured by: " + ", ".join(fav[c["name"]])
    return data


# --------------------------------------------------------------------------------------
# Datasheet de primarca
# --------------------------------------------------------------------------------------
NUM = {"one": 1, "two": 2, "three": 3}


def parse_primarch_page(text: str) -> dict:
    s = soup_of(text)
    ds = s.select_one(".datasheet")
    name_el = ds.select_one(".dsH2Header > div")
    name = name_el.get_text(strip=True) if name_el else ""
    right = ds.select_one(".dsRightColFlat") or ds
    abil = {}
    for a in right.select(".dsAbility"):
        b = a.find("b")
        if b and b.get_text(strip=True).endswith(":"):
            abil[b.get_text(strip=True)[:-1].strip().lower()] = a
    lead_name, lead_el, items = None, None, []
    for hdr in ds.select(".dsLeftColFlat .dsHeader, .dsRightColFlat .dsHeader"):
        key = hdr.get_text(" ", strip=True).lower()
        # habilidade lider: mesmo nome da secao (Mortarion) ou que cita "the <secao> section" (Magnus)
        if not key:
            continue
        lead = abil.get(key) or next((a for a in abil.values()
                                      if f"the {key} section" in a.get_text(" ", strip=True).lower()), None)
        if lead is not None:
            lead_name = lead.find("b").get_text(strip=True)[:-1]
            lead_el = lead
            sib = hdr.find_next_sibling()
            while sib is not None and "dsAbility" in classes(sib):
                items.append(sib)
                sib = sib.find_next_sibling()
            break
    if lead_el is None:
        raise ValueError(f"{name}: bloco de habilidades do primarca nao encontrado")

    lead_el.find("b").extract()
    lead_html = re.sub(r"\s*\((?:see|ver) (?:left|right|below|above)\)", "", conv_nodes(list(lead_el.children)))
    plain = re.sub("<[^>]+>", "", lead_html)
    m = re.search(r"select (up to )?(one|two|three) of", plain, re.I)
    if re.search(r"once per turn", plain, re.I):
        uses, sub = "Use 1", "Once per turn"
    elif m:
        n = NUM[m.group(2).lower()]
        uses = f"Up to {n}" if m.group(1) else f"Choose {n}"
        when = re.search(r"At the start of (?:the )?(your opponent’s Command phase|your Command phase|battle round|the battle round)", plain, re.I)
        sub = {"your opponent’s command phase": "Opponent’s Command Phase", "your command phase": "Your Command Phase",
               "battle round": "Start of Battle Round", "the battle round": "Start of Battle Round"}.get(
            when.group(1).lower() if when else "", "")
    else:
        uses, sub = "", ""

    abilities = []
    for it in items:
        b = it.find("b")
        raw = b.get_text(strip=True).rstrip(":") if b else ""
        b.extract() if b else None
        tags = []
        mt = re.match(r"^(.*?)\s*\(([^)]+)\)$", raw)
        if mt:
            raw, tags = mt.group(1), [t.strip() for t in mt.group(2).split(",")]
        abilities.append({"name": raw, "tags": tags, "html": conv_nodes(list(it.children))})
    return {"name": name, "uses": uses, "uses_sub": sub, "lead": {"name": lead_name, "html": lead_html}, "abilities": abilities}


# --------------------------------------------------------------------------------------
# Entrada usada pelo codex_vault.py
# --------------------------------------------------------------------------------------
def slug(name: str) -> str:
    s = name.lower().replace("’", "'").replace("'", "")
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


# Regras que o Wahapedia lista no Army Rules geral mas sao de um capitulo especifico
CHAPTER_RULES = {
    "Heirs of Sigismund": "Black Templars", "Veteran Recruits": "Deathwatch",
    "The Ravenwing": "Dark Angels", "The Deathwing": "Dark Angels",
    "Curse of the Wulfen": "Space Wolves",
}


def group_subrules(rules: list[dict]) -> list[dict]:
    """'X DOCTRINE' logo apos 'Combat Doctrines' viram caixas internas; o 'Unless otherwise stated'
    grudado na ultima doutrina volta para o final da regra mae."""
    out = []
    for r in rules:
        if out and re.fullmatch(r"[A-Z ]+ DOCTRINE", r["name"]) and out[-1]["name"] == "Combat Doctrines":
            out[-1].setdefault("subs", []).append(r)
            continue
        out.append(r)
    for r in out:
        subs = r.pop("subs", None)
        if not subs:
            continue
        tail = ""
        last = subs[-1]
        m = re.search(r"(?:<br>)?\s*(Unless otherwise stated.*)$", last["html"], re.S)
        if m:
            last["html"], tail = last["html"][:m.start()].strip(), m.group(1)
        boxes = "".join(f"<div class='subrule'><div class='sn'>{x['name']}</div>{x['html']}</div>" for x in subs)
        r["html"] = f"{r['html']}{boxes}{f'<div>{tail}</div>' if tail else ''}"
        r["wide"] = True
    return out


def load_faction(folder: str, cfg: tuple, cache: Path, refetch: bool = False, html_file: Path | None = None) -> dict:
    waha_slug, display, _color = cfg
    text = html_file.read_text("utf-8") if html_file else fetch(WAHA + waha_slug + "/", cache, refetch)
    data = parse_faction_page(text)
    data["name"] = display
    data["army_rules"] = group_subrules(data["army_rules"])
    subs = data.pop("subfactions", [])
    moved = {}
    for r in data["army_rules"]:
        if r["name"] in CHAPTER_RULES:
            moved.setdefault(CHAPTER_RULES[r["name"]], []).append(r)
    if moved:
        data["army_rules"] = [r for r in data["army_rules"] if r["name"] not in CHAPTER_RULES]
        for sf in subs:
            sf["army_rules"] = sf["army_rules"] + moved.pop(sf["name"], [])
        subs += [{"name": k, "army_rules": v} for k, v in moved.items()]
    if subs:
        data["army_cards"] = [{"slug": "army_rules"}]
        for sf in subs:
            data["army_cards"].append({
                "slug": "army_rules_" + slug(sf["name"]),
                "subtitle": f"{sf['name']} — Army Rules",
                "color": SUBFACTION_COLORS.get(sf["name"]),
                "army_rules": data["army_rules"] + sf["army_rules"],
            })
    prims = []
    for page, chapter in PRIMARCHS.get(folder, []):
        try:
            p = parse_primarch_page(fetch(WAHA + waha_slug + "/" + page, cache, refetch))
        except Exception as e:                       # um primarca com problema nao derruba a faccao
            print(f"  ! primarca {page}: {e}")
            continue
        if chapter:
            p["chapter"] = chapter
            p["color"] = SUBFACTION_COLORS.get(chapter)
        prims.append(p)
    if prims:
        data["primarchs"] = prims
    return data
