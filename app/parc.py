"""Traçabilité du parc : remises, inventaire, stock, fichiers, QR, passeport, journal, GPS."""
import io
import math
import os
import secrets
import threading
from datetime import date, datetime, time, timedelta, timezone
from flask import Response, abort, g, jsonify, redirect, render_template, request, session, url_for
import segno
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from . import courriels, gps, ia, offre, whatsapp
from .gps import distance
from .journal import NOMS, noter, verifier
from .models import Boitier, Code, Doc, EtatGps, Evenement, Fichier, Journal, Org, Position, Rappel, User, maintenant
from .schemas import ID

SIGN = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"%PDF-", "application/pdf"))
COTES = {"avant": "avant", "arriere": "arrière", "gauche": "côté gauche", "droite": "côté droit", "detail": "détail"}


def regles(o, coll, id, data, ancien, v):
    """Règles propres aux enregistrements de traçabilité. Complète data avec ce que seul le serveur peut attester."""
    Refus, ici = o.Refus, datetime.now().isoformat(timespec="minutes")

    def fichier(i, image=True):
        f = g.s.get(Fichier, i)
        if not f or f.org_id != g.u.org_id or f.v != (v.id if v else id) or image and not f.mime.startswith("image/"):
            raise Refus("Photo ou document introuvable.")

    if coll in ("clients", "settings"):
        s = o.lire("settings", "main")
        conf = data if coll == "settings" else s.data if s else {}
        if coll == "settings":
            data["demo"] = s.data.get("demo", "") if s else ""  # la mention « données fictives » ne s'enlève pas
        tel = data["waAdmin"] if coll == "settings" else data["phone"] if data["wa"] else ""
        if data.get("wa") and not data["phone"] or tel and not whatsapp.numero(tel, whatsapp.indicatif(conf)):
            raise Refus("Numéro WhatsApp invalide. Écrivez-le avec l'indicatif, par exemple +225 07 00 00 00 00.")
    elif coll == "remises":
        passees = sorted((d for d in o.docs("remises") if d.data["v"] == v.id), key=lambda d: d.data["quand"] + str(d.version))
        dehors = passees and passees[-1].data["sens"] == "depart"
        if data["sens"] == "depart" and dehors:
            raise Refus(f"Véhicule déjà sorti avec {passees[-1].data['who']}. Enregistrez d'abord son retour.", 409)
        if data["sens"] == "retour" and not dehors:
            raise Refus("Ce véhicule n'est pas sorti.", 409)
        if data["sens"] == "depart":
            if any(i.data["v"] == v.id and i.data["sev"] == "Immobilisé" and not i.data["done"] for i in o.docs("issues")):
                raise Refus("Véhicule immobilisé par une panne ouverte.", 409)
            if any(s.data["v"] == v.id and not s.data["fin"] for s in o.docs("sejours")):
                raise Refus("Véhicule au garage. Enregistrez d'abord sa sortie.", 409)
            r = next((b.data for b in o.docs("bookings") if b.data["v"] == v.id and b.data["from"] <= date.today().isoformat() <= b.data["to"]), None)
            data["reserve"] = r["who"] if r else ""
        if data["km"] is None or data["km"] < (v.data.get("km") or 0):
            raise Refus(f"Kilométrage inférieur au dernier relevé ({v.data.get('km') or 0:.0f} km).")
        for i in [*data["photos"].values(), data["sign"]]:
            fichier(i)
        data.update(quand=datetime.now().isoformat(timespec="seconds"), agent=g.u.nom, depart=passees[-1].id if dehors else "")
        v.data, v.version = {**v.data, "km": data["km"], "kmDate": date.today().isoformat()} | ({"parking": data["parking"]} if data["sens"] == "retour" and data["parking"] else {}), v.version + 1
    elif coll == "entries":
        for k in ("photo", "photoKm"):
            if data[k] and (not ancien or data[k] != ancien.data.get(k)):
                fichier(data[k])
    elif coll == "lieux" and not data["rayon"]:
        raise Refus("Indiquez un rayon.")
    elif coll == "sejours":
        data["auto"] = ancien.data.get("auto", "") if ancien else ""
        if data["fin"] and data["fin"] < data["debut"]:
            raise Refus("La sortie précède l'entrée au garage.")
        if not data["fin"] and any(s.id != id and s.data["v"] == v.id and not s.data["fin"] for s in o.docs("sejours")):
            raise Refus("Ce véhicule est déjà au garage.", 409)
    elif coll == "papiers":
        fichier(data["file"], False)
    elif coll == "vehicles" and data.get("photo") and data["photo"] != (ancien.data.get("photo") if ancien else None):
        fichier(data["photo"])
    elif coll == "mouvements":
        if not o.lire("pieces", data["p"], True):
            raise Refus("Pièce introuvable.", 404)
        if data["v"] and not o.lire("vehicles", data["v"]):
            raise Refus("Véhicule introuvable.", 404)
        stock = sum(m.data["delta"] for m in o.docs("mouvements") if m.data["p"] == data["p"])
        if stock + data["delta"] < 0:
            raise Refus(f"Stock insuffisant : il reste {stock:g}.", 409)
        data["agent"] = g.u.nom
    elif coll == "campagnes":
        if ancien:
            data["attendus"], data["debut"], data["client"] = ancien.data["attendus"], ancien.data["debut"], ancien.data["client"]
        else:
            data["debut"] = ici
            data["attendus"] = [d.id for d in o.docs("vehicles") if (not data["client"] or d.data.get("client") == data["client"])
                                and (not d.data.get("sellDate") or d.data["sellDate"] > date.today().isoformat())]
    elif coll == "scans":
        c = o.lire("campagnes", data["c"])
        if not c or c.data["done"]:
            raise Refus("Cet inventaire est clos.", 409)
        if id != f"{data['c']}-{data['v']}"[:40]:
            raise Refus("Contrôle invalide.")
        data.update(quand=ici, agent=g.u.nom)
    elif coll == "zones" and not data["rayon"]:
        raise Refus("Indiquez un rayon.")


