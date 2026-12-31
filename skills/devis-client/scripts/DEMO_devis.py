#!/usr/bin/env python3
"""Calcule un devis et l'écrit en HTML (une page A4).

La commande arrive en JSON sur l'entrée standard (format dans SKILL.md).
Les prix viennent de sources/Tarifs.csv, les règles de sources/Infos devis.txt.
Aucun prix ni taux n'est écrit dans ce script : s'il en manque un, il s'arrête.

Usage : python3 DEMO_devis.py [--sources DOSSIER] [--sortie DOSSIER] [--articles]
"""
import argparse
import csv
import html
import json
import re
import sys
import unicodedata
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

MODELE = Path(__file__).resolve().parent.parent / "assets" / "DEMO_modele.html"
LIVRAISON = {True: "Livraison Grand Tunis", False: "Livraison hors Grand Tunis"}
LIGNES_AEREES = 4  # au-delà, le tableau passe en présentation serrée
LIGNES_MAX = 10  # au-delà, le devis risque de dépasser une page A4


class Erreur(Exception):
    pass


def cle(texte):
    """Compare sans tenir compte des accents, majuscules et espaces en trop."""
    t = unicodedata.normalize("NFKD", str(texte))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(t.casefold().split())


def nombre(texte, ou):
    t = re.sub(r"\s", "", str(texte)).replace(",", ".")
    try:
        n = Decimal(t)
    except InvalidOperation:
        n = None
    if n is None or not n.is_finite() or n < 0:
        raise Erreur(f"Nombre illisible dans {ou} : « {texte} »")
    return n


def millimes(montant):
    return montant.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def dt(montant):
    return f"{millimes(montant):,.3f}".replace(",", "\u00a0").replace(".", ",") + "\u00a0DT"


def taux(valeur):
    return f"{valeur.normalize():f}".replace(".", ",") + "\u00a0%"


def lire(chemin):
    if not chemin.is_file():
        raise Erreur(f"Fichier introuvable : {chemin}")
    try:
        return chemin.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:  # CSV enregistré par un ancien Excel
        return chemin.read_text(encoding="cp1252")


def lire_tarifs(chemin):
    """{clé: (nom, [(quantité minimum, prix), ...] triés)}"""
    texte = lire(chemin)
    lecteur = csv.DictReader(texte.splitlines(), delimiter=";")
    colonnes = {cle(c): c for c in lecteur.fieldnames or []}
    try:
        c_nom, c_min, c_prix = (
            colonnes[k] for k in ("article", "quantite minimum", "prix unitaire ht (dt)")
        )
    except KeyError as e:
        raise Erreur(f"Colonne absente de {chemin.name} : {e}") from None
    tarifs = {}
    for i, ligne in enumerate(lecteur, 2):
        nom = (ligne[c_nom] or "").strip()
        if not nom:
            continue
        ou = f"{chemin.name}, ligne {i}"
        mini, prix = nombre(ligne[c_min], ou), nombre(ligne[c_prix], ou)
        paliers = tarifs.setdefault(cle(nom), (nom, []))[1]
        if any(m == mini for m, _ in paliers):
            raise Erreur(f"Deux prix pour « {nom} » à partir de {mini} ({ou})")
        paliers.append((mini, prix))
    for _, paliers in tarifs.values():
        paliers.sort()
    return tarifs


