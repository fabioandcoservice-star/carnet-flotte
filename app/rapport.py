"""Rapport d'un véhicule ou de tout le parc sur une période, carte d'identité, export Excel."""
import io
from collections import defaultdict
from datetime import date, datetime, timedelta
from flask import Response, abort, g, render_template, request
from .gps import publics
from .regles import echeance, jour, rythme

fr = lambda s: date.fromisoformat(s[:10]).strftime("%d/%m/%Y") if s else ""
frh = lambda s: datetime.fromisoformat(s).strftime("%d/%m/%Y %H:%M") if s and len(s) > 10 else fr(s)
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
TEINTES = {"#f2f4f4": "Blanc", "#20262a": "Noir", "#7d8a8f": "Gris", "#c3cbce": "Argent", "#1f4e8c": "Bleu", "#b3262e": "Rouge", "#2f6b45": "Vert", "#e2b21c": "Jaune", "#d96a1d": "Orange", "#6b4630": "Marron", "#d9c9a8": "Beige"}


def situation(v, remises, sejours, pannes, auj, gps=None):
    """(état, détail). Le garage l'emporte sur la mission, la mission sur la panne."""
    if v.get("sellDate") and v["sellDate"] <= auj.isoformat():
        return "Sorti du parc", fr(v["sellDate"])
    s = next((s for s in sejours if not s.get("fin")), None)
    if s:
        return "Au garage", f"{s['garage']}, depuis le {fr(s['debut'])}"
    r = max(remises, key=lambda r: r["quand"], default=None)
    if r and r["sens"] == "depart":
        return "En mission", r["who"] + (f", {r['mission']}" if r.get("mission") else "") + f", depuis le {fr(r['quand'])}"
    if gps and gps["marche"]:
        return "En déplacement", "vu par GPS, sans prise enregistrée"
    lieu = gps and gps["lieu"] or v.get("parking") or "parking non précisé"
    return ("Immobilisé" if any(p["sev"] == "Immobilisé" and not p.get("done") for p in pannes) else "Disponible"), lieu


def journees(remises, sejours, debut, fin):
    """Jours au garage et en mission. Une journée n'est comptée qu'une fois, le garage d'abord."""
    ga, mi = set(), set()

    def ajouter(e, a, b):
        a, b = max(a, debut), min(b, fin)
        while a <= b:
            e.add(a)
            a += timedelta(days=1)
    for s in sejours:
        ajouter(ga, jour(s["debut"]), jour(s.get("fin")) or fin)
    dep = None
    for r in sorted(remises, key=lambda r: r["quand"]):
        j = date.fromisoformat(r["quand"][:10])
        if r["sens"] == "depart":
            dep = j
        elif dep:
            ajouter(mi, dep, j)
            dep = None
    if dep:
        ajouter(mi, dep, fin)
    return len(ga), len(mi - ga)


def pieces(entrees):
    """Pièces remplacées, avec la distance tenue par la précédente au même emplacement."""
    L, avant = [], {}
    for e in sorted((e for e in entrees if e.get("rp")), key=lambda e: (e["date"], e.get("km") or 0)):
        k = (e["rp"], e.get("rpos") or "")
        p = avant.get(k)
        L.append(e | {"tenu": e["km"] - p["km"] if p and e.get("km") and p.get("km") and e["km"] >= p["km"] else None})
        avant[k] = e
    return L


