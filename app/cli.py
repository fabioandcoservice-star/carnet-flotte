"""python -m app.cli init | lien adresse@exemple.fr | rappels | modeles-whatsapp | super-admin adresse@exemple.fr"""
import os
import sys
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import auto, creer_lien, rappels, whatsapp
from .models import Base, Super, User, moteur

db = moteur(os.getenv("DATABASE_URL", "sqlite:///flotte.db"))
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "init":
    Base.metadata.create_all(db)
elif cmd == "rappels":
    print(rappels.lancer(db) + auto.quotidien(db), "message(s) envoyé(s)")
elif cmd == "modeles-whatsapp":
    whatsapp.creer_modeles()
elif cmd == "super-admin" and len(sys.argv) > 2:
    with Session(db) as s:
        u = s.scalar(select(User).where(User.email == sys.argv[2].strip().lower()))
        if not u:
            sys.exit("Compte introuvable")
        if not s.get(Super, u.id):
            s.add(Super(user_id=u.id))
            s.commit()
        print(u.email, "est super admin")
elif cmd == "lien" and len(sys.argv) > 2:
    with Session(db) as s:
        u = s.scalar(select(User).where(User.email == sys.argv[2].strip().lower()))
        if not u:
            sys.exit("Compte introuvable")
        j = creer_lien(s, u, 1)
        s.commit()
        print((os.getenv("BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:5000") + "/acces/" + j)
else:
    sys.exit(__doc__)
