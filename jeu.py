#!/usr/bin/env python3
"""
Blind test en direct, façon Kahoot : l'écran principal (PC / TV) joue les extraits, chaque joueur
répond sur son téléphone parmi 4 propositions, résultats et classement entre chaque question.

  python jeu.py                       ATELIER : page web pour fabriquer les blind tests et lancer les parties
  python jeu.py --console             ancien mode : choix du lot dans cette fenêtre
  python jeu.py --dossier extraits_20s
  python jeu.py --nouveaux-choix      régénère les 4 propositions de chaque question

Les téléphones se connectent par le Wi-Fi de la maison, ou par Internet (tunnel Cloudflare).
Aucune installation : Python seul suffit (plus ffmpeg pour fabriquer les extraits).
"""

import argparse
from collections import Counter
import hashlib
import json
import mimetypes
import os
import random
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import blindtest as bt
import donnees_quiz as dq

DOSSIER_PAGES = bt.RESOURCE_BASE / "jeu"
POINTS_MAX, POINTS_MIN = 1000, 500          # bonne réponse : de 1000 (immédiate) à 500 (dernière seconde)
PSEUDO_MAX = 16
JOUEURS_MAX = 100
ESSAIS_CODE_MAX = 10                            # codes faux autorisés par minute et par appareil
ESSAIS_RELAIS_MAX = 60                          # ... et par minute pour tous les joueurs passés par Internet
ADRESSES_LOCALES = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def afficher(msg=""):
    bt.afficher(msg)          # console, et journal de la page web pendant une préparation


# ---------- Les 4 propositions ----------

CYRILLIQUE, GREC = bt.CYRILLIQUE, bt.GREC      # tables partagées avec la recherche des titres d'une liste


def latin(texte):
    """Cyrillique et grec écrits en lettres latines (« Группа крови » -> « Gruppa krovi ») : sinon, au milieu de
    leurres en cyrillique, la seule proposition lisible serait la bonne."""
    return bt.translitterer(texte)


def ecriture_latine(texte):
    """Vrai si toutes les lettres sont latines (pas de chinois, japonais, coréen, arabe, hébreu, thaï...)."""
    return all(not ch.isalpha() or unicodedata.name(ch, "").startswith("LATIN") for ch in texte or "")


def famille_ecriture(texte):
    """Famille d'alphabet utilisée par une proposition, pour garder un jeu entièrement coréen, chinois, arabe..."""
    if not texte:
        return "autre"
    for c in texte:
        if "\uac00" <= c <= "\ud7a3":
            return "hangul"
        if "\u3040" <= c <= "\u30ff":
            return "kana"
        if "\u4e00" <= c <= "\u9fff":
            return "han"
        if "\u0600" <= c <= "\u06ff":
            return "arabic"
        if "\u0590" <= c <= "\u05ff":
            return "hebrew"
        if "\u0e00" <= c <= "\u0e7f":
            return "thai"
        if "\u0400" <= c <= "\u052f":
            return "cyrillic"
        if "\u0370" <= c <= "\u03ff":
            return "greek"
    return "latin"


def propositions_ecriture_coherente(choix):
    familles = {famille_ecriture(a) for a, _ in choix} | {famille_ecriture(t) for _, t in choix}
    return len(familles) == 1


def titre_affiche(c):
    """Artiste et titre corrects : ceux de la liste (« Kino - Gruppa Krovi ») plutôt que ceux de Deezer
    (« Кино - Группа крови »), sans « Remastered »..., en lettres latines."""
    if c.get("oeuvre"):
        artiste, titre = c["artiste"].strip(), (c.get("titre_court") or c["titre"]).strip()
    else:
        artiste, titre = bt.artiste_titre(c)
        titre = c.get("titre_court") if c.get("titre_court") and not c.get("reponse") else titre
    return latin(artiste).strip(), latin(titre).strip()


def meme(a, b):
    return bt.normaliser(a) == bt.normaliser(b)


# mode difficile : il faut reconnaître la chanson précise (titre ET artiste, ou le bon titre parmi 4 du même
# artiste), avec les artistes les plus proches en premier ; le titre n'est jamais donné
FORMES_DIFFICILES = ("grille", "meme_artiste", "differents")
FORMES = {
    # forme : consigne affichée (None = « titre et artiste », pas de consigne particulière)
    "grille": None,                                   # 2 artistes x 2 titres
    "meme_artiste": "Quel est le titre ?",            # 1 artiste, 4 titres
    "meme_titre": "Qui chante ?",                     # 4 artistes, 1 titre
    "differents": None,                               # 4 artistes, 4 titres
}
# blind test à œuvres (comédies musicales, films) : les propositions portent sur le titre et l'œuvre,
# pas sur l'interprète (sinon « Rod Janois » et « la troupe de 1789 » seraient deux réponses justes)
CONSIGNES_OEUVRE = {"grille": None, "meme_artiste": "Quel est le titre ?",
                    "meme_titre": "De quel film ou spectacle ?", "differents": None}

# titres que beaucoup d'œuvres partagent : « Introduction » proposée avec 4 films serait juste 4 fois
GENERIQUES = re.compile(r"^(intro|introduction|ouverture|overture|prologue|epilogue|finale?|entracte|entr acte|"
                        r"main title|main theme|theme|end credits|suite|medley|opening|bows|exit music)\b")
MOTS_VIDES = {"the", "le", "la", "les", "l", "de", "du", "des", "of", "a", "an", "and", "et"}


def mots(s):
    return set(bt.normaliser(s).split()) - MOTS_VIDES


def meme_oeuvre(a, b):
    """« Le Roi Soleil » = « Le Roi Soleil: De Versailles à Monaco », « Mozart Opera Rock » = « Mozart l'Opéra Rock »,
    « Frozen » = « Frozen 2 » (trop proches pour être proposées l'une contre l'autre)."""
    if not bt.normaliser(a) or not bt.normaliser(b):
        return False
    if bt.normaliser(a) == bt.normaliser(b):
        return True
    petit, grand = sorted((mots(a), mots(b)), key=len)
    return bool(petit) and petit <= grand


def symetrique(choix):
    """Vrai si aucune proposition ne se distingue par le nombre d'apparitions de son artiste ou de son titre
    (sinon, un joueur malin trouverait la bonne réponse sans écouter)."""
    artistes = [bt.normaliser(a) for a, _ in choix]
    titres = [bt.normaliser_titre(t) for _, t in choix]
    signatures = {(artistes.count(a), titres.count(t)) for a, t in zip(artistes, titres)}
    distinctes = len({(a, t) for a, t in zip(artistes, titres)}) == len(choix)
    return len(choix) == 4 and len(signatures) == 1 and distinctes


# --- Profil des artistes (homme, femme, groupe) : quatre voix d'hommes et une de femme, ça se devine ---

MB_API = "https://musicbrainz.org/ws/2/artist/"
MB_UA = bt.MB_UA
FICHIER_PROFILS = bt.DOSSIER_CACHE / "profils_artistes.json"


class Profils:
    """Profil d'un artiste d'après MusicBrainz (base musicale ouverte), gardé en mémoire d'une fois sur l'autre.
    MusicBrainz n'accepte qu'une demande par seconde : la première préparation est un peu plus longue."""

    def __init__(self):
        self.verrou, self.reseau, self.dernier = threading.Lock(), threading.Lock(), 0.0
        try:
            self.connus = json.loads(FICHIER_PROFILS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.connus = {}
        self.nouveaux = 0

    def __call__(self, nom):
        cle = bt.normaliser(nom)
        if not cle:
            return "inconnu"
        if bt.COLLECTIFS.search(cle):
            return "groupe"
        with self.verrou:
            if cle in self.connus:
                return self.connus[cle]
        profil = self._chercher(nom, cle)
        if profil is None:                     # MusicBrainz injoignable : on réessaiera la prochaine fois
            return "inconnu"
        with self.verrou:
            self.connus[cle] = profil
            self.nouveaux += 1
        return profil

    def _chercher(self, nom, cle):
        q = urllib.parse.quote('artist:"' + nom.replace('"', "") + '"')
        artistes = None
        for _ in range(3):
            with self.reseau:                  # une demande par seconde, tous fils confondus
                pause = 1.1 - (time.monotonic() - self.dernier)
                if pause > 0:
                    time.sleep(pause)
                self.dernier = time.monotonic()
            try:
                req = urllib.request.Request(f"{MB_API}?query={q}&fmt=json&limit=8", headers=MB_UA)
                with urllib.request.urlopen(req, timeout=15) as r:
                    artistes = json.load(r).get("artists", [])
                break
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503):
                    return None
                time.sleep(2)
            except (OSError, ValueError):
                time.sleep(2)
        if artistes is None:
            return None
        exacts = [a for a in artistes if a.get("score", 0) >= 90
                  and (bt.normaliser(a.get("name", "")) == cle
                       or any(bt.normaliser(x.get("name", "")) == cle for x in a.get("aliases") or []))]
        profils = {self._profil(a) for a in exacts[:3]}
        # homonymes de profils différents (« Six » : groupe ou chanteur ?) : on ne tranche pas
        return profils.pop() if len(profils) == 1 else "inconnu"

    @staticmethod
    def _profil(a):
        if a.get("type") in ("Group", "Orchestra", "Choir"):
            return "groupe"
        return {"male": "homme", "female": "femme"}.get((a.get("gender") or "").lower(), "inconnu")

    def enregistrer(self):
        if not self.nouveaux:
            return
        bt.DOSSIER_CACHE.mkdir(exist_ok=True)
        tmp = FICHIER_PROFILS.with_suffix(".tmp")
        with self.verrou:
            tmp.write_text(json.dumps(self.connus, ensure_ascii=False, indent=0), encoding="utf-8")
        bt.remplacer_fichier(tmp, FICHIER_PROFILS)


class Ressources:
    """Ce qu'on demande à Deezer, partagé entre les questions (une seule demande par artiste, album...)."""

    def __init__(self):
        self.pistes, self.albums, self.tops, self.proches, self.chante = {}, {}, {}, {}, {}
        self.profil = Profils()
        self.usage = Counter()                           # combien de fois chaque leurre a déjà servi
        self.verrou_leurres = threading.Lock()
        self._oeuvres = None

    def oeuvres_externes(self, pool):
        with self.verrou_leurres:
            if self._oeuvres is None:
                self._oeuvres = OeuvresExternes(pool)
            return self._oeuvres

    @staticmethod
    def _memo(cache, cle, calcul, defaut):
        if cle not in cache:
            try:
                cache[cle] = calcul()
            except Exception:
                cache[cle] = defaut
        return cache[cle]

    def piste(self, id_piste):
        return self._memo(self.pistes, id_piste, lambda: bt.api(f"/track/{id_piste}"), {})

    def album(self, id_album):
        return self._memo(self.albums, id_album,
                          lambda: bt.api(f"/album/{id_album}/tracks?limit=100").get("data", []), [])

    def top(self, id_artiste):
        return self._memo(self.tops, id_artiste, lambda: [
            x.get("title_short") or x["title"]
            for x in bt.api(f"/artist/{id_artiste}/top?limit=25").get("data", [])], [])

    def voisins(self, id_artiste):
        return self._memo(self.proches, id_artiste, lambda: [
            (x["id"], x["name"]) for x in bt.api(f"/artist/{id_artiste}/related?limit=20").get("data", [])], [])

    def a_chante(self, nom, titre):
        """Vrai si cet artiste a vraiment enregistré ce titre (reprise, autre version) : la proposition
        « Jo Stafford — Over the Rainbow » serait alors juste elle aussi."""
        cle = (bt.normaliser(nom), bt.normaliser_titre(titre))

        def chercher():
            q = urllib.parse.quote(f'artist:"{nom.replace(chr(34), "")}" track:"{titre.replace(chr(34), "")}"')
            return any(bt.normaliser_titre(p.get("title_short") or p.get("title", "")) == cle[1]
                       and bt.normaliser(p.get("artist", {}).get("name", "")) == cle[0]
                       for p in bt.api(f"/search?q={q}&limit=15").get("data", []))
        return self._memo(self.chante, cle, chercher, False)


VARIANTE = re.compile(r"\b(remix|rmx|mix|live|version|edit|acoustic|acoustique|instrumental|karaoke|sped up|slowed)\b",
                      re.I)


def propre(titre):
    """Titre affiché sur les cartes : sans « (feat. X) », « (From "Film") », « - Remastered 2011 », ni ce qui le
    ferait repérer au milieu de titres courts : « Finale: I Will Follow Him ["Chariot"] » -> « I Will Follow Him »,
    « Cups (Pitch Perfect’s “When I’m Gone”) » -> « Cups »."""
    t = re.sub(r"\s*[\(\[]\s*(feat\.?|ft\.?|with|from|remaster)[^\)\]]*[\)\]]", "", titre, flags=re.I)
    t = re.sub(r"\s*[\(\[][^\(\)\[\]]*[\"“”«»][^\(\)\[\]]*[\)\]]", "", t)     # parenthèse avec guillemets
    t = re.sub(r"\s+[-–—]\s+[^-–—]*\b(remaster\w*|version)\b.*$", "", t, flags=re.I)
    t = re.sub(r"^(finale?|medley|reprise|prologue|epilogue|ouverture|overture|entr'?acte|"
               r"act[e]? [ivx\d]+)\s*[:–—-]\s+", "", t.strip(), flags=re.I)
    return t.strip() or titre


def originaux(titres):
    """Écarte remix, live, versions : un leurre « Tell Me Why (Dorado Remix) » se repère tout de suite."""
    return [t for t in titres if t and not VARIANTE.search(t)]


def distincts(titres, exclus):
    """Titres sans doublon (« Remastered », « Reprise » et accents ignorés), hors titres exclus."""
    vus, res = {bt.normaliser_titre(x) for x in exclus}, []
    for t in titres:
        k = bt.normaliser_titre(t or "")
        if k and k not in vus:
            vus.add(k)
            res.append(t)
    return res


def relations_titres(artiste, titre):
    """Titres proches vérifiés manuellement : reprise, interpolation, sample ou base musicale commune."""
    cle = (bt.cle_artiste(artiste), bt.normaliser_titre(titre))
    proches = []
    for gauche, relation, droite in dq.RELATIONS_TITRES:
        gauche_cle = (bt.cle_artiste(gauche[0]), bt.normaliser_titre(gauche[1]))
        droite_cle = (bt.cle_artiste(droite[0]), bt.normaliser_titre(droite[1]))
        if cle == gauche_cle:
            proches.append((droite[0], droite[1], relation))
        elif cle == droite_cle:
            proches.append((gauche[0], gauche[1], relation))
    return proches


def chansons_oeuvre(x, res):
    """Chansons de l'album de l'œuvre de x, seulement si c'est bien l'album de cette œuvre (pas une compilation
    où « Circle of Life » passerait pour une chanson de Cendrillon)."""
    oeuvre = x["oeuvre"]
    infos = res.piste(x["id"]).get("album") or {}
    album_propre = bt.nettoyer_oeuvre(infos.get("title", ""))
    if not (album_propre and meme_oeuvre(album_propre, oeuvre)):
        return []
    titres = []
    for p in res.album(infos.get("id")):
        cite = bt.oeuvre_citee(p.get("title", ""))
        if cite and not meme_oeuvre(cite, oeuvre):
            continue
        titres.append(bt.titre_sans_oeuvre(p.get("title_short") or p.get("title", ""), oeuvre))
    return [t for t in originaux(titres) if len(t) <= 45]


LEURRE_MAX = 2                                           # un même leurre : 2 fois maximum par partie


class OeuvresExternes:
    """Œuvres connues qui ne sont PAS dans le blind test (donnees_quiz.OEUVRES), pour servir de leurres :
    sinon, dans un blind test où chaque œuvre ne passe qu'une fois, la seule œuvre jamais sortie est la bonne."""

    def __init__(self, pool):
        du_lot = [c["oeuvre"] for c in pool if c.get("oeuvre")]
        fr = en = 0
        for o in set(du_lot):
            for nom, nom_fr, _, _ in dq.OEUVRES:
                if nom_fr and meme_oeuvre(o, nom_fr) and not meme_oeuvre(o, nom):
                    fr += 1
                elif meme_oeuvre(o, nom):
                    en += 1
        self.francais = fr > en                           # leurres écrits comme les œuvres du blind test
        # catégorie dominante du blind test : pour une œuvre inconnue du catalogue (pas de Peau d'âne parmi Broadway)
        cats = Counter(c for c in (self.categorie(o) for o in set(du_lot)) if c)
        self.cat_lot = cats.most_common(1)[0][0] if cats else None
        self.catalogue = [(nom_fr if self.francais and nom_fr else nom, cat, chansons)
                          for nom, nom_fr, cat, chansons in dq.OEUVRES
                          if not any(meme_oeuvre(o, nom) or (nom_fr and meme_oeuvre(o, nom_fr)) for o in du_lot)]

    @staticmethod
    def categorie(oeuvre):
        return next((cat for nom, nom_fr, cat, _ in dq.OEUVRES
                     if meme_oeuvre(oeuvre, nom) or (nom_fr and meme_oeuvre(oeuvre, nom_fr))), None)

    def choisir(self, oeuvre, n, res):
        """n œuvres de la même catégorie d'abord, les moins utilisées jusqu'ici dans la partie."""
        cat = self.categorie(oeuvre) or self.cat_lot
        ordre = ([cat] + dq.CATEGORIES_PROCHES.get(cat, [])) if cat else []
        with res.verrou_leurres:
            tri = sorted(self.catalogue, key=lambda x: (res.usage[x[0]] >= LEURRE_MAX,
                                                        ordre.index(x[1]) if x[1] in ordre else len(ordre),
                                                        res.usage[x[0]], random.random()))
            for x in tri[:3]:                             # compté tout de suite : les questions se préparent en parallèle
                res.usage[x[0]] += 1
            return tri[:n]

    @staticmethod
    def compter(noms, res):
        with res.verrou_leurres:
            for n in noms:
                res.usage[n] += 1


def reponses_a_venir(pool, rang):
    """Réponses des questions suivantes : jamais en leurre (ce serait leur donner la réponse d'avance)."""
    return {bt.normaliser_titre(x.get("titre_court") or x["titre"]) for x in pool[rang + 1:]}


def choix_oeuvres(c, pool, res, rang):
    """Formes « titre + œuvre ». Renvoie {forme: fabrique}."""
    oeuvre, titre = c["oeuvre"], (c.get("titre_court") or c["titre"]).strip()
    a_venir = reponses_a_venir(pool, rang)

    def hors_spoil(titres):
        return [t for t in titres if t and bt.normaliser_titre(t) not in a_venir]

    # autres chansons de la même œuvre : son album, et les titres de la partie déjà joués
    titres_oeuvre = distincts(hors_spoil(chansons_oeuvre(c, res) + [
        x.get("titre_court") for x in pool[:rang] if x.get("oeuvre") and meme_oeuvre(x["oeuvre"], oeuvre)]), [titre])
    random.shuffle(titres_oeuvre)
    # Leurres : surtout des œuvres HORS du blind test (même catégorie), et au plus UNE œuvre déjà sortie dans la
    # partie. Ainsi, il y a toujours au moins 2 propositions jamais sorties : « la seule nouvelle » ne marche plus.
    externes = res.oeuvres_externes(pool)
    autres = {}                                          # œuvre -> quelques-unes de ses chansons
    for nom, _, chansons in externes.choisir(oeuvre, 4, res):
        autres[nom] = [t for t in chansons if bt.normaliser_titre(t) != bt.normaliser_titre(titre)]
    deja = {}                                            # œuvres déjà sorties avant cette question
    for x in pool[:rang]:
        o = x.get("oeuvre")
        if not o or meme_oeuvre(o, oeuvre):
            continue
        cle = next((k for k in deja if meme_oeuvre(k, o)), o)
        deja.setdefault(cle, []).extend(hors_spoil(chansons_oeuvre(x, res) + [(x.get("titre_court") or x["titre"]).strip()]))
    noms = list(autres)
    random.shuffle(noms)
    pieges = [o for o in deja if res.usage[o] < LEURRE_MAX]
    if pieges and random.random() < 0.5:                 # une ancienne réponse, de temps en temps, comme piège
        ancienne = min(pieges, key=lambda o: (res.usage[o], random.random()))
        autres[ancienne] = deja[ancienne]
        noms.insert(random.randrange(min(3, len(noms)) + 1), ancienne)
    generique = bool(GENERIQUES.match(bt.normaliser_titre(titre)))

    def grille():
        if generique or not titres_oeuvre or not noms:
            return None
        o2, t2 = noms[0], titres_oeuvre[0]
        return [(oeuvre, titre), (oeuvre, t2), (o2, titre), (o2, t2)]

    def meme_artiste():
        return [(oeuvre, titre)] + [(oeuvre, t) for t in titres_oeuvre[:3]] if len(titres_oeuvre) >= 3 else None

    def meme_titre():
        return None if generique or len(noms) < 3 else [(oeuvre, titre)] + [(o, titre) for o in noms[:3]]

    def differents():
        choix, pris = [(oeuvre, titre)], [titre]
        for o in noms:
            t = next(iter(distincts(autres[o], pris)), None)
            if t and len(choix) < 4:
                choix.append((o, t))
                pris.append(t)
        return choix if len(choix) == 4 else None

    return {"grille": grille, "meme_artiste": meme_artiste, "meme_titre": meme_titre, "differents": differents}


