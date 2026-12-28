# Carnet de flotte

Application Flask + PostgreSQL. Chaque entreprise a son espace étanche ; dans cet espace, chaque client ne voit que ses véhicules.

| Rôle | Voit | Peut faire |
|---|---|---|
| Administrateur | tout l'espace | tout, dont accès et réglages |
| Équipe | tout l'espace | tout, sauf accès, réglages et suppression de fiches |
| Client | ses véhicules et leurs coûts | relevés, dépenses, réservations, signalements, demandes de RDV |
| Conducteur | les véhicules de son client, sans les coûts | comme le client |

## Essayer sur votre Mac

Installez Python 3.11 ou plus récent (python.org), puis dans le Terminal, depuis ce dossier :

    bash lancer.sh

La première fois, le script installe ce qu'il faut. Ouvrez http://localhost:5050 et touchez « Créer mon espace ». Les données vont dans `flotte.db` : copiez ce fichier dans le nouveau dossier quand vous changez de version. Sur Windows : `py -m venv .venv`, `.venv\Scripts\python -m pip install -r requirements.txt`, puis `.venv\Scripts\python -m flask --app app run --port 5050`.

## Super admin

Le premier compte créé sur une installation est super admin. Il garde son propre espace et gère en plus toutes les entreprises à l'adresse `/super` : création, suspension, date de fin, nombre de véhicules, modules inclus, suppression. Il voit des volumes, pas le contenu des dossiers. En ligne, créez donc votre compte avant de donner le code d'inscription à quelqu'un.

    python -m app.cli super-admin adresse@exemple.fr   # ajouter un autre super admin

La page d'accueil publique affiche l'adresse `CONTACT_EMAIL` si vous la renseignez.

## Mettre en ligne sur Render

1. Mettez ce dossier à la racine d'un dépôt GitHub privé.
2. Dans Render : New > Blueprint, choisissez le dépôt. `render.yaml` crée le service et la base. Les deux plans sont payants : vérifiez le prix affiché avant de valider.
3. Render demande trois valeurs. Vous pouvez les laisser vides et les ajouter plus tard :
   - `EMAIL_FROM` : adresse d'expédition validée chez Brevo
   - `BREVO_API_KEY` : clé API Brevo, pour les invitations et les rappels
   - `ANTHROPIC_API_KEY` : clé API Claude, pour l'expert IA (facturée à l'usage)
4. Copiez `CODE_INSCRIPTION` depuis l'onglet Environment, puis ouvrez `https://votre-adresse/inscription`.
5. Avec votre propre nom de domaine, ajoutez `BASE_URL=https://votre-domaine`.

Le code d'inscription permet de créer une nouvelle entreprise : donnez-le uniquement aux entreprises que vous acceptez, et changez-le quand vous voulez.

## Réglages facultatifs