def calculer(d, debut, fin, auj, gps={}):
    """d : {collection: [dict avec id]} déjà limité aux véhicules voulus."""
    par = {c: defaultdict(list) for c in ("entries", "remises", "sejours", "issues", "affectations", "bookings")}
    for c in par:
        for x in d.get(c, []):
            par[c][x["v"]].append(x)
    a, b, dans = debut.isoformat(), fin.isoformat(), lambda s: bool(s) and debut.isoformat() <= s[:10] <= fin.isoformat()
    jours, F = (min(fin, auj) - debut).days + 1, []
    for v in sorted(d["vehicles"], key=lambda v: v["name"].lower()):
        i = v["id"]
        E, R, S, P, AF = (par[c][i] for c in ("entries", "remises", "sejours", "issues", "affectations"))
        dep = sorted((e for e in E if dans(e["date"]) and e["cat"] != "Relevé km"), key=lambda e: (e["date"], e["id"]))
        cat, four, mois = defaultdict(float), defaultdict(float), defaultdict(float)
        for e in dep:
            if e.get("cost"):
                cat[e["cat"]] += e["cost"]
                four[(e.get("garage") or "").strip() or "Non indiqué"] += e["cost"]
                mois[e["date"][:7]] += e["cost"]
        k = [e["km"] for e in E if e.get("km") and dans(e["date"])] + [r["km"] for r in R if r.get("km") is not None and dans(r["quand"])]
        dist, total = (max(k) - min(k) if len(k) > 1 else 0), sum(cat.values())
        ga, mi = journees(R, S, debut, min(fin, auj)) if jours > 0 else (0, 0)
        M = [(r["quand"], "Départ en mission" if r["sens"] == "depart" else "Retour au parc", ", ".join(x for x in (r["who"], r.get("mission"), r.get("parking") and "garé : " + r["parking"], r.get("note")) if x), r.get("km")) for r in R if dans(r["quand"])]
        M += [(s["debut"], "Entrée au garage", ", ".join(x for x in (s["garage"], s.get("motif")) if x), None) for s in S if dans(s["debut"])]
        M += [(s["fin"], "Sortie du garage", s["garage"], None) for s in S if dans(s.get("fin"))]
        M += [(x["date"], "Affectation", ", ".join(y for y in (x["lieu"], x.get("who")) if y), None) for x in AF if dans(x["date"])]
        r, ech = rythme(v, E), []
        for t in v.get("tasks") or []:
            e = echeance(v, t, r, auj)
            if e and (e[0] or e[1] is not None):
                ech.append({"nom": t["name"], "date": e[0].isoformat() if e[0] else "", "reste": e[1], "retard": bool(e[0] and e[0] < auj)})
        for c, n in (("patente", "Patente"), ("station", "Carte de stationnement")):
            if v.get(c) and v.get(c + "An"):
                ech.append({"nom": f"{n} {v[c + 'An']}", "date": f"{v[c + 'An']}-12-31", "reste": None, "retard": v[c + "An"] < auj.year})
        etat, detail = situation(v, R, S, P, auj, gps.get(i))
        F.append({"v": v, "etat": etat, "detail": detail, "depenses": dep, "cat": sorted(cat.items(), key=lambda x: -x[1]), "four": sorted(four.items(), key=lambda x: -x[1]), "mois": dict(mois), "total": round(total, 2), "km": dist,
                  "litres": sum(e.get("qty") or 0 for e in dep if e["cat"] == "Carburant"), "parkm": total / dist if dist >= 100 and total else None, "garage": ga, "mission": mi, "libre": max(0, jours - ga - mi), "jours": max(jours, 0),
                  "mouvements": sorted(M, key=lambda m: m[0]), "pieces": [p for p in pieces(E) if dans(p["date"])], "autres": [e for e in dep if e.get("pieces") and not e.get("rp")],
                  "pannes": sorted((p for p in P if dans(p["date"]) or dans(p.get("done"))), key=lambda p: p["date"]), "echeances": sorted(ech, key=lambda x: x["date"] or "9"),
                  "affectation": max(AF, key=lambda x: x["date"], default=None)})
    cat, four, mois = defaultdict(float), defaultdict(float), defaultdict(float)
    for f in F:
        for x, y in ((cat, f["cat"]), (four, f["four"]), (mois, f["mois"].items())):
            for n, m in y:
                x[n] += m
    L, m = [], debut.replace(day=1)
    while m <= fin:
        L.append([f"{MOIS[m.month - 1]} {m.year}", round(mois.get(m.isoformat()[:7], 0), 2)])
        m = (m + timedelta(days=32)).replace(day=1)
    return {"fiches": F, "total": round(sum(f["total"] for f in F), 2), "km": sum(f["km"] for f in F), "cat": sorted(cat.items(), key=lambda x: -x[1]), "four": sorted(four.items(), key=lambda x: -x[1]), "mois": L}