def choix_artistes(c, pool, res, oeuvres_lot, suivi, rang, difficile=False):
    """Formes « titre + artiste », sans fausse proposition qui serait juste elle aussi, ni artiste qui
    détonne (voix de femme parmi trois voix d'hommes, troupe parmi des solistes)."""
    artiste, titre = titre_affiche(c)
    piste = res.piste(c["id"])
    aid = piste.get("artist", {}).get("id")
    album = res.album(piste.get("album", {}).get("id")) if piste.get("album") else []
    # ceux qui chantent sur le même album ou le même titre (membres du cast, invités) : jamais en leurre
    membres = {bt.normaliser(n) for n in [artiste] + [x.get("name", "") for x in piste.get("contributors", [])]
               + [p.get("artist", {}).get("name", "") for p in album]}
    collectif = bool(bt.COLLECTIFS.search(bt.normaliser(artiste)))
    profil_bonne = res.profil(artiste)

    def valable(nom, titres=()):
        n = bt.normaliser(nom)
        if not n or n in membres:
            return False
        if bool(bt.COLLECTIFS.search(n)) != collectif:           # troupe contre soliste
            return False
        if any(meme_oeuvre(nom, o) for o in oeuvres_lot):         # « Le Roi Soleil » n'est pas un chanteur
            return False
        if any(res.a_chante(nom, t) for t in titres):             # sa version existe : réponse juste aussi
            return False
        if profil_bonne != "inconnu" and res.profil(nom) != profil_bonne:
            return False
        return True

    a_venir = reponses_a_venir(pool, rang)

    def hors_spoil(titres):
        return [t for t in titres if t and bt.normaliser_titre(t) not in a_venir]

    autres_titres = distincts(hors_spoil(originaux(res.top(aid)[:15])), [titre]) if aid else []
    random.shuffle(autres_titres)
    proches_verifies = relations_titres(artiste, titre) if difficile else []
    candidats_relies = [nom for nom, _, _ in proches_verifies]
    if candidats_relies:
        candidats_relies.extend(n for n in [artiste] if n)
    voisins = [(i, n) for i, n in (res.voisins(aid) if aid else []) if not meme(n, artiste)]
    if not difficile:
        random.shuffle(voisins)
    lot_autres = [(i, x) for i, x in enumerate(pool) if x is not c and not meme(titre_affiche(x)[0], artiste)]
    random.shuffle(lot_autres)
    # artistes déjà entendus d'abord : un artiste à venir, montré en leurre, annoncerait une réponse future
    lot_autres.sort(key=lambda ix: ix[0] >= rang)
    candidats = candidats_relies or [n for _, n in voisins] or [titre_affiche(x)[0] for _, x in lot_autres]

    def chanson_de(i, x, jouee_permise=True):
        """Titre déjà joué (une seule fois par question : avec plusieurs, la bonne réponse serait « celle qu'on
        n'a pas encore entendue »), sinon une autre chanson de cet artiste qui n'est pas dans la partie."""
        if i < rang and jouee_permise:
            return titre_affiche(x)[1]
        id_x = res.piste(x["id"]).get("artist", {}).get("id")
        exclus = [titre_affiche(x)[1]] if i < rang else []
        return next(iter(distincts(hors_spoil(originaux(res.top(id_x)[:10])), exclus) if id_x else []), None)

    def noms_valables(nb, titres=()):
        pris = []
        for n in candidats:
            if len(pris) == nb:
                break
            if not any(meme(n, x) for x in pris) and valable(n, titres):
                pris.append(n)
        return pris if len(pris) == nb else None

    def multi(choix):                                    # plusieurs artistes : profil inconnu = à vérifier
        if choix and profil_bonne == "inconnu":
            suivi["doute"] = True
        return choix

    def grille():
        if not autres_titres:
            return None
        t2 = autres_titres[0]
        b = noms_valables(1, (titre, t2))
        return multi([(artiste, titre), (artiste, t2), (b[0], titre), (b[0], t2)]) if b else None

    def meme_artiste():
        return [(artiste, titre)] + [(artiste, t) for t in autres_titres[:3]] if len(autres_titres) >= 3 else None

    def meme_titre():
        noms = None if GENERIQUES.match(bt.normaliser_titre(titre)) else noms_valables(3, (titre,))
        return multi([(artiste, titre)] + [(n, titre) for n in noms]) if noms else None

    def differents():
        choix, pris = [(artiste, titre)], [titre]
        if difficile:
            for nom, titre_relie, _relation in relations_titres(artiste, titre):
                if len(choix) >= 4:
                    break
                nt = bt.normaliser_titre(titre_relie)
                if nt not in a_venir and nt not in {bt.normaliser_titre(t) for t in pris}:
                    choix.append((nom, titre_relie))
                    pris.append(titre_relie)
        for id_v, nom in voisins:                        # artistes proches avec une de leurs chansons
            if len(choix) == 4:
                break
            chansons = distincts(hors_spoil(originaux(res.top(id_v)[:10])), pris)
            if chansons and not any(meme(nom, a) for a, _ in choix) and valable(nom):
                t = random.choice(chansons[:6])
                choix.append((nom, t))
                pris.append(t)
        jouees = 0
        for i, x in lot_autres:                          # complément : autres artistes de la partie
            if len(choix) == 4:
                break
            a = titre_affiche(x)[0]
            if any(meme(a, y) for y, _ in choix) or not valable(a):
                continue
            t = chanson_de(i, x, jouees == 0)
            if t and distincts([t], pris):
                choix.append((a, t))
                pris.append(t)
                if i < rang and bt.normaliser_titre(t) == bt.normaliser_titre(titre_affiche(x)[1]):
                    jouees += 1
        return multi(choix) if len(choix) == 4 else None

    return {"grille": grille, "meme_artiste": meme_artiste, "meme_titre": meme_titre, "differents": differents}


def proposer(c, pool, res, oeuvres_lot, preferee=None, rang=0, difficile=False):
    """4 propositions (dont la bonne) selon la forme préférée, ou une autre si elle est impossible.
    Renvoie un dict : forme, mode (« oeuvre » ou « artiste »), choix, bonne, doute."""
    bt.verifier_annulation()
    ordre = list(FORMES)
    random.shuffle(ordre)                                # les autres formes en repli, dans le désordre
    if c.get("oeuvre"):
        ordre = ["meme_titre", "differents", "grille", "meme_artiste"]
    if difficile:
        if c.get("oeuvre"):
            # Pour une œuvre connue, reconnaître d'abord un titre précis parmi les morceaux voisins de cette œuvre.
            ordre = ["meme_artiste", "grille", "differents", "meme_titre"]
        else:
            # « Qui chante ? » reste exclu : les titres doivent être trouvés avec des artistes proches.
            ordre = list(FORMES_DIFFICILES) + ["meme_titre"]
    if preferee in ordre:
        ordre.remove(preferee)
        ordre.insert(0, preferee)
    essais = []
    if c.get("oeuvre"):
        essais.append(("oeuvre", (c["oeuvre"], (c.get("titre_court") or c["titre"]).strip()),
                       lambda s: choix_oeuvres(c, pool, res, rang)))
    else:
        essais.append(("artiste", titre_affiche(c),
                       lambda s: choix_artistes(c, pool, res, oeuvres_lot, s, rang, difficile=difficile)))
    for mode, bonne, fabrique in essais:
        suivi = {"doute": False}
        fabriques = fabrique(suivi)
        for forme in ordre:
            suivi["doute"] = False
            choix = fabriques[forme]()
            if choix and symetrique(choix):
                choix = [(latin(a), latin(propre(t))) for a, t in choix]
                # une proposition en chinois, arabe... au milieu des autres en lettres latines se repère : forme écartée
                if not propositions_ecriture_coherente(choix):
                    continue
                if symetrique(choix):
                    return {"forme": forme, "mode": mode, "choix": choix, "bonne": (latin(bonne[0]), latin(propre(bonne[1]))),
                            "doute": suivi["doute"]}
    return {"forme": None, "mode": "artiste", "choix": [titre_affiche(c)], "bonne": titre_affiche(c),
            "doute": True}


def proposer_local(c, pool, leurres, rang=0, difficile=False):
    """Propositions d'un dossier audio local : d'abord les morceaux gardés hors de la partie (leurres), avec au
    plus UNE réponse déjà jouée ; sinon la bonne réponse serait « la seule qu'on n'a pas encore entendue »."""
    a_venir = reponses_a_venir(pool, rang)

    def proximite(x):
        score = 0
        if bt.normaliser(x.get("genre") or "") == bt.normaliser(c.get("genre") or "") and x.get("genre"):
            score += 4
        if bt.normaliser(x.get("album") or "") == bt.normaliser(c.get("album") or "") and x.get("album"):
            score += 3
        try:
            if x.get("annee") and c.get("annee") and abs(int(str(x["annee"])[:4]) - int(str(c["annee"])[:4])) <= 5:
                score += 2
        except ValueError:
            pass
        if x.get("oeuvre") and c.get("oeuvre") and meme_oeuvre(x["oeuvre"], c["oeuvre"]):
            score += 2
        if x.get("pays") and c.get("pays") and bt.normaliser(x["pays"]) == bt.normaliser(c["pays"]):
            score += 1
        return (-score, random.random())

    def ordonner(liste):
        liste = list(liste)
        if difficile:
            liste.sort(key=proximite)
        else:
            random.shuffle(liste)
        return liste

    neufs, joues = ordonner(leurres), ordonner(pool[:rang])

    def fabriquer(mode):
        if mode == "oeuvre":
            bonne = (c["oeuvre"], propre((c.get("titre_court") or c["titre"]).strip()))
            filtre = lambda x: x.get("oeuvre")
            paire = lambda x: (x["oeuvre"], propre((x.get("titre_court") or x["titre"]).strip()))
        else:
            a, t = titre_affiche(c)
            bonne = (a, propre(t))
            filtre = lambda x: True
            paire = lambda x: (titre_affiche(x)[0], propre(titre_affiche(x)[1]))
        choix = [bonne]
        artistes, titres = {bt.normaliser(bonne[0])}, {bt.normaliser_titre(bonne[1])}

        def ajouter(liste, maximum):
            pris = 0
            for x in liste:
                if len(choix) == 4 or pris == maximum:
                    break
                if not filtre(x):
                    continue
                a, t = paire(x)
                na, nt = bt.normaliser(a), bt.normaliser_titre(t)
                if not na or not nt or nt in a_venir or na in artistes or nt in titres:
                    continue
                choix.append((a, t))
                artistes.add(na)
                titres.add(nt)
                pris += 1

        ajouter(joues, 1 if neufs and random.random() < 0.5 else 0)   # parfois une ancienne réponse, en piège
        ajouter(neufs, 3)
        ajouter(joues, 3)                                # pas assez de morceaux en plus : on complète quand même
        if len(choix) == 4 and symetrique(choix):
            return {"forme": "differents", "mode": mode, "choix": choix, "bonne": bonne, "doute": False}
        return None

    if c.get("oeuvre"):
        resultat = fabriquer("oeuvre")
        if resultat:
            return resultat
    resultat = fabriquer("artiste")
    if resultat:
        return resultat
    bonne = titre_affiche(c)
    return {"forme": None, "mode": "artiste", "choix": [bonne], "bonne": bonne, "doute": True}


VERSION_QUIZ = 9        # 9 : base étendue de 42 reprises, samples, interpolations et proches musicaux.


MODES_DONNEES = ("annee", "langue", "pays")   # modes sans les 4 propositions : seule compte une donnée par titre


def fichier_quiz(dossier, difficile=False, donnees=False):
    """Le mode difficile a ses propres propositions : il ne remplace pas celles du mode classique. Les modes
    « année », « langue » et « pays » n'ont besoin que des données de chaque titre (quiz_donnees.json)."""
    return Path(dossier) / ("quiz_difficile.json" if difficile else "quiz_donnees.json" if donnees else "quiz.json")


def fichier_du_quiz(dossier, quiz):
    return fichier_quiz(dossier, quiz.get("difficile"), quiz.get("donnees"))


def lire_quiz_pret(dossier, difficile=False, lot=None, donnees=False):
    """Quiz déjà préparé et à jour pour ce lot (même version, mêmes titres), sinon None."""
    try:
        if lot is None:
            lot = json.loads((Path(dossier) / "lot.json").read_text(encoding="utf-8"))
        quiz = json.loads(fichier_quiz(dossier, difficile, donnees).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(quiz, dict) and quiz.get("version") == VERSION_QUIZ
            and quiz.get("empreinte") == [empreinte_piste(c) for c in lot]
            and bool(quiz.get("difficile")) == bool(difficile) and bool(quiz.get("donnees")) == bool(donnees)):
        return quiz
    return None


def quiz_du_mode(dossier, mode, lot=None):
    """Quiz déjà préparé pour jouer dans ce mode, sinon None. « Année », « langue » et « pays » se contentent
    du quiz classique s'il est déjà là : ses données y sont ajoutées."""
    if mode in MODES_DONNEES:
        return lire_quiz_pret(dossier, lot=lot, donnees=True) or lire_quiz_pret(dossier, lot=lot)
    return lire_quiz_pret(dossier, mode == "difficile", lot)


def modes_prets(dossier, lot=None):
    """Modes où plus rien de long n'est à préparer avant de jouer (propositions, ou données du mode)."""
    classique = lire_quiz_pret(dossier, lot=lot)
    donnees = lire_quiz_pret(dossier, lot=lot, donnees=True)
    prets = ["classique", "progressif"] if classique else []
    if lire_quiz_pret(dossier, True, lot):
        prets.append("difficile")
    prets += [m for m in MODES_DONNEES
              if any(q and all(m in x for x in q["questions"]) for q in (donnees, classique))]
    return prets


def preparer_donnees(dossier, lot=None):
    """« Trouver l'année », « Quelle langue ? », « Quel pays ? » n'utilisent pas les 4 propositions du mode
    classique (1 à 3 min de Deezer et MusicBrainz) : on ne prépare que la liste des questions, que
    enrichir_quiz complète avec la pochette et la donnée du mode."""
    if lot is None:
        lot = json.loads((Path(dossier) / "lot.json").read_text(encoding="utf-8"))
    quiz = {"version": VERSION_QUIZ, "empreinte": [empreinte_piste(c) for c in lot], "donnees": True,
            "questions": [{"numero": n, "audio": f"{n:02d}.mp3"} for n in range(1, len(lot) + 1)]}
    ecrire_quiz(Path(dossier), quiz, [])
    return quiz


def oublier_donnees(dossier, numeros):
    """Réponse retouchée : son année, sa langue, son pays et sa pochette seront recherchés à nouveau."""
    fichier = fichier_quiz(dossier, donnees=True)
    if not fichier.exists():
        return
    try:
        quiz = json.loads(fichier.read_text(encoding="utf-8"))
        for n in numeros:
            for cle in ("annee", "annee_deezer", "langue", "pays", "pochette"):
                quiz["questions"][n - 1].pop(cle, None)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        fichier.unlink(missing_ok=True)
        return
    tmp = fichier.with_suffix(".tmp")
    tmp.write_text(json.dumps(quiz, ensure_ascii=False, indent=1), encoding="utf-8")
    bt.remplacer_fichier(tmp, fichier)


def empreinte_piste(c):
    if c.get("id"):
        return c["id"]
    if not c.get("audio_local"):
        return None
    champs = ("artiste", "titre", "album", "annee", "genre", "oeuvre", "interprete", "titre_court")
    infos = [c.get(k) for k in champs]
    return "local:" + json.dumps(infos, ensure_ascii=False, separators=(",", ":"))


def faire_question(n, c, r):
    """Question du quiz (et éventuelle remarque « à vérifier ») à partir du résultat de proposer()."""
    choix = r["choix"]
    random.shuffle(choix)
    remarque = None
    if r["forme"] is None:
        afficher(f"  Attention : impossible de préparer 4 propositions équilibrées pour la question {n}.")
        remarque = f"{n:02d}. {bt.texte_reponse(c)} : pas de propositions équilibrées possibles"
    elif r["doute"]:
        remarque = (f"{n:02d}. {bt.texte_reponse(c)} : profil de l'artiste inconnu (homme, femme, groupe ?), "
                    "propositions à vérifier")
    consignes = CONSIGNES_OEUVRE if r["mode"] == "oeuvre" else FORMES
    question = {"numero": n, "audio": f"{n:02d}.mp3", "forme": r["forme"], "mode": r["mode"],
                "consigne": consignes.get(r["forme"]),
                "choix": [{"artiste": a, "titre": t} for a, t in choix],
                "bonne": choix.index(r["bonne"]),
                "info": bt.texte_reponse(c) if c.get("oeuvre") else None}
    return question, remarque


def ecrire_quiz(dossier, quiz, a_verifier):
    fichier = fichier_du_quiz(dossier, quiz)
    tmp = fichier.with_suffix(".tmp")
    tmp.write_text(json.dumps(quiz, ensure_ascii=False, indent=1), encoding="utf-8")
    bt.remplacer_fichier(tmp, fichier)
    if quiz.get("difficile") or quiz.get("donnees"):     # la liste « à vérifier » de l'atelier : mode classique
        return
    verif = dossier / "propositions_a_verifier.txt"
    if a_verifier:
        verif.write_text("Questions du jeu à vérifier avant de jouer\n\n" + "\n".join(sorted(a_verifier)) + "\n",
                         encoding="utf-8")
    else:
        verif.unlink(missing_ok=True)


def preparer_quiz(dossier, regenerer=False, difficile=False):
    lot_json = dossier / "lot.json"
    if not lot_json.exists():
        raise bt.Erreur(f"Pas de lot.json dans {dossier.name} : fabriquez d'abord un blind test avec blindtest.py.")
    lot = json.loads(lot_json.read_text(encoding="utf-8"))
    empreinte = [empreinte_piste(c) for c in lot]
    local = bool(lot) and all(c.get("audio_local") for c in lot)
    # propositions d'une version plus ancienne (moins fiables) : refaites automatiquement
    quiz = None if regenerer else lire_quiz_pret(dossier, difficile, lot)
    if quiz:
        afficher(f"Propositions déjà prêtes ({len(quiz['questions'])} questions).")
        return quiz
    if not local and not all(empreinte):
        raise bt.Erreur("Ce lot ne contient pas les identifiants Deezer nécessaires pour préparer les choix.")
    afficher(f"Préparation des propositions locales pour {len(lot)} questions..." if local else
             f"Préparation des 4 propositions pour {len(lot)} questions (Deezer et MusicBrainz, 1 à 3 min)...")
    res = None if local else Ressources()
    oeuvres_lot = {c["oeuvre"] for c in lot if c.get("oeuvre")}
    # formes distribuées comme un paquet de cartes mélangé : aléatoire, mais équilibré sur la partie
    paquet = []
    while len(paquet) < len(lot):
        tour = list(FORMES_DIFFICILES if difficile else FORMES)
        random.shuffle(tour)
        paquet += tour
    if local:
        leurres = next((c.get("audio_leurres", []) for c in lot if c.get("audio_leurres")), [])
        resultats = [proposer_local(lot[r], lot, leurres, r, difficile=difficile) for r in range(len(lot))]
    else:
        with ThreadPoolExecutor(bt.PARALLELE) as ex:
            resultats = list(ex.map(lambda r: proposer(lot[r], lot, res, oeuvres_lot, paquet[r], r,
                                                        difficile=difficile),
                                    range(len(lot))))
        res.profil.enregistrer()
    questions, formes, a_verifier = [], [], []
    for n, (c, r) in enumerate(zip(lot, resultats), 1):
        question, remarque = faire_question(n, c, r)
        questions.append(question)
        formes.append(r["forme"])
        if remarque:
            a_verifier.append(remarque)
    quiz = {"version": VERSION_QUIZ, "empreinte": empreinte, "difficile": bool(difficile),
            "questions": questions}
    ecrire_quiz(dossier, quiz, a_verifier)
    noms = {"grille": "grille 2x2", "meme_artiste": "1 artiste", "meme_titre": "4 artistes",
            "differents": "4 différents"}
    repartition = ", ".join(f"{noms[f]} : {formes.count(f)}" for f in FORMES if formes.count(f))
    nb_oeuvres = sum(1 for q in questions if q["mode"] == "oeuvre")
    afficher(f"Propositions prêtes ({repartition}" + (f" ; {nb_oeuvres} sur l'œuvre" if nb_oeuvres else "")
             + f"), enregistrées dans {dossier.name}/{fichier_quiz(dossier, difficile).name}.")
    if a_verifier:
        afficher(f"  {len(a_verifier)} question(s) à vérifier : voir propositions_a_verifier.txt")
    return quiz


def actualiser_quiz(dossier, numeros, difficile=False, creer=True):
    """Après une retouche dans l'éditeur : refait seulement les questions modifiées (même forme qu'avant), dans
    les propositions du mode classique ou du mode difficile. Sans quiz utilisable : prépare tout (creer), ou
    efface le quiz périmé, refait seulement si l'on joue dans ce mode."""
    lot = json.loads((dossier / "lot.json").read_text(encoding="utf-8"))
    fichier = fichier_quiz(dossier, difficile)
    quiz = {}
    try:
        quiz = json.loads(fichier.read_text(encoding="utf-8"))
        utilisable = (quiz.get("version") == VERSION_QUIZ and len(quiz.get("questions", [])) == len(lot)
                      and bool(quiz.get("difficile")) == bool(difficile) and not quiz.get("donnees"))
    except (OSError, ValueError, AttributeError):
        utilisable = False
    if not utilisable:
        if not creer:
            fichier.unlink(missing_ok=True)
            return None
        local = bool(lot) and all(c.get("audio_local") for c in lot)
        return preparer_quiz(dossier, True, difficile) if local or all(c.get("id") for c in lot) else None
    numeros = sorted({n for n in numeros if 1 <= n <= len(lot)})
    afficher(f"Mise à jour du quizz : question(s) {', '.join(f'{n:02d}' for n in numeros)}...")
    local = bool(lot) and all(c.get("audio_local") for c in lot)
    res = None if local else Ressources()
    leurres = next((c.get("audio_leurres", []) for c in lot if c.get("audio_leurres")), [])
    oeuvres_lot = {c["oeuvre"] for c in lot if c.get("oeuvre")}
    try:
        verif = (dossier / "propositions_a_verifier.txt").read_text(encoding="utf-8").splitlines()
        a_verifier = [l for l in verif if re.match(r"\d+\.", l) and int(l.split(".")[0]) not in numeros]
    except OSError:
        a_verifier = []
    for n in numeros:
        ancienne = quiz["questions"][n - 1]
        r = (proposer_local(lot[n - 1], lot, leurres, n - 1, difficile=difficile) if local else
             proposer(lot[n - 1], lot, res, oeuvres_lot, ancienne.get("forme"), n - 1, difficile=difficile))
        question, remarque = faire_question(n, lot[n - 1], r)
        quiz["questions"][n - 1] = question
        if remarque:
            a_verifier.append(remarque)
    if not local:
        res.profil.enregistrer()
    quiz["empreinte"] = [empreinte_piste(c) for c in lot]
    ecrire_quiz(dossier, quiz, a_verifier)
    afficher("Quizz à jour.")
    return quiz


