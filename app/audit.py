"""Audit de parc : constats chiffrés, rapport figé et plan d'action.

Trois montants, jamais additionnés entre eux :
- perte     : dépense probablement excessive, calculée ligne par ligne
- justifier : dépense réelle à laquelle il manque une explication
- valeur    : valeur des véhicules que l'inventaire n'a pas retrouvés
"""
import csv
import hashlib
import io
import json
import secrets
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from flask import Response, abort, g, jsonify, render_template, request
from sqlalchemy import select
from .journal import noter, verifier
from .models import Doc, Journal
from .regles import echeance, jour, rythme

vg = lambda x, f: format(x, f).replace(".", ",")
GRAVITES = ("Critique", "Important", "À améliorer")
STATUTS = ("À lancer", "En cours", "Terminé", "Risque accepté")
fr = lambda s: date.fromisoformat(s[:10]).strftime("%d/%m/%Y") if s else ""


def calculer(d, debut, fin, auj, cout_km=None, prix_litre=None, journal=()):
    """d : {collection: [dict avec id]}. Renvoie un résultat sérialisable, sans arrondi caché."""
    V = {v["id"]: v for v in d["vehicles"] if not v.get("sellDate") or v["sellDate"] > auj.isoformat()}
    ent, rem = defaultdict(list), defaultdict(list)
    for e in d["entries"]:
        if e["v"] in V:
            ent[e["v"]].append(e)
    for r in d["remises"]:
        if r["v"] in V:
            rem[r["v"]].append(r)
    a, b = debut.isoformat(), fin.isoformat()
    dans = lambda s: a <= s[:10] <= b
    nom = lambda i: V[i]["name"] + (f" ({V[i]['plate']})" if V[i].get("plate") else "")
    C = []

    def constat(code, gravite, titre, pourquoi, action, lignes, genre=None, methode=""):
        """lignes : (véhicule, date, détail, montant ou None)"""
        if not lignes:
            return
        m = [x[3] for x in lignes if x[3] is not None]
        C.append({"code": code, "gravite": gravite, "titre": titre, "pourquoi": pourquoi, "action": action, "methode": methode, "genre": genre,
                  "montant": round(sum(m), 2) if genre and m else None, "sans_montant": len(lignes) - len(m) if genre else 0,
                  "lignes": [{"v": x[0], "date": x[1], "detail": x[2], "montant": round(x[3], 2) if x[3] is not None else None} for x in lignes]})

    # repères de coût, tirés des données de la période
    dep = sum(e.get("cost") or 0 for l in ent.values() for e in l if dans(e["date"]))
    dist = 0
    for i, l in ent.items():
        k = [e["km"] for e in l if e.get("km") and dans(e["date"])] + [r["km"] for r in rem[i] if dans(r["quand"])]
        dist += max(k) - min(k) if len(k) > 1 else 0
    ck, ck_source = (cout_km, "fixé pour cet audit") if cout_km else (dep / dist, "dépenses de la période divisées par les kilomètres relevés") if dist >= 500 and dep else (None, "non calculable")

    # 1. inventaire
    clos = sorted((c for c in d["campagnes"] if c.get("done")), key=lambda c: c["done"])
    inv = clos[-1] if clos else None
    if inv:
        vus = {s["v"] for s in d["scans"] if s["c"] == inv["id"]}
        absents = [i for i in inv["attendus"] if i in V and i not in vus]
        constat("inventaire", "Critique", "Véhicules non retrouvés au dernier inventaire", "Un véhicule absent de l'inventaire peut être en mission, prêté, volé ou cédé sans trace.",
                "Localiser chaque véhicule, puis recommencer le contrôle pour les absents.",
                [(nom(i), inv["done"], ("Sorti avec " + max(rem[i], key=lambda r: r["quand"])["who"]) if rem[i] and max(rem[i], key=lambda r: r["quand"])["sens"] == "depart" else "Aucune sortie en cours enregistrée", V[i].get("value")) for i in absents],
                "valeur", f"Inventaire « {inv['name']} » clos le {fr(inv['done'])}. Montant : valeur actuelle indiquée sur la fiche.")
    # 2. kilomètres sans conducteur
    L = []
    for i, l in rem.items():
        l.sort(key=lambda r: r["quand"])
        for x, y in zip(l, l[1:]):
            km = (y.get("km") or 0) - (x.get("km") or 0)
            if x["sens"] == "retour" and y["sens"] == "depart" and km > 20 and dans(y["quand"]):
                L.append((nom(i), y["quand"][:10], f"{km:.0f} km entre le retour de {x['who']} et le départ de {y['who']}", km * ck if ck else None))
    constat("km", "Critique", "Kilomètres parcourus sans conducteur déclaré", "Le véhicule a roulé entre deux remises : usage non autorisé, ou remise oubliée.",
            "Rendre la remise obligatoire à chaque prise de véhicule et faire expliquer ces trajets.", L, "perte", f"Kilomètres au-delà de 20 entre deux remises, multipliés par le coût au kilomètre ({ck_source}).")
    # 3. carburant
    exces, sur, pris = [], [], set()
    for i, l in ent.items():
        P = sorted((e for e in l if e["cat"] == "Carburant" and e.get("qty") and e.get("km")), key=lambda e: e["km"])
        pl = lambda e: e["cost"] / e["qty"] if e.get("cost") else prix_litre
        for e in (e for e in l if e["cat"] == "Carburant" and e.get("qty") and dans(e["date"])):
            t = V[i].get("tank")
            if t and e["qty"] > t * 1.05:
                pris.add(e["id"])
                exces.append((nom(i), e["date"], f"{vg(e['qty'], 'g')} L pour un réservoir de {vg(t, 'g')} L", (e["qty"] - t) * pl(e) if pl(e) else None))
        cs = [(y, y["qty"] / (y["km"] - x["km"]) * 100, y["km"] - x["km"]) for x, y in zip(P, P[1:]) if y["km"] - x["km"] >= 50]
        if len(cs) >= 4:
            ref = median(c for _, c, _ in cs)
            for e, c, km in cs:
                if dans(e["date"]) and e["id"] not in pris and c > ref * 1.2:
                    sup = (c - ref) * km / 100
                    sur.append((nom(i), e["date"], f"{vg(c, '.1f')} L/100 contre {vg(ref, '.1f')} d'habitude, soit {sup:.0f} L de plus", sup * pl(e) if pl(e) else None))
    constat("reservoir", "Critique", "Pleins supérieurs au réservoir", "La quantité facturée ne peut pas entrer dans le véhicule.",
            "Demander le ticket et l'explication au conducteur, puis exiger une photo de la pompe et du compteur.", exces, "perte", "Litres au-delà de la capacité indiquée, au prix payé par litre. Tolérance de 5 %.")
    constat("conso", "Important", "Surconsommation de carburant", "Un écart isolé peut venir d'un plein incomplet. S'il se répète, il faut chercher une panne ou un détournement.",
            "Contrôler pneus, filtre et freins, puis comparer les trajets et les tickets.", sur, "perte", "Litres au-delà de la consommation médiane du véhicule, si l'écart dépasse 20 % et avec quatre mesures au moins.")
    # 4. dépenses à justifier : une dépense n'est comptée qu'une fois
    vues, doubles, compte = {}, [], set()
    for i, l in ent.items():
        for e in sorted((e for e in l if e.get("cost") and dans(e["date"])), key=lambda e: (e["date"], e["id"])):
            k = (i, e["date"], e["cat"], e["cost"])
            if k in vues:
                compte.add(e["id"])
                doubles.append((nom(i), e["date"], f"{e.get('label') or e['cat']}, même montant et même jour qu'une autre ligne", e["cost"]))
            vues[k] = 1
    constat("doublons", "Important", "Dépenses peut-être enregistrées deux fois", "Même véhicule, même jour, même nature et même montant.", "Rapprocher des factures et supprimer les doubles.", doubles, "justifier", "Montant de la seconde ligne seulement.")
    sans = [(nom(i), e["date"], e.get("label") or e["cat"], e["cost"]) for i, l in ent.items() for e in sorted(l, key=lambda e: e["date"])
            if e.get("cost") and dans(e["date"]) and e["cat"] in ("Entretien", "Réparation", "Pneus", "Carburant", "Autre") and not (e.get("garage") or "").strip() and not (e.get("note") or "").strip() and e["id"] not in compte]
    constat("justificatif", "Important", "Dépenses sans fournisseur ni référence", "Sans fournisseur ni numéro de facture, la dépense ne peut pas être contrôlée.", "Compléter chaque ligne avec le fournisseur et le numéro de facture.", sans, "justifier", "Montant total des lignes concernées.")
    # 5. papiers et entretien
    papiers, retard = [], []
    for i, v in V.items():
        r = rythme(v, ent[i])
        for t in v.get("tasks") or []:
            e = echeance(v, t, r, auj)
            if t["kind"] == "doc" and jour(t.get("due")) and jour(t["due"]) < auj:
                papiers.append((nom(i), t["due"], f"{t['name']}, échéance dépassée depuis {(auj - jour(t['due'])).days} jours", None))
            elif t["kind"] == "rev" and e and e[0] and e[0] < auj:
                retard.append((nom(i), "", f"{t['name']}, " + (f"{-e[1]:.0f} km de dépassement" if e[1] is not None and e[1] < 0 else f"dépassé depuis {(auj - e[0]).days} jours"), None))
        for k, n in (("patente", "Patente"), ("station", "Carte de stationnement")):
            if v.get(k) and v.get(k + "An") and v[k + "An"] < auj.year:
                papiers.append((nom(i), f"{v[k + 'An']}-12-31", f"{n} {v[k + 'An']} non renouvelée", None))
    constat("papiers", "Critique", "Papiers expirés", "Un accident sans assurance valable peut laisser les dommages à la charge de l'organisation.", "Immobiliser les véhicules sans assurance et régulariser les autres papiers.", papiers, methode="Situation au jour du rapport.")
    constat("entretien", "Important", "Révisions en retard", "Un entretien repoussé augmente le risque de panne et de réparation lourde.", "Planifier ces révisions, en commençant par les freins, les pneus et la distribution.", retard, methode="Situation au jour du rapport, kilométrage estimé.")
    # 6. fiabilité des compteurs
    recul = []
    for i, l in ent.items():
        k = sorted((e for e in l if e.get("km")), key=lambda e: (e["date"], e["km"]))
        recul += [(nom(i), y["date"], f"{y['km']:.0f} km après {x['km']:.0f} km le {fr(x['date'])}", None) for x, y in zip(k, k[1:]) if y["km"] < x["km"] and dans(y["date"])]
    constat("compteur", "Important", "Compteurs incohérents", "Un compteur qui recule fausse les révisions, les consommations et la valeur de revente.", "Relever de nouveau le compteur avec une photo.", recul)
    # 7. utilisation
    peu = []
    for i, v in V.items():
        k = sorted([(e["date"], e["km"]) for e in ent[i] if e.get("km")] + ([(v["kmDate"], v["km"])] if v.get("kmDate") and v.get("km") is not None else []))
        if len(k) > 1 and (n := (jour(k[-1][0]) - jour(k[0][0])).days) >= 60:
            m = (k[-1][1] - k[0][1]) / n * 30.4
            if 0 <= m < 400:
                peu.append((nom(i), "", f"{m:.0f} km par mois en moyenne", None))
    constat("usage", "À améliorer", "Véhicules peu utilisés", "Ils coûtent en assurance et en entretien sans rendre beaucoup de service.", "Étudier un partage entre services, une réaffectation ou une cession.", peu, methode="Moins de 400 km par mois, sur 60 jours de relevés au moins.")
    # 8. équipements
    eq = []
    for i, l in rem.items():
        if not l:
            continue
        x = max(l, key=lambda r: r["quand"])
        eq += [(nom(i), x["quand"][:10], f"{q['name']} : {q['etat'].lower()}", None) for q in x.get("equip") or [] if q["etat"] != "Présent"]
    eq += [(nom(q["v"]), q["expire"], f"{q['name']} périmé", None) for q in d["equipements"] if q["v"] in V and q.get("expire") and q["expire"] < auj.isoformat()]
    constat("equipements", "À améliorer", "Équipements manquants, abîmés ou périmés", "Il s'agit souvent d'équipements de sécurité.", "Remplacer et faire signer la remise suivante.", eq)
    # 9. réparations répétées
    rp = []
    for i, l in ent.items():
        x = [e for e in l if e["cat"] == "Réparation" and dans(e["date"])]
        if len(x) >= 3:
            rp.append((nom(i), "", f"{len(x)} réparations sur la période", sum(e.get("cost") or 0 for e in x)))
    constat("reparations", "À améliorer", "Réparations répétées", "Trois réparations ou plus : cause mal traitée, ou véhicule en fin de vie.", "Demander un diagnostic complet et comparer avec un remplacement.", rp, methode="Montants donnés pour information, non ajoutés aux totaux.")
    # 10. traces
    mod = [(nom(j["v"]), j["date"], f"{j['nom']} : {j['texte']}", None) for j in journal if j["v"] in V]
    constat("traces", "Important", "Dépenses ou compteurs modifiés après saisie", "Une correction est normale. Le contrôle consiste à vérifier qu'elle est expliquée.", "Faire valider ces changements par une autre personne que leur auteur.", mod)

    # fiabilité : ce que l'audit n'a pas pu contrôler
    n = len(V)
    part = lambda f: round(100 * sum(1 for i in V if f(i)) / n) if n else 0
    fiab = [["Châssis renseigné", part(lambda i: V[i].get("vin"))], ["Relevé de moins de 45 jours", part(lambda i: jour(V[i].get("kmDate")) and (auj - jour(V[i]["kmDate"])).days <= 45)],
            ["Capacité du réservoir connue", part(lambda i: V[i].get("tank"))], ["Échéance d'assurance connue", part(lambda i: any(t["kind"] == "doc" and "assurance" in t["name"].lower() and t.get("due") for t in V[i].get("tasks") or []))],
            ["Valeur du véhicule connue", part(lambda i: V[i].get("value"))], ["Au moins une remise signée", part(lambda i: rem[i])]]
    lim = []
    if not inv:
        lim.append("Aucun inventaire clos : la présence physique des véhicules n'a pas été contrôlée.")
    elif (auj - jour(inv["done"])).days > 180:
        lim.append(f"Le dernier inventaire date du {fr(inv['done'])} : il devrait être refait.")
    if ck is None:
        lim.append("Le coût au kilomètre n'a pas pu être calculé : les kilomètres sans conducteur ne sont pas chiffrés.")
    lim += [f"{x[0]} : {x[1]} % des véhicules. Les contrôles qui en dépendent sont incomplets." for x in fiab if x[1] < 80]
    C.sort(key=lambda c: (GRAVITES.index(c["gravite"]), -(c["montant"] or 0)))
    tot = {k: round(sum(c["montant"] or 0 for c in C if c["genre"] == k), 2) for k in ("perte", "justifier", "valeur")}
    return {"constats": C, "totaux": tot, "vehicules": n, "depenses": round(dep, 2), "km": round(dist), "cout_km": round(ck, 4) if ck else None, "cout_km_source": ck_source, "fiabilite": fiab, "limites": lim}