def lire_infos(chemin):
    champs = {}
    for ligne in lire(chemin).splitlines():
        nom, sep, valeur = ligne.partition(":")
        if sep:
            champs[cle(nom)] = valeur.strip()

    def champ(nom):
        if not champs.get(cle(nom)):
            raise Erreur(f"« {nom} » absent de {chemin.name}")
        return champs[cle(nom)]

    def extraire(nom, motif):
        m = re.search(motif, champ(nom))
        if not m:
            raise Erreur(f"« {nom} » illisible dans {chemin.name} : {champ(nom)}")
        return nombre(m.group(1), chemin.name)

    # Le script ne sait appliquer que ces deux règles : si elles changent, le dire
    # plutôt que de calculer un devis faux.
    if "toute la quantite" not in cle(champ("Prix")):
        raise Erreur(f"Règle de prix non gérée : {champ('Prix')}")
    if "livraison comprise" not in cle(champ("TVA")):
        raise Erreur(f"Règle de TVA non gérée : {champ('TVA')}")
    if "ttc" not in cle(champ("Acompte à la commande")):
        raise Erreur(f"Règle d'acompte non gérée : {champ('Acompte à la commande')}")

    pourcent = r"(\d+(?:[.,]\d+)?)\s*%"
    return {
        # La note entre parenthèses est pour nous, pas pour le client.
        "entreprise": re.sub(r"\s*\(.*?\)\s*$", "", champ("Entreprise")),
        "adresse": champ("Adresse"),
        "email": champ("E-mail"),
        "tva": extraire("TVA", pourcent),
        "acompte": extraire("Acompte à la commande", pourcent),
        "validite": int(extraire("Validité du devis", r"(\d+)\s*jours?")),
        "grand_tunis": {cle(v) for v in champ("Grand Tunis").split(",")},
    }


def prix_palier(tarif, quantite):
    nom, paliers = tarif
    atteints = [(m, p) for m, p in paliers if m <= quantite]
    if not atteints:
        raise Erreur(f"« {nom} » : quantité minimum {paliers[0][0]}, demandé {quantite}")
    return atteints[-1]


def calculer(commande, tarifs, infos):
    produits = {k: v for k, v in tarifs.items() if not k.startswith("livraison")}
    demandes, inconnus, totaux = [], [], {}
    for a in commande.get("articles") or []:
        nom, q = a.get("article", ""), a.get("quantite")
        if cle(nom) not in produits:
            inconnus.append(str(nom))
            continue
        if isinstance(q, bool) or not isinstance(q, int) or q < 1:
            raise Erreur(f"Quantité invalide pour « {nom} » : {q!r} (entier de 1 ou plus)")
        demandes.append((cle(nom), q, a.get("detail") or ""))
        totaux[cle(nom)] = totaux.get(cle(nom), 0) + q
    if inconnus:
        raise Erreur(
            "Pas dans les tarifs, aucun prix : " + ", ".join(f"« {n} »" for n in inconnus)
            + "\nArticles disponibles : " + ", ".join(n for n, _ in produits.values())
            + "\nLes mettre dans « hors_tarif » et prévenir l'utilisateur."
        )
    if not demandes:
        raise Erreur("Aucun article avec un prix : pas de devis à faire.")

    lignes = []
    for k, q, detail in demandes:
        mini, prix = prix_palier(produits[k], totaux[k])
        lignes.append((produits[k][0], detail, q, prix, q * prix, mini))

    livraison = commande.get("livraison")
    if livraison:
        gouvernorat = str(livraison.get("gouvernorat") or "").strip()
        if not gouvernorat:
            raise Erreur("Livraison demandée sans « gouvernorat ».")
        nom = LIVRAISON[cle(gouvernorat) in infos["grand_tunis"]]
        if cle(nom) not in tarifs:
            raise Erreur(f"« {nom} » n'est pas dans les tarifs.")
        mini, prix = prix_palier(tarifs[cle(nom)], 1)
        lieu = str(livraison.get("lieu") or gouvernorat)
        lignes.append((tarifs[cle(nom)][0], lieu, 1, prix, prix, mini))

    ht = sum((l[4] for l in lignes), Decimal(0))
    tva = millimes(ht * infos["tva"] / 100)
    ttc = millimes(ht) + tva
    return lignes, {"ht": ht, "tva": tva, "ttc": ttc, "acompte": millimes(ttc * infos["acompte"] / 100)}


