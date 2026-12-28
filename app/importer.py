"""Import du parc depuis Excel ou CSV : lecture, correspondance des colonnes, contrôle, puis enregistrement."""
import csv
import io
import re
import secrets
import unicodedata
import zipfile
from datetime import date, datetime, timedelta
from flask import Response, g, jsonify, request
from .journal import ecarts
from .models import Doc
from .schemas import SCHEMAS, Invalide, nettoyer

MAX_LIGNES, MAX_COL = 1000, 60
# (champ, libellé, motif) : le premier motif qui correspond l'emporte
CHAMPS = [
    ("", "", r"avant vidange"),
    ("buyPrice", "Prix d'achat", r"(prix|cout|montant|valeur).*(achat|acqui)"),
    ("vidInt", "Vidange tous les (km)", r"vidange.*(chaque|tous les|intervalle|periodicite)|(chaque|intervalle|periodicite).*vidange"),
    ("lastKm", "Dernière vidange (km)", r"vidange.*(km|kilom|compteur)|(km|kilom|compteur).*vidange"),
    ("last", "Dernière vidange (date)", r"vidange"),
    ("affDate", "Date d'affectation", r"date.*affect|affect.*date"),
    ("serviceDate", "Date de mise en service", r"mise en (service|circulation)"),
    ("buyDate", "Date d'acquisition", r"acqui|achat|achete"),
    ("affLieu", "Lieu d'affectation", r"affect|\blieu\b|agence|\bsite\b|localisation"),
    ("ct", "Visite technique", r"technique|\bvt\b|\bct\b"),
    ("ins", "Échéance de l'assurance", r"assurance"),
    ("carteGrise", "N° de carte grise", r"carte grise"),
    ("patenteAn", "Année de la patente", r"annee.*patente$|annee patente"),
    ("patente", "N° de patente", r"patente"),
    ("stationAn", "Année de la carte de stationnement", r"^annee.*stationnement"),
    ("station", "N° de carte de stationnement", r"stationnement"),
    ("vin", "N° de châssis", r"chassis|\bvin\b|serie"),
    ("plate", "N° minéralogique", r"mineralogique|immatricul|plaque"),
    ("kmDate", "Date du relevé", r"date.*(releve|kilom|compteur)|releve le"),
    ("km", "Kilométrage", r"kilom|compteur|\bkm\b"),
    ("panne", "Panne en cours", r"panne"),
    ("pieces", "Pièces changées", r"pieces?\b"),
    ("color", "Couleur", r"couleur"),
    ("marque", "Marque", r"marque"),
    ("model", "Modèle", r"modele"),
    ("fuel", "Énergie", r"carburant|energie"),
    ("type", "Type", r"\btype\b|genre|categorie"),
    ("driver", "Conducteur", r"conducteur|chauffeur|utilisateur"),
    ("client", "Client", r"client|proprietaire"),
    ("tank", "Réservoir (litres)", r"reservoir"),
    ("year", "Année", r"annee|millesime"),
    ("note", "Notes", r"note|observation|remarque|commentaire"),
    ("name", "Nom du véhicule", r"\bnom\b|vehicule|designation|libelle"),
]
LIBELLES = {c: l for c, l, _ in CHAMPS if c}
DATES = {"affDate", "serviceDate", "buyDate", "ct", "ins", "last", "kmDate"}
NOMBRES = {"buyPrice", "vidInt", "lastKm", "km", "tank", "year", "patenteAn", "stationAn"}
TEINTES = {"blanc": "#f2f4f4", "noir": "#20262a", "gris": "#7d8a8f", "argent": "#c3cbce", "bleu": "#1f4e8c", "rouge": "#b3262e", "vert": "#2f6b45",
           "jaune": "#e2b21c", "orange": "#d96a1d", "marron": "#6b4630", "beige": "#d9c9a8"}
