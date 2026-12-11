"""
errata.py - aplica as erratas oficiais (Update Log da GW) por cima dos dados do Wahapedia.

O Wahapedia demora (ou esquece) de aplicar algumas erratas. Este modulo le errata.json e corrige
os dados de cada faccao DEPOIS do parse e ANTES do render. O data/<faccao>.json continua guardando
o texto cru do Wahapedia; a errata e reaplicada em toda execucao.

Cada entrada informa o que aconteceu:
  aplicada    - a errata mudou o card
  ja no waha  - o Wahapedia ja tem esse texto: pode apagar a entrada do errata.json
  revisar     - aplicou, mas algo nao bateu (texto antigo nao encontrado, Wahapedia mudou o texto...)
  nao achou   - alvo nao encontrado (nome de detachment/stratagem/regra diferente no Wahapedia?)
  pendente    - errata que precisa de ajuste manual (campo "todo")

Formato do texto novo (campos set.*, append, e o segundo item de replace):
  {WARLORD}        palavra-chave (negrito, caixa alta)
  **texto**        negrito
  _texto_          italico
  linha com "- "   item de lista
  linha em branco  quebra de paragrafo
"""
from __future__ import annotations

import copy
import html as htmllib
import json
import re
from pathlib import Path

ERRATA_FILE = Path(__file__).with_name("errata.json")
SP = "<div class='sp'></div>"
FIELD_KEYS = ("when", "target", "effect", "restrictions")