def classeur(r, cur):
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    w = openpyxl.Workbook()
    w.remove(w.active)

    def feuille(titre, tetes, lignes):
        f = w.create_sheet(titre)
        for i, l in enumerate([tetes, *lignes], 1):
            for j, x in enumerate(l, 1):
                if isinstance(x, str) and len(x) == 10 and x[4:5] == "-" and jour(x):
                    x = jour(x)
                c = f.cell(i, j, x)
                if isinstance(x, str):
                    c.data_type = "s"  # jamais une formule
                elif isinstance(x, date):
                    c.number_format = "DD/MM/YYYY"
                elif isinstance(x, float):
                    c.number_format = "#,##0" if cur == "XOF" else "#,##0.00"
                if i == 1:
                    c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0C3B46")
        for j, t in enumerate(tetes, 1):
            f.column_dimensions[get_column_letter(j)].width = min(45, max([len(str(t))] + [len(str(l[j - 1] or "")) for l in lignes[:200]]) + 3)
        f.freeze_panes = "A2"
        f.auto_filter.ref = f.dimensions
    F, m = r["fiches"], "FCFA" if cur == "XOF" else "€"
    nom = lambda f: [f["v"]["name"], f["v"].get("plate") or ""]
    feuille("Synthèse", ["Véhicule", "Plaque", "Situation", "Détail", "Affectation", f"Dépenses ({m})", "Km parcourus", f"Coût au km ({m})", "Litres", "Jours en mission", "Jours au garage", "Jours disponibles", "Pannes"],
            [nom(f) + [f["etat"], f["detail"], f["affectation"]["lieu"] if f["affectation"] else "", float(f["total"]), f["km"], round(f["parkm"], 2) if f["parkm"] else None, f["litres"], f["mission"], f["garage"], f["libre"], len(f["pannes"])] for f in F])
    feuille("Dépenses", ["Véhicule", "Plaque", "Date", "Catégorie", "Libellé", "Garage ou fournisseur", f"Coût ({m})", "Km", "Quantité", "Pièces", "Notes"],
            [nom(f) + [e["date"], e["cat"], e.get("label") or "", e.get("garage") or "", float(e["cost"]) if e.get("cost") is not None else None, e.get("km"), e.get("qty"), (e.get("pieces") or "").replace("\n", ", "), e.get("note") or ""] for f in F for e in f["depenses"]])
    feuille("Mouvements", ["Véhicule", "Plaque", "Date", "Heure", "Mouvement", "Détail", "Km"], [nom(f) + [x[0][:10], x[0][11:16], x[1], x[2], x[3]] for f in F for x in f["mouvements"]])
    feuille("Pièces", ["Véhicule", "Plaque", "Date", "Pièce", "Emplacement", "Quantité", "Marque ou référence", "Km", "Précédente a tenu (km)", "Garage", f"Coût ({m})"],
            [nom(f) + [p["date"], p["rp"], p.get("rpos") or "", p.get("rnb"), p.get("rref") or "", p.get("km"), p["tenu"], p.get("garage") or "", float(p["cost"]) if p.get("cost") is not None else None] for f in F for p in f["pieces"]])
    feuille("Pannes", ["Véhicule", "Plaque", "Signalée le", "Panne", "Gravité", "Résolue le"], [nom(f) + [p["date"], p["what"], p["sev"], p.get("done") or ""] for f in F for p in f["pannes"]])
    feuille("Échéances", ["Véhicule", "Plaque", "Échéance", "Date", "Km restants", "En retard"], [nom(f) + [x["nom"], x["date"], x["reste"], "Oui" if x["retard"] else "Non"] for f in F for x in f["echeances"]])
    b = io.BytesIO()
    w.save(b)
    return b.getvalue()


def argent(cur):
    def f(n):
        if n is None:
            return "–"
        return (f"{n:,.0f}" if cur == "XOF" else f"{n:,.2f}").replace(",", "\u202f").replace(".", ",") + ("\u00a0FCFA" if cur == "XOF" else "\u00a0€")
    return f