TYPES = [("Moto", r"moto|scooter|2 roues"), ("Camion", r"camion(?!nette)|poids lourd|\bpl\b|benne|tracteur"), ("Utilitaire", r"utilitaire|fourgon|camionnette|pick|van\b|minibus"),
         ("Voiture", r"voiture|berline|4x4|suv|\bvl\b|vehicule leger|citadine|break|tourisme|station wagon")]
ENERGIES = [("Diesel", r"diesel|gas ?oil|gazole"), ("Hybride", r"hybrid"), ("Électrique", r"electri"), ("GPL", r"gpl"), ("Essence", r"essence|super|sans plomb")]
PLAN = [("Vidange et filtre à huile", 5000, 12), ("Filtre à air", 30000, 24), ("Filtre d'habitacle", 15000, 12), ("Plaquettes et disques (contrôle)", 20000, 12),
        ("Pneus (usure, permutation)", 10000, None), ("Liquide de frein", None, 24), ("Liquide de refroidissement", None, 48), ("Courroie de distribution", 120000, 72), ("Batterie (contrôle)", None, 12)]
PLAN_ELEC = [("Filtre d'habitacle", 15000, 12), ("Plaquettes et disques (contrôle)", 30000, 12), ("Pneus (usure, permutation)", 10000, None), ("Liquide de frein", None, 24), ("Batterie 12 V (contrôle)", None, 12)]
uid = lambda: "i" + secrets.token_hex(8)


def simple(s):
    s = unicodedata.normalize("NFD", str(s or "").lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if unicodedata.category(c) != "Mn")).split())


def deviner(entete):
    """Associe chaque colonne à un champ, sans utiliser deux fois le même."""
    out, pris = [], set()
    for h in entete:
        c = next((c for c, _, m in CHAMPS if re.search(m, simple(h))), "") if simple(h) else ""
        out.append("" if c in pris else c)
        pris.add(out[-1])
    return out


def cellule(x):
    if x is None:
        return ""
    if isinstance(x, datetime):
        x = x.date()
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, float) and x == int(x):
        x = int(x)
    return str(x).strip()[:500]


def lire(nom, b):
    """Renvoie (entête, lignes, tronqué)."""
    if b[:4] == b"PK\x03\x04":
        import openpyxl
        try:
            with zipfile.ZipFile(io.BytesIO(b)) as z:
                if sum(i.file_size for i in z.infolist()) > 80e6:
                    raise Invalide("Ce classeur est trop volumineux.")
            w = openpyxl.load_workbook(io.BytesIO(b), read_only=True, data_only=True)
            feuilles = []
            for f in w.worksheets[:10]:
                f.reset_dimensions()
                feuilles.append([[cellule(c) for c in l] for l in f.iter_rows(max_row=MAX_LIGNES + 30, max_col=MAX_COL, values_only=True)])
        except Invalide:
            raise
        except Exception:
            raise Invalide("Ce fichier Excel est illisible ou protégé par un mot de passe.")
    elif b[:4] == b"\xd0\xcf\x11\xe0":
        raise Invalide("Ancien format .xls ou fichier protégé : ouvrez-le dans Excel et enregistrez-le en .xlsx.")
    else:
        try:
            t = b.decode("utf-8-sig")
        except UnicodeDecodeError:
            t = b.decode("cp1252", "replace")
        if "\x00" in t:
            raise Invalide("Format non reconnu. Utilisez un fichier .xlsx ou .csv.")
        debut = t[:5000]
        sep = max(";,\t", key=debut.count)
        try:
            feuilles = [[[cellule(c) for c in l[:MAX_COL]] for _, l in zip(range(MAX_LIGNES + 30), csv.reader(io.StringIO(t, newline=""), delimiter=sep))]]
        except csv.Error:
            raise Invalide("Ce fichier CSV est illisible.")
    # la ligne d'entête est celle où l'on reconnaît le plus de colonnes, même sous un titre
    score, fi, li = max(((sum(1 for c in set(deviner(l)) if c), -i, -j) for i, f in enumerate(feuilles) for j, l in enumerate(f[:20])), default=(0, 0, 0))
    if score < 2:
        raise Invalide("Aucune ligne d'entête reconnue. Il faut une ligne de titres, comme Marque, N° minéralogique, Kilométrage.")
    f, li = feuilles[-fi], -li
    n = max(len(l) for l in f[li:])
    lignes = [l + [""] * (n - len(l)) for l in f[li + 1:] if any(l)]
    return f[li] + [""] * (n - len(f[li])), lignes[:MAX_LIGNES], len(lignes) > MAX_LIGNES