# ---------- Modes de jeu : données en plus (pochette, année, langue, pays) ----------

MODES = {
    "classique": ("Classique", "4 propositions, les points baissent avec le temps"),
    "difficile": ("Difficile – leurres proches", "4 propositions choisies parmi artistes voisins ou œuvres proches"),
    "progressif": ("Lettre par lettre", "les 4 propositions s'écrivent lettre par lettre pendant l'extrait"),
    "annee": ("Trouver l'année", "chacun propose une année de sortie ; plus on est proche, plus on marque"),
    "langue": ("Quelle langue ?", "dans quelle langue la chanson est-elle chantée ?"),
    "pays": ("Quel pays ?", "de quel pays vient l'artiste ?"),
}
CONSIGNES_MODE = {"annee": "En quelle année est sorti ce titre ?",
                  "langue": "Dans quelle langue est chantée cette chanson ?",
                  "pays": "De quel pays vient l'artiste ?"}
NOMS_LANGUE_JEU = {"fr": "Français", "en": "Anglais", "es": "Espagnol", "it": "Italien", "de": "Allemand",
                   "pt": "Portugais", "kr": "Coréen", "jp": "Japonais", "ar": "Arabe", "zh": "Chinois",
                   "ru": "Russe", "el": "Grec", "th": "Thaï", "he": "Hébreu"}
NOMS_PAYS = {
    "FR": "France", "BE": "Belgique", "CH": "Suisse", "LU": "Luxembourg", "MC": "Monaco", "CA": "Canada",
    "US": "États-Unis", "GB": "Royaume-Uni", "IE": "Irlande", "AU": "Australie", "NZ": "Nouvelle-Zélande",
    "DE": "Allemagne", "AT": "Autriche", "IT": "Italie", "ES": "Espagne", "PT": "Portugal", "NL": "Pays-Bas",
    "SE": "Suède", "NO": "Norvège", "DK": "Danemark", "FI": "Finlande", "IS": "Islande", "PL": "Pologne",
    "CZ": "Tchéquie", "HU": "Hongrie", "GR": "Grèce", "TR": "Turquie", "RU": "Russie", "UA": "Ukraine",
    "RO": "Roumanie", "HR": "Croatie", "RS": "Serbie", "BR": "Brésil", "AR": "Argentine", "MX": "Mexique",
    "CO": "Colombie", "CL": "Chili", "PE": "Pérou", "VE": "Venezuela", "CU": "Cuba", "PR": "Porto Rico",
    "DO": "République dominicaine", "JM": "Jamaïque", "TT": "Trinité-et-Tobago", "BB": "Barbade",
    "JP": "Japon", "KR": "Corée du Sud", "CN": "Chine", "IN": "Inde", "IL": "Israël", "LB": "Liban",
    "EG": "Égypte", "MA": "Maroc", "DZ": "Algérie", "TN": "Tunisie", "SN": "Sénégal", "CI": "Côte d'Ivoire",
    "CM": "Cameroun", "CD": "RD Congo", "ML": "Mali", "NG": "Nigeria", "GH": "Ghana", "ZA": "Afrique du Sud",
    "HT": "Haïti", "CV": "Cap-Vert", "BG": "Bulgarie", "SK": "Slovaquie", "SI": "Slovénie", "EE": "Estonie",
    "LV": "Lettonie", "LT": "Lituanie", "BY": "Biélorussie", "AM": "Arménie", "AL": "Albanie", "KZ": "Kazakhstan",
}
CODES_LANGUE = {v.lower(): k for k, v in NOMS_LANGUE_JEU.items()}   # « Français » -> fr (évite les doublons)
NOMS_PAYS.update({
    "MT": "Malte", "BA": "Bosnie-Herzégovine", "MK": "Macédoine du Nord", "MD": "Moldavie", "SY": "Syrie",
    "JO": "Jordanie", "IQ": "Irak", "IR": "Iran", "SA": "Arabie saoudite", "AE": "Émirats arabes unis",
    "GE": "Géorgie", "AZ": "Azerbaïdjan", "KE": "Kenya", "TZ": "Tanzanie", "ET": "Éthiopie", "MG": "Madagascar",
    "AO": "Angola", "GN": "Guinée", "UY": "Uruguay", "TW": "Taïwan", "HK": "Hong Kong", "PK": "Pakistan",
    "VN": "Viêt Nam", "TH": "Thaïlande", "PH": "Philippines", "ID": "Indonésie", "MY": "Malaisie", "MN": "Mongolie",
})
FICHIER_ANNEES = bt.DOSSIER_CACHE / "annees.json"


def code_tag_local(valeur, noms):
    valeur = (valeur or "").strip()
    code = next((code for code in noms if code.lower() == valeur.lower()), None)
    if code:
        return code
    cle = bt.normaliser(valeur)
    return next((code for code, nom in noms.items() if bt.normaliser(nom) == cle), None)


def drapeau(code):
    return "".join(chr(0x1F1E6 + ord(ch) - 65) for ch in code) if len(code or "") == 2 and code.isalpha() else ""


def nom_valeur(mode, v):
    if mode == "pays":
        return f"{drapeau(v)} {NOMS_PAYS.get(v, v)}".strip()
    return NOMS_LANGUE_JEU.get(v, v)


class Annees:
    """Année de première sortie d'un titre d'après MusicBrainz (bien plus juste que la date d'une compilation
    ou d'un remaster sur Deezer), gardée en mémoire d'une fois sur l'autre (cache/annees.json)."""

    def __init__(self):
        try:
            self.connues = json.loads(FICHIER_ANNEES.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.connues = {}
        self.dernier, self.nouvelles, self.echecs = 0.0, 0, 0

    @staticmethod
    def _cle(artiste, titre):
        return f"{bt.normaliser(artiste)}|{bt.normaliser_titre(titre)}"

    def connu(self, artiste, titre):
        """MusicBrainz a déjà répondu pour ce titre : année trouvée, ou titre qu'il ne connaît pas."""
        return self._cle(artiste, titre) in self.connues

    def __call__(self, artiste, titre):
        cle = self._cle(artiste, titre)
        if cle in self.connues:
            return self.connues[cle] or None
        if self.echecs >= 3:                              # MusicBrainz injoignable : on n'insiste pas
            return None
        annee = self._chercher(artiste, titre)
        if annee is None:
            self.echecs += 1
            return None
        self.echecs = 0
        self.connues[cle] = annee
        self.nouvelles += 1
        return annee or None

    def _chercher(self, artiste, titre):
        propre = re.sub(r"\s*[\(\[].*?[\)\]]", "", titre).split(" - ")[0].strip() or titre
        q = urllib.parse.quote(f'recording:"{propre.replace(chr(34), "")}" AND artist:"{artiste.replace(chr(34), "")}"')
        for _ in range(3):
            bt.verifier_annulation()
            pause = 1.1 - (time.monotonic() - self.dernier)
            if pause > 0:
                time.sleep(pause)
            self.dernier = time.monotonic()
            try:
                req = urllib.request.Request(f"https://musicbrainz.org/ws/2/recording/?query={q}&fmt=json&limit=25",
                                             headers=MB_UA)
                with urllib.request.urlopen(req, timeout=15) as r:
                    recs = json.load(r).get("recordings", [])
                break
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503):
                    return None
                time.sleep(2)
            except (OSError, ValueError):
                time.sleep(2)
        else:
            return None
        voulu_t, voulu_a = bt.normaliser_titre(propre), bt.normaliser(artiste)
        annees = []
        for r in recs:
            credit = " ".join(bt.normaliser(a.get("name", "")) for a in r.get("artist-credit") or [] if isinstance(a, dict))
            date = r.get("first-release-date") or ""
            if (r.get("score", 0) >= 80 and bt.normaliser_titre(r.get("title", "")) == voulu_t
                    and voulu_a and voulu_a in credit and re.match(r"\d{4}", date)):
                annees.append(int(date[:4]))
        return min(annees) if annees else 0

    def enregistrer(self):
        if self.nouvelles:
            bt.DOSSIER_CACHE.mkdir(exist_ok=True)
            tmp = FICHIER_ANNEES.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.connues, ensure_ascii=False, indent=0), encoding="utf-8")
            bt.remplacer_fichier(tmp, FICHIER_ANNEES)
            self.nouvelles = 0


# album dont la date n'est pas celle de la chanson
REEDITION = re.compile(r"\b(best of|greatest hits|the very best|le meilleur|plus grands succes|essential|collection|"
                       r"anthology|anthologie|integrale|remaster\w*|deluxe|expanded|edition|anniversary|anniversaire|"
                       r"reissue|reedition|legacy|coffret|box set)\b")


def artiste_et_titre(c):
    """Titre affiché pour une œuvre, sans afficher l'interprète."""
    artiste, titre = bt.artiste_titre(c)
    if c.get("oeuvre"):
        artiste, titre = c.get("artiste") or artiste, c.get("titre_court") or titre
    return artiste, titre


def enrichir_quiz(dossier, quiz, besoins):
    """Ajoute aux questions ce dont la partie a besoin : la pochette (toujours), et selon le mode l'année de sortie,
    le pays de l'artiste ou la langue. Gardé dans le fichier du quiz (quiz.json, quiz_difficile.json ou
    quiz_donnees.json) : la deuxième fois, c'est immédiat."""
    lot = json.loads((dossier / "lot.json").read_text(encoding="utf-8"))
    qs = quiz["questions"]
    change = False
    sans = [i for i, q in enumerate(qs) if "pochette" not in q]
    if sans:
        a_telecharger = sum(1 for i in sans if lot[i].get("id"))
        if a_telecharger:                       # fichiers locaux : aucune pochette à télécharger, pas de message
            afficher(f"Pochettes des albums ({a_telecharger})...")

        def piste(i):
            try:
                return bt.api(f"/track/{lot[i]['id']}") if lot[i].get("id") else {}
            except (bt.Erreur, bt.Introuvable):
                return {}

        with ThreadPoolExecutor(bt.PARALLELE) as ex:
            for i, p in zip(sans, ex.map(piste, sans)):
                album = p.get("album") or {}
                qs[i]["pochette"] = album.get("cover_big") or album.get("cover_medium")
                date = p.get("release_date") or ""
                # date Deezer : seulement en secours (titre que MusicBrainz ne connaît pas), et jamais celle d'une
                # compilation ou d'une réédition (« Thriller 25 Super Deluxe Edition » : 2008)
                titre_album = bt.normaliser(album.get("title", ""))
                qs[i]["annee_deezer"] = int(date[:4]) if re.match(r"\d{4}", date) and album.get("type") != "compile" \
                    and "compil" not in titre_album and not REEDITION.search(titre_album) else None
        change = True
    if "annee" in besoins and any("annee" not in q for q in qs):
        a_faire = [i for i, q in enumerate(qs) if "annee" not in q]
        distants = [i for i in a_faire if not lot[i].get("audio_local")]
        afficher(f"Années de sortie ({len(a_faire)} titres)...")
        if distants:
            annees = Annees()
            afficher(f"Recherche MusicBrainz pour {len(distants)} titres (environ {len(distants)} s la première fois)...")
            sans_reponse = 0
            for i in distants:
                artiste, titre = artiste_et_titre(lot[i])
                annee = annees(artiste, titre)
                if annee:
                    qs[i]["annee"] = annee
                elif annees.connu(artiste, titre):           # titre inconnu de MusicBrainz : la date Deezer, filtrée
                    qs[i]["annee"] = qs[i].get("annee_deezer")
                else:
                    # MusicBrainz injoignable : rien d'enregistré, l'année sera recherchée au prochain lancement. Avant,
                    # la date de l'album Deezer prenait sa place, souvent celle d'une réédition (Thriller : 2008), et
                    # restait dans le quiz
                    sans_reponse += 1
            annees.enregistrer()
            if sans_reponse:
                afficher(f"Attention : MusicBrainz ne répond pas : {sans_reponse} titre(s) sans année sûre, laissé(s) de "
                         "côté cette fois. Leur année sera recherchée à nouveau au prochain lancement.")
        for i in a_faire:
            if lot[i].get("audio_local"):
                qs[i]["annee"] = lot[i].get("annee")
        change = True
    if besoins & {"pays", "langue"} and any("pays" not in q for q in qs):
        a_faire = [i for i, q in enumerate(qs) if "pays" not in q]
        distants = [i for i in a_faire if not lot[i].get("audio_local")]
        if distants:
            pays = bt.PaysArtistes()
            afficher(f"Pays des artistes ({len(distants)} titres, MusicBrainz)...")
            echecs = 0
            for i in distants:
                artiste = artiste_et_titre(lot[i])[0]
                code = pays(artiste) if echecs < 3 or pays.connu(artiste) else None
                if code is None and not pays.connu(artiste):
                    echecs += 1
                qs[i]["pays"] = code or None
            pays.enregistrer()
        for i in a_faire:
            if lot[i].get("audio_local"):
                qs[i]["pays"] = code_tag_local(lot[i].get("pays"), NOMS_PAYS)
        change = True
    if "langue" in besoins and any("langue" not in q for q in qs):
        codes_audio = {"eng": "en", "fra": "fr", "fre": "fr", "spa": "es", "ita": "it", "deu": "de",
                       "ger": "de", "por": "pt", "kor": "kr", "jpn": "jp", "ara": "ar",
                       "english": "en", "french": "fr", "spanish": "es", "italian": "it",
                       "german": "de", "portuguese": "pt", "korean": "kr", "japanese": "jp",
                       "arabic": "ar"}
        for i, q in enumerate(qs):
            if "langue" in q:
                continue
            if lot[i].get("audio_local"):
                langue = (lot[i].get("langue") or "").strip()
                q["langue"] = (langue if langue in NOMS_LANGUE_JEU else
                               codes_audio.get(bt.normaliser(langue)) or code_tag_local(langue, NOMS_LANGUE_JEU))
                continue
            # liste « Artiste - Titre | Langue » : la langue écrite dans la liste fait foi
            note = (lot[i].get("note") or "").strip()
            if note and not any(ch.isdigit() for ch in note):
                q["langue"] = CODES_LANGUE.get(note.lower(), note)
                continue
            lt = bt.langue_titre(artiste_et_titre(lot[i])[1])
            if not lt and q.get("pays"):                  # titre sans indice : la langue du pays, s'il n'en a qu'une
                ls = bt.LANGUES_PAYS.get(q["pays"])
                lt = next(iter(ls)) if ls and len(ls) == 1 else None
            q["langue"] = lt
        change = True
    if change:
        fichier = fichier_du_quiz(dossier, quiz)
        tmp = fichier.with_suffix(".tmp")
        tmp.write_text(json.dumps(quiz, ensure_ascii=False, indent=1), encoding="utf-8")
        bt.remplacer_fichier(tmp, fichier)
    return quiz


def leurres_mode(mode, v, passees, toutes, usage):
    """3 leurres pour « Quelle langue ? » / « Quel pays ? » : au plus une réponse déjà sortie (piège de mémoire),
    le reste HORS du blind test, de la même famille de langues / région d'abord, chacun 2 fois maximum."""
    if mode == "langue":
        groupe, proches, catalogue = dq.LANGUES_MONDE.get, dq.FAMILLES_PROCHES, list(dq.LANGUES_MONDE)
    else:
        groupe, proches, catalogue = dq.REGIONS_PAYS.get, dq.REGIONS_PROCHES, list(dq.REGIONS_PAYS)
    g = groupe(v)
    ordre = ([g] + proches.get(g, [])) if g else []
    choix = []
    pieges = [x for x in dict.fromkeys(passees) if usage[x] < LEURRE_MAX]
    if pieges and random.random() < 0.5:                # une ancienne réponse comme piège, parmi les moins utilisées
        choix.append(min(pieges, key=lambda x: (usage[x], random.random())))
    candidats = [x for x in catalogue if x not in toutes and x != v]
    candidats.sort(key=lambda x: (usage[x] >= LEURRE_MAX, ordre.index(groupe(x)) if groupe(x) in ordre else len(ordre),
                                  usage[x], random.random()))
    for x in candidats:
        if len(choix) == 3:
            break
        if nom_valeur(mode, x) not in {nom_valeur(mode, y) for y in choix + [v]}:
            choix.append(x)
    for x in choix:
        usage[x] += 1
    return choix


def questions_du_mode(quiz, dossier, mode):
    """Questions de la partie selon le mode. Les titres sans donnée sûre (année, pays...) sont laissés de côté."""
    lot = json.loads((dossier / "lot.json").read_text(encoding="utf-8"))
    qs = quiz["questions"]
    res = []
    valeur = (lambda v: NOMS_LANGUE_JEU.get(v, v)) if mode == "langue" else (lambda v: v)
    toutes = {valeur(q[mode]) for q in qs if q.get(mode)} if mode in ("langue", "pays") else set()
    passees, usage = [], Counter()
    for q, c in zip(qs, lot):
        chanson = bt.texte_reponse(c)
        if mode in ("classique", "progressif", "difficile"):
            x = dict(q, chanson=chanson)
            if q.get("forme") == "meme_titre" and q.get("choix") and isinstance(q.get("bonne"), int):
                # « Qui chante ? » / « De quel film ? » : le même titre écrit 4 fois donnait la moitié de la réponse.
                # Les cartes ne montrent que les artistes (ou les œuvres) ; le titre est donné aux résultats.
                b = q["choix"][q["bonne"]]
                x["reponse"] = {"titre": b["titre"], "artiste": b["artiste"]}
                x["choix"] = [{"titre": ch["artiste"], "artiste": ""} for ch in q["choix"]]
            if mode == "progressif":
                x["lettres"] = 0.75                         # texte complet aux 3/4 de l'extrait (fraction de la durée)
        elif mode == "annee":
            m = re.match(r"\d{4}", str(q.get("annee") or ""))
            if not m:
                continue
            x = {"type": "annee", "annee": int(m.group(0)), "consigne": CONSIGNES_MODE["annee"]}
        else:
            if not q.get(mode):
                continue
            v = valeur(q[mode])
            options = [v] + leurres_mode(mode, v, [p for p in passees if p != v], toutes, usage)
            passees.append(v)
            random.shuffle(options)
            x = {"type": "choix", "forme": "mode", "consigne": CONSIGNES_MODE[mode], "bonne": options.index(v),
                 "choix": [{"titre": nom_valeur(mode, o), "artiste": ""} for o in options]}
        x.update(numero=q["numero"], audio=q["audio"], pochette=q.get("pochette"), chanson=chanson,
                 info=q.get("info") if mode in ("classique", "progressif") else chanson)
        res.append(x)
    return res


# ---------- La partie ----------

# Sauvegarde de la partie en cours (scores, joueurs, question atteinte) à chaque changement : si la fenêtre se
# ferme ou si le PC plante, l'atelier propose de la reprendre, avec le même code (les téléphones se reconnectent).
FICHIER_PARTIE = bt.BASE / "_partie_en_cours.json"
EQUIPES = [{"nom": "Rouges", "couleur": "#e5486b"}, {"nom": "Bleus", "couleur": "#3f8cff"},
           {"nom": "Jaunes", "couleur": "#f2b632"}, {"nom": "Verts", "couleur": "#2fbf71"}]
SERIE_BONUS, SERIE_BONUS_MAX = 100, 500                   # +100 par bonne réponse de suite (à partir de 2), 500 max
JOURNAL_DETAILLE = True                                   # une ligne par question dans journal.txt
PRESENCE_MAX = 40          # s sans nouvelles d'un téléphone (écran éteint, réseau coupé) : joueur absent, on ne l'attend plus
CHAMPS_JOUEUR = ("jeton", "pseudo", "score", "arrivee", "equipe", "serie", "bonnes", "serie_max", "plus_rapide",
                 "repondues", "rates_consecutifs", "pouvoir_charge", "malus_suivant", "pouvoir_utilise",
                 "score_depart")
POUVOIRS = {
    "lettres_lentes": {"nom": "Révélation au ralenti", "icone": "🔤",
                       "description": "Les réponses se dévoilent lettre par lettre.",
                       "gravite": 100, "duree": None},
    "tomate": {"nom": "Tomate à l’écran", "icone": "🍅",
               "description": "Plusieurs tomates de la même taille masquent temporairement les réponses pendant 7 secondes.",
               "gravite": 80, "duree": 7},
    "brouillard": {"nom": "Brouillard", "icone": "🌫️",
                   "description": "Un brouillard dense masque les propositions pendant 8 secondes.",
                   "gravite": 80, "duree": 8},
    "ecran_cinema": {"nom": "Petit écran de cinéma", "icone": "🎬",
                     "description": "Un rideau de cinéma couvre la question pendant une ouverture lente de 8 secondes.",
                     "gravite": 80, "duree": 8},
}
POUVOIRS_SANS_CHOIX = {"tomate", "brouillard", "ecran_cinema"}