| Variable | Effet |
|---|---|
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` | SMTP à la place de Brevo |
| `INSCRIPTION=ouverte` | inscription libre, sans code |
| `IA_QUOTA_MENSUEL` | demandes IA par entreprise et par mois (200 par défaut) |
| `ANTHROPIC_MODEL` | modèle utilisé (`claude-sonnet-5-6` par défaut) |
| `TZ` | fuseau horaire, `Africa/Abidjan` par exemple |

## Première connexion

À sa première entrée, chaque personne voit une visite guidée en six étapes, selon son rôle. Elle ne revient pas ensuite ; on la relance depuis Aide. L'administrateur a aussi une liste « Premiers pas » sur le planning, qui se coche seule et peut être masquée. La page de connexion explique comment entrer la première fois.

## Mode simple et guides

Le mode simple réduit l'écran aux gestes courants : prendre, rendre, plein, compteur, panne et échéances urgentes. Les clients et les conducteurs commencent dans ce mode. Pour l'équipe, le réglage de départ est dans Réglages, ou à la création de l'entreprise dans la console super admin. Chacun change de mode en bas de page, sur son appareil. Ce n'est pas un droit d'accès : les droits restent ceux du rôle.

Trois guides d'une page se trouvent dans Aide, et sont publics à `/guide/conducteur`, `/guide/client` et `/guide/gestionnaire`. Une fois en ligne, ils portent le QR code de votre adresse.

## Situation, garage et rapports

- **Situation** de chaque véhicule : Disponible (avec le parking), Réservé, En mission (conducteur et destination), Au garage (garage et motif), Immobilisé. Elle découle des prises, des retours et des passages au garage enregistrés.
- **Délais d'alerte** : Réglages, un délai par type (visite technique, assurance, carte de stationnement, patente) et un nombre de kilomètres pour la vidange. Ils valent aussi pour les e-mails et WhatsApp.
- **Carte d'identité** : fiche du véhicule, à imprimer, avec QR code.
- **Pneus et pièces** : chaque remplacement garde l'emplacement, la référence et le compteur ; l'outil calcule la distance tenue par la pièce précédente au même emplacement.
- **Rapports** : Coûts > Rapports, par mois ou aux dates choisies, pour un véhicule ou tout le parc, en page imprimable ou en Excel. Les conducteurs n'y ont pas accès ; un client ne voit que ses véhicules.

## Audit de parc

Gestion > Audit, réservé aux administrateurs. L'audit porte sur une période et donne trois montants qui ne s'additionnent pas :

- **Perte estimée** : pleins au-delà du réservoir, surconsommation, kilomètres sans conducteur déclaré ;
- **Dépenses à justifier** : doublons possibles, dépenses sans fournisseur ni référence ;
- **Véhicules non retrouvés** : valeur des absents au dernier inventaire clos.

Le rapport est figé à sa création et porte une empreinte : une retouche dans la base s'affiche en tête du rapport. Seul le plan d'action évolue, et chaque changement va au journal. Les limites listent ce que les données ne permettent pas de contrôler : lisez-les avant de présenter un résultat.

**Démonstration** : dans la console super admin, créez une entreprise en cochant « Remplir avec un parc fictif ». La mention « Données fictives » reste sur ses audits.

## Importer un parc

Véhicules > Importer. Fichiers .xlsx ou .csv, 1 000 véhicules et 6 Mo au maximum. Les colonnes sont reconnues d'après leur titre, vous les corrigez si besoin, puis un contrôle liste les erreurs avant l'enregistrement. Un véhicule déjà présent est reconnu à sa plaque ou à son châssis. Le modèle Excel se télécharge sur la même page.

## Traçabilité et inventaire

- **Étiquettes QR** : Véhicules > Étiquettes QR, puis Imprimer. Scanner une étiquette ouvre la fiche, après connexion. Imprimez-les après avoir fixé l'adresse définitive (`BASE_URL`) : elle est inscrite dans le code.
- **Remises** : départ et retour avec compteur, photos, équipements et signature. Une remise enregistrée ne se modifie ni ne se supprime dans l'application.
- **Journal** : chaque ligne porte l'empreinte de la précédente. « Vérifier l'intégrité » détecte une ligne retouchée directement dans la base. Une personne qui aurait accès à la base et recalculerait toute la suite ne serait pas détectée : limitez cet accès.
- **Passeport** : page publique, activée véhicule par véhicule, sans prix ni noms de personnes. Elle affiche des informations déclarées, pas certifiées.
- **Fichiers** : photos et PDF sont stockés dans la base, 500 Mo par entreprise (`STOCKAGE_MO`). Surveillez la taille du disque de la base dans Render.

## Ce que l'outil fait seul

À régler dans Réglages > Automatismes. Les envois demandent que les e-mails soient configurés et que l'outil soit en ligne.
- Relances : véhicule non rendu, garage dépassé, compteur non relevé, stock bas. Au conducteur s'il a un accès au même nom que sur la remise, et aux administrateurs.
- Rapport du mois précédent, avec le fichier Excel, entre le 1er et le 7 : aux administrateurs, et à chaque client pour ses seuls véhicules. Arrêté par défaut.
- Audit du trimestre, début janvier, avril, juillet et octobre. Arrêté par défaut.
- Rendez-vous de révision proposé dans Planning : premier jour ouvré où le véhicule est libre. L'outil ne connaît pas les disponibilités du garage : prévenez-le.
- Liste d'achat dans Inventaire, d'après les seuils de stock.
- Avec une clé IA : lecture du ticket, du compteur et des papiers. Les champs restent à vérifier avant d'enregistrer.

## GPS

Fiche du véhicule > GPS crée une adresse secrète. Elle accepte :
- l'application Traccar Client ou un boîtier qui envoie `lat`, `lon` et `timestamp` ;
- un serveur Traccar qui transfère ses positions en JSON.

Les positions sont gardées 60 jours, et seulement dans les horaires de Réglages (7 h à 20 h en semaine par défaut). Le compteur est estimé au plus une fois par jour. Avant d'activer le suivi de salariés, vérifiez vos obligations : information des personnes, justification, registre des traitements, règles locales (CNIL en France, ARTCI en Côte d'Ivoire). La carte utilise les serveurs publics d'OpenStreetMap, prévus pour un usage modéré : prenez un fournisseur de cartes si le trafic grandit.

### Démarrage et stationnement

Enregistrez d'abord vos parkings et garages dans Carte > Ajouter un lieu.
- Boîtier relié au fil de contact (ACC) : l'outil lit le contact dans `ignition` (`true` ou `false`) et connaît l'heure du démarrage et de l'arrêt.
- Boîtier sans ce fil, ou téléphone : le départ est déduit d'un déplacement de 100 m, l'arrêt de 5 minutes sans bouger.
- Avec un serveur Traccar, réglez-le pour recopier `ignition` dans chaque position (attributs copiés), car certains boîtiers ne l'envoient qu'au changement.
- Un véhicule garé dans un lieu de type Garage y est noté entré ; il est noté sorti quand il se gare ailleurs.
- Un départ sans prise enregistrée prévient les administrateurs, une fois par jour.
- Hors des horaires de suivi, aucun départ ni arrêt n'est enregistré.

## Rappels

Le serveur vérifie les échéances toutes les heures entre 8 h et 20 h et envoie par e-mail, par WhatsApp, ou les deux. Une même étape (à prévoir, 7 jours, retard, veille de RDV) n'est envoyée qu'une fois. Les administrateurs les reçoivent toujours ; les clients seulement si l'option est activée dans Réglages et que leur fiche a un e-mail. Gardez `--workers 1` et un plan payant : un service gratuit s'endort et n'enverrait rien.

## WhatsApp

Les messages partent par l'API Cloud officielle de Meta. Un seul numéro d'envoi sert à toutes les entreprises de l'application ; le nom de chacune figure dans le message.

1. Sur developers.facebook.com, créez une application de type Business et ajoutez le produit WhatsApp. Reliez-y votre entreprise, un numéro dédié et un moyen de paiement.
2. Créez un jeton permanent (utilisateur système, droits `whatsapp_business_messaging` et `whatsapp_business_management`). Le jeton d'essai expire vite.
3. Dans Render, renseignez :
   - `WHATSAPP_TOKEN` : le jeton permanent
   - `WHATSAPP_PHONE_ID` : l'identifiant du numéro (pas le numéro lui-même)
   - `WHATSAPP_WABA_ID` : l'identifiant du compte WhatsApp Business
   - `WHATSAPP_APP_SECRET` : la clé secrète de l'application
4. Dans le Shell de Render : `python -m app.cli modeles-whatsapp`. Les deux modèles, `flotte_rappel` et `flotte_alerte`, partent en validation chez Meta. Rien ne peut être envoyé avant leur approbation.
5. Dans la configuration du webhook Meta : adresse `https://votre-adresse/whatsapp/retour`, jeton de vérification = valeur de `WHATSAPP_VERIFY_TOKEN` dans Render, puis abonnez le champ `messages`. Sans cette étape, les réponses STOP ne sont pas prises en compte : n'activez pas les rappels clients avant.
6. Dans l'application : Réglages > WhatsApp de l'équipe, enregistrez, puis « Envoyer un WhatsApp de test ».
7. Activez les rappels aux clients, et sur la fiche de chaque client indiquez qu'il a donné son accord.

| Variable facultative | Effet |
|---|---|
| `WHATSAPP_QUOTA_MENSUEL` | messages par entreprise et par mois (500 par défaut) |
| `WHATSAPP_VERSION` | version de l'API Meta (`v26.0` par défaut), à relever quand Meta en retire une |
| `WHATSAPP_MODELE_RAPPEL`, `WHATSAPP_MODELE_ALERTE`, `WHATSAPP_LANGUE` | si vos modèles portent d'autres noms |

Un message « accepté » n'est pas forcément remis : les échecs signalés par Meta apparaissent dans le Journal.

## Dépannage

    python -m app.cli lien vous@exemple.fr   # nouveau lien de mot de passe, valable 24 h
    python -m app.cli rappels                # lance les rappels maintenant
    pip install pytest && python -m pytest   # tests

## Avant de vendre

À prévoir : mentions légales, CGV et politique de confidentialité (l'IA transmet la fiche du véhicule et les photos à Anthropic), contrat de sous-traitance RGPD, sauvegardes vérifiées de la base, encaissement des abonnements.