def lire_point(req):
    """Accepte Traccar (serveur ou application) et tout boîtier qui envoie lat, lon et timestamp."""
    j = req.get_json(silent=True) or {}
    p = j.get("position") or j.get("location") or j
    p = {**p, **(p.get("coords") or {})} if isinstance(p, dict) else {}
    val = lambda *n: next((x for k in n for x in (p.get(k), req.values.get(k)) if x not in (None, "")), None)
    try:
        lat, lon, t = float(val("lat", "latitude")), float(val("lon", "lng", "longitude")), val("fixTime", "timestamp", "time")
        if t is None:
            q = maintenant()
        else:
            try:
                n = float(t)
                q = datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc).replace(tzinfo=None)
            except ValueError:
                q = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
                q = q.astimezone(timezone.utc).replace(tzinfo=None) if q.tzinfo else q
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or not maintenant() - timedelta(days=7) < q < maintenant() + timedelta(minutes=10):
        return None
    at = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
    c = next((x for x in (at.get("ignition"), p.get("ignition"), req.values.get("ignition")) if x is not None), None)
    contact = c if isinstance(c, bool) else {"true": True, "1": True, "on": True, "false": False, "0": False, "off": False}.get(str(c).lower())
    return lat, lon, q, contact


def trajets(points):
    """Découpe une suite de points : une pause de plus de 10 minutes termine un trajet."""
    out = []
    for p in points:
        if out and (p.quand - out[-1][-1].quand).total_seconds() <= 600:
            out[-1].append(p)
        else:
            out.append([p])
    ms = lambda q: int(q.replace(tzinfo=timezone.utc).timestamp() * 1000)
    r = []
    for t in out:
        m = sum(distance(a.lat, a.lon, b.lat, b.lon) for a, b in zip(t, t[1:]))
        if m >= 200:
            r.append({"debut": ms(t[0].quand), "fin": ms(t[-1].quand), "metres": round(m), "points": [[round(p.lat, 5), round(p.lon, 5)] for p in t]})
    return r