def en_date(x):
    x = x.strip()
    if m := re.fullmatch(r"(\d{4})-(\d\d?)-(\d\d?)(?:[T ].*)?", x):
        a, mo, j = map(int, m.groups())
    elif m := re.fullmatch(r"(\d\d?)[/.\- ](\d\d?)[/.\- ](\d{4}|\d\d)", x):
        j, mo, a = map(int, m.groups())
        a += 2000 if a < 100 else 0
    elif re.fullmatch(r"\d{5}", x):  # date Excel restée en nombre
        return (date(1899, 12, 30) + timedelta(days=int(x))).isoformat()
    else:
        raise ValueError
    return date(a, mo, j).isoformat()


def en_nombre(x):
    y = re.sub(r"(?i)[\s\u00a0\u202f']|km|kms|fcfa|cfa|€|litres?|l$", "", x)
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", y):
        y = re.sub(r"[.,]", "", y)
    n = float(y.replace(",", "."))
    return int(n) if n == int(n) else n


def convertir(l, corr):
    """Une ligne du fichier devient {champ: valeur}, avec ses erreurs et remarques."""
    d, err, rem = {}, [], []
    for c, x in zip(corr, l):
        if not c or not x or simple(x) in ("", "neant", "n a", "na", "nc"):
            continue
        try:
            if c in DATES:
                d[c] = en_date(x)
            elif c in NOMBRES:
                d[c] = en_nombre(x)
            elif c == "color":
                h = next((v for k, v in TEINTES.items() if simple(x).startswith(k)), None)
                if h:
                    d[c] = h
                else:
                    rem.append(f"couleur « {x} » non reconnue")
            elif c in ("type", "fuel"):
                v = next((v for v, m in (TYPES if c == "type" else ENERGIES) if re.search(m, simple(x))), None)
                d[c] = v or "Autre"
                if not v and simple(x) != "autre":
                    rem.append(f"{LIBELLES[c].lower()} « {x} » classé dans Autre")
            else:
                d[c] = x
        except (ValueError, OverflowError):
            err.append(f"{LIBELLES[c]} illisible : « {x[:40]} »")
    for c in ("patente", "station"):
        if d.get(c) and not d.get(c + "An"):
            d[c + "An"] = date.today().year
    return d, err, rem