def brancher(o):
    app, Refus = o.app, o.Refus

    def preparer():
        q = request.args
        debut, fin = jour(q.get("debut")), jour(q.get("fin"))
        if not debut or not fin or debut > fin or (fin - debut).days > 1100 or debut > date.today():
            raise Refus("Période invalide : trois ans au maximum.")
        vs = [x for x in o.docs("vehicles") if o.a_moi(x)]
        if q.get("v"):
            vs = [x for x in vs if x.id == q["v"]] or abort(404)
        elif q.get("client"):
            vs = [x for x in vs if x.data.get("client") == q["client"]]
        ids = {x.id for x in vs}
        d = {"vehicles": [x.data | {"id": x.id} for x in vs]}
        for c in ("entries", "remises", "sejours", "issues", "affectations"):
            d[c] = [x.data | {"id": x.id} for x in o.docs(c) if x.data["v"] in ids]
        s = o.lire("settings", "main")
        conf = s.data if s else {}
        return calculer(d, debut, fin, date.today(), publics(g.s, g.u.org_id, ids)), debut, fin, conf, bool(q.get("v"))

    @app.get("/rapport")
    @o.acces("admin", "equipe", "client")
    def rapport_page():
        r, a, b, conf, seul = preparer()
        entier = a.day == 1 and (b + timedelta(days=1)).day == 1 and (a.year, a.month) == (b.year, b.month)
        return render_template("rapport.html", r=r, periode=f"{MOIS[a.month - 1].capitalize()} {a.year}" if entier else f"Du {fr(a.isoformat())} au {fr(b.isoformat())}", seul=seul, demo=conf.get("demo") == "oui", encours=b > date.today(),
                               marque=conf.get("brand") or g.u.org.nom, argent=argent(conf.get("cur", "EUR")), fr=fr, frh=frh, q=request.query_string.decode(), jourj=fr(date.today().isoformat()), maxi=max([x[1] for x in r["mois"]] + [1]))

    @app.get("/rapport.xlsx")
    @o.acces("admin", "equipe", "client")
    def rapport_excel():
        r, a, b, conf, _ = preparer()
        return Response(classeur(r, conf.get("cur", "EUR")), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f"attachment; filename=rapport-vehicules-{a}-{b}.xlsx"})

    @app.get("/carte/<v>")
    @o.acces()
    def carte_identite(v):
        x = o.lire("vehicles", v[:40])
        if not o.a_moi(x):
            abort(404)
        de = lambda c: [y.data for y in o.docs(c) if y.data["v"] == x.id]
        af, d = sorted(de("affectations"), key=lambda y: y["date"], reverse=True), x.data
        doc = lambda m: next((fr(t["due"]) for t in d.get("tasks") or [] if t["kind"] == "doc" and m in t["name"].lower() and t.get("due")), "")
        s, etat = o.lire("settings", "main"), situation(d, de("remises"), de("sejours"), de("issues"), date.today(), publics(g.s, g.u.org_id, {x.id}).get(x.id) if g.u.role != "conducteur" else None)
        c = o.lire("clients", d["client"]) if d.get("client") else None
        L = [("Marque", d.get("marque")), ("Modèle", d.get("model")), ("Type", d.get("type")), ("Énergie", d.get("fuel")), ("Année", int(d["year"]) if d.get("year") else ""), ("Couleur", TEINTES.get(d.get("color"), "")), ("N° de châssis", d.get("vin")), ("N° de carte grise", d.get("carteGrise")),
             ("Date d'acquisition", fr(d.get("buyDate"))), ("Mise en service", fr(d.get("serviceDate"))), ("Lieu d'affectation", af[0]["lieu"] if af else ""), ("Affecté le", fr(af[0]["date"]) if af else ""), ("Attribué à", (af[0].get("who") if af else "") or d.get("driver")), ("Propriétaire", c.data["name"] if c else ""),
             ("Visite technique", doc("technique")), ("Assurance", doc("assurance")), (f"Patente {d.get('patenteAn') or ''}", d.get("patente")), (f"Stationnement {d.get('stationAn') or ''}", d.get("station")), ("Kilométrage", f"{d['km']:,.0f} km".replace(",", "\u202f") if d.get("km") is not None else ""), ("Situation", ", ".join(y for y in etat if y))]
        return render_template("identite.html", v=d, l=L, id=x.id, af=af, fr=fr, marque=(s.data.get("brand") if s else "") or g.u.org.nom, svg=o.etiquette(x.id), jourj=fr(date.today().isoformat()))