def sceau(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def etablir(s, org, auteur, par, debut, fin, client="", cl=None, titre="", cout_km=None, prix_litre=None, ident=None, auj=None):
    """Calcule et enregistre un audit, sans valider la transaction. Renvoie None s'il n'y a aucun véhicule."""
    auj = auj or date.today()
    docs = lambda k: s.scalars(select(Doc).where(Doc.org_id == org.id, Doc.coll == k)).all()
    d = {k: [x.data | {"id": x.id} for x in docs(k)] for k in ("vehicles", "entries", "remises", "campagnes", "scans", "equipements")}
    if client:
        d["vehicles"] = [v for v in d["vehicles"] if v.get("client") == client]
    if not d["vehicles"]:
        return None
    t0, t1 = (datetime.combine(x, time()).astimezone(timezone.utc).replace(tzinfo=None) for x in (debut, fin + timedelta(days=1)))
    J = []
    for j in s.scalars(select(Journal).where(Journal.org_id == org.id, Journal.coll == "entries", Journal.quand >= t0, Journal.quand < t1).order_by(Journal.id)):
        ch = {k: w for k, w in j.champs.items() if k in ("cost", "km", "qty", "date")}
        noms = {"cost": "coût", "km": "compteur", "qty": "quantité", "date": "date"}
        if j.action == "Modification" and ch:
            J.append({"v": j.v, "date": j.quand.date().isoformat(), "nom": j.nom, "texte": ", ".join(f"{noms[k]} {'vide' if a is None else a} → {'vide' if b is None else b}" for k, (a, b) in ch.items())})
        elif j.action == "Suppression" and (ch.get("cost") or [None])[0]:
            J.append({"v": j.v, "date": j.quand.date().isoformat(), "nom": j.nom, "texte": f"suppression d'une dépense de {ch['cost'][0]}"})
    cf = s.get(Doc, (org.id, "settings", "main"))
    conf = cf.data if cf else {}
    res = calculer(d, debut, fin, auj, cout_km, prix_litre, J)
    lignes, casse = verifier(s, org.id)
    res["journal"] = {"lignes": lignes, "intact": casse is None}
    prec = next(iter(sorted((x for x in docs("audits") if x.data["client"] == client), key=lambda x: x.data["cree"], reverse=True)), None)
    x = {"titre": titre or "Audit du parc automobile", "debut": debut.isoformat(), "fin": fin.isoformat(), "client": client, "perimetre": cl.data["name"] if cl else "Tout le parc",
         "cree": datetime.now().isoformat(timespec="seconds"), "auteur": auteur, "entreprise": conf.get("brand") or org.nom, "cur": conf.get("cur", "EUR"), "demo": conf.get("demo") == "oui", "resultat": res,
         "precedent": {k: prec.data[k] for k in ("debut", "fin")} | {"totaux": prec.data["resultat"]["totaux"]} if prec else None}
    x["sceau"] = sceau(x)
    x["plan"] = {}
    n = Doc(org_id=org.id, coll="audits", id=ident or "a" + secrets.token_hex(8), data=x, version=1, par=par)
    s.add(n)
    noter(s, org.id, auteur, "Création", "audits", n.id, "", f"Audit {x['titre']}", {"sceau": [None, x["sceau"]]})
    return n


def brancher(o):
    app, Refus = o.app, o.Refus

    def lire(id, verrou=False):
        x = o.lire("audits", id[:40], verrou)
        return x or abort(404)

    def resume(x):
        return {"id": x.id, **{k: x.data[k] for k in ("titre", "debut", "fin", "cree", "auteur", "perimetre")}, "totaux": x.data["resultat"]["totaux"], "nb": len(x.data["resultat"]["constats"]),
                "faits": sum(p.get("statut") in ("Terminé", "Risque accepté") for p in x.data["plan"].values())}

    @app.get("/api/audits")
    @o.acces("admin")
    def audits_liste():
        return jsonify(sorted((resume(x) for x in o.docs("audits")), key=lambda x: x["cree"], reverse=True))

    @app.post("/api/audits")
    @o.acces("admin")
    def audits_creer():
        o.exiger("audit")
        c = request.get_json(silent=True) or {}
        debut, fin, client = jour(c.get("debut")), jour(c.get("fin")), str(c.get("client") or "")[:40]
        if not debut or not fin or debut > fin or fin > date.today() + timedelta(days=1) or (fin - debut).days > 1100:
            raise Refus("Période invalide : trois ans au maximum, sans dépasser aujourd'hui.")
        nombre = lambda k: c[k] if isinstance(c.get(k), (int, float)) and not isinstance(c.get(k), bool) and 0 < c[k] < 1e6 else None
        cl = o.lire("clients", client) if client else None
        if client and not cl:
            raise Refus("Client introuvable.")
        n = etablir(g.s, g.u.org, g.u.nom, g.u.id, debut, fin, client, cl, str(c.get("titre") or "").strip()[:120], nombre("cout_km"), nombre("prix_litre"))
        if not n:
            raise Refus("Aucun véhicule à auditer.")
        g.s.commit()
        return jsonify(resume(n))

    @app.get("/api/audits/<id>")
    @o.acces("admin")
    def audits_lire(id):
        x = lire(id)
        return jsonify(x.data | {"id": x.id, "_v": x.version, "statuts": STATUTS})

    @app.put("/api/audits/<id>/plan")
    @o.acces("admin")
    def audits_plan(id):
        x, c = lire(id, True), request.get_json(silent=True) or {}
        code = c.get("code")
        q = next((q for q in x.data["resultat"]["constats"] if q["code"] == code), None)
        if not q or c.get("statut") not in STATUTS or c.get("date") and not jour(c["date"]):
            raise Refus("Action invalide.")
        avant = x.data["plan"].get(code, {})
        p = {"statut": c["statut"], "resp": str(c.get("resp") or "").strip()[:120], "date": c.get("date") or "", "reponse": str(c.get("reponse") or "").strip()[:2000]}
        x.data, x.version = {**x.data, "plan": {**x.data["plan"], code: p}}, x.version + 1
        o.tracer("Modification", "audits", id, {"name": f"{x.data['titre']}, {q['titre']}"[:200]}, {k: [avant.get(k), p[k]] for k in p if (avant.get(k) or None) != (p[k] or None)})
        g.s.commit()
        return jsonify(ok=True)

    @app.delete("/api/audits/<id>")
    @o.acces("admin")
    def audits_supprimer(id):
        x = lire(id, True)
        o.tracer("Suppression", "audits", id, {"name": x.data["titre"]}, {"sceau": [x.data["sceau"], None]})
        g.s.delete(x)
        g.s.commit()
        return jsonify(ok=True)

    @app.get("/audit/<id>")
    @o.acces("admin")
    def audit_rapport(id):
        x = lire(id).data
        corps = {k: w for k, w in x.items() if k not in ("sceau", "plan")}

        def argent(n):
            if n is None:
                return "–"
            t = f"{n:,.0f}" if x["cur"] == "XOF" else f"{n:,.2f}"
            return t.replace(",", "\u202f").replace(".", ",") + ("\u00a0FCFA" if x["cur"] == "XOF" else "\u00a0€")
        return render_template("audit.html", a=x, r=x["resultat"], intact=sceau(corps) == x["sceau"], argent=argent, fr=fr, id=id,
                               maxi=max([c["montant"] or 0 for c in x["resultat"]["constats"] if c["genre"] in ("perte", "justifier")] + [1]))

    @app.get("/audit/<id>.csv")
    @o.acces("admin")
    def audit_csv(id):
        x, b = lire(id).data, io.StringIO()
        w = csv.writer(b, delimiter=";")
        w.writerow(["Constat", "Gravité", "Nature du montant", "Véhicule", "Date", "Détail", "Montant"])
        sur = lambda s: "'" + s if s[:1] in "=+-@" else s
        for c in x["resultat"]["constats"]:
            for l in c["lignes"]:
                w.writerow([c["titre"], c["gravite"], {"perte": "Perte estimée", "justifier": "À justifier", "valeur": "Valeur non localisée"}.get(c["genre"], ""), sur(l["v"]), l["date"], sur(l["detail"]), "" if l["montant"] is None else str(l["montant"]).replace(".", ",")])
        return Response("\ufeff" + b.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=audit-parc.csv"})