def lire_sauvegarde():
    """Partie interrompue qu'on peut reprendre (même lot), sinon None."""
    try:
        data = json.loads(FICHIER_PARTIE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        dossier = Path(data["dossier"])
        lot = json.loads((dossier / "lot.json").read_text(encoding="utf-8"))
        if not isinstance(lot, list):
            return None
        joueurs = data.get("joueurs")
        questions = data.get("questions")
        if not isinstance(joueurs, list) or not isinstance(questions, list):
            return None
        if not isinstance(data.get("empreinte"), list):
            return None
        if not isinstance(data.get("suite", 0), int):
            return None
        if not isinstance(data.get("stats", []), list):
            return None
        if not all(isinstance(j, dict) and isinstance(j.get("jeton"), str)
                   and isinstance(j.get("pseudo"), str) for j in joueurs):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if [empreinte_piste(c) for c in lot] != data.get("empreinte") or not data.get("questions"):
        return None
    if not data.get("joueurs") or data.get("suite", 0) >= len(data["questions"]):
        return None
    return data


def points_annee(ecart):
    """Mode année : 1000 pile, puis de moins en moins (rien au-delà de 10 ans d'écart)."""
    return {0: 1000, 1: 750, 2: 500, 3: 300, 4: 200, 5: 120}.get(ecart, 50 if ecart <= 10 else 0)


def bornes_annees(questions):
    """Curseur « Trouver l'année » : de 1940 (ou plus tôt si le blind test remonte plus loin) à cette année."""
    annees = [q["annee"] for q in questions if q.get("type") == "annee" and isinstance(q.get("annee"), int)]
    actuelle = time.localtime().tm_year
    if not annees:
        return 1940, actuelle
    return min(1940, min(annees) // 10 * 10), max(actuelle, max(annees))


def melanger_questions(questions):
    """Revanche : autre ordre des questions et autres places pour les bonnes réponses (sinon on les retient)."""
    random.shuffle(questions)
    for q in questions:
        if q.get("choix") and isinstance(q.get("bonne"), int) and 0 <= q["bonne"] < len(q["choix"]):
            bonne = q["choix"][q["bonne"]]
            random.shuffle(q["choix"])
            q["bonne"] = next(i for i, ch in enumerate(q["choix"]) if ch is bonne)
    return questions


def joueur_neuf(jeton, pseudo, arrivee):
    return {"jeton": jeton, "pseudo": pseudo, "score": 0, "score_depart": 0, "arrivee": arrivee, "dernier": None,
            "equipe": None,
            "serie": 0, "bonnes": 0, "serie_max": 0, "plus_rapide": None, "repondues": 0, "rang_avant": None,
            "rates_consecutifs": 0, "pouvoir_charge": False, "malus_suivant": None, "malus_actif": None,
            "pouvoir_utilise": None}


def identifiant_public(jeton):
    """Ce que les autres téléphones connaissent d'un joueur (cible d'un pouvoir). Jamais son jeton : il permet de
    voter, d'utiliser un pouvoir ou d'animer à sa place, et il reste le même quand on rejoue."""
    return hashlib.sha256(jeton.encode("utf-8")).hexdigest()[:16]


class Partie:
    def __init__(self, quiz, duree, dossier, ident, code, precedente=None, mode="classique", equipes=0,
                 cumuler=False):
        self.questions = [dict(q) for q in quiz["questions"]]
        self.mode = mode if mode in MODES else "classique"
        self.nb_equipes = equipes if equipes in (2, 3, 4) else 0
        self.scores_equipes = [0] * self.nb_equipes       # somme, question après question, des gains moyens
        self.gains_equipes = None
        self.cumul = False                               # manche suivante : les scores continuent
        self.cree = time.monotonic()
        self.vus = {}                                    # jeton -> dernière nouvelle du téléphone (présence)
        self.annee_min, self.annee_max = bornes_annees(self.questions)
        self.duree = duree
        self.dossier = dossier
        self.id = ident                                  # change à chaque lancement du serveur
        self.code = code                                 # code de partie à 6 chiffres (façon Kahoot)
        self.echecs = {}                                 # appareil -> heures des codes faux récents
        self.verrou = threading.Condition()
        self.version = 0
        self.joueurs = {}                                # jeton -> joueur
        self.stats = []                                  # une ligne par question jouée (fin de partie)
        if precedente:
            # nouvelle partie dans la même soirée : les joueurs inscrits restent, leurs scores repartent à 0
            with precedente.verrou:
                if precedente.minuteur:
                    precedente.minuteur.cancel()
                self.version = precedente.version + 1
                self.cumul = bool(cumuler and precedente.joueurs)
                for t, j in precedente.joueurs.items():
                    n = joueur_neuf(t, j["pseudo"], j["arrivee"])
                    if self.cumul:                       # « manche 2 » : on repart des scores de la manche 1
                        n["score"] = n["score_depart"] = j["score"]
                    if self.nb_equipes and j.get("equipe") is not None and j["equipe"] < self.nb_equipes:
                        n["equipe"] = j["equipe"]
                    self.joueurs[t] = n
                if self.cumul and precedente.nb_equipes == self.nb_equipes:
                    self.scores_equipes = list(precedente.scores_equipes)
                # l'ancienne partie est déclarée « remplacée » par installer_partie, APRÈS la mise en place de
                # celle-ci : sinon les écrans réveillés liraient encore l'ancienne et rateraient la salle d'attente
        self.manche = secrets.token_hex(4)               # identifie cette partie (une nouvelle question 1 ≠ l'ancienne)
        self._equilibrer()
        # questions à points doubles : environ une sur dix, jamais la première, annoncées à l'écran
        if len(self.questions) >= 6 and not any(q.get("double") for q in self.questions):
            for i in random.sample(range(1, len(self.questions)), max(1, len(self.questions) // 10)):
                self.questions[i]["double"] = True
        self.phase = "attente"                           # attente, question, resultats, fin
        self.idx = -1
        self.debut = 0.0
        self.votes = {}                                  # jeton -> (choix, secondes)
        self.resultats = None
        self.minuteur = None
        self.pause_depuis = None                         # question en pause (invités qui arrivent, bruit...)
        try:
            # comme le quiz : les titres d'un dossier local n'ont pas d'identifiant Deezer (avant, deux lots locaux
            # de même longueur avaient la même empreinte, et la reprise pouvait mélanger les questions)
            self.empreinte = [empreinte_piste(c)
                              for c in json.loads((dossier / "lot.json").read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            self.empreinte = None

    def reprendre(self, data):
        """Remet les joueurs, leurs scores et leurs statistiques d'une partie interrompue ; elle repart de la salle
        d'attente, et « Reprendre » lance la question qui suit la dernière terminée (une question coupée est rejouée)."""
        self.joueurs = {}
        for j in data["joueurs"]:
            n = joueur_neuf(j["jeton"], j["pseudo"], j["arrivee"])
            n.update({k: j[k] for k in CHAMPS_JOUEUR if k in j})
            self.joueurs[j["jeton"]] = n
        self.stats = data.get("stats") or []
        self.idx = data["suite"] - 1
        self.cumul = bool(data.get("cumul"))
        self._equilibrer()
        se = data.get("scores_equipes")
        if isinstance(se, list) and len(se) == self.nb_equipes and all(isinstance(x, (int, float)) for x in se):
            self.scores_equipes = [round(x) for x in se]
        else:                                            # sauvegarde d'avant : moyenne des scores des membres
            for e in range(self.nb_equipes):
                membres = [j["score"] for j in self.joueurs.values() if j.get("equipe") == e]
                self.scores_equipes[e] = round(sum(membres) / len(membres)) if membres else 0

    # --- utilitaires (à appeler verrou pris) ---
    def _changer(self):
        self.version += 1
        self.verrou.notify_all()
        self._sauver()

    def _sauver(self):
        if self.phase == "remplacee" or not self.empreinte:
            return
        try:
            if self.phase == "fin":
                FICHIER_PARTIE.unlink(missing_ok=True)
                return
            if not self.joueurs:
                return
            # prochaine question à jouer : celle en cours si elle a été coupée, sinon la suivante
            suite = self.idx + 1 if self.phase in ("resultats", "attente") else max(self.idx, 0)
            data = {"dossier": str(self.dossier), "empreinte": self.empreinte, "id": self.id, "code": self.code,
                    "suite": suite, "total": len(self.questions), "date": time.strftime("%d/%m/%Y %H:%M"),
                    "mode": self.mode, "equipes": self.nb_equipes, "questions": self.questions,
                    "stats": self.stats[:suite], "scores_equipes": self.scores_equipes, "cumul": self.cumul,
                    "joueurs": [{k: j.get(k) for k in CHAMPS_JOUEUR} for j in self.joueurs.values()]}
            tmp = FICHIER_PARTIE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            bt.remplacer_fichier(tmp, FICHIER_PARTIE)
        except OSError:
            pass                                         # la partie continue, même sans sauvegarde

    def _classement(self):
        return sorted(self.joueurs.values(), key=lambda j: (-j["score"], j["arrivee"]))

    def _equilibrer(self):
        """Mode équipes : chaque joueur sans équipe rejoint la moins nombreuse."""
        if not self.nb_equipes:
            for j in self.joueurs.values():
                j["equipe"] = None
            return
        for j in sorted(self.joueurs.values(), key=lambda x: x["arrivee"]):
            if j.get("equipe") is None:
                tailles = [sum(1 for x in self.joueurs.values() if x.get("equipe") == e) for e in range(self.nb_equipes)]
                j["equipe"] = tailles.index(min(tailles))

    def _equipes(self):
        res = []
        for e in range(self.nb_equipes):
            membres = [j for j in self.joueurs.values() if j.get("equipe") == e]
            # score d'équipe : à chaque question, la moyenne des points de ses joueurs présents (juste même si les
            # équipes n'ont pas la même taille, et sans chute quand quelqu'un arrive en cours de partie ou s'en va)
            res.append(dict(EQUIPES[e], indice=e, membres=len(membres), score=self.scores_equipes[e],
                            gain=self.gains_equipes[e] if self.gains_equipes and self.phase == "resultats" else None))
        return sorted(res, key=lambda x: -x["score"])

    def _presents(self):
        """Joueurs dont le téléphone a donné des nouvelles récemment (ou qui ont déjà répondu)."""
        maintenant = time.monotonic()
        return {t for t in self.joueurs
                if t in self.votes or maintenant - self.vus.get(t, self.cree) < PRESENCE_MAX}

    def _tous_ont_repondu(self):
        return bool(self.votes) and all(t in self.votes for t in self._presents())

    def signaler(self, jeton):
        """Le téléphone de ce joueur est là (il demande l'état de la partie)."""
        if jeton and jeton in self.joueurs:
            self.vus[jeton] = time.monotonic()

    def verifier_presence(self):
        """Appelé toutes les 2 s : si les seuls qui n'ont pas répondu sont partis, on n'attend pas la fin du chrono."""
        with self.verrou:
            if self.phase == "question" and self.pause_depuis is None and self._tous_ont_repondu():
                self._reveler()

    def son(self, jeton):
        """Extrait de la question en cours, pour un joueur qui joue à distance (pendant la question et les résultats)."""
        with self.verrou:
            if jeton in self.joueurs and self.phase in ("question", "resultats") and self.idx >= 0:
                return Path(self.dossier) / self.questions[self.idx]["audio"]
        return None

    # --- actions des joueurs ---
    def rejoindre(self, pseudo, jeton=None, code=None, appareil=""):
        """Renvoie (joueur, None) ou (None, message d'erreur)."""
        with self.verrou:
            if jeton in self.joueurs:
                self.signaler(jeton)
                return self.joueurs[jeton], None
            maintenant = time.monotonic()
            recents = [t for t in self.echecs.get(appareil, []) if maintenant - t < 60]
            if len(recents) >= ESSAIS_CODE_MAX:
                return None, "Trop d'essais : attends une minute."
            # via Internet, l'adresse vient d'un en-tête du tunnel : un plafond commun borne les essais au hasard
            if appareil.startswith("relais:") and sum(
                    1 for a, ts in self.echecs.items() if a.startswith("relais:")
                    for t in ts if maintenant - t < 60) >= ESSAIS_RELAIS_MAX:
                return None, "Trop d'essais : attends une minute."
            if str(code or "").strip() != self.code:
                self.echecs[appareil] = recents + [maintenant]
                return None, "Code de partie incorrect."
            if len(self.joueurs) >= JOUEURS_MAX:
                return None, "La partie est complète."
            pseudo = "".join(ch for ch in str(pseudo or "") if ch.isprintable())
            pseudo = " ".join(pseudo.split())[:PSEUDO_MAX] or "Joueur"
            base, n = pseudo, 2
            while any(j["pseudo"].lower() == pseudo.lower() for j in self.joueurs.values()):
                pseudo = f"{base[:PSEUDO_MAX - 3]} {n}"
                n += 1
            jeton = secrets.token_urlsafe(12)
            self.joueurs[jeton] = joueur_neuf(jeton, pseudo, time.time())
            self.vus[jeton] = maintenant
            self._equilibrer()
            self._changer()
            return self.joueurs[jeton], None

    def choisir_equipe(self, jeton, equipe):
        with self.verrou:
            if (self.phase != "attente" or jeton not in self.joueurs or not isinstance(equipe, int)
                    or not 0 <= equipe < self.nb_equipes):
                return False
            self.joueurs[jeton]["equipe"] = equipe
            self._changer()
            return True

    def choisir_pouvoir(self, jeton, pouvoir, cible):
        with self.verrou:
            if not all(isinstance(valeur, str) for valeur in (jeton, pouvoir, cible)):
                return False
            if cible not in self.joueurs:                 # identifiant public envoyé par le téléphone
                cible = next((t for t in self.joueurs if identifiant_public(t) == cible), None)
            if self.phase != "resultats" or jeton not in self.joueurs or cible not in self.joueurs:
                return False
            joueur, destinataire = self.joueurs[jeton], self.joueurs[cible]
            if (self.idx + 1 >= len(self.questions) or not joueur["pouvoir_charge"] or cible == jeton
                    or pouvoir not in POUVOIRS or destinataire.get("malus_suivant")
                    or destinataire.get("malus_actif")):
                return False
            prochaine = self.questions[self.idx + 1]
            if prochaine.get("type") == "annee" and pouvoir not in POUVOIRS_SANS_CHOIX:
                return False
            if (self.nb_equipes and joueur.get("equipe") == destinataire.get("equipe")):
                return False
            destinataire["malus_suivant"] = {"id": pouvoir, "nom": POUVOIRS[pouvoir]["nom"]}
            joueur["pouvoir_charge"] = False
            joueur["pouvoir_utilise"] = {"nom": POUVOIRS[pouvoir]["nom"], "cible": destinataire["pseudo"]}
            self._changer()
            return True

    def voter(self, jeton, choix):
        with self.verrou:
            if (self.phase != "question" or self.pause_depuis is not None or jeton not in self.joueurs
                    or jeton in self.votes or isinstance(choix, bool) or not isinstance(choix, int)):
                return False
            q = self.questions[self.idx]
            ecoule = time.monotonic() - self.debut
            if q.get("type") == "annee":
                if not min(1900, self.annee_min) <= choix <= max(2100, self.annee_max):
                    return False
            else:
                if not 0 <= choix < len(q["choix"]):
                    return False
            self.votes[jeton] = (choix, ecoule)
            self.signaler(jeton)
            if self._tous_ont_repondu():                 # tout le monde (encore là) a répondu
                self._reveler()
            else:
                self._changer()
            return True

    # --- actions de l'écran principal ---
    def animateur(self):
        """Jeton de l'animateur : le premier joueur arrivé encore présent. Il pilote la partie depuis son téléphone.
        (Avant, le premier arrivé même parti : un téléphone éteint gardait les commandes.)"""
        with self.verrou:
            if not self.joueurs:
                return None
            presents = self._presents()
            candidats = [j for t, j in self.joueurs.items() if t in presents] or list(self.joueurs.values())
            return min(candidats, key=lambda j: j["arrivee"])["jeton"]

    def action_animateur(self, jeton, action):
        with self.verrou:
            if not jeton or jeton != self.animateur():
                return False
        if action == "suivant":
            self.suivant()
        elif action == "reveler":
            self.reveler()
        elif action == "pause":
            self.basculer_pause()
        else:
            return False
        return True

    def retirer(self, jeton):
        """Retire un joueur (parti, ou inscrit deux fois), à tout moment de la partie : on ne l'attend plus pour
        révéler la réponse. Son téléphone revient à l'inscription."""
        with self.verrou:
            if self.phase in ("fin", "remplacee") or not isinstance(jeton, str) or self.joueurs.pop(jeton, None) is None:
                return False
            self.votes.pop(jeton, None)
            self.vus.pop(jeton, None)
            if self.phase == "question" and self.pause_depuis is None and self._tous_ont_repondu():
                self._reveler()
            else:
                self._changer()
            return True

    def lancer_question(self, idx):
        if JOURNAL_DETAILLE:
            print(f"Partie : question {idx + 1} / {len(self.questions)} ({len(self.joueurs)} joueurs)", file=sys.stderr,
                  flush=True)
        with self.verrou:
            self.idx, self.phase = idx, "question"
            self.votes, self.resultats, self.gains_equipes = {}, None, None
            for joueur in self.joueurs.values():
                joueur["malus_actif"] = joueur.get("malus_suivant")
                joueur["pouvoir_utilise"] = None
            self.debut = time.monotonic()
            self.pause_depuis = None
            if self.minuteur:
                self.minuteur.cancel()
            self.minuteur = threading.Timer(self.duree + 0.3, self.fin_du_temps, args=(idx,))
            self.minuteur.daemon = True
            self.minuteur.start()
            self._changer()

    def fin_du_temps(self, idx):
        with self.verrou:
            if self.phase == "question" and self.idx == idx:
                self._reveler()

    def reveler(self):
        with self.verrou:
            if self.phase == "question":
                self._reveler()

    def basculer_pause(self):
        """Met la question en pause (chrono arrêté, votes bloqués), ou la reprend là où elle en était."""
        with self.verrou:
            if self.phase != "question":
                return
            if self.pause_depuis is None:
                self.pause_depuis = time.monotonic()
                if self.minuteur:
                    self.minuteur.cancel()
            else:
                ecoule = self.pause_depuis - self.debut
                self.debut = time.monotonic() - ecoule      # les points restent calculés sur le temps joué
                self.pause_depuis = None
                self.minuteur = threading.Timer(max(0.0, self.duree - ecoule) + 0.3, self.fin_du_temps,
                                                args=(self.idx,))
                self.minuteur.daemon = True
                self.minuteur.start()
            self._changer()

    def _reveler(self):
        q = self.questions[self.idx]
        annee = q.get("type") == "annee"
        avant = {j["jeton"]: r for r, j in enumerate(self._classement(), 1)}
        comptes = [0] * len(q.get("choix") or [])
        gains, rapide, proches, nb_bons = {}, None, [], 0
        facteur = 2 if q.get("double") else 1
        presents = self._presents()
        for jeton, j in self.joueurs.items():
            j["rang_avant"] = avant[jeton]
            malus = j.get("malus_actif")
            vote = self.votes.get(jeton)
            gain, bon, d = 0, False, {"choix": None}
            if jeton not in presents:
                d.update(absent=True, bon=False, gain=0, bonus=0, serie=j["serie"], double=facteur == 2,
                         pouvoir_gagne=False, malus=malus.get("id") if malus else None)
                j["dernier"] = d
                j["malus_actif"] = None
                j["malus_suivant"] = None
                gains[jeton] = 0
                continue
            if vote is not None:
                choix, t = vote
                j["repondues"] += 1
                vitesse = max(0.0, 1 - t / self.duree)
                if annee:
                    ecart = abs(choix - q["annee"])
                    gain = round(points_annee(ecart) * (0.75 + 0.25 * vitesse))
                    bon = ecart <= 2
                    proches.append((ecart, t, j["pseudo"], choix))
                    d["ecart"] = ecart
                else:
                    comptes[choix] += 1
                    bon = choix == q["bonne"]
                    gain = round(POINTS_MIN + (POINTS_MAX - POINTS_MIN) * vitesse) if bon else 0
                d.update(choix=choix, temps=round(t, 1))
                if bon and (rapide is None or t < rapide["temps"]):
                    rapide = {"jeton": jeton, "pseudo": j["pseudo"], "temps": round(t, 1)}
            gain *= facteur
            bonus = 0
            if bon:
                nb_bons += 1
                j["serie"] += 1
                j["rates_consecutifs"] = 0
                j["bonnes"] += 1
                j["serie_max"] = max(j["serie_max"], j["serie"])
                j["plus_rapide"] = vote[1] if j["plus_rapide"] is None else min(j["plus_rapide"], vote[1])
                bonus = min(SERIE_BONUS * (j["serie"] - 1), SERIE_BONUS_MAX)
            else:
                j["serie"] = 0
                j["rates_consecutifs"] += 1
            pouvoir_gagne = False
            if j["rates_consecutifs"] >= 2:
                if not j["pouvoir_charge"] and self.idx + 1 < len(self.questions):
                    j["pouvoir_charge"] = True
                    pouvoir_gagne = True
                j["rates_consecutifs"] = 0
            d.update(bon=bon, gain=gain + bonus, bonus=bonus, serie=j["serie"], double=facteur == 2,
                     pouvoir_gagne=pouvoir_gagne, malus=malus.get("id") if malus else None)
            j["dernier"] = d
            j["score"] += gain + bonus
            gains[jeton] = gain + bonus
            j["malus_actif"] = None
            j["malus_suivant"] = None
        if rapide:
            self.joueurs[rapide["jeton"]]["dernier"]["plus_rapide"] = True
            rapide = {k: v for k, v in rapide.items() if k != "jeton"}     # le jeton reste secret
        proches.sort()
        if self.nb_equipes:                              # chaque équipe gagne la moyenne de ses joueurs présents
            presents = self._presents()
            self.gains_equipes = []
            for e in range(self.nb_equipes):
                actifs = [t for t, j in self.joueurs.items() if j.get("equipe") == e and t in presents]
                g = round(sum(gains[t] for t in actifs) / len(actifs)) if actifs else 0
                self.scores_equipes[e] += g
                self.gains_equipes.append(g)
        rep = q.get("reponse") or (q["choix"][q["bonne"]] if not annee else {})
        bonne = (str(q["annee"]) if annee else " — ".join(x for x in (rep.get("titre"), rep.get("artiste")) if x))
        self.stats[self.idx:] = [{"numero": self.idx + 1, "reponse": bonne, "chanson": q.get("chanson"),
                                  "taux": round(nb_bons / max(len(self._presents()), nb_bons, 1), 2)
                                  if self.joueurs else 0,
                                  "rapide": rapide, "scores": {t: j["score"] for t, j in self.joueurs.items()}}]
        self.resultats = {"comptes": comptes, "gains": gains, "rapide": rapide,
                          "proches": [{"pseudo": p, "annee": a, "ecart": e} for e, _, p, a in proches[:5]]}
        self.phase = "resultats"
        self.pause_depuis = None
        if self.minuteur:
            self.minuteur.cancel()
        self._changer()

    def suivant(self):
        with self.verrou:
            phase, idx = self.phase, self.idx
        if phase == "attente":
            if self.joueurs:
                self.lancer_question(idx + 1)
        elif phase == "question":
            self.reveler()
        elif phase == "resultats":
            if idx + 1 < len(self.questions):
                self.lancer_question(idx + 1)
            else:
                with self.verrou:
                    self.phase = "fin"
                    self._changer()

    def _stats_fin(self):
        s = [x for x in self.stats if x]
        if not s or not self.joueurs:
            return None
        rapides = [x["rapide"] for x in s if x.get("rapide")]
        serie = max(self.joueurs.values(), key=lambda j: j["serie_max"])
        # sans les scores de chaque question : ils sont rangés par jeton, que les téléphones ne doivent pas recevoir
        public = lambda x: {k: v for k, v in x.items() if k != "scores"}
        return {"plus_ratee": public(min(s, key=lambda x: x["taux"])),
                "plus_trouvee": public(max(s, key=lambda x: x["taux"])),
                "plus_rapide": min(rapides, key=lambda x: x["temps"]) if rapides else None,
                "meilleure_serie": {"pseudo": serie["pseudo"], "serie": serie["serie_max"]}
                if serie["serie_max"] >= 2 else None,
                "questions": len(s)}

    # --- ce que voit chacun ---
    def etat(self, jeton=None, hote=False):
        with self.verrou:
            if not hote and jeton not in self.joueurs:
                # visiteur non inscrit (ou jeton d'une ancienne partie) : il ne voit rien de la partie
                return {"partie": self.id, "version": self.version, "phase": self.phase, "moi": None}
            classement = self._classement()
            gains = (self.resultats or {}).get("gains", {})
            e = {"partie": self.id, "manche": self.manche, "version": self.version, "phase": self.phase,
                 "numero": self.idx + 1,
                 "total": len(self.questions), "duree": self.duree, "mode": self.mode,
                 "nom_mode": MODES[self.mode][0], "nb_joueurs": len(self.joueurs), "nb_votes": len(self.votes),
                 "nb_presents": len(self._presents()), "cumul": self.cumul,
                 "annee_min": self.annee_min, "annee_max": self.annee_max,
                 "classement": [{"pseudo": j["pseudo"], "score": j["score"], "gain": gains.get(j["jeton"]),
                                 "equipe": j.get("equipe"), "serie": j["serie"],
                                 # places gagnées (+) ou perdues (-) à cette question
                                 "evolution": (j["rang_avant"] - r) if self.phase == "resultats" and j.get("rang_avant")
                                 else 0,
                                 **({"jeton": j["jeton"]} if hote else {})}
                                for r, j in enumerate(classement, 1)]}
            if self.nb_equipes:
                e["equipes"] = self._equipes()
            if self.phase in ("question", "resultats"):
                q = self.questions[self.idx]
                e["type"] = q.get("type") or "choix"
                e["choix"] = q.get("choix")
                e["consigne"] = q.get("consigne")            # « Quel est le titre ? », « Qui chante ? »
                e["forme"] = q.get("forme")
                e["double"] = bool(q.get("double"))
                # lettre par lettre : secondes au bout desquelles le texte des propositions est complet
                e["lettres"] = round(q["lettres"] * self.duree, 2) if q.get("lettres") else None
                maintenant = self.pause_depuis if self.pause_depuis is not None else time.monotonic()
                e["reste_ms"] = max(0, int((self.duree - (maintenant - self.debut)) * 1000)) \
                    if self.phase == "question" else 0
                e["pause"] = self.pause_depuis is not None
                if hote:
                    e["audio"] = q["audio"]
            if self.phase == "resultats":
                q = self.questions[self.idx]
                e["bonne"] = q.get("bonne")
                e["reponse"] = q.get("reponse")              # « Qui chante ? » : le titre, caché pendant la question
                e["annee"] = q.get("annee")
                e["info"] = q.get("info")
                e["chanson"] = q.get("chanson")
                e["pochette"] = q.get("pochette")
                e["comptes"] = self.resultats["comptes"]
                e["rapide"] = self.resultats["rapide"]
                e["proches"] = self.resultats["proches"]
            if self.phase == "fin":
                e["stats"] = self._stats_fin()
            if jeton in self.joueurs:
                j = self.joueurs[jeton]
                e["moi"] = {"pseudo": j["pseudo"], "score": j["score"],
                            "rang": classement.index(j) + 1,
                            "a_vote": jeton in self.votes,
                            # sa réponse, pour la lui rappeler en attendant les autres
                            "vote": self.votes[jeton][0] if jeton in self.votes and self.phase == "question" else None,
                            "equipe": j.get("equipe"), "serie": j["serie"],
                            "animateur": jeton == self.animateur(),
                            "dernier": j["dernier"] if self.phase in ("resultats", "fin") else None,
                            "bilan": {"bonnes": j["bonnes"], "total": len([x for x in self.stats if x]),
                                      "serie_max": j["serie_max"],
                                      "plus_rapide": round(j["plus_rapide"], 1) if j["plus_rapide"] is not None
                                      else None} if self.phase == "fin" else None}
                e["moi"]["malus"] = j.get("malus_actif") if self.phase == "question" else None
                e["moi"]["pouvoir_charge"] = j["pouvoir_charge"]
                e["moi"]["pouvoir_utilise"] = j.get("pouvoir_utilise") if self.phase == "resultats" else None
                e["moi"]["pouvoir_gagne"] = bool(j.get("dernier") and j["dernier"].get("pouvoir_gagne")) \
                    if self.phase == "resultats" else False
                if (self.phase == "resultats" and j["pouvoir_charge"]
                        and self.idx + 1 < len(self.questions)):
                    prochaine = self.questions[self.idx + 1]
                    pouvoirs = POUVOIRS.items()
                    if prochaine.get("type") == "annee":
                        pouvoirs = ((ident, info) for ident, info in pouvoirs if ident in POUVOIRS_SANS_CHOIX)
                    e["moi"]["pouvoirs"] = [{"id": ident, **info} for ident, info in pouvoirs]
                    e["moi"]["cibles"] = [
                        {"id": identifiant_public(autre["jeton"]), "pseudo": autre["pseudo"]}
                        for autre in self.joueurs.values()
                        if autre["jeton"] != jeton and not autre.get("malus_suivant") and not autre.get("malus_actif")
                        and (not self.nb_equipes or autre.get("equipe") != j.get("equipe"))
                    ]
                if self.phase == "fin":
                    historique_complet = (
                        len(self.stats) == len(self.questions)
                        and all(isinstance(x, dict) and isinstance(x.get("scores"), dict) for x in self.stats)
                    )
                    e["moi"]["evolution"] = (
                        [{"numero": 0, "score": j.get("score_depart") or 0}] + [
                            {"numero": x["numero"], "score": x["scores"].get(jeton, 0)} for x in self.stats
                        ] if historique_complet else []
                    )
            animateur = self.animateur()
            e["animateur"] = self.joueurs[animateur]["pseudo"] if animateur else None
            if hote:
                e["code"] = self.code
            return e

    def attendre(self, version, delai=15):
        with self.verrou:
            self.verrou.wait_for(lambda: self.version != version, timeout=delai)
            return self.version


# ---------- Fabrication en arrière-plan (page « atelier ») ----------

class Fabrication:
    """Une tâche longue à la fois (fabriquer un lot, préparer une partie...), suivie par la page atelier :
    journal des messages, état final, annulation."""

    JOURNAL_MAX = 3000

    def __init__(self):
        self.verrou = threading.Condition()
        self.version = 0
        self.tache = None

    def _changer(self):
        self.version += 1
        self.verrou.notify_all()

    def occupee(self):
        return bool(self.tache and self.tache["etat"] == "en_cours")

    def ecrit_dans(self, dossier):
        with self.verrou:
            return self.occupee() and any(d == Path(dossier) for d in getattr(self, "dossiers", ()))

    def lancer(self, nom, fonction, ecrit=()):
        """`ecrit` : les dossiers de lots dont la tâche remplace les fichiers (fabrication, remplacement d'un
        extrait, essai gardé) : pendant ce temps, on n'y lance pas de partie et l'éditeur n'y enregistre rien."""
        with self.verrou:
            if self.occupee():
                return False
            bt.ANNULATION.clear()
            self.dossiers = [Path(d) for d in ecrit]
            self.tache = {"nom": nom, "etat": "en_cours", "journal": [], "debut": time.time(), "fin": None,
                          "resultat": None, "erreur": None, "lots": [chemin_relatif(d) for d in ecrit]}
            self._changer()
        threading.Thread(target=self._executer, args=(fonction,), daemon=True).start()
        return True

    def annuler(self):
        if self.occupee():
            bt.ANNULATION.set()
            bt.afficher("Annulation demandée : arrêt au prochain point sûr...")

    def _ecouter(self, ligne):
        with self.verrou:
            if self.occupee():
                j = self.tache["journal"]
                j.append(ligne)
                del j[:-self.JOURNAL_MAX]
                self._changer()

    def _executer(self, fonction):
        bt.ECOUTEURS.append(self._ecouter)
        resultat, etat, erreur = None, "termine", None
        try:
            resultat = fonction()
        except bt.Annule as e:
            etat, erreur = "annule", str(e)
        except bt.Erreur as e:
            etat, erreur = "erreur", str(e)
        except Exception as e:                            # ne jamais laisser la page sans réponse
            traceback.print_exc()
            etat, erreur = "erreur", f"Erreur inattendue : {type(e).__name__} : {e}"
        finally:
            bt.ECOUTEURS.remove(self._ecouter)
            bt.ANNULATION.clear()
        with self.verrou:
            self.tache.update(etat=etat, erreur=erreur, resultat=resultat, fin=time.time())
            self._changer()

    def attendre(self, version, delai):
        with self.verrou:
            self.verrou.wait_for(lambda: self.version != version, timeout=delai)

    def etat(self):
        with self.verrou:
            # les 400 dernières lignes suffisent à la page (elle est rafraîchie à chaque nouvelle ligne)
            return dict(self.tache, journal=self.tache["journal"][-400:]) if self.tache else None


def chemin_relatif(d):
    try:
        return Path(d).relative_to(bt.BASE).as_posix()
    except ValueError:                                   # lot hors du dossier (python jeu.py --dossier ailleurs)
        return str(d)


def lire_texte(f):
    try:
        return f.read_text(encoding="utf-8")
    except OSError:
        return ""


def lire_meta(d):
    """atelier.json : ce que l'atelier retient d'un lot (nom choisi, vidéo à refaire, quiz à mettre à jour)."""
    try:
        return json.loads((d / "atelier.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ecrire_meta(d, **valeurs):
    meta = lire_meta(d)
    meta.update(valeurs)
    meta = {k: v for k, v in meta.items() if v}
    if meta:
        (d / "atelier.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    else:
        (d / "atelier.json").unlink(missing_ok=True)


def infos_lot(d):
    lot = json.loads((d / "lot.json").read_text(encoding="utf-8"))
    meta = lire_meta(d)
    reponses = lire_texte(d / "reponses.txt")
    source = next((l[len("Source : "):] for l in reponses.splitlines() if l.startswith("Source : ")), "")
    date = re.search(r"Blind test du (\S+ \S+)", reponses)
    m = re.match(r"(?:thème|playlist(?: \w+)*|liste|dossier audio|favoris(?: \w+)*) « (.+?) »", source)
    nom = meta.get("nom") or (m.group(1) if m else (source.split(" (")[0] or d.name))
    mode = meta.get("mode") if meta.get("mode") in MODES else "classique"   # choisi à la fabrication
    prets = [] if meta.get("quiz_a_actualiser") else modes_prets(d, lot)
    a_verifier = lire_texte(d / "propositions_a_verifier.txt")
    video = next(d.glob("*.mp4"), None)
    categorie = "archive" if d.parent.name == "archives" else ("essai" if d.name.startswith("essai_") else "actuel")
    return {"id": chemin_relatif(d), "dossier": d.name, "categorie": categorie, "nom": nom, "source": source,
            "date": date.group(1) if date else "", "nombre": len(lot), "duree": duree_lot(d),
            "video": video.name if video else None, "mode": mode, "quiz": mode in prets, "prets": prets,
            "video_perimee": bool(video and meta.get("video_perimee")),
            "a_verifier": len(re.findall(r"^\d+\.", a_verifier, re.M)),
            "problemes": (d / "problemes.txt").exists(), "modifie": (d / "lot.json").stat().st_mtime}


def lister_lots():
    dossiers = (sorted(bt.BASE.glob("extraits_*s")) + sorted(bt.BASE.glob("essai_*s"))
                + sorted((bt.BASE / "archives").glob("*"), key=lambda d: d.stat().st_mtime, reverse=True))
    lots = []
    for d in dossiers:
        if (d / "lot.json").exists():
            try:
                lots.append(infos_lot(d))
            except (OSError, ValueError, KeyError):
                continue
    return lots


def trouver_lot(ident):
    """Dossier d'un lot à partir de son identifiant (chemin relatif), seulement parmi les lots connus."""
    for d in (bt.BASE.glob("extraits_*s"), bt.BASE.glob("essai_*s"), (bt.BASE / "archives").glob("*")):
        for x in d:
            if chemin_relatif(x) == ident and (x / "lot.json").exists():
                return x
    raise bt.Erreur("Ce blind test n'existe plus (déplacé ou supprimé ?).")


FICHIERS_LISIBLES = ("reponses.txt", "problemes.txt", "propositions_a_verifier.txt")


def corbeille(chemin):
    """Envoie un dossier à la corbeille (récupérable), au lieu de l'effacer."""
    if os.name != "nt":                                  # Mac : la Corbeille du Finder est ~/.Trash
        poubelle = Path.home() / ".Trash"
        cible, n = poubelle / Path(chemin).name, 2
        while cible.exists():
            cible, n = poubelle / f"{Path(chemin).name} {n}", n + 1
        try:
            poubelle.mkdir(exist_ok=True)
            shutil.move(str(chemin), str(cible))
        except OSError:
            raise bt.Erreur(f"Impossible de mettre {Path(chemin).name} à la corbeille (fichier ouvert ailleurs ?).")
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    op = SHFILEOPSTRUCTW(None, 3, str(Path(chemin).resolve()) + "\0", None, 0x40 | 0x10 | 0x04 | 0x400, False, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) or op.fAnyOperationsAborted:
        raise bt.Erreur(f"Impossible de mettre {Path(chemin).name} à la corbeille (fichier ouvert ailleurs ?).")


def ouvrir_dossier(chemin):
    """Le dossier d'un blind test dans l'Explorateur (Windows) ou le Finder (Mac)."""
    if os.name == "nt":
        os.startfile(chemin)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(chemin)])


SANS_PARTIE = -2                                         # « version » renvoyée tant qu'aucune partie n'est lancée
SANS_PAGE_MAX = 30         # s après la fermeture de la dernière page (atelier, écran de jeu) : le blind test s'arrête
PREMIERE_PAGE_MAX = 180    # s laissées au navigateur pour ouvrir la première page au démarrage
LIBELLES_SOURCE = {"theme": "thème", "playlist": "playlist Deezer", "deezer_playlist": "playlist Deezer (compte)",
                   "spotify": "playlist Spotify", "youtube": "playlist YouTube", "deezer_favoris": "favoris Deezer",
                   "lignes": "liste de titres", "audio_dir": "fichiers audio locaux"}


# ---------- Application : serveur web, partie en cours, accès Internet ----------

class Application:
    def __init__(self, port, fond):
        self.port = port
        self.fond = fond
        self.id = secrets.token_hex(4)                   # change à chaque lancement du serveur
        self.code = f"{secrets.randbelow(900000) + 100000}"
        self.cle_hote = secrets.token_urlsafe(8)
        self.cle_atelier = secrets.token_urlsafe(12)
        self.partie = None
        self.changement = threading.Condition()          # attentes des pages tant qu'aucune partie n'existe
        self.url_locale = f"http://{ip_locale()}:{port}/"
        self.url_joueur = self.url_locale
        self.tunnel = None
        self.funnel = False                              # adresse publique fixe Tailscale ouverte ?
        self._url_tunnel = None
        self.alerte = None
        self.fabrication = Fabrication()
        self.arret = threading.Event()                   # bouton « Quitter » de l'atelier
        self.raison_arret = "bouton « Quitter » de l'atelier"
        self.pages_hote = 0                              # atelier et écran de jeu ouverts (attentes en cours)
        self.derniere_page = time.monotonic() + PREMIERE_PAGE_MAX - SANS_PAGE_MAX
        self.verrou_pages = threading.Lock()
        self.apercus = {}                                # aperçus de sélection (avant fabrication)
        self.reprise = lire_sauvegarde()                 # partie interrompue la dernière fois ?
        if self.reprise:
            self.id, self.code = self.reprise["id"], self.reprise["code"]

    @property
    def url_ecran(self):
        return f"http://localhost:{self.port}/ecran?cle={self.cle_hote}"

    @property
    def url_atelier(self):
        return f"http://localhost:{self.port}/atelier?cle={self.cle_atelier}"

    def installer_partie(self, quiz, duree, dossier, reprise=None, mode="classique", equipes=0, cumuler=False):
        self.verifier_pas_en_ecriture(dossier, "lancer une partie avec lui")
        if reprise and (reprise.get("mode") == "progressif"):
            for q in reprise["questions"]:              # partie sauvegardée avant le mode « lettre par lettre »
                q.setdefault("lettres", 0.75)
        print(f"Partie : {'reprise' if reprise else 'nouvelle'}, {dossier.name}, mode {reprise.get('mode') if reprise else mode}",
              file=sys.stderr, flush=True)
        if reprise:                                      # même identifiant et même code : les téléphones se reconnectent
            self.id, self.code = reprise["id"], reprise["code"]
            partie = Partie({"questions": reprise["questions"]}, duree, dossier, self.id, self.code,
                            mode=reprise.get("mode", "classique"), equipes=reprise.get("equipes", 0))
            partie.reprendre(reprise)
        else:
            partie = Partie(quiz, duree, dossier, self.id, self.code, self.partie, mode, equipes, cumuler)
        ancienne, self.partie = self.partie, partie
        if ancienne:                                     # réveille ceux qui attendaient l'ancienne partie
            with ancienne.verrou:
                partie.version = max(partie.version, ancienne.version + 1)
                ancienne.phase = "remplacee"
                ancienne._changer()
        if not reprise:
            with self.partie.verrou:                     # la sauvegarde suit la nouvelle partie tout de suite
                if self.partie.joueurs:
                    self.partie._sauver()
                else:
                    FICHIER_PARTIE.unlink(missing_ok=True)
        self.reprise = None
        with self.changement:
            self.changement.notify_all()
        self.fabrication_changee()

    def fabrication_changee(self):
        with self.fabrication.verrou:
            self.fabrication._changer()

    # --- accès Internet : adresse fixe Tailscale si possible, sinon tunnel Cloudflare temporaire ---
    def internet_actif(self):
        return bool(self.funnel or (self.tunnel and self.tunnel.poll() is None))

    def ouvrir_internet(self):
        if self.internet_actif():
            if self.funnel:
                if adresse_public_vivante(self._url_tunnel, tentatives=1, attente=0):
                    self.url_joueur = self._url_tunnel
                    return
                fermer_funnel()
                self.funnel = False
            else:
                self.url_joueur = self._url_tunnel
                return
        erreur_tailscale = None
        if adresse_tailscale():
            try:
                url = ouvrir_funnel(self.port)
            except bt.Erreur as e:
                erreur_tailscale = str(e)
            else:
                if url:
                    self.url_joueur = url
                    self.funnel = True
                    self.alerte = None
                    self._url_tunnel = url
                    return
        try:
            self.tunnel, self.url_joueur = lancer_tunnel(self.port)
            self.funnel = False
        except bt.Erreur as e:
            if erreur_tailscale:
                raise bt.Erreur(f"Tailscale indisponible : {erreur_tailscale} Cloudflare indisponible : {e}")
            raise
        self.alerte = None
        self._url_tunnel = self.url_joueur

    def wifi_seulement(self):
        self.url_joueur = self.url_locale
        if self.funnel:                                  # plus besoin de l'adresse publique : on la ferme
            fermer_funnel()
            self.funnel = False

    def occupe(self):
        """Partie en cours ou fabrication : le PC ne doit pas se mettre en veille (réglé sur 15 min ici)."""
        p = self.partie
        return self.fabrication.occupee() or bool(p and p.joueurs and p.phase not in ("fin", "remplacee"))

    def surveiller_tunnel(self):
        tours = 0
        while True:
            time.sleep(2)
            tours += 1
            if os.name == "nt" and tours % 15 == 0 and self.occupe():
                # remet à zéro le compte à rebours de mise en veille (et d'extinction de l'écran) de Windows
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x00000001 | 0x00000002)
            elif sys.platform == "darwin" and tours % 15 == 0 and self.occupe():
                # le Mac ne se met pas en veille et garde l'écran allumé pendant 40 s (renouvelé toutes les 30 s)
                try:
                    subprocess.Popen(["caffeinate", "-d", "-i", "-t", "40"], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                except OSError:
                    pass
            p = self.partie
            if p:
                p.verifier_presence()                    # les seuls qui n'ont pas répondu sont partis ?
            if self.funnel and tours % 15 == 0:
                if not adresse_public_vivante(self._url_tunnel, tentatives=1, attente=0):
                    fermer_funnel()
                    self.funnel = False
                    if self.url_joueur != self.url_locale:
                        self.url_joueur = self.url_locale
                        self.alerte = ("L'accès Tailscale s'est coupé : les téléphones en 4G ne peuvent plus "
                                       "jouer. Relancez la partie en choisissant « Internet ».")
                        afficher("\nATTENTION : " + self.alerte)
                        self.fabrication_changee()
            if self.tunnel and self.tunnel.poll() is not None:
                self.tunnel = None
                if self.url_joueur != self.url_locale:
                    self.url_joueur = self.url_locale
                    self.alerte = ("L'accès Internet s'est coupé : les téléphones en 4G ne peuvent plus jouer. "
                                   "Relancez la partie en choisissant « Internet » (il faudra rescanner le QR code).")
                    afficher("\nATTENTION : " + self.alerte)
                    self.fabrication_changee()

    # --- arrêt automatique quand plus aucune page n'est ouverte ---
    def page_attend(self):
        """Une page de l'hôte (atelier, écran de jeu) attend des nouvelles : tant qu'elle est ouverte, elle en
        redemande aussitôt, si bien qu'il y en a presque toujours une en cours."""
        with self.verrou_pages:
            self.pages_hote += 1

    def page_servie(self):
        with self.verrou_pages:
            self.pages_hote -= 1
            self.derniere_page = max(self.derniere_page, time.monotonic())

    def doit_s_arreter(self, maintenant):
        """Atelier et écran de jeu fermés depuis SANS_PAGE_MAX secondes, et aucune fabrication en cours : le blind
        test ne sert plus à rien. Avant, il tournait en arrière-plan sans fenêtre jusqu'à l'arrêt du PC."""
        with self.verrou_pages:
            if self.pages_hote > 0 or self.fabrication.occupee():
                self.derniere_page = max(self.derniere_page, maintenant)   # fabrication : on attend qu'elle finisse
                return False
            return maintenant - self.derniere_page > SANS_PAGE_MAX

    def surveiller_pages(self):
        avant = time.monotonic()
        while not self.arret.wait(2):
            maintenant = time.monotonic()
            if maintenant - avant > 10:                  # le PC sortait de veille : on laisse les pages revenir
                with self.verrou_pages:
                    self.derniere_page = max(self.derniere_page, maintenant)
            avant = maintenant
            if self.doit_s_arreter(maintenant):
                self.raison_arret = "atelier et écran de jeu fermés"
                self.arret.set()

    def fermer(self):
        if self.funnel:
            fermer_funnel()
        if self.tunnel and self.tunnel.poll() is None:
            self.tunnel.terminate()
        (bt.BASE / "_tunnel.pid").unlink(missing_ok=True)
        (bt.BASE / FICHIER_ATELIER).unlink(missing_ok=True)

    # --- tâches lancées depuis l'atelier ---
    def verifier_libre(self, dossier, quoi="modifier ce blind test", attente_ok=False):
        """Refuse de toucher au lot d'une partie en cours. Salle d'attente (aucune question posée) : une simple
        correction reste possible, la partie la prend en compte tout de suite."""
        self.verifier_pas_en_ecriture(dossier, quoi)
        p = self.partie
        if p and p.phase not in ("fin", "remplacee") and Path(p.dossier) == Path(dossier):
            if attente_ok and p.phase == "attente" and p.idx < 0:
                return
            raise bt.Erreur(f"Une partie est en cours avec ce blind test : terminez-la avant de {quoi}.")

    def verifier_pas_en_ecriture(self, dossier, quoi):
        """Avant, l'éditeur pouvait enregistrer pendant qu'un remplacement réécrivait le même lot.json (une des
        deux modifications était perdue), et une partie pouvait démarrer sur un lot en pleine fabrication."""
        if self.fabrication.ecrit_dans(dossier):
            raise bt.Erreur(f"« {self.fabrication.tache['nom']} » modifie ce blind test en ce moment : attendez "
                            f"la fin avant de {quoi}.")

    def rafraichir_partie(self, d):
        """Salle d'attente sur ce lot : la partie reprend les questions corrigées, préparées pour SON mode (année,
        pays, « Qui chante ? » sans le titre...), pas les questions brutes du quiz."""
        p = self.partie
        if p and Path(p.dossier) == Path(d) and p.phase == "attente" and p.idx < 0:
            try:
                questions = self.preparer_partie(Path(d), p.mode)["questions"]
            except (bt.Erreur, OSError, ValueError, KeyError) as e:
                afficher(f"La partie en attente garde ses anciennes questions : {e}")
                return
            with p.verrou:
                doubles = {q["audio"] for q in p.questions if q.get("double")}
                p.questions = [dict(q, double=True) if q["audio"] in doubles else dict(q) for q in questions]
                p.annee_min, p.annee_max = bornes_annees(p.questions)
                p._changer()

    def lancer_tache(self, nom, fonction, ecrit=()):
        if not self.fabrication.lancer(nom, fonction, ecrit):
            raise bt.Erreur("Une fabrication est déjà en cours : attendez la fin, ou annulez-la.")
        return {"tache": True}

    def reglages_depuis(self, r):
        """Réglages d'une fabrication depuis le formulaire de l'atelier, vérifiés."""
        try:
            duree = int(r.get("duree"))
            nombre = int(r.get("nombre") or bt.nombre_par_defaut(duree))
            debut = float(r.get("debut") or 0)
        except (TypeError, ValueError):
            raise bt.Erreur("Durée, nombre d'extraits ou décalage non valide.")
        if not bt.DUREE_MIN <= duree <= bt.DUREE_MAX:
            raise bt.Erreur(f"La durée doit être comprise entre {bt.DUREE_MIN} et {bt.DUREE_MAX} secondes.")
        if not 1 <= nombre <= 200:
            raise bt.Erreur("Le nombre d'extraits doit être compris entre 1 et 200.")
        type_, valeur = bt.detecter_source(r.get("source"))
        maxi = bt.DEBUT_MAX_LOCAL if type_ == "audio_dir" else bt.debut_maxi(duree)
        if not 0 <= debut <= maxi:
            raise bt.Erreur(f"Le décalage de départ doit être compris entre 0 et {maxi} s.")
        oeuvre = {"oui": True, "non": False}.get(r.get("oeuvre"))
        nom = (str(r.get("nom") or "").strip() or "blindtest")[:80]
        args = bt.reglages(duree=duree, nombre=nombre, debut=debut, video=False, nom=nom,
                           oeuvre=oeuvre, melanger=bool(r.get("melanger")), essai=bool(r.get("essai")),
                           exclure_playlists=[str(x) for x in r.get("exclure_playlists") or []])
        setattr(args, type_, valeur)
        return args, duree, nombre, LIBELLES_SOURCE[type_]

    def apercu(self, r):
        args, duree, nombre, libelle = self.reglages_depuis(r)

        def tache():
            res = bt.apercu(args)
            ident = secrets.token_hex(4)
            self.apercus[ident] = {"args": args, "res": res, "libelle": libelle}
            for ancien in list(self.apercus)[:-3]:            # on garde les 3 derniers
                del self.apercus[ancien]
            afficher(f"\nAperçu prêt : {min(len(res['cands']), nombre)} titres retenus"
                     + (f", {len(res['cands']) - nombre} remplaçants" if len(res["cands"]) > nombre else "") + ".")
            return {"apercu": ident, "nombre": nombre, "trouves": len(res["cands"])}

        return self.lancer_tache(f"Aperçu : {nombre} extraits de {duree} s ({libelle})", tache)

    def detail_apercu(self, ident):
        ap = self.apercus.get(ident)
        if not ap:
            raise bt.Erreur("Cet aperçu n'existe plus : refaites-le.")
        res = ap["res"]
        return {"id": ident, "source": res["source"], "nombre": res["nombre"], "duree": res["duree"],
                "notes": res["notes"], "details": res["details"], "libelle": ap["libelle"],
                "titres": [{"cle": c["cle"], "artiste": c["artiste"], "titre": c["titre"], "id": c.get("id"),
                            "note": c.get("note")} for c in res["cands"]]}

    def fabriquer(self, r):
        try:
            duree = int(r.get("duree"))
            nombre = int(r.get("nombre") or bt.nombre_par_defaut(duree))
            debut = float(r.get("debut") or 0)
        except (TypeError, ValueError):
            raise bt.Erreur("Durée, nombre d'extraits ou décalage non valide.")
        if not bt.DUREE_MIN <= duree <= bt.DUREE_MAX:
            raise bt.Erreur(f"La durée doit être comprise entre {bt.DUREE_MIN} et {bt.DUREE_MAX} secondes.")
        if not 1 <= nombre <= 200:
            raise bt.Erreur("Le nombre d'extraits doit être compris entre 1 et 200.")
        mode = r.get("mode") if r.get("mode") in MODES else "classique"
        ap = self.apercus.get(str(r.get("apercu") or "")) if r.get("apercu") else None
        if r.get("apercu") and not ap:
            raise bt.Erreur("Cet aperçu n'existe plus : refaites-le.")
        if ap:                                            # durée, nombre et source : ceux de l'aperçu
            duree, nombre = ap["res"]["duree"], ap["res"]["nombre"]
            r = dict(r, source=None)
        type_, valeur = bt.detecter_source(r.get("source")) if not ap else (None, None)
        local = type_ == "audio_dir" or bool(ap and getattr(ap["args"], "audio_dir", None))
        maxi = bt.DEBUT_MAX_LOCAL if local else bt.debut_maxi(duree)
        if not ap and not 0 <= debut <= maxi:
            raise bt.Erreur(f"Le décalage de départ doit être compris entre 0 et {maxi} s.")
        cible = bt.BASE / f"{'essai' if r.get('essai') else 'extraits'}_{duree}s"
        p = self.partie
        if p and p.phase not in ("fin", "remplacee") and Path(p.dossier) == cible:
            raise bt.Erreur(f"Une partie est en cours avec les extraits de {duree} s ({cible.name}) : la fabrication "
                            "les remplacerait en plein jeu. Terminez la partie, ou choisissez une autre durée "
                            "ou le mode essai.")
        oeuvre = {"oui": True, "non": False}.get(r.get("oeuvre"))
        nom = (str(r.get("nom") or "").strip() or "blindtest")[:80]
        if ap:
            args = ap["args"]
            retirer = set(r.get("retirer") or [])
            cands = [c for c in ap["res"]["cands"] if c["cle"] not in retirer]
            if not cands:
                raise bt.Erreur("Tous les titres ont été retirés de la sélection.")
            notes = list(ap["res"]["notes"])
            if retirer:
                notes.append(f"{len(retirer)} titres retirés à la main dans l'aperçu.")
            for k, v in (("video", False), ("nom", nom), ("oeuvre", oeuvre), ("essai", bool(r.get("essai")))):
                setattr(args, k, v)
            args.selection = {"cands": cands, "source": ap["res"]["source"], "notes": notes}
            libelle = ap["libelle"]
        else:
            args = bt.reglages(duree=duree, nombre=nombre, debut=debut, video=False, nom=nom,
                               oeuvre=oeuvre, melanger=bool(r.get("melanger")), essai=bool(r.get("essai")))
            if type_ not in LIBELLES_SOURCE:
                raise bt.Erreur("Source non reconnue.")
            setattr(args, type_, valeur)
            libelle = LIBELLES_SOURCE[type_]

        def tache():
            res = bt.lancer(args)
            afficher("")
            ecrire_meta(res["dossier"], mode=mode)
            # le quiz est préparé pour le mode choisi, et seulement pour lui : la partie démarre tout de suite
            pret = True
            try:
                self.preparer_partie(res["dossier"], mode)
                afficher(f"Quizz prêt pour le mode « {MODES[mode][0]} ».")
            except bt.Annule:
                raise bt.Annule("Le blind test est bien fabriqué, mais le quizz n'est pas préparé : il le sera "
                                "au moment de jouer.")
            except bt.Erreur as e:                       # ex. trop peu d'années sûres pour « Trouver l'année »
                afficher(f"Attention : {e}")
                pret = False
            infos = infos_lot(res["dossier"])
            return {"lot": chemin_relatif(res["dossier"]), "nombre": res["nombre"], "demandes": res["demandes"],
                    "notes": len(res["notes"]), "archive": res["archive"].name if res["archive"] else None,
                    "quiz": pret and infos["quiz"], "mode": MODES[mode][0], "a_verifier": infos["a_verifier"]}

        return self.lancer_tache(f"Fabrication : {nombre} extraits de {duree} s ({libelle}, mode {MODES[mode][0]})",
                                 tache, ecrit=[cible])

    # --- éditeur de réponses ---
    @staticmethod
    def champs_affiches(c):
        """Ce que l'éditeur montre d'une réponse (et ce qu'il faut comparer pour savoir si elle a changé)."""
        artiste, titre = bt.artiste_titre(c)
        if c.get("oeuvre"):
            artiste, titre = c.get("artiste") or artiste, c.get("titre_court") or titre
        return {"artiste": artiste, "titre": titre, "oeuvre": c.get("oeuvre") or "",
                "compositeur": c.get("compositeur") or "", "note": c.get("note") or ""}

    def lot_detail(self, ident):
        d = trouver_lot(ident)
        lot = json.loads((d / "lot.json").read_text(encoding="utf-8"))
        alertes, corrigees = {}, set(lire_meta(d).get("corrigees") or [])
        for f, motif in (("problemes.txt", r"(?:réponse|Réponse) (\d{2})"), ("propositions_a_verifier.txt", r"^(\d{2})\.")):
            for ligne in lire_texte(d / f).splitlines():
                m = re.search(motif, ligne)
                if m and not (f == "problemes.txt" and int(m.group(1)) in corrigees):
                    alertes.setdefault(int(m.group(1)), []).append(ligne.split(" : ", 1)[-1] if f.startswith("prop")
                                                                   else ligne)
        mode = lire_meta(d).get("mode") if lire_meta(d).get("mode") in MODES else "classique"
        quiz = quiz_du_mode(d, mode, lot) or {}
        qs = quiz.get("questions") or []
        questions = []
        for n, c in enumerate(lot, 1):
            q = qs[n - 1] if len(qs) == len(lot) else {}
            # ce que la partie montrera dans le mode du blind test : les 4 propositions (classique, difficile...),
            # pour les relire et en demander d'autres, ou la donnée à trouver (année, langue, pays)
            props, donnee = [], None
            if mode in MODES_DONNEES:
                if q.get(mode):
                    donnee = {"libelle": {"annee": "Année", "langue": "Langue", "pays": "Pays"}[mode],
                              "valeur": str(q[mode]) if mode == "annee" else nom_valeur(mode, q[mode])}
            else:
                props = [{"texte": " — ".join(x for x in (ch.get("titre"), ch.get("artiste")) if x),
                          "bonne": i == q.get("bonne")} for i, ch in enumerate(q.get("choix") or [])]
            questions.append(dict(self.champs_affiches(c), n=n, texte=bt.texte_reponse(c), alertes=alertes.get(n, []),
                                  piste=str(empreinte_piste(c)),
                                  propositions=props, consigne=q.get("consigne"), donnee=donnee))
        return dict(infos_lot(d), questions=questions, mode_oeuvre=any(c.get("oeuvre") for c in lot),
                    occupe=self.fabrication.ecrit_dans(d),
                    en_jeu=bool(self.partie and self.partie.phase not in ("fin", "remplacee")
                                and not (self.partie.phase == "attente" and self.partie.idx < 0)
                                and Path(self.partie.dossier) == d))

    @staticmethod
    def quiz_en_attente(d):
        """Questions dont le quiz est à refaire : {numéro: heure de la retouche}."""
        a = lire_meta(d).get("quiz_a_actualiser") or {}
        return {str(n): 0 for n in a} if isinstance(a, list) else a

    def apres_retouche(self, d, numeros):
        """Retouche enregistrée : quiz à mettre à jour (tout de suite si possible), vidéo à refaire, alertes
        de la fabrication levées pour ces questions."""
        meta = lire_meta(d)
        attente = self.quiz_en_attente(d)
        quand = time.time()
        attente.update({str(n): quand for n in numeros})
        ecrire_meta(d, video_perimee=bool(next(d.glob("*.mp4"), None)) or meta.get("video_perimee"),
                    quiz_a_actualiser=attente if (fichier_quiz(d).exists() or fichier_quiz(d, True).exists())
                    else None,
                    corrigees=sorted(set(meta.get("corrigees") or []) | set(numeros)))
        oublier_donnees(d, numeros)                      # année, langue, pays : recherchés à nouveau au lancement
        self.fabrication_changee()

    def actualiser_quiz_lot(self, d):
        """Met le quiz à jour. Une retouche enregistrée PENDANT la mise à jour reste en attente et est
        traitée au tour suivant (sinon sa question garderait l'ancienne réponse)."""
        fait = False
        for _ in range(5):
            attente = self.quiz_en_attente(d)
            if not attente:
                break
            # propositions classiques et difficiles déjà préparées : seules les questions retouchées sont refaites
            # (un quiz périmé est effacé, et refait seulement si l'on joue dans son mode)
            for difficile in (False, True):
                if fichier_quiz(d, difficile).exists():
                    actualiser_quiz(d, [int(n) for n in attente], difficile, creer=False)
            fait = True
            reste = {n: t for n, t in self.quiz_en_attente(d).items() if attente.get(n) != t}
            ecrire_meta(d, quiz_a_actualiser=reste or None)
        if fait:
            self.rafraichir_partie(d)

    def modifier_lot(self, r):
        d = trouver_lot(str(r.get("lot") or ""))
        self.verifier_libre(d, attente_ok=True)
        lot = json.loads((d / "lot.json").read_text(encoding="utf-8"))
        changes = []
        for m in r.get("modifs") or []:
            try:
                n = int(m.get("n"))
            except (TypeError, ValueError):
                continue
            if not 1 <= n <= len(lot):
                continue
            if m.get("piste") is not None and str(m["piste"]) != str(empreinte_piste(lot[n - 1])):
                # extrait remplacé (ou lot refabriqué) depuis l'ouverture de l'éditeur : la correction visait un
                # autre morceau, elle ne doit pas devenir la réponse de celui-ci
                raise bt.Erreur(f"Question {n:02d} : le morceau a changé depuis l'ouverture de l'éditeur. "
                                "Rouvrez « Réponses », puis refaites la correction.")
            c = dict(lot[n - 1])
            val = {k: " ".join(str(m.get(k) or "").split())[:150] for k in ("artiste", "titre", "oeuvre", "compositeur",
                                                                             "note")}
            if val == self.champs_affiches(c):
                continue                                  # rien de changé sur cette ligne
            if not val["artiste"] or not val["titre"]:
                raise bt.Erreur(f"Question {n:02d} : l'artiste et le titre sont obligatoires.")
            c["artiste"], c["titre_court"] = val["artiste"], val["titre"]
            c["reponse"] = f"{val['artiste']} - {val['titre']}"
            for k in ("oeuvre", "compositeur", "note"):
                if val[k]:
                    c[k] = val[k]
                else:
                    c.pop(k, None)
            if not c.get("oeuvre"):
                c.pop("compositeur", None)
            c.pop("interprete", None)
            if c != lot[n - 1]:
                lot[n - 1] = c
                changes.append(n)
        if changes:
            bt.reecrire_reponses(d, lot)
            self.apres_retouche(d, changes)
            if self.quiz_en_attente(d) and not self.fabrication.occupee():
                self.lancer_tache(f"Mise à jour du quizz ({len(changes)} question(s))", lambda: self.actualiser_quiz_lot(d))
        return {"modifiees": changes}

    def nouvelles_propositions(self, r):
        """Éditeur : d'autres fausses propositions pour une question (même forme), le reste du quizz ne bouge pas."""
        d = trouver_lot(str(r.get("lot") or ""))
        self.verifier_libre(d, attente_ok=True)
        try:
            n = int(r.get("n") or 0)
        except (TypeError, ValueError):
            n = 0
        lot = json.loads((d / "lot.json").read_text(encoding="utf-8"))
        if not 1 <= n <= len(lot):
            raise bt.Erreur("Question introuvable.")

        difficile = lire_meta(d).get("mode") == "difficile"   # les propositions que montre l'éditeur

        def tache():
            actualiser_quiz(d, [n], difficile)
            self.rafraichir_partie(d)
            self.fabrication_changee()
            return {"lot": chemin_relatif(d), "question": n}

        return self.lancer_tache(f"Nouvelles propositions pour la question {n:02d}", tache)

    def remplacer(self, r):
        d = trouver_lot(str(r.get("lot") or ""))
        self.verifier_libre(d, attente_ok=True)
        n, ident = int(r.get("n") or 0), int(r.get("id") or 0)
        lot = json.loads((d / "lot.json").read_text(encoding="utf-8"))
        oeuvre = any(c.get("oeuvre") for c in lot)

        def tache():
            piste = bt.api(f"/track/{ident}")
            if not piste.get("preview"):
                raise bt.Erreur("Ce morceau n'a pas d'extrait sur Deezer : choisissez-en un autre.")
            cand = bt.piste_vers_dict(piste)
            nouveau = bt.remplacer_extrait(d, n, cand, duree_lot(d), oeuvre)
            self.apres_retouche(d, [n])
            if self.quiz_en_attente(d):
                self.actualiser_quiz_lot(d)
            return {"lot": chemin_relatif(d), "remplace": n, "texte": bt.texte_reponse(nouveau)}

        return self.lancer_tache(f"Remplacement de la question {n:02d}", tache, ecrit=[d])

    def garder_essai(self, r):
        d = trouver_lot(str(r.get("lot") or ""))
        if not d.name.startswith("essai_"):
            raise bt.Erreur("Seul un essai peut devenir le blind test officiel.")
        dest = bt.BASE / ("extraits_" + d.name[len("essai_"):])
        self.verifier_libre(d, "le garder")
        self.verifier_libre(dest, "remplacer le blind test officiel de cette durée")

        def tache():
            afficher(f"{d.name} devient {dest.name}...")
            archive = bt.garder_essai(d, dest)
            if archive:
                afficher(f"Ancien blind test rangé dans les archives : {archive.name}")
            afficher("Fait : ses titres entrent dans l'historique (pas de répétition aux prochains lancements).")
            return {"lot": chemin_relatif(dest), "archive": archive.name if archive else None}

        return self.lancer_tache(f"Garder l'essai ({infos_lot(d)['nom']})", tache, ecrit=[d, dest])

    def renommer(self, r):
        d = trouver_lot(str(r.get("lot") or ""))
        self.verifier_pas_en_ecriture(d, "le renommer")
        ecrire_meta(d, nom=" ".join(str(r.get("nom") or "").split())[:80] or None)
        self.fabrication_changee()
        return {}

    def supprimer(self, r):
        d = trouver_lot(str(r.get("lot") or ""))
        if not (d.parent.name == "archives" or d.name.startswith("essai_")):
            raise bt.Erreur("Seuls les essais et les archives se suppriment (le blind test actuel est remplacé "
                            "automatiquement par le suivant).")
        self.verifier_libre(d, "le supprimer")
        if FICHIER_PARTIE.exists() and self.reprise and Path(self.reprise["dossier"]) == d:
            self.oublier_reprise()
        corbeille(d)
        self.fabrication_changee()
        return {}

    @staticmethod
    def preparer_partie(dossier, mode, nouveaux=False):
        """Quiz prêt + données du mode (pochettes, années, pays, langues) -> questions de la partie. « Année »,
        « langue » et « pays » ne préparent jamais les 4 propositions, qu'ils n'utilisent pas."""
        if mode in MODES_DONNEES:
            quiz = quiz_du_mode(dossier, mode) or preparer_donnees(dossier)
        else:
            quiz = preparer_quiz(dossier, nouveaux, difficile=(mode == "difficile"))
        enrichir_quiz(dossier, quiz, {"pochette"} | ({mode} if mode in MODES_DONNEES else set()))
        questions = questions_du_mode(quiz, dossier, mode)
        ecartees = len(quiz["questions"]) - len(questions)
        if len(questions) < bt.EXTRAITS_MIN:
            if mode not in MODES_DONNEES:
                raise bt.Erreur(f"Ce blind test n'a que {len(questions)} question(s) : il en faut au moins "
                                f"{bt.EXTRAITS_MIN} pour jouer.")
            injoignable = mode == "annee" and any("annee" not in q for q in quiz["questions"])
            suite = (" : MusicBrainz, qui donne les années de sortie, ne répond pas en ce moment. Réessayez dans "
                     "quelques minutes, ou choisissez un autre mode." if injoignable else ". Choisissez un autre mode.")
            raise bt.Erreur(f"Mode « {MODES[mode][0]} » : seulement {len(questions)} titre(s) avec une donnée sûre "
                            f"dans ce blind test{suite}")
        if ecartees:
            afficher(f"Mode « {MODES[mode][0]} » : {ecartees} titre(s) sans donnée sûre laissé(s) de côté.")
        if mode in ("langue", "pays"):
            valeurs = Counter(quiz["questions"][q["numero"] - 1].get(mode) for q in questions)
            v, n = valeurs.most_common(1)[0]
            if n / len(questions) > 0.8:
                afficher(f"Attention : {n} réponses sur {len(questions)} sont « {nom_valeur(mode, v)} » : "
                         "ce mode sera facile avec ce blind test.")
        return {"questions": questions}

    def rejouer(self):
        """Podium : même blind test, même mode, mêmes joueurs, scores remis à zéro."""
        p = self.partie
        if not p or p.phase != "fin":
            return False

        def relancer():
            try:
                self.verifier_pas_en_ecriture(p.dossier, "rejouer")
                quiz = self.preparer_partie(p.dossier, p.mode)
                melanger_questions(quiz["questions"])
                self.installer_partie(quiz, p.duree, p.dossier, mode=p.mode, equipes=p.nb_equipes)
            except bt.Erreur as e:
                afficher(f"Impossible de rejouer : {e}")

        threading.Thread(target=relancer, daemon=True).start()
        return True

    def jouer(self, r):
        reprise = self.reprise if r.get("reprise") else None
        if r.get("reprise") and not reprise:
            raise bt.Erreur("Cette partie ne peut plus être reprise.")
        dossier = Path(reprise["dossier"]) if reprise else trouver_lot(str(r.get("lot") or ""))
        internet = bool(r.get("internet"))
        nouveaux = bool(r.get("nouveaux_choix")) and not reprise
        mode = r.get("mode") if r.get("mode") in MODES else "classique"
        try:
            equipes = int(r.get("equipes") or 0)
        except (TypeError, ValueError):
            equipes = 0
        equipes = equipes if equipes in (2, 3, 4) else 0
        cumuler = bool(r.get("cumuler")) and not reprise

        def tache():
            afficher(f"Lot : {dossier.name}")
            if not nouveaux:
                self.actualiser_quiz_lot(dossier)
            quiz = {"questions": reprise["questions"]} if reprise else self.preparer_partie(dossier, mode, nouveaux)
            if internet:
                self.ouvrir_internet()
            else:
                self.wifi_seulement()
            self.installer_partie(quiz, duree_lot(dossier), dossier, reprise, mode, equipes, cumuler)
            if reprise:
                afficher(f"\nPartie reprise : {len(reprise['joueurs'])} joueurs, scores conservés. Elle repart "
                         f"à la question {reprise['suite'] + 1} / {len(quiz['questions'])}.")
            afficher(f"\nPartie prête : {len(quiz['questions'])} questions de {duree_lot(dossier)} s, mode "
                     f"« {MODES[self.partie.mode][0]} »" + (f", {self.partie.nb_equipes} équipes" if self.partie.nb_equipes
                                                            else "") + ".")
            afficher(f"Joueurs ({'Internet' if internet else 'même Wi-Fi'}) : {self.url_joueur}   "
                     f"code {self.code}")
            return {"lot": chemin_relatif(dossier), "url_ecran": self.url_ecran}

        if self.fabrication.lancer(f"Préparation de la partie ({infos_lot(dossier)['nom']})", tache):
            return {"tache": True}
        # pendant une fabrication : possible seulement si tout est déjà prêt (quiz, pochettes, données du mode)
        immediat = ((reprise or (not nouveaux and not self.quiz_en_attente(dossier)))
                    and (not internet or (self.internet_actif() and self._url_tunnel)))
        if immediat and not reprise:
            quiz_fichier = quiz_du_mode(dossier, mode)
            cles = {"pochette"} | ({mode} if mode in MODES_DONNEES else set())
            immediat = bool(quiz_fichier) and all(k in q for q in quiz_fichier["questions"] for k in cles)
        if not immediat:
            raise bt.Erreur("Une fabrication est en cours : ce blind test demande une préparation (quizz, pochettes, "
                            "données du mode ou accès Internet). Attendez la fin de la fabrication, ou annulez-la.")
        self.verifier_pas_en_ecriture(dossier, "lancer une partie avec lui")
        quiz = {"questions": reprise["questions"]} if reprise else self.preparer_partie(dossier, mode)
        if internet:
            self.ouvrir_internet()
        else:
            self.wifi_seulement()
        self.installer_partie(quiz, duree_lot(dossier), dossier, reprise, mode, equipes, cumuler)
        return {"tache": False, "url_ecran": self.url_ecran}

    def oublier_reprise(self):
        self.reprise = None
        FICHIER_PARTIE.unlink(missing_ok=True)
        self.fabrication_changee()

    def resume_reprise(self):
        d = self.reprise
        if not d:
            return None
        dossier = Path(d["dossier"])
        try:
            nom = infos_lot(dossier)["nom"]
            lot = chemin_relatif(dossier)
        except (OSError, ValueError, KeyError):
            nom, lot = dossier.name, None
        tete = sorted(d["joueurs"], key=lambda j: (-j["score"], j["arrivee"]))[:3]
        return {"lot": lot, "nom": nom, "date": d.get("date"), "suite": d["suite"], "total": d.get("total"),
                "mode": MODES.get(d.get("mode"), MODES["classique"])[0], "equipes": d.get("equipes") or 0,
                "joueurs": len(d["joueurs"]), "tete": [{"pseudo": j["pseudo"], "score": j["score"]} for j in tete]}

    def resume_partie(self):
        p = self.partie
        if not p:
            return None
        with p.verrou:
            return {"lot": chemin_relatif(p.dossier), "phase": p.phase, "numero": p.idx + 1,
                    "total": len(p.questions), "joueurs": len(p.joueurs), "mode": MODES[p.mode][0],
                    "equipes": p.nb_equipes, "cumul": p.cumul}

    def etat_atelier(self):
        return {"version": self.fabrication.version, "tache": self.fabrication.etat(), "lots": lister_lots(),
                "partie": self.resume_partie(), "internet": self.internet_actif() and self.url_joueur != self.url_locale,
                "url_joueur": self.url_joueur, "url_ecran": self.url_ecran, "code": self.code, "alerte": self.alerte,
                "reprise": self.resume_reprise(),
                "spotify": bt.spotify_etat(),
                "deezer": bt.deezer_etat(),
                "formats": [{"duree": f["duree"], "nombre": f["nombre"]} for f in bt.FORMATS.values()],
                "duree_min": bt.DUREE_MIN, "duree_max": bt.DUREE_MAX, "preview": bt.DUREE_PREVIEW,
                "duree_reponse": bt.DUREE_REPONSE, "adresse_fixe": adresse_tailscale(),
                "debut_max_local": bt.DEBUT_MAX_LOCAL, "leurres_locaux": bt.LEURRES_LOCAUX_MIN,
                "modes": [{"id": k, "nom": v[0], "aide": v[1], "propositions": k not in MODES_DONNEES}
                          for k, v in MODES.items()],
                "cloudflared": bool(adresse_tailscale() or trouver_cloudflared())}


# ---------- Serveur web ----------

def fabriquer_gestionnaire(app):
    class Gestionnaire(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _json(self, obj, code=200):
            corps = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corps)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corps)

        def _fichier(self, chemin, type_=None):
            if not chemin or not Path(chemin).is_file():
                return self._json({"erreur": "introuvable"}, 404)
            donnees = Path(chemin).read_bytes()
            # envoi par morceaux (« Range ») : Safari (Mac, iPad, iPhone) ne lit pas un son sans cela
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
            debut, fin = 0, len(donnees) - 1
            if m and donnees and (m.group(1) or m.group(2)):
                if m.group(1):
                    debut = int(m.group(1))
                    fin = min(int(m.group(2)), fin) if m.group(2) else fin
                else:                                        # « bytes=-500 » : les 500 derniers octets
                    debut = max(0, len(donnees) - int(m.group(2)))
                if debut > fin:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(donnees)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {debut}-{fin}/{len(donnees)}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", type_ or mimetypes.guess_type(str(chemin))[0]
                             or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(fin - debut + 1))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(donnees[debut:fin + 1])

        def _lire_corps(self, maxi=10_000):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                return None
            if n < 0 or n > maxi:
                return None
            try:
                corps = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return None
            return corps if isinstance(corps, dict) else None      # une liste, un nombre : refusés (400)

        def _est_hote(self, q):
            return q.get("cle", [""])[0] == app.cle_hote

        def _appareil(self):
            """Qui essaie un code de partie. Les en-têtes de proxy sont modifiables par le client : ils ne comptent
            que pour une connexion arrivée par le tunnel local (cloudflared, Tailscale Funnel), où tous les
            joueurs ont l'adresse 127.0.0.1 ; avant, 10 codes faux en tout bloquaient toute la salle une minute."""
            adresse = self.client_address[0]
            if adresse not in ADRESSES_LOCALES:
                return adresse
            relais = (self.headers.get("Cf-Connecting-Ip")
                      or (self.headers.get("X-Forwarded-For") or "").split(",")[-1]).strip()
            return "relais:" + relais[:64] if relais else adresse

        def _est_atelier(self, q):
            # l'atelier fabrique des fichiers sur ce PC : réservé à ce PC, jamais via le Wi-Fi ni le tunnel
            # Internet (cloudflared se connecte en local, mais ajoute toujours ses en-têtes Cf-...)
            local = self.client_address[0] in ADRESSES_LOCALES
            relaye = any(h in self.headers for h in ("Cf-Connecting-Ip", "Cf-Ray", "X-Forwarded-For",
                                                     "Tailscale-Funnel-Request", "Tailscale-User-Login"))
            return local and not relaye and secrets.compare_digest(q.get("cle", [""])[0], app.cle_atelier)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/qrcode.min.js":
                return self._fichier(DOSSIER_PAGES / "qrcode.min.js", "application/javascript; charset=utf-8")
            if u.path in ("/", "/joueur"):
                return self._fichier(DOSSIER_PAGES / "joueur.html", "text/html; charset=utf-8")
            if u.path == "/ecran":
                if not self._est_hote(q):
                    return self._json({"erreur": "réservé à l'écran principal"}, 403)
                return self._fichier(DOSSIER_PAGES / "ecran.html", "text/html; charset=utf-8")
            if u.path == "/fond":
                return self._fichier(app.fond)
            if u.path == "/favicon.ico":                      # pas d'icône : réponse vide, sans erreur
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path == "/infos":
                return self._json({"url_joueur": app.url_joueur, "partie": app.id})
            if u.path.startswith("/audio/") and self._est_hote(q) and app.partie:
                nom = u.path[len("/audio/"):]
                if not re.fullmatch(r"\d{1,3}\.mp3", nom):         # 01.mp3 ... 200.mp3, rien d'autre du dossier
                    return self._json({"erreur": "introuvable"}, 404)
                return self._fichier(app.partie.dossier / nom, "audio/mpeg")
            if u.path == "/son" and app.partie:              # joueurs à distance : le son sur leur téléphone
                fichier = app.partie.son(q.get("jeton", [None])[0])
                return self._fichier(fichier, "audio/mpeg") if fichier else self._json({"erreur": "introuvable"}, 404)
            if u.path == "/etat":
                # « attente longue » : on ne répond que lorsque la partie change (ou au bout de 25 s).
                # Contrairement à un flux continu, ça traverse sans souci le tunnel Cloudflare.
                try:
                    version = int(q.get("version", ["-1"])[0])
                except ValueError:
                    version = -1
                hote = self._est_hote(q)
                jeton = q.get("jeton", [None])[0]
                partie = app.partie
                if partie is not None:
                    partie.signaler(jeton)                    # ce téléphone est là (présence)
                if hote:
                    app.page_attend()                         # écran de jeu ouvert : le blind test reste lancé
                try:
                    if partie is None:
                        if version == SANS_PARTIE:            # déjà prévenu : on attend qu'une partie soit lancée
                            with app.changement:
                                app.changement.wait(25)
                        partie = app.partie
                    else:
                        partie.attendre(version, 25)
                        partie = app.partie                   # remplacée pendant l'attente ?
                finally:
                    if hote:
                        app.page_servie()
                if partie is None:
                    return self._json({"partie": app.id, "version": SANS_PARTIE, "phase": "aucune", "moi": None})
                partie.signaler(jeton)
                e = partie.etat(jeton, hote)
                if hote:
                    e["url_joueur"] = app.url_joueur
                return self._json(e)
            if u.path == "/atelier":
                if not self._est_atelier(q):
                    return self._json({"erreur": "réservé à ce PC : relancez « Blind test » pour ouvrir l'atelier"},
                                      403)
                return self._fichier(DOSSIER_PAGES / "atelier.html", "text/html; charset=utf-8")
            if u.path == "/atelier/etat" and self._est_atelier(q):
                try:
                    version = int(q.get("version", ["-1"])[0])
                except ValueError:
                    version = -1
                app.page_attend()
                try:
                    app.fabrication.attendre(version, 20)
                finally:
                    app.page_servie()
                return self._json(app.etat_atelier())
            if u.path == "/atelier/apercu" and self._est_atelier(q):
                try:
                    return self._json(app.detail_apercu(q.get("id", [""])[0]))
                except bt.Erreur as e:
                    return self._json({"erreur": str(e)}, 404)
            if u.path == "/atelier/lot" and self._est_atelier(q):
                try:
                    return self._json(app.lot_detail(q.get("lot", [""])[0]))
                except (bt.Erreur, OSError, ValueError) as e:
                    return self._json({"erreur": str(e)}, 404)
            if u.path == "/atelier/audio" and self._est_atelier(q):
                try:
                    d = trouver_lot(q.get("lot", [""])[0])
                    n = int(q.get("n", ["0"])[0])
                except (bt.Erreur, ValueError):
                    return self._json({"erreur": "introuvable"}, 404)
                return self._fichier(d / f"{n:02d}.mp3", "audio/mpeg")
            if u.path == "/atelier/ecoute" and self._est_atelier(q):
                # extrait Deezer à écouter dans l'aperçu : les liens en cache expirent, on en demande un neuf
                try:
                    lien = bt.api(f"/track/{int(q.get('id', ['0'])[0])}").get("preview")
                except (bt.Erreur, bt.Introuvable, ValueError):
                    lien = None
                if not lien:
                    return self._json({"erreur": "extrait indisponible"}, 404)
                self.send_response(302)
                self.send_header("Location", lien)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path == "/atelier/chercher" and self._est_atelier(q):
                texte = q.get("q", [""])[0].strip()
                if not texte:
                    return self._json({"resultats": []})
                try:
                    data = bt.api("/search?limit=15&q=" + urllib.parse.quote(texte)).get("data", [])
                except bt.Erreur as e:
                    return self._json({"erreur": str(e)}, 400)
                return self._json({"resultats": [
                    {"id": x["id"], "artiste": x["artist"]["name"], "titre": x.get("title"),
                     "album": (x.get("album") or {}).get("title"), "preview": x.get("preview")}
                    for x in data if x.get("preview") and x.get("readable", True)]})
            if u.path == "/atelier/fichier" and self._est_atelier(q):
                nom = q.get("nom", [""])[0]
                try:
                    dossier = trouver_lot(q.get("lot", [""])[0])
                except bt.Erreur as e:
                    return self._json({"erreur": str(e)}, 404)
                if nom not in FICHIERS_LISIBLES:
                    return self._json({"erreur": "introuvable"}, 404)
                return self._fichier(dossier / nom, "text/plain; charset=utf-8")
            return self._json({"erreur": "introuvable"}, 404)

        def do_POST(self):
            try:
                return self._post()
            except (TypeError, ValueError, KeyError, AttributeError):
                # valeur d'un type inattendu dans la requête : réponse claire au lieu d'une connexion coupée
                traceback.print_exc()
                return self._json({"erreur": "Requête invalide."}, 400)

        def _post(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path.startswith("/atelier/"):
                if not self._est_atelier(q):
                    return self._json({"erreur": "action refusée"}, 403)
                corps = self._lire_corps(200_000)             # une liste de titres collée peut être longue
                if corps is None:
                    return self._json({"erreur": "Corps HTTP invalide ou trop volumineux."}, 400)
                try:
                    actions = {"/atelier/apercu": app.apercu, "/atelier/lot/modifier": app.modifier_lot,
                               "/atelier/lot/remplacer": app.remplacer,
                               "/atelier/lot/propositions": app.nouvelles_propositions,
                               "/atelier/lot/garder": app.garder_essai, "/atelier/lot/renommer": app.renommer,
                               "/atelier/lot/supprimer": app.supprimer}
                    if u.path in actions:
                        return self._json(dict(actions[u.path](corps) or {}, ok=True))
                    if u.path == "/atelier/spotify/configurer":
                        return self._json(dict(bt.spotify_configurer(corps.get("client_id")), ok=True))
                    if u.path == "/atelier/spotify/connexion":
                        return self._json(dict(bt.spotify_demarrer_connexion(), ok=True))
                    if u.path == "/atelier/spotify/deconnexion":
                        return self._json(dict(bt.spotify_deconnecter(), ok=True))
                    if u.path == "/atelier/spotify/playlists":
                        return self._json({"playlists": bt.spotify_lister_playlists(), "ok": True})
                    if u.path == "/atelier/deezer/configurer":
                        return self._json(dict(bt.deezer_configurer(
                            corps.get("app_id"), corps.get("secret")), ok=True))
                    if u.path == "/atelier/deezer/connexion":
                        return self._json(dict(bt.deezer_demarrer_connexion(), ok=True))
                    if u.path == "/atelier/deezer/deconnexion":
                        return self._json(dict(bt.deezer_deconnecter(), ok=True))
                    if u.path == "/atelier/deezer/sources":
                        return self._json(dict(bt.deezer_lister_sources(), ok=True))
                    if u.path == "/atelier/connexion":
                        try:
                            bt.api("/search?q=Daft%20Punk&limit=1")
                        except (bt.Erreur, bt.Introuvable) as e:
                            return self._json({"erreur": f"Accès à Deezer indisponible : {e}"}, 503)
                        return self._json({"ok": True})
                    if u.path == "/atelier/fabriquer":
                        app.fabriquer(corps)
                    elif u.path == "/atelier/jouer":
                        return self._json(dict(app.jouer(corps), ok=True))
                    elif u.path == "/atelier/oublier":     # ne pas reprendre la partie interrompue
                        app.oublier_reprise()
                    elif u.path == "/atelier/annuler":
                        app.fabrication.annuler()
                    elif u.path == "/atelier/ouvrir":       # le dossier du lot dans l'Explorateur Windows
                        ouvrir_dossier(trouver_lot(str(corps.get("lot") or "")))
                    elif u.path == "/atelier/quitter":
                        self._json({"ok": True})
                        threading.Timer(0.5, app.arret.set).start()
                        return
                    else:
                        return self._json({"erreur": "introuvable"}, 404)
                except bt.Erreur as e:
                    return self._json({"erreur": str(e)}, 400)
                except OSError as e:
                    return self._json({"erreur": f"Impossible : {e}"}, 400)
                return self._json({"ok": True})
            corps = self._lire_corps()
            if corps is None:
                return self._json({"erreur": "Corps HTTP invalide ou trop volumineux."}, 400)
            partie = app.partie
            if u.path == "/rejoindre":
                if not partie:
                    return self._json({"erreur": "Pas encore de partie : attends que l'hôte la lance."}, 400)
                appareil = self._appareil()
                j, erreur = partie.rejoindre(corps.get("pseudo"), corps.get("jeton"), corps.get("code"), appareil)
                if erreur:
                    return self._json({"erreur": erreur}, 400)
                return self._json({"jeton": j["jeton"], "pseudo": j["pseudo"], "partie": app.id})
            if u.path == "/animateur":                    # boutons de l'animateur, sur son téléphone
                action = corps.get("action")
                if action == "rejouer":
                    ok = bool(partie) and partie.animateur() == corps.get("jeton") and app.rejouer()
                else:
                    ok = bool(partie) and partie.action_animateur(corps.get("jeton"), action)
                return self._json({"ok": bool(ok)})
            if u.path == "/equipe":
                ok = bool(partie) and partie.choisir_equipe(corps.get("jeton"), corps.get("equipe"))
                return self._json({"ok": ok})
            if u.path == "/pouvoir":
                ok = bool(partie) and partie.choisir_pouvoir(
                    corps.get("jeton"), corps.get("pouvoir"), corps.get("cible")
                )
                return self._json({"ok": ok}, 200 if ok else 400)
            if u.path == "/voter":
                ok = bool(partie) and partie.voter(corps.get("jeton"), corps.get("choix"))
                return self._json({"ok": ok})
            if partie and self._est_hote(q):
                if u.path == "/hote/suivant":
                    partie.suivant()
                    return self._json({"ok": True})
                if u.path == "/hote/reveler":
                    partie.reveler()
                    return self._json({"ok": True})
                if u.path == "/hote/retirer":
                    return self._json({"ok": partie.retirer(corps.get("jeton"))})
                if u.path == "/hote/pause":
                    partie.basculer_pause()
                    return self._json({"ok": True})
                if u.path == "/hote/rejouer":
                    return self._json({"ok": app.rejouer()})
            return self._json({"erreur": "action refusée"}, 403)

    return Gestionnaire


def trouver_cloudflared():
    candidats = []
    if os.name == "nt":
        candidats = [Path(os.environ.get("ProgramFiles(x86)", "")) / "cloudflared" / "cloudflared.exe",
                     Path(os.environ.get("ProgramFiles", "")) / "cloudflared" / "cloudflared.exe"]
        candidats += list((Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages")
                          .glob("Cloudflare.cloudflared*/**/cloudflared*.exe"))
    return bt.chercher_programme("cloudflared", candidats)


# ---------- Adresse publique fixe (Tailscale Funnel) ----------
# Gratuit, même adresse à chaque soirée (https://<pc>.<réseau>.ts.net) : le QR code ne change plus.

def trouver_tailscale():
    autres = ([Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"]
              if os.name == "nt" else [Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")])
    return bt.chercher_programme("tailscale", autres)


def tailscale(*args, delai=30):
    exe = trouver_tailscale()
    return subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=delai, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


_ADRESSE_TS = {}


def adresse_tailscale():
    """Adresse https fixe de ce PC si Tailscale est installé et connecté, sinon None (vérifiée toutes les 30 s)."""
    if time.monotonic() - _ADRESSE_TS.get("quand", -99) < 30:
        return _ADRESSE_TS.get("url")
    url = None
    if trouver_tailscale():
        try:
            etat = json.loads(tailscale("status", "--json", delai=10).stdout)
            nom = (etat.get("Self") or {}).get("DNSName", "").rstrip(".")
            if etat.get("BackendState") == "Running" and nom:
                url = f"https://{nom}/"
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    _ADRESSE_TS.update(quand=time.monotonic(), url=url)
    return url


def adresse_public_vivante(url, tentatives=30, attente=3):
    """Vérifie qu'une adresse publique HTTPS atteint bien /infos avant de l'afficher aux joueurs."""
    if not url:
        return False
    url = url.rstrip("/") + "/infos"
    for _ in range(tentatives):
        try:
            with urllib.request.urlopen(url, timeout=5):
                return True
        except Exception:
            time.sleep(attente)
    return False


def ouvrir_funnel(port):
    url = adresse_tailscale()
    if not url:
        raise bt.Erreur("Tailscale ne fournit aucune adresse publique.")
    afficher(f"Ouverture de l'adresse Internet fixe {url} (Tailscale)...")
    try:
        r = tailscale("funnel", "--bg", str(port), delai=30)
    except subprocess.TimeoutExpired:
        raise bt.Erreur("Tailscale ne répond pas. L'option « Funnel » est-elle activée sur votre compte ? "
                        "Lancez « tailscale funnel 8000 » dans une fenêtre de commande pour voir le lien d'activation.")
    if r.returncode != 0:
        lien = re.search(r"https://login\.tailscale\.com/\S+", r.stdout + r.stderr)
        raise bt.Erreur("Tailscale refuse d'ouvrir l'adresse publique"
                        + (f" : activez « Funnel » ici, puis relancez : {lien.group(0)}" if lien
                           else f" ({(r.stderr or r.stdout).strip()[:200]})."))
    if adresse_public_vivante(url, tentatives=20, attente=3):
        return url
    afficher("Attention : l'adresse Tailscale ne répond pas. Bascule vers le tunnel Cloudflare.")
    fermer_funnel()
    return None


def fermer_funnel():
    try:
        tailscale("funnel", "reset", delai=15)
    except (OSError, subprocess.TimeoutExpired):
        pass


def lancer_tunnel(port):
    """Tunnel Cloudflare gratuit (sans compte) : donne une adresse https publique vers ce PC.
    Renvoie (processus, adresse). Le processus doit rester en vie pendant toute la partie."""
    exe = trouver_cloudflared()
    if not exe:
        raise bt.Erreur("cloudflared est introuvable. Installez-le avec : "
                        + ("winget install Cloudflare.cloudflared" if os.name == "nt" else "brew install cloudflared"))
    afficher("Ouverture de l'accès Internet (tunnel Cloudflare)...")
    # fenêtre fermée d'un coup la fois précédente : le tunnel a pu rester ouvert, on le ferme
    fichier_pid = bt.BASE / "_tunnel.pid"
    if fichier_pid.exists():
        ancien = fichier_pid.read_text().strip()
        if ancien.isdigit():
            try:
                if os.name == "nt":
                    bt.executer(["taskkill", "/PID", ancien, "/F", "/FI", "IMAGENAME eq cloudflared*"], 15)
                else:                                    # Mac : seulement si ce numéro est bien un cloudflared
                    r = bt.executer(["ps", "-p", ancien, "-o", "comm="], 15, text=True)
                    if "cloudflared" in r.stdout:
                        os.kill(int(ancien), signal.SIGTERM)
            except (OSError, bt.Erreur):
                pass
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://localhost:{port}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    fichier_pid.write_text(str(proc.pid))
    trouve = {}
    pret = threading.Event()

    def lire():                                          # cloudflared écrit son adresse dans son journal
        for ligne in proc.stderr:                        # (et on continue de vider le journal ensuite)
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", ligne)
            if m and not pret.is_set():
                trouve["url"] = m.group(0)
                pret.set()

    threading.Thread(target=lire, daemon=True).start()
    if not pret.wait(45):
        proc.terminate()
        raise bt.Erreur("Le tunnel Cloudflare ne répond pas (connexion Internet ?). "
                        "Vous pouvez jouer en Wi-Fi local en attendant.")
    url = trouve["url"]
    # l'adresse met 20 à 30 s à être connue sur Internet : on attend qu'elle réponde vraiment avant
    # d'afficher le QR code (un téléphone qui la scanne trop tôt garderait « site introuvable » en mémoire)
    afficher("Adresse obtenue, attente de sa mise en service (jusqu'à 90 s)...")
    if not adresse_public_vivante(url, tentatives=30, attente=3):
        afficher("Attention : l'adresse Internet ne répond pas encore. Si un téléphone affiche "
                 "« introuvable », attendez une minute puis rescannez.")
    return proc, url + "/"


def ip_locale():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 80))                # aucun paquet n'est envoyé
            return s.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())


def duree_lot(dossier):
    """Durée de la question : celle de l'extrait (reponses.txt), sinon le nom du dossier (extraits_20s)."""
    try:
        m = re.search(r"extraits de (\d+) s", (dossier / "reponses.txt").read_text(encoding="utf-8"))
    except OSError:
        m = None
    m = m or re.search(r"(\d+)s$", dossier.name)
    return int(m.group(1)) if m else 20


def choisir_dossier(args):
    if args.dossier:
        d = Path(args.dossier)
        return d if d.is_absolute() else bt.BASE / d
    lots = [d for d in sorted(bt.BASE.glob("extraits_*s")) + sorted((bt.BASE / "archives").glob("*"))
            if (d / "lot.json").exists()]
    if not lots:
        raise bt.Erreur("Aucun lot d'extraits trouvé : fabriquez d'abord un blind test avec blindtest.py.")
    if len(lots) == 1:
        return lots[0]
    afficher("Quel lot d'extraits jouer ?")
    for i, d in enumerate(lots, 1):
        video = next(d.glob("*.mp4"), None)
        nb = len(json.loads((d / "lot.json").read_text(encoding="utf-8")))
        afficher(f"  {i}) {d.name} : {nb} extraits de {duree_lot(d)} s" + (f" ({video.stem})" if video else ""))
    rep = bt.demander("Votre choix : ", {str(i) for i in range(1, len(lots) + 1)})
    return lots[int(rep) - 1]


FICHIER_ATELIER = "_atelier.url"
FICHIER_JOURNAL = bt.BASE / "journal.txt"            # tout ce qui s'affiche, erreurs comprises, avec l'heure
JOURNAL_MAX = 2_000_000


CLE_URL = re.compile(r"([?&]cle=)[A-Za-z0-9_-]+")


class Double:
    """Écrit à la fois dans la fenêtre et dans journal.txt (horodaté) : même fenêtre fermée, on sait ce qui s'est passé.
    Dans le fichier, les clés des adresses (atelier, écran) sont masquées : le journal se colle dans les signalements."""

    def __init__(self, console, fichier):
        self.console, self.fichier, self.debut_ligne = console, fichier, True
        self.verrou = threading.Lock()

    def write(self, texte):
        try:
            if self.console:
                self.console.write(texte)
        except (OSError, ValueError, UnicodeError):
            pass
        with self.verrou:
            try:
                for morceau in texte.splitlines(keepends=True):
                    if self.debut_ligne:
                        self.fichier.write(time.strftime("%d/%m %H:%M:%S  "))
                    self.fichier.write(CLE_URL.sub(r"\1***", morceau))
                    self.debut_ligne = morceau.endswith("\n")
                self.fichier.flush()
            except (OSError, ValueError):
                pass
        return len(texte)

    def flush(self):
        try:
            if self.console:
                self.console.flush()
        except (OSError, ValueError):
            pass

    def __getattr__(self, nom):                          # encoding, isatty... : ceux de la fenêtre
        return getattr(self.console, nom)


def ouvrir_journal():
    try:
        if FICHIER_JOURNAL.exists() and FICHIER_JOURNAL.stat().st_size > JOURNAL_MAX:
            os.replace(FICHIER_JOURNAL, FICHIER_JOURNAL.with_name("journal.ancien.txt"))
        f = open(FICHIER_JOURNAL, "a", encoding="utf-8", errors="replace")
    except OSError:
        return
    sys.stdout, sys.stderr = Double(sys.stdout, f), Double(sys.stderr, f)
    contexte = "application Windows" if getattr(sys, "frozen", False) else f"Python {sys.version.split()[0]}, pid {os.getpid()}"
    print("\n" + "-" * 30 + f" démarrage ({contexte}) " + "-" * 30, flush=True)


def surveiller_fermeture(app):
    """Fenêtre noire fermée avec la croix : on le note dans le journal et on ferme proprement l'accès Internet."""
    if os.name != "nt":
        return None
    import ctypes

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
    def gestionnaire(evenement):
        if evenement in (2, 5, 6):                       # fermeture de la fenêtre, fin de session, arrêt du PC
            raison = {2: "fenêtre fermée", 5: "fin de session Windows", 6: "arrêt du PC"}[evenement]
            print(f"\nArrêt : {raison}.", flush=True)
            try:
                app.fermer()
            except Exception:
                pass
        return False
    ctypes.windll.kernel32.SetConsoleCtrlHandler(gestionnaire, True)
    return gestionnaire                                  # à garder en vie tant que le programme tourne


def atelier_deja_ouvert():
    """Double-clic alors que le programme tourne déjà : on rouvre simplement sa page.
    On ouvre l'atelier lui-même avec sa clé : un autre blind test sur le même port (version précédente
    pas encore fermée, copie lancée depuis le code source) répondait aussi, et la page s'ouvrait sur
    « réservé à ce PC » à chaque relance."""
    try:
        url = (bt.BASE / FICHIER_ATELIER).read_text(encoding="utf-8").strip()
        if urlparse(url).hostname != "localhost":
            return None
        with urllib.request.urlopen(url, timeout=2):          # 403 si la clé n'est pas la sienne
            return url
    except (OSError, ValueError, TypeError):
        return None


class SansBruit:
    """Un téléphone qui ferme la page (écran verrouillé, onglet fermé) coupe la connexion en pleine réponse :
    sans gravité, mais cela remplissait journal.txt d'erreurs et pouvait cacher une vraie panne.
    Sous Windows, SO_REUSEADDR laisse un 2e programme écouter sur le MÊME port : deux blind tests ouverts
    se partageaient le port 8000 et chaque demande tombait sur l'un ou l'autre. Le port est donc réservé
    à ce programme, et une 2e copie prend le port suivant."""
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class ServeurIPv4(SansBruit, ThreadingHTTPServer):
    pass


class ServeurDouble(SansBruit, ThreadingHTTPServer):
    """Écoute en IPv6 ET en IPv4 : « localhost » se résout d'abord en ::1 sous Windows ; un serveur IPv4 seul
    faisait attendre 2 s chaque demande faite par ce nom."""
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def port_occupe(port):
    """Un programme écoute déjà sur ce port (version précédente du blind test, autre logiciel) : Windows laisse
    parfois s'y installer quand même, et chaque demande irait à l'un ou à l'autre. Un port libre ne répond
    pas sous Windows (il ne refuse qu'au bout d'une seconde) : 0,2 s suffit à un programme local pour répondre."""
    for hote in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((hote, port), timeout=0.2):
                return True
        except OSError:
            pass
    return False


def ouvrir_serveur(premier):
    for port in range(premier, premier + 10):
        if port_occupe(port):
            continue
        try:
            return ServeurDouble(("::", port), None), port
        except OSError:
            try:                                         # IPv6 désactivé sur ce PC : IPv4 seul
                return ServeurIPv4(("0.0.0.0", port), None), port
            except OSError:
                continue
    raise bt.Erreur("Aucun port libre pour démarrer le serveur.")


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    try:
        bt.BASE.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        message = f"ERREUR : impossible de créer le dossier de données {bt.BASE} : {e}"
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        if getattr(sys, "frozen", False) and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "Blind test", 0x10)
        sys.exit(1)
    ouvrir_journal()
    # erreur dans un fil d'arrière-plan (fin du temps d'une question, tunnel...) : notée au lieu de passer inaperçue
    threading.excepthook = lambda a: print(f"\nERREUR dans un fil d'arrière-plan ({a.thread.name if a.thread else '?'}) :\n"
                                           + "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)),
                                           file=sys.stderr, flush=True)
    p = argparse.ArgumentParser(description="Blind test en direct avec les téléphones")
    p.add_argument("--dossier", help="jouer directement ce lot d'extraits (ex. extraits_20s), sans l'atelier")
    p.add_argument("--console", action="store_true", help="ancien mode : choix du lot dans cette fenêtre")
    p.add_argument("--nouveaux-choix", action="store_true", help="régénérer les 4 propositions")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--sans-navigateur", action="store_true", help="ne pas ouvrir le navigateur")
    p.add_argument("--internet", action="store_true",
                   help="les téléphones se connectent par Internet (4G), via un tunnel Cloudflare")
    args = p.parse_args()
    console = bool(args.dossier or args.console)
    interactif = args.console and not args.dossier
    if not console:
        url = atelier_deja_ouvert()
        if url:
            afficher(f"Le blind test est déjà ouvert : {url}")
            if not args.sans_navigateur:
                webbrowser.open(url)
            return
    app = None
    try:
        fond = bt.trouver_fichier(["fond", "background"], bt.EXT_IMAGES)
        serveur, port = ouvrir_serveur(args.port)
        app = Application(port, fond if isinstance(fond, Path) else None)
        serveur.RequestHandlerClass = fabriquer_gestionnaire(app)
        serveur.daemon_threads = True
        threading.Thread(target=serveur.serve_forever, daemon=True).start()
        threading.Thread(target=app.surveiller_tunnel, daemon=True).start()
        app.garde_fermeture = surveiller_fermeture(app)   # doit rester référencé
        if console:
            dossier = choisir_dossier(args)
            if interactif:
                afficher("\nComment les téléphones se connectent-ils ?")
                afficher("  1) Par le Wi-Fi de la maison")
                afficher("  2) Par Internet (4G ou autre Wi-Fi)")
                args.internet = bt.demander("Votre choix [1] : ", {"1", "2"}, defaut="1") == "2"
            quiz = app.preparer_partie(dossier, "classique", args.nouveaux_choix)
            if args.internet:
                app.ouvrir_internet()
            app.installer_partie(quiz, duree_lot(dossier), dossier)
            afficher("\n" + "=" * 64)
            afficher(f"  Blind test prêt : {len(quiz['questions'])} questions de {duree_lot(dossier)} s "
                     f"({dossier.name})")
            afficher(f"  Joueurs ({'Internet' if args.internet else 'même Wi-Fi'}) : {app.url_joueur}")
            afficher(f"  Code de la partie : {app.code}   (inclus dans le QR code affiché à l'écran)")
            afficher(f"  Écran principal : {app.url_ecran}")
            afficher("  Arrêter la partie : fermez cette fenêtre ou Ctrl+C")
            afficher("=" * 64)
            if not args.internet:
                afficher("Si Windows demande l'autorisation du pare-feu : cochez « Réseaux privés » et autorisez.")
            if not args.sans_navigateur:
                webbrowser.open(app.url_ecran)
        else:
            (bt.BASE / FICHIER_ATELIER).write_text(app.url_atelier, encoding="utf-8")
            afficher("=" * 64)
            afficher("  BLIND TEST : la page s'ouvre dans votre navigateur.")
            afficher(f"  Si elle ne s'ouvre pas, copiez cette adresse : {app.url_atelier}")
            if not getattr(sys, "frozen", False):
                afficher("  Laissez cette fenêtre ouverte (vous pouvez la réduire).")
            afficher(f"  Pour tout arrêter : bouton « Quitter » de la page, ou fermez ses onglets "
                     f"(arrêt au bout de {SANS_PAGE_MAX} s).")
            afficher("=" * 64)
            afficher("Si Windows demande l'autorisation du pare-feu : cochez « Réseaux privés » et autorisez.")
            if not args.sans_navigateur:
                webbrowser.open(app.url_atelier)
                # l'application Windows n'a pas de fenêtre : sans cela, fermer les pages la laissait tourner en
                # arrière-plan (port occupé, ancienne version encore ouverte après une mise à jour...)
                threading.Thread(target=app.surveiller_pages, daemon=True, name="pages").start()
        while not app.arret.wait(1):
            pass
        afficher(f"\nBlind test arrêté ({app.raison_arret}).")
    except (bt.Erreur, bt.Introuvable) as e:
        message = f"ERREUR : {e}"
        afficher(f"\n{message}")
        if getattr(sys, "frozen", False) and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "Blind test", 0x10)
        elif interactif or not console:
            input("\nAppuyez sur Entrée pour fermer...")
        sys.exit(1)
    except KeyboardInterrupt:
        afficher("\nBlind test arrêté (Ctrl+C).")
    except Exception:
        traceback.print_exc()
        message = f"Erreur inattendue : le blind test s'est arrêté. Le détail est dans {FICHIER_JOURNAL}."
        afficher(f"\n{message}")
        if getattr(sys, "frozen", False) and os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, "Blind test", 0x10)
        else:
            try:
                input("\nAppuyez sur Entrée pour fermer...")
            except (EOFError, OSError):
                pass
        sys.exit(1)
    finally:
        if app:
            app.fabrication.annuler()                    # « Quitter » pendant une fabrication : elle s'arrête
            app.fermer()


if __name__ == "__main__":
    try:
        main()
        code = 0
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    # Une fois arrêté, rien ne doit le retenir (téléchargement ou conversion d'une fabrication interrompue) :
    # le programme se termine vraiment au lieu de rester en arrière-plan.
    for flux in (sys.stdout, sys.stderr):
        try:
            flux.flush()
        except (AttributeError, OSError, ValueError):
            pass
    os._exit(code)