def brancher(o):
    app, Refus, acces = o.app, o.Refus, o.acces

    def vehicule(id, verrou=False):
        v = o.lire("vehicles", id[:40], verrou)
        if not o.a_moi(v):
            raise Refus("Véhicule introuvable.", 404)
        return v

    # ---------- fichiers
    @app.post("/api/fichiers")
    @acces()
    def fichier_ajouter():
        v, f = vehicule(request.form.get("v", "")), request.files.get("fichier")
        b = f.read() if f else b""
        mt = next((m for s, m in SIGN if b.startswith(s)), None)
        if not mt:
            raise Refus("Format refusé. Envoyez une photo JPEG ou PNG, ou un PDF.")
        total = g.s.scalar(select(func.coalesce(func.sum(Fichier.taille), 0)).where(Fichier.org_id == g.u.org_id))
        if total + len(b) > int(os.getenv("STOCKAGE_MO", "500")) * 1048576:
            raise Refus("L'espace de stockage de votre entreprise est plein.", 413)
        x = Fichier(id=secrets.token_hex(16), org_id=g.u.org_id, v=v.id, nom=(f.filename or "fichier")[-160:], mime=mt, taille=len(b), par=g.u.id, donnees=b)
        g.s.add(x)
        g.s.commit()
        return jsonify(id=x.id)

    @app.get("/api/fichiers/<id>")
    @acces()
    def fichier_lire(id):
        f = g.s.get(Fichier, id)
        if not f or f.org_id != g.u.org_id:
            abort(404)
        vehicule(f.v)
        r = Response(f.donnees, mimetype=f.mime)
        if f.mime == "application/pdf":
            r.headers["Content-Disposition"] = "attachment; filename=document.pdf"
        return r

    # ---------- QR et passeport
    def code(v, genre, creer=True):
        c = g.s.scalar(select(Code).where(Code.org_id == g.u.org_id, Code.v == v, Code.genre == genre))
        if not c and creer:
            c = Code(code=secrets.token_urlsafe(12 if genre == "acces" else 18), org_id=g.u.org_id, v=v, genre=genre)
            g.s.add(c)
            g.s.commit()
        return c

    def qr(url):
        b = io.BytesIO()
        segno.make(url, error="m", micro=False).save(b, kind="svg", scale=4, border=2, xmldecl=False, svgns=True, omitsize=True)
        return b.getvalue().decode()

    @app.get("/q/<c>")
    def qr_ouvrir(c):
        x = g.s.get(Code, c)
        if not x or x.genre != "acces":
            abort(404)
        if not g.u:
            session["suite"] = f"/q/{c}"
            return redirect(url_for("connexion"))
        if x.org_id != g.u.org_id or not o.a_moi(o.lire("vehicles", x.v)):
            raise Refus("Ce véhicule n'est pas rattaché à votre accès.", 403)
        return redirect(f"/#v-{x.v}")

    o.etiquette = lambda v: qr(f"{o.url_base()}/q/{code(v, 'acces').code}")

    @app.get("/api/code/<c>")
    @acces()
    def qr_resoudre(c):
        x = g.s.get(Code, c)
        if not x or x.genre != "acces" or x.org_id != g.u.org_id or not o.a_moi(o.lire("vehicles", x.v)):
            raise Refus("Cette étiquette n'est pas rattachée à votre accès.", 404)
        return jsonify(v=x.v)

    @app.get("/etiquettes")
    @acces("admin", "equipe")
    def etiquettes():
        seul = request.args.get("v")
        vs = [d for d in o.docs("vehicles") if not seul or d.id == seul]
        return render_template("etiquettes.html", l=[{"nom": d.data["name"], "plaque": d.data.get("plate", ""), "svg": qr(f"{o.url_base()}/q/{code(d.id, 'acces').code}")} for d in vs], marque=g.u.org.nom)

    @app.get("/guide/<role>")
    def guide(role):
        if role not in ("conducteur", "client", "gestionnaire"):
            abort(404)
        base, d = o.url_base(), None
        if g.u:
            d = o.lire("settings", "main")
        local = "//localhost" in base or "//127." in base
        return render_template("guide.html", role=role, marque=(d.data.get("brand") if d else "") or "", adresse=None if local else base, svg=None if local else qr(base))

    @app.get("/api/passeport/<v>")
    @acces("admin", "equipe")
    def passeport_etat(v):
        vehicule(v)
        c = code(v, "passeport", False)
        return jsonify(lien=f"{o.url_base()}/p/{c.code}" if c else None)

    @app.put("/api/passeport/<v>")
    @acces("admin", "equipe")
    def passeport_regler(v):
        d, actif = vehicule(v), bool((request.get_json(silent=True) or {}).get("actif"))
        if actif:
            o.exiger("passeport")
        if actif:
            c = code(v, "passeport")
        else:
            g.s.execute(delete(Code).where(Code.org_id == g.u.org_id, Code.v == v, Code.genre == "passeport"))
        o.tracer("Activation" if actif else "Désactivation", "passeport", v, {"v": v, "name": d.data["name"]})
        g.s.commit()
        return jsonify(lien=f"{o.url_base()}/p/{c.code}" if actif else None)

    @app.get("/p/<c>")
    def passeport(c):
        x = g.s.get(Code, c)
        v = g.s.get(Doc, (x.org_id, "vehicles", x.v)) if x and x.genre == "passeport" else None
        if not v or not offre.a(g.s, x.org_id, "passeport"):
            abort(404)
        crea = {j.doc: j.quand.date() for j in g.s.scalars(select(Journal).where(Journal.org_id == x.org_id, Journal.v == x.v, Journal.coll == "entries", Journal.action == "Création"))}
        modif = set(g.s.scalars(select(Journal.doc).where(Journal.org_id == x.org_id, Journal.v == x.v, Journal.coll == "entries", Journal.action == "Modification")))
        L = [d for d in g.s.scalars(select(Doc).where(Doc.org_id == x.org_id, Doc.coll == "entries")) if d.data["v"] == x.v and d.data["cat"] in ("Entretien", "Réparation", "Pneus", "Administratif", "Relevé km")]
        fr = lambda s: date.fromisoformat(s).strftime("%d/%m/%Y")
        lignes = [{"date": fr(d.data["date"]), "quoi": d.data["label"] or d.data["cat"], "km": d.data["km"], "pieces": d.data.get("pieces"), "modif": d.id in modif,
                   "tard": crea[d.id].strftime("%d/%m/%Y") if d.id in crea and (crea[d.id] - date.fromisoformat(d.data["date"])).days > 15 else None}
                  for d in sorted(L, key=lambda d: d.data["date"], reverse=True)]
        km = [(d.data["date"], d.data["km"]) for d in L if d.data["km"]]
        km.sort()
        recul = any(b[1] < a[1] for a, b in zip(km, km[1:]))
        return render_template("passeport.html", v=v.data, km_date=fr(v.data["kmDate"]) if v.data.get("kmDate") else "", lignes=lignes, recul=recul,
                               intact=verifier(g.s, x.org_id)[1] is None, marque=g.s.get(Org, x.org_id).nom, jour=date.today().strftime("%d/%m/%Y"))

    # ---------- journal
    @app.get("/api/journal")
    @acces("admin")
    def journal_lire():
        q = select(Journal).where(Journal.org_id == g.u.org_id)
        if request.args.get("v"):
            q = q.where(Journal.v == request.args["v"])
        if request.args.get("avant", "").isdigit():
            q = q.where(Journal.id < int(request.args["avant"]))
        return jsonify([{"id": j.id, "quand": int(j.quand.replace(tzinfo=timezone.utc).timestamp() * 1000), "nom": j.nom, "action": j.action, "genre": NOMS.get(j.coll, j.coll),
                         "resume": j.resume, "champs": j.champs, "v": j.v} for j in g.s.scalars(q.order_by(Journal.id.desc()).limit(100))])

    @app.get("/api/journal/controle")
    @acces("admin")
    def journal_controle():
        n, casse = verifier(g.s, g.u.org_id)
        return jsonify(lignes=n, intact=casse is None, ligne=casse)

    # ---------- comparaison de photos
    @app.post("/api/comparer/<id>")
    @acces()
    def comparer(id):
        r = o.lire("remises", id)
        if not r or r.data["sens"] != "retour" or not o.a_moi(o.lire("vehicles", r.data["v"])):
            raise Refus("Retour introuvable.", 404)
        d = o.lire("remises", r.data["depart"])
        cotes = [c for c in ("avant", "arriere", "gauche", "droite") if d and c in d.data["photos"] and c in r.data["photos"]]
        if not cotes:
            raise Refus("Il faut une photo du même côté au départ et au retour.")
        if not ia.actif():
            raise Refus("L'expert IA n'est pas activé.", 503)
        images = [(f"{n}, {COTES[c]}", g.s.get(Fichier, x.data["photos"][c]).donnees) for c in cotes for n, x in (("Départ", d), ("Retour", r))]
        o.quota_ia()
        try:
            return jsonify(resultat=ia.demander("compare", "Compare chaque côté.", images))
        except ia.ErreurIA as e:
            raise Refus(str(e), 502)

    # ---------- GPS
    def reglages(s, org):
        d = s.get(Doc, (org, "settings", "main"))
        return d.data if d else {}

    @app.put("/api/gps/<v>")
    @acces("admin")
    def gps_activer(v):
        o.exiger("gps")
        d = vehicule(v)
        if not (request.get_json(silent=True) or {}).get("informe"):
            raise Refus("Confirmez que les conducteurs ont été informés.")
        j = secrets.token_urlsafe(18)
        g.s.execute(delete(Boitier).where(Boitier.org_id == g.u.org_id, Boitier.v == v))
        g.s.add(Boitier(org_id=g.u.org_id, v=v, empreinte=o.empreinte(j)))
        o.tracer("Activation", "gps", v, {"v": v, "name": d.data["name"] + ", conducteurs informés"})
        g.s.commit()
        return jsonify(lien=f"{o.url_base()}/gps/{j}")

    @app.delete("/api/gps/<v>")
    @acces("admin")
    def gps_couper(v):
        d = vehicule(v)
        for t in (Boitier, Position, EtatGps, Evenement):
            g.s.execute(delete(t).where(t.org_id == g.u.org_id, t.v == v))
        o.tracer("Désactivation", "gps", v, {"v": v, "name": d.data["name"]})
        g.s.commit()
        return jsonify(ok=True)

    @app.get("/api/gps")
    @acces("admin", "equipe", "client")
    def gps_liste():
        gps.arrets(o.db, g.u.org_id)
        vs = {d.id for d in o.docs("vehicles") if o.a_moi(d)}
        return jsonify([{"v": b.v, "lat": b.lat, "lon": b.lon, "hors": b.hors, "quand": int(b.quand.replace(tzinfo=timezone.utc).timestamp() * 1000) if b.quand else None}
                        for b in g.s.scalars(select(Boitier).where(Boitier.org_id == g.u.org_id)) if b.v in vs])

    @app.get("/api/gps/<v>/trajets")
    @acces("admin", "equipe", "client")
    def gps_trajets(v):
        vehicule(v)
        try:
            j = date.fromisoformat(request.args.get("jour", ""))
            a, b = (datetime.combine(x, time()).astimezone(timezone.utc).replace(tzinfo=None) for x in (j, j + timedelta(days=1)))
        except (ValueError, OverflowError):
            raise Refus("Date invalide.")
        return jsonify(trajets(g.s.scalars(select(Position).where(Position.org_id == g.u.org_id, Position.v == v, Position.quand >= a, Position.quand < b).order_by(Position.quand)).all()))

    def sans_prise(s, org, v, conf, loc):
        """Prévient l'équipe, une fois par jour, si un véhicule part sans prise enregistrée."""
        if conf.get("autoRelance", "oui") != "oui":
            return
        l = [x.data for x in s.scalars(select(Doc).where(Doc.org_id == org, Doc.coll.in_(["remises", "sejours"]))) if x.data["v"] == v.id]
        r = max((x for x in l if "sens" in x), key=lambda x: x["quand"], default=None)
        cle = f"depart|{v.id}|{loc.date()}"
        if r and r["sens"] == "depart" or any("garage" in x and not x["fin"] for x in l) or s.get(Rappel, (org, cle)):
            return
        s.add(Rappel(org_id=org, cle=cle))
        t = f"{v.data['name']} {v.data.get('plate', '')}".strip() + f" a démarré à {loc.strftime('%H:%M')} sans prise enregistrée"
        dest = s.scalars(select(User.email).where(User.org_id == org, User.role == "admin", User.actif)).all()
        threading.Thread(target=lambda: [courriels.envoyer(e, f"Départ sans prise : {v.data['name']}", t + ".") for e in dest] + [whatsapp.alerter(o.db, org, t)]).start()

    @app.get("/api/gps/<v>/evenements")
    @acces("admin", "equipe", "client")
    def gps_evenements(v):
        vehicule(v)
        try:
            j = date.fromisoformat(request.args.get("jour", ""))
            a, b = (datetime.combine(x, time()).astimezone(timezone.utc).replace(tzinfo=None) for x in (j, j + timedelta(days=1)))
        except (ValueError, OverflowError):
            raise Refus("Date invalide.")
        return jsonify([{"quand": int(e.quand.replace(tzinfo=timezone.utc).timestamp() * 1000), "genre": e.genre, "lieu": e.lieu, "lat": round(e.lat, 5), "lon": round(e.lon, 5)}
                        for e in g.s.scalars(select(Evenement).where(Evenement.org_id == g.u.org_id, Evenement.v == v, Evenement.quand >= a, Evenement.quand < b).order_by(Evenement.quand))])

    @app.route("/gps/<jeton>", methods=["GET", "POST"], endpoint="gps_recevoir")
    def recevoir(jeton):
        with Session(o.db, expire_on_commit=False) as s:
            b = s.scalar(select(Boitier).where(Boitier.empreinte == o.empreinte(jeton)))
            if not b or not offre.a(s, b.org_id, "gps"):
                return "", 404
            p = lire_point(request)
            if not p:
                return "", 400
            lat, lon, q, contact = p
            # verrous dans le même ordre que l'enregistrement d'une fiche : véhicule d'abord
            v = s.get(Doc, (b.org_id, "vehicles", b.v), with_for_update=True)
            s.refresh(b, with_for_update=True)
            conf, loc = reglages(s, b.org_id), q.replace(tzinfo=timezone.utc).astimezone()
            de, a, h = conf.get("gpsDe", "07:00"), conf.get("gpsA", "20:00"), loc.strftime("%H:%M")
            permis = (loc.weekday() < 5 or conf.get("gpsWe") == "oui") and (not de or h >= de) and (not a or h <= a)
            if not permis or not v:
                gps.oublier(s, b.org_id, b.v, lat, lon)
                s.commit()
                return "", 204  # hors plage : rien n'est conservé
            if b.quand and q <= b.quand:
                return "", 204
            if b.quand:
                m, sec = distance(b.lat, b.lon, lat, lon), (q - b.quand).total_seconds()
                if m / max(sec, 1) > 70:  # saut impossible (plus de 250 km/h)
                    return "", 204
            depart = gps.suivre(s, b.org_id, b.v, lat, lon, q, contact)
            if depart:
                sans_prise(s, b.org_id, v, conf, loc)
            if b.quand:
                if m < 30 or sec < 5:
                    s.commit()
                    return "", 204
                km = v.data.get("km")
                if b.base_km != km:
                    b.base_km, b.metres = km, 0
                b.metres += m
                if km is not None and b.metres >= 1000 and (v.data.get("kmDate") or "") < loc.date().isoformat():
                    neuf = km + int(b.metres // 1000)  # au plus une mise à jour du compteur par jour
                    v.data, v.version = {**v.data, "km": neuf, "kmDate": loc.date().isoformat()}, v.version + 1
                    b.metres, b.base_km = b.metres % 1000, neuf
                    noter(s, b.org_id, "GPS", "Modification", "vehicles", v.id, v.id, "Compteur estimé par GPS", {"km": [km, neuf]})
            b.lat, b.lon, b.quand = lat, lon, q
            s.add(Position(org_id=b.org_id, v=b.v, quand=q, lat=lat, lon=lon))
            zs = [z.data for z in s.scalars(select(Doc).where(Doc.org_id == b.org_id, Doc.coll == "zones")) if z.data["v"] in ("", b.v)]
            hors = bool(zs) and all(distance(z["lat"], z["lon"], lat, lon) > z["rayon"] for z in zs)
            if hors and not b.hors:
                noter(s, b.org_id, "GPS", "Alerte", "gps", v.id, v.id, f"{v.data['name']} est sorti de la zone autorisée")
                dest = s.scalars(select(User.email).where(User.org_id == b.org_id, User.role == "admin", User.actif)).all()
                t = f"{v.data['name']} {v.data.get('plate', '')} est sorti de la zone autorisée le {loc.strftime('%d/%m/%Y à %H:%M')}.\n\nCarte : {(os.getenv('BASE_URL') or os.getenv('RENDER_EXTERNAL_URL') or '').rstrip('/')}/#carte"
                threading.Thread(target=lambda: [courriels.envoyer(e, f"Sortie de zone : {v.data['name']}", t) for e in dest] + [whatsapp.alerter(o.db, b.org_id, f"{v.data['name']} {v.data.get('plate', '')} est sorti de la zone autorisée à {loc.strftime('%H:%M')}")]).start()
            b.hors = hors
            s.commit()
            return "", 204