cle = lambda s: re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def brancher(o):
    app, Refus = o.app, o.Refus

    @app.post("/api/import/lire")
    @o.acces("admin", "equipe")
    def import_lire():
        o.exiger("importer")
        f = request.files.get("fichier")
        if not f:
            raise Refus("Choisissez un fichier.")
        try:
            e, l, t = lire(f.filename or "", f.read())
        except Invalide as x:
            raise Refus(str(x))
        if not l:
            raise Refus("Le fichier ne contient aucun véhicule sous la ligne de titres.")
        return jsonify(entete=e, lignes=l, tronque=t, corr=deviner(e), champs=[[c, LIBELLES[c]] for c in LIBELLES])

    @app.post("/api/import/valider")
    @o.acces("admin", "equipe")
    def import_valider():
        o.exiger("importer")
        c = request.get_json(silent=True) or {}
        lignes, corr, reel, maj = c.get("lignes"), c.get("corr"), c.get("essai") is False, bool(c.get("maj"))
        if (not isinstance(lignes, list) or not isinstance(corr, list) or not 0 < len(lignes) <= MAX_LIGNES or len(corr) > MAX_COL
                or any(x and x not in LIBELLES for x in corr) or any(not isinstance(l, list) or any(not isinstance(x, str) for x in l) for l in lignes)):
            raise Refus("Données d'import invalides.")
        if len([x for x in corr if x]) != len({x for x in corr if x}):
            raise Refus("Le même champ est choisi pour deux colonnes.")
        if not {"plate", "vin", "name"} & set(corr):
            raise Refus("Il faut au moins le N° minéralogique, le N° de châssis ou le nom du véhicule.")
        existants = o.docs("vehicles")
        par = {("p", cle(d.data.get("plate"))): d for d in existants if cle(d.data.get("plate"))} | {("v", cle(d.data.get("vin"))): d for d in existants if cle(d.data.get("vin"))}
        clients = {simple(d.data["name"]): d.id for d in o.docs("clients")}
        affs = {}
        for a in sorted(o.docs("affectations"), key=lambda a: a.data["date"]):
            affs[a.data["v"]] = a.data["lieu"]
        vus, bilan, defaut = set(), [], c.get("client") if o.lire("clients", str(c.get("client") or "")[:40]) else ""

        def ajouter(coll, data):
            x = Doc(org_id=g.u.org_id, coll=coll, id=uid(), data=nettoyer(SCHEMAS[coll], data), version=1, par=g.u.id)
            if reel:
                g.s.add(x)
                o.tracer("Import", coll, x.id, x.data)
            return x.id

        for i, l in enumerate(lignes):
            d, err, rem = convertir(l, corr)
            cles = [k for k in (("p", cle(d.get("plate"))), ("v", cle(d.get("vin")))) if k[1]]
            trouves = {par[k].id: par[k] for k in cles if k in par}
            nom = d.get("name") or " ".join(x for x in (d.get("marque"), d.get("model")) if x) or d.get("plate") or d.get("vin") or ""
            r = {"ligne": i + 1, "nom": nom, "plaque": d.get("plate", ""), "etat": "neuf", "notes": rem}
            bilan.append(r)
            if not nom:
                err.append("ni nom, ni marque, ni plaque")
            if any(k in vus for k in cles):
                err.append("véhicule déjà présent plus haut dans le fichier")
            if len(trouves) > 1:
                err.append("la plaque et le châssis désignent deux véhicules différents")
            vus |= set(cles)
            if err:
                r.update(etat="erreur", notes=err)
                continue
            vieux = next(iter(trouves.values()), None)
            if vieux and not maj:
                r["etat"] = "ignore"
                continue
            try:
                a = dict(vieux.data) if vieux else {"type": "Voiture", "fuel": "Essence", "color": "#f2f4f4", "client": defaut or "", "name": nom[:120]}
                if not vieux and "fuel" not in d:
                    rem.append("énergie non indiquée : Essence par défaut")
                for k in SCHEMAS["vehicles"]:
                    if k in d and k not in ("client", "km", "kmDate", "tasks"):
                        a[k] = d[k]
                if "pieces" in d:
                    p = "Pièces changées : " + d["pieces"]
                    if p not in (a.get("note") or ""):
                        a["note"] = "\n".join(x for x in (a.get("note"), p) if x)[:2000]
                if "km" in d:
                    if a.get("km") is not None and d["km"] < a["km"]:
                        rem.append("kilométrage inférieur au relevé actuel : conservé tel quel")
                    else:
                        a["km"], a["kmDate"] = d["km"], d.get("kmDate") or date.today().isoformat()
                if "client" in d:
                    if simple(d["client"]) not in clients:
                        clients[simple(d["client"])] = ajouter("clients", {"name": d["client"]})
                        rem.append(f"client « {d['client']} » créé")
                    a["client"] = clients[simple(d["client"])]
                T = [dict(t) for t in a.get("tasks") or []]
                if not vieux:
                    T = [{"id": uid(), "kind": "doc", "name": n, "months": 12} for n in ("Assurance", "Visite technique")]
                    T += [{"id": uid(), "kind": "rev", "name": n, "km": k, "months": m} for n, k, m in (PLAN_ELEC if a["fuel"] == "Électrique" else PLAN)]

                def tache(motif, nom, genre, **v):
                    v = {k: x for k, x in v.items() if x is not None}
                    if not v:
                        return
                    t = next((t for t in T if t["kind"] == genre and re.search(motif, simple(t["name"]))), None)
                    if not t:
                        T.append(t := {"id": uid(), "kind": genre, "name": nom, "months": 12} | ({"km": 5000} if genre == "rev" else {}))
                    t.update(v)
                tache("assurance", "Assurance", "doc", due=d.get("ins"))
                tache("technique", "Visite technique", "doc", due=d.get("ct"))
                tache("vidange", "Vidange et filtre à huile", "rev", km=d.get("vidInt"), lastKm=d.get("lastKm"), lastDate=d.get("last"))
                a["tasks"] = T
                a = nettoyer(SCHEMAS["vehicles"], a)
                if vieux:
                    ch = ecarts(vieux.data, a)
                    r["etat"] = "maj" if ch else "identique"
                    vid = vieux.id
                    if reel and ch:
                        vieux.data, vieux.version = a, vieux.version + 1
                        o.tracer("Import", "vehicles", vid, a, ch)
                else:
                    vid = ajouter("vehicles", a)
                if d.get("affLieu") and affs.get(vid) != d["affLieu"]:
                    ajouter("affectations", {"v": vid, "lieu": d["affLieu"], "who": d.get("driver", ""), "date": d.get("affDate") or date.today().isoformat()})
                    if r["etat"] == "identique":
                        r["etat"] = "maj"
                if d.get("panne") and not vieux and simple(d["panne"]) not in ("non", "aucune", "ras", "rien", "0"):
                    ajouter("issues", {"v": vid, "what": d["panne"][:200], "sev": "À surveiller", "date": date.today().isoformat(), "who": g.u.nom})
            except Invalide as x:
                k, _, m = str(x).partition(" : ")
                r.update(etat="erreur", notes=[f"{LIBELLES.get(k, k)} : {m}"])
        neufs = sum(r["etat"] == "neuf" for r in bilan)
        if neufs:
            o.place(0 if reel else neufs)  # à l'enregistrement, les nouveaux sont déjà comptés
        if reel:
            g.s.commit()
        return jsonify(bilan=bilan, compte={e: sum(r["etat"] == e for r in bilan) for e in ("neuf", "maj", "identique", "ignore", "erreur")})

    @app.get("/modele-import.xlsx")
    @o.acces("admin", "equipe")
    def import_modele():
        import openpyxl
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
        w = openpyxl.Workbook()
        f = w.active
        f.title = "Véhicules"
        ordre = ["name", "marque", "model", "type", "vin", "plate", "color", "fuel", "buyDate", "serviceDate", "affDate", "affLieu", "driver", "ct", "carteGrise", "patente", "patenteAn",
                 "station", "stationAn", "ins", "km", "lastKm", "last", "vidInt", "panne", "pieces", "client", "note"]
        for i, c in enumerate(ordre, 1):
            x = f.cell(1, i, LIBELLES[c])
            x.font, x.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0C3B46")
            f.column_dimensions[get_column_letter(i)].width = max(15, len(LIBELLES[c]) + 3)
            if c in DATES:
                for l in range(2, 502):
                    f.cell(l, i).number_format = "DD/MM/YYYY"
        f.freeze_panes = "A2"
        a = w.create_sheet("Aide")
        for t in ("Une ligne par véhicule dans la feuille Véhicules.", "Seul le N° minéralogique, le N° de châssis ou le nom est obligatoire.", "Dates au format jour/mois/année.",
                  "Type : Voiture, Utilitaire, Camion, Moto ou Autre.", "Énergie : Essence, Diesel, Hybride, Électrique, GPL ou Autre.", "Couleur : " + ", ".join(k.capitalize() for k in TEINTES) + "."):
            a.append([t])
        a.column_dimensions["A"].width = 80
        b = io.BytesIO()
        w.save(b)
        return Response(b.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": "attachment; filename=modele-import-vehicules.xlsx"})