def ecrire_html(commande, lignes, totaux, infos, jour):
    e = lambda t: html.escape(str(t))
    client = commande["client"]
    coordonnees = [client.get(k) for k in ("organisation", "adresse", "contact") if client.get(k)]
    corps = "\n".join(
        f'<tr><th scope="row">{e(nom)}{f"<small>{e(detail)}</small>" if detail else ""}</th>'
        f"<td>{q}</td><td>{dt(prix)}</td><td>{dt(total)}</td></tr>"
        for nom, detail, q, prix, total, _ in lignes
    )
    hors = commande.get("hors_tarif") or []
    note = ""
    if hors:
        note = (
            '<section class="note"><h2>Non compris dans ce devis</h2>'
            f"<p>{e(', '.join(map(str, hors)))}. Nous n’avons pas de tarif pour cette demande : "
            "elle n’est pas comptée dans le total.</p></section>"
        )
    retrait = "" if commande.get("livraison") else "<li>Livraison non comprise.</li>"
    valeurs = {
        "ENTREPRISE": e(infos["entreprise"]),
        "ADRESSE": e(infos["adresse"]),
        "EMAIL": e(infos["email"]),
        "CLIENT": e(client["nom"]),
        "COORDONNEES": "".join(f"<p>{e(c)}</p>" for c in coordonnees),
        "DATE": f"{jour:%d/%m/%Y}",
        "VALIDITE": f"{jour + timedelta(days=infos['validite']):%d/%m/%Y}",
        "JOURS": str(infos["validite"]),
        "LIGNES": corps,
        "HT": dt(totaux["ht"]),
        "TAUX_TVA": taux(infos["tva"]),
        "TVA": dt(totaux["tva"]),
        "TTC": dt(totaux["ttc"]),
        "TAUX_ACOMPTE": taux(infos["acompte"]),
        "ACOMPTE": dt(totaux["acompte"]),
        "SERRE": " serre" if len(lignes) > LIGNES_AEREES else "",
        "HORS_TARIF": note,
        "RETRAIT": retrait,
    }
    # Un seul passage : un texte du client qui contient {{...}} n'est pas remplacé.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: valeurs[m.group(1)], MODELE.read_text(encoding="utf-8"))


def chemin_libre(dossier, nom, jour):
    simple = re.sub(r"[^a-z0-9]+", "_", cle(nom)).strip("_") or "client"
    base = f"DEMO_devis_{simple}_{jour:%Y-%m-%d}"
    chemin, n = dossier / f"{base}.html", 2
    while chemin.exists():
        chemin, n = dossier / f"{base}_v{n}.html", n + 1
    return chemin


def main():
    ici = Path.cwd()
    racine = ici if (ici / "sources").is_dir() else Path(__file__).resolve().parents[4]
    p = argparse.ArgumentParser(description="Calcule un devis HTML à partir d'une commande JSON.")
    p.add_argument("--sources", type=Path, default=racine / "sources")
    p.add_argument("--sortie", type=Path, default=racine / "results")
    p.add_argument("--articles", action="store_true", help="afficher les tarifs, sans faire de devis")
    args = p.parse_args()

    tarifs = lire_tarifs(args.sources / "Tarifs.csv")
    if args.articles:
        for nom, paliers in tarifs.values():
            print(f"{nom} : " + " ; ".join(f"dès {m} = {dt(px)}" for m, px in paliers))
        return
    infos = lire_infos(args.sources / "Infos devis.txt")

    try:
        commande = json.load(sys.stdin)
    except json.JSONDecodeError as err:
        raise Erreur(f"JSON illisible : {err}") from None
    if not (commande.get("client") or {}).get("nom"):
        raise Erreur("Nom du client absent.")
    lignes, totaux = calculer(commande, tarifs, infos)

    jour = date.today()
    page = ecrire_html(commande, lignes, totaux, infos, jour)
    args.sortie.mkdir(parents=True, exist_ok=True)
    chemin = chemin_libre(args.sortie, commande["client"]["nom"], jour)
    chemin.write_text(page, encoding="utf-8")

    for nom, detail, q, prix, total, mini in lignes:
        print(f"{q} x {nom}{f' ({detail})' if detail else ''} : {dt(prix)} (palier {mini}) = {dt(total)}")
    print(f"Total HT {dt(totaux['ht'])} | TVA {dt(totaux['tva'])} | TTC {dt(totaux['ttc'])} | acompte {dt(totaux['acompte'])}")
    for h in commande.get("hors_tarif") or []:
        print(f"SANS PRIX : {h}")
    if len(lignes) > LIGNES_MAX:
        print(f"ATTENTION : {len(lignes)} lignes, vérifier que le devis tient sur une page.")
    print(f"Devis : {chemin}")


if __name__ == "__main__":
    try:
        main()
    except Erreur as err:
        sys.exit(f"ERREUR : {err}")