# --------------------------------------------------------------------------------------
# Texto
# --------------------------------------------------------------------------------------
def key(s: str) -> str:
    """Mesma ideia do key_of do codex_vault: so letras/numeros."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _inline(t: str) -> str:
    t = htmllib.escape(t, quote=False)
    t = re.sub(r"\{([^{}]+)\}", r"<span class='kw'>\1</span>", t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<i>\1</i>", t)
    return t


def md(t: str | None) -> str | None:
    if t is None:
        return None
    out, in_ul = [], False
    for ln in t.split("\n"):
        s = ln.strip()
        if s.startswith("- "):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline(s[2:])}</li>")
            continue
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if not s:
            out.append(SP)
            continue
        if out and not out[-1].endswith(("</ul>", SP)):
            out.append("<br>")
        out.append(_inline(s))
    if in_ul:
        out.append("</ul>")
    return tidy("".join(out))


def tidy(h: str) -> str:
    prev = None
    while prev != h:
        prev = h
        h = re.sub(r"<(li|ul|p|b|i|em|strong|span)(?:\s[^>]*)?>\s*</\1>", "", h)
        h = re.sub(rf"{re.escape(SP)}\s*(<br>\s*)*{re.escape(SP)}", SP, h)
        h = re.sub(r"(<br>\s*){2,}", "<br>", h)
        h = re.sub(rf"<br>\s*({re.escape(SP)}|<ul>)", r"\1", h)
    h = re.sub(rf"^(\s|<br>|{re.escape(SP)})+|(\s|<br>|{re.escape(SP)})+$", "", h)
    return re.sub(r"[ \t\r\n]+", " ", h).strip()


QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "″": '"', "‑": "-", "–": "-", "—": "-", " ": " "})
BLOCK_TAG = re.compile(r"</?(br|li|p|div|ul|table|tr|td|th)\b", re.I)
ENTITY = re.compile(r"&(#\d+|#x[0-9a-fA-F]+|\w+);")


def _plain_index(h: str):
    """Texto normalizado (minusculo, aspas retas, espacos unicos, sem tags) + posicao de cada letra no HTML."""
    chars, spans, i = [], [], 0
    while i < len(h):
        c = h[i]
        if c == "<":
            j = h.find(">", i)
            j = len(h) - 1 if j == -1 else j
            if BLOCK_TAG.match(h, i):
                chars.append(" ")
                spans.append((i, j + 1))
            i = j + 1
            continue
        if c == "&":
            m = ENTITY.match(h, i)
            if m:
                for ch in htmllib.unescape(m.group(0)):
                    chars.append(ch)
                    spans.append((i, m.end()))
                i = m.end()
                continue
        chars.append(c)
        spans.append((i, i + 1))
        i += 1
    text, idx = [], []
    for ch, sp in zip(chars, spans):
        ch = ch.translate(QUOTES).lower()
        if ch.isspace():
            if not text or text[-1] == " ":
                continue
            ch = " "
        text.append(ch)
        idx.append(sp)
    return "".join(text), idx


def _norm_needle(t: str) -> str:
    return " ".join(t.translate(QUOTES).lower().split())


def plain(h) -> str:
    return _plain_index(h or "")[0].strip()


def contains(h: str, text: str) -> bool:
    # sem espacos: o Wahapedia as vezes cola palavras-chave (<kw>KILL</kw><kw>TEAM</kw>)
    return _norm_needle(text).replace(" ", "") in plain(h).replace(" ", "")


def _widen(h: str, s: int, e: int):
    """Inclui no trecho as tags que abrem logo antes e fecham logo depois (ex.: <li>...</li>, <b>...</b>)."""
    left, p = [], s
    while True:
        m = re.search(r"<([a-zA-Z0-9]+)(?:\s[^>]*)?>$", h[:p])
        if not m or m.group(1).lower() == "br":
            break
        left.append((m.start(), m.group(1).lower()))
        p = m.start()
    right, q = [], e
    while True:
        m = re.match(r"\s*</([a-zA-Z0-9]+)\s*>", h[q:])
        if not m:
            break
        right.append((q + m.end(), m.group(1).lower()))
        q += m.end()
    for (ls, ln), (re_, rn) in zip(left, right):
        if ln != rn:
            break
        s, e = ls, re_
    return s, e


def sub_text(h: str, old: str, new_html: str) -> tuple[str, int]:
    """Troca todas as ocorrencias do texto `old` (comparado sem tags/caixa/aspas) por `new_html`."""
    needle = _norm_needle(old).replace(" ", "")      # compara sem espacos (ver contains)
    if not needle:
        return h, 0
    n, start_at = 0, 0
    while True:
        text, idx = _plain_index(h)
        keep = [i for i, c in enumerate(text) if c != " "]
        text, idx = "".join(text[i] for i in keep), [idx[i] for i in keep]
        pos = text.find(needle, start_at)
        if pos < 0:
            break
        s, e = idx[pos][0], idx[pos + len(needle) - 1][1]
        if not new_html:
            s, e = _widen(h, s, e)
        h = h[:s] + new_html + h[e:]
        n += 1
        start_at = len(_plain_index(h[:s] + new_html)[0].replace(" ", ""))
    return (tidy(h) if n else h), n


def _snap(x):
    """Versao 'so texto' de um objeto, para saber se a errata mudou algo de verdade."""
    if isinstance(x, str):
        return plain(x)
    if isinstance(x, list):
        return [_snap(v) for v in x]
    if isinstance(x, dict):
        return {k: _snap(v) for k, v in x.items() if k != "slug_name"}
    return x


# --------------------------------------------------------------------------------------
# Edicao de um objeto (regra, enhancement, habilidade, stratagem)
# --------------------------------------------------------------------------------------
def _edit_texts(get_htmls, set_html, e: dict, notes: list):
    for old, new in e.get("replace", []):
        total = 0
        for i, h in enumerate(get_htmls()):
            h2, n = sub_text(h, old, _inline(new))
            if n:
                set_html(i, h2)
                total += n
        if not total and not e.get("_multi") and not any(contains(h, plain(_inline(new))) for h in get_htmls()):
            notes.append(f"texto nao encontrado: '{old}'")
    for old in e.get("remove", []):
        total = 0
        for i, h in enumerate(get_htmls()):
            h2, n = sub_text(h, old, "")
            if n:
                set_html(i, h2)
                total += n
        if not total and not e.get("_multi"):
            notes.append(f"texto a remover nao encontrado (ja removido?): '{old}'")


def _edit_item(obj: dict, e: dict, notes: list):
    """Regra / enhancement / habilidade: {name, html, legend?, pts?, tags?}"""
    s = e.get("set", {})
    for k in ("name", "pts"):
        if k in s:
            obj[k] = s[k]
    if "legend" in s:
        obj["legend"] = md(s["legend"])
    if "tags" in s:
        obj["tags"] = list(s["tags"])
    if "text" in s:
        obj["html"] = md(s["text"])
    if "append" in e and not contains(obj.get("html", ""), plain(md(e["append"]))):
        obj["html"] = tidy((obj.get("html") or "") + SP + md(e["append"]))

    def put(i, h):
        obj["html"] = h
    _edit_texts(lambda: [obj.get("html", "")], put, e, notes)


def _when(fields) -> str:
    return next((plain(h) for k, h in fields if (k or "").upper() == "WHEN"), "")


def _turn(fields) -> str:
    when = _when(fields)
    if "the fight phase" in when or "any phase" in when:
        return "either"
    if re.search(r"\byour opponent", when):      # "Start of your opponent's Movement phase"
        return "opp"
    if re.search(r"\byour ", when):
        return "your"
    return "either"


def _edit_card(card: dict, e: dict, notes: list, slug_name: str | None = None):
    """Stratagem / carta WHEN-TARGET-EFFECT: {name, cp, turn, fields: [[LABEL, html]]}"""
    s = e.get("set", {})
    if "name" in s:
        if slug_name:
            card.setdefault("slug_name", slug_name)   # arquivo e posicao no deck continuam os mesmos
        card["name"] = s["name"].upper()
    if "cp" in s:
        card["cp"] = s["cp"]
    fields = card.setdefault("fields", [])
    old_when = _when(fields)
    if "fields" in s:                                   # troca o texto todo (some com SECONDARY etc.)
        fields[:] = [[k.upper(), md(v)] for k, v in s["fields"].items()]
    for k in FIELD_KEYS:
        if k in s:
            row = next((r for r in fields if (r[0] or "").upper() == k.upper()), None)
            if row:
                row[1] = md(s[k])
            else:
                fields.append([k.upper(), md(s[k])])
    if _when(fields) != old_when:                       # so mexe na cor do turno se o WHEN mudou
        card["turn"] = _turn(fields)

    def put(i, h):
        fields[i][1] = h
    _edit_texts(lambda: [r[1] for r in fields], put, e, notes)
    fields[:] = [r for r in fields if r[0] or r[1]]


def _run(obj: dict, e: dict, editor, **kw) -> tuple[str, str]:
    original = copy.deepcopy(obj)
    notes: list[str] = []
    editor(obj, e, notes, **kw) if kw else editor(obj, e, notes)
    changed = _snap(obj) != _snap(original)
    if not changed:
        keep = obj.get("slug_name")
        obj.clear()
        obj.update(original)                            # mantem a formatacao do Wahapedia
        if keep:
            obj["slug_name"] = keep
        return ("revisar", "; ".join(notes)) if notes else ("ja no waha", "")
    was = e.get("was")
    if was and not contains(json.dumps(_snap(original), ensure_ascii=False), was):
        notes.append(f"o texto antigo '{was}' nao estava no Wahapedia: ele pode ter mudado de outro jeito, confira")
    return ("revisar", "; ".join(notes)) if notes else ("aplicada", "")


# --------------------------------------------------------------------------------------
# Alvos
# --------------------------------------------------------------------------------------
def _find(items, name, field="name"):
    k = key(name)
    return [x for x in items if key(x.get(field, "")) == k]


def _dets(f: dict, e: dict):
    ds = f.get("detachments", [])
    if e.get("detachment"):
        ds = _find(ds, e["detachment"])
    return ds


def _merge(results: list[tuple[str, str]]) -> tuple[str, str]:
    for st in ("aplicada", "revisar"):
        hit = [m for s, m in results if s == st]
        if hit:
            return st, "; ".join(dict.fromkeys(m for m in hit if m))
    if results and all(s == "ja no waha" for s, _ in results):
        return "ja no waha", ""
    return results[0] if results else ("nao achou", "")


def _group(items: list, e: dict, editor, **kw) -> tuple[str, str]:
    """Aplica a mesma errata em varios itens (ex.: todas as habilidades do primarca)."""
    if len(items) == 1:
        return _run(items[0], e, editor, **kw)
    em = {**e, "_multi": True}
    st, msg = _merge([_run(x, em, editor, **kw) for x in items])
    if st == "ja no waha":
        blob = json.dumps(_snap(items), ensure_ascii=False)
        miss = [old for old, new in e.get("replace", []) if not contains(blob, plain(_inline(new)))]
        if miss:
            return "revisar", "texto nao encontrado: " + ", ".join(f"'{m}'" for m in miss)
    return st, msg


def _target_stratagem(f, e):
    found = []
    for d in _dets(f, e):
        for c in d.get("stratagems", []):
            if key(c["name"]) in (key(e["stratagem"]), key(e.get("set", {}).get("name", "-"))):
                found.append(c)
    if not found:
        return "nao achou", f"stratagem '{e['stratagem']}'" + (f" em '{e['detachment']}'" if e.get("detachment") else "")
    return _group(found, e, _edit_card, slug_name=e["stratagem"])


def _target_enhancement(f, e):
    found = [x for d in _dets(f, e) for x in d.get("enhancements", [])
             if key(x["name"]) in (key(e["enhancement"]), key(e.get("set", {}).get("name", "-")))]
    if not found:
        return "nao achou", f"enhancement '{e['enhancement']}'" + (f" em '{e['detachment']}'" if e.get("detachment") else "")
    return _group(found, e, _edit_item)


def _target_det_rule(f, e):
    ds = _dets(f, e)
    if not ds:
        return "nao achou", f"detachment '{e.get('detachment')}'"
    found = []
    for d in ds:
        rules = d.get("rules") or []
        if e["rule"] == "*":
            found += rules if e.get("replace") or e.get("remove") else rules[:1]
        else:
            found += _find(rules, e["rule"])
    if not found:
        return "nao achou", f"regra '{e['rule']}'" + (f" em '{e['detachment']}'" if e.get("detachment") else "")
    return _group(found, e, _edit_item)


def _army_lists(f, e):
    lists, seen = [], set()
    want = e.get("army_card")
    if not want or want == "army_rules":
        lists.append(f.setdefault("army_rules", []))
    for ac in f.get("army_cards") or []:
        if "army_rules" in ac and (not want or ac.get("slug") == want):
            lists.append(ac["army_rules"])
    out = []
    for lst in lists:
        if id(lst) not in seen:
            seen.add(id(lst))
            out.append(lst)
    return out


def _target_army_rule(f, e):
    results, done = [], set()
    for lst in _army_lists(f, e):
        secs = _find(lst, e["army_rule"])
        if not secs and e.get("add") and not e.get("card"):
            new = {"name": e["army_rule"], "html": md(e.get("set", {}).get("text", ""))}
            lst.append(new)
            done.add(id(new))
            results.append(("aplicada", ""))
            continue
        if not secs:
            results.append(("nao achou", f"regra de exercito '{e['army_rule']}'"))
            continue
        for sec in secs:
            if id(sec) in done:
                continue
            done.add(id(sec))
            if e.get("card"):
                cards = _find(sec.get("cards", []), e["card"])
                if not cards:
                    results.append(("nao achou", f"carta '{e['card']}' em '{e['army_rule']}'"))
                for c in cards:
                    results.append(_run(c, e, _edit_card))
            else:
                results.append(_run(sec, e, _edit_item))
    return _merge(results)


def _target_primarch(f, e):
    ps = _find(f.get("primarchs", []), e["primarch"])
    if not ps:
        return "nao achou", f"primarca '{e['primarch']}'"
    results = []
    for p in ps:
        ab = e.get("ability", "*")
        if ab == "*":
            items = [p["lead"]] + p.get("abilities", [])
        else:
            items = _find([p["lead"]] + p.get("abilities", []), ab)
            if not items:
                results.append(("nao achou", f"habilidade '{ab}' do {p['name']}"))
                continue
            if e.get("delete"):
                p["abilities"] = [a for a in p.get("abilities", []) if a not in items]
                results.append(("aplicada", ""))
                continue
        results.append(_group(items, e, _edit_item))
    return _merge(results)


# --------------------------------------------------------------------------------------
# Entrada
# --------------------------------------------------------------------------------------
class Report:
    ORDER = ("revisar", "nao achou", "erro", "pendente", "aplicada", "ja no waha")

    def __init__(self):
        self.rows: list[tuple[str, str, str, str]] = []

    def add(self, status, eid, folder, msg=""):
        self.rows.append((status, eid, folder, msg))

    def print(self):
        if not self.rows:
            return
        print("\n=== errata ===")
        for st in self.ORDER:
            rows = [r for r in self.rows if r[0] == st]
            if not rows:
                continue
            print(f"-- {st} ({len(rows)})")
            for _, eid, folder, msg in rows:
                print(f"   [{folder}] {eid}" + (f": {msg}" if msg else ""))
        if any(r[0] == "ja no waha" for r in self.rows):
            print("   (entradas 'ja no waha' podem ser apagadas do errata.json)")


_cache: list | None = None


def load(path: Path = ERRATA_FILE) -> list:
    global _cache
    if _cache is None:
        _cache = json.loads(path.read_text("utf-8")).get("errata", []) if path.exists() else []
    return _cache


def apply(folder: str, f: dict, report: Report, errata: list | None = None) -> dict:
    for e in (load() if errata is None else errata):
        facs = e.get("faction")
        facs = [facs] if isinstance(facs, str) else (facs or [])
        if folder not in facs:
            continue
        eid = e.get("id", "?")
        if "todo" in e:
            report.add("pendente", eid, folder, e["todo"])
            continue
        try:
            if "primarch" in e:
                st, msg = _target_primarch(f, e)
            elif "army_rule" in e:
                st, msg = _target_army_rule(f, e)
            elif "stratagem" in e:
                st, msg = _target_stratagem(f, e)
            elif "enhancement" in e:
                st, msg = _target_enhancement(f, e)
            elif "rule" in e:
                st, msg = _target_det_rule(f, e)
            else:
                st, msg = "erro", "entrada sem alvo (army_rule / rule / enhancement / stratagem / primarch)"
        except Exception as ex:                          # uma errata quebrada nao derruba a geracao
            st, msg = "erro", repr(ex)
        report.add(st, eid, folder, msg)
    return f
