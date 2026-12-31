#!/usr/bin/env python3
"""
Blind test : génère des extraits audio (01.mp3, 02.mp3...) à partir des extraits
gratuits de 30 s de Deezer, et la fiche réponses.

Double-clic sur le script : menu interactif.

En ligne de commande :
  python blindtest.py --option 1 --theme "années 80"
  python blindtest.py --option 2 --playlist https://www.deezer.com/fr/playlist/867825522
  python blindtest.py --option 3 --liste titres.txt
  python blindtest.py --duree 15 --nombre 40 --spotify https://open.spotify.com/playlist/...
  python blindtest.py --duree 15 --nombre 40 --youtube https://www.youtube.com/playlist?list=...
  python blindtest.py --annuler              (annule le dernier lancement de l'historique)

Formats :
  option 1 : 50 extraits de 10 s  -> dossier extraits_10s
  option 2 : 35 extraits de 20 s  -> dossier extraits_20s
  option 3 : 25 extraits de 30 s  -> dossier extraits_30s
  --duree N : durée libre de 5 à 30 s -> dossier extraits_Ns

Le même moteur sert à la page web (python jeu.py) : voir reglages() et lancer().

Options utiles :
  --essai            génère les extraits dans essai_10s / essai_20s / essai_30s,
                     sans toucher aux dossiers extraits_... ni à l'historique
  --melanger         mode liste : mélange l'ordre des titres
  --debut 5          décalage de départ dans l'extrait Deezer (options 1 et 2),
                     ou dans le morceau pour un dossier audio local (jusqu'à 120 s)
  --max-artiste 2    nombre max de titres par artiste
  --top 50           ne garder que les X % de titres les plus populaires
  --blocage 2        nombre de lancements pendant lesquels un titre utilisé est bloqué
  --nombre N         forcer le nombre d'extraits (tests)

Prérequis : Python 3.8+ et ffmpeg / ffprobe (dans le PATH ou à côté du script).
"""

import argparse
import base64
import hashlib
import html
import json
import math
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

try:
    import yt_dlp as YT_DLP
except ImportError:
    YT_DLP = None

try:
    from pypinyin import Style, pinyin as _pinyin
except ImportError:
    _pinyin = None

try:
    import pykakasi
    _PYKAKASI = pykakasi.kakasi()
except (ImportError, AttributeError, OSError):
    _PYKAKASI = None

RESOURCE_BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
BASE = (Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "BlindTest"
        if getattr(sys, "frozen", False) else Path(__file__).resolve().parent)
API = "https://api.deezer.com"
UA = {"User-Agent": "Mozilla/5.0 (blindtest)"}

FORMATS = {
    1: {"nombre": 50, "duree": 10},
    2: {"nombre": 35, "duree": 20},
    3: {"nombre": 25, "duree": 30},
}
DUREE_PREVIEW = 30
DUREE_MIN, DUREE_MAX = 5, DUREE_PREVIEW
FONDU = 0.5
TOLERANCE = 0.5          # un extrait peut être jusqu'à 0,5 s plus court que prévu
MARGE = 1.10             # 10 % de candidats en plus pour remplacer les extraits défaillants
PALIERS_PLAYLISTS = [3, 5, 8, 12, 20, 30, 45]
POPULARITES = [50, 75, 100]
CACHE_DUREE = 6 * 3600
PARALLELE = 6

FICHIER_HISTORIQUE = BASE / "historique.json"
DOSSIER_CACHE = BASE / "cache"
DOSSIER_TRAVAIL = BASE / "_travail"
FICHIER_VERROU = BASE / "_generation.lock"
FICHIER_SPOTIFY = BASE / "spotify.json"
FICHIER_DEEZER = BASE / "deezer.json"
SPOTIFY_REDIRECT = "http://127.0.0.1:8765/callback"
DEEZER_REDIRECT = "http://127.0.0.1:8766/callback"
SPOTIFY_PUBLIC_CLIENT_ID = "9aa9f2fe49544c10b7331c5545798ed4"
SPOTIFY_SCOPES = (
    "playlist-read-private playlist-read-collaborative "
    "user-library-read user-read-recently-played user-follow-read"
)
WINDOWS = os.name == "nt"
# Mac : Homebrew installe dans ces dossiers, absents du PATH quand le programme est lancé par double-clic
DOSSIERS_HOMEBREW = [Path("/opt/homebrew/bin"), Path("/usr/local/bin")]


def chercher_programme(nom, autres=()):
    """Chemin d'un programme : livré avec l'application, à côté du script, dans le PATH, chez Homebrew (Mac),
    puis aux emplacements donnés."""
    exe = nom + (".exe" if WINDOWS else "")
    for local in (RESOURCE_BASE / exe, BASE / exe):
        if local.is_file():
            return str(local)
    chemin = shutil.which(nom)
    if chemin:
        return chemin
    candidats = list(autres) + ([] if WINDOWS else [d / nom for d in DOSSIERS_HOMEBREW])
    return next((str(c) for c in candidats if Path(c).is_file()), None)


def remplacer_fichier(source, cible, essais=8):
    """os.replace qui réessaie : sous Windows, un antivirus, OneDrive ou une page qui lit le fichier au même
    moment le bloque quelques instants (« Accès refusé »), et la modification était perdue."""
    for essai in range(essais):
        try:
            os.replace(source, cible)
            return
        except PermissionError:
            if essai == essais - 1:
                raise
            time.sleep(0.15 * (essai + 1))


# Application Windows sans console (PyInstaller --windowed) : sans ce drapeau, chaque appel à ffmpeg ou ffprobe
# ouvrait une fenêtre noire (environ 5 par titre). Sans effet sur Mac.
SANS_FENETRE = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def executer(commande, delai=None, annulable=False, **options):
    """subprocess.run sans fenêtre de console, avec un délai maximal (un ffmpeg bloqué ne bloque plus toute la
    fabrication). `annulable` : le bouton « Annuler » arrête aussi le programme en cours (montage vidéo)."""
    options.setdefault("capture_output", True)
    if SANS_FENETRE:
        options.setdefault("creationflags", SANS_FENETRE)
    nom = Path(str(commande[0])).stem
    if not annulable:
        try:
            return subprocess.run(commande, timeout=delai, **options)
        except subprocess.TimeoutExpired:
            raise Erreur(f"{nom} ne répond plus (arrêté au bout de {delai} s).")
    options.pop("capture_output")
    texte = {k: options.pop(k) for k in ("text", "encoding", "errors") if k in options}
    with subprocess.Popen(commande, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **texte, **options) as proc:
        sorties = {}

        def lire(flux, cle):
            sorties[cle] = flux.read()

        fils = [threading.Thread(target=lire, args=(proc.stdout, "out"), daemon=True),
                threading.Thread(target=lire, args=(proc.stderr, "err"), daemon=True)]
        for f in fils:
            f.start()
        debut = time.monotonic()
        while proc.poll() is None:
            if ANNULATION.is_set() or (delai and time.monotonic() - debut > delai):
                proc.kill()
                proc.wait()
                if ANNULATION.is_set():
                    raise Annule("Arrêté à votre demande.")
                raise Erreur(f"{nom} ne répond plus (arrêté au bout de {delai} s).")
            time.sleep(0.2)
        for f in fils:
            f.join()
    return subprocess.CompletedProcess(commande, proc.returncode, sorties.get("out"), sorties.get("err"))


# dernière connexion Deezer / Spotify échouée : affichée dans l'atelier (avant, l'erreur restait dans la fenêtre
# d'autorisation du navigateur, et l'atelier disait seulement « Cliquez sur Se connecter »)
ERREURS_CONNEXION = {"spotify": None, "deezer": None}


def page_connexion(service, message, detail=None):
    """Page affichée dans le navigateur à la fin d'une autorisation (le détail vient de l'extérieur : échappé)."""
    if detail:
        message += " Détail : " + str(detail)[:300]
    return (f"<!doctype html><meta charset=\"utf-8\"><title>{service}</title>"
            f"<p style=\"font:18px sans-serif\">{html.escape(message)}</p>").encode("utf-8")


def spotify_config():
    try:
        data = json.loads(FICHIER_SPOTIFY.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}
    return data


def spotify_configurer(client_id):
    client_id = str(client_id or SPOTIFY_PUBLIC_CLIENT_ID).strip()
    if not re.fullmatch(r"[A-Za-z0-9]+", client_id):
        raise Erreur("Le Spotify Client ID n’est pas valide.")
    config = spotify_config()
    config["client_id"] = client_id
    config["redirect"] = SPOTIFY_REDIRECT
    BASE.mkdir(parents=True, exist_ok=True)
    FICHIER_SPOTIFY.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return {"connecte": bool(config.get("tokens"))}


def spotify_etat():
    config = spotify_config()
    client_id = config.get("client_id") or os.environ.get("SPOTIFY_CLIENT_ID", "").strip() or SPOTIFY_PUBLIC_CLIENT_ID
    return {
        "configure": bool(client_id),
        "connecte": bool(config.get("tokens")),
        "redirect": SPOTIFY_REDIRECT,
        "erreur": None if config.get("tokens") else ERREURS_CONNEXION.get("spotify"),
    }


def spotify_deconnecter():
    config = spotify_config()
    config.pop("tokens", None)
    if config:
        FICHIER_SPOTIFY.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    else:
        FICHIER_SPOTIFY.unlink(missing_ok=True)
    return {"connecte": False}


def deezer_config():
    try:
        data = json.loads(FICHIER_DEEZER.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}
    return data


def deezer_configurer(app_id, secret):
    app_id = str(app_id or "").strip()
    secret = str(secret or "").strip()
    if not app_id or not secret:
        raise Erreur("Indiquez l’Application ID et la clé secrète Deezer.")
    if not re.fullmatch(r"[0-9]+", app_id):
        raise Erreur("L’Application ID Deezer doit contenir uniquement des chiffres.")
    if not re.fullmatch(r"[A-Za-z0-9]+", secret):
        raise Erreur("La clé secrète Deezer est invalide.")
    config = deezer_config()
    config.update({"app_id": app_id, "secret": secret, "redirect": DEEZER_REDIRECT})
    BASE.mkdir(parents=True, exist_ok=True)
    FICHIER_DEEZER.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return {"connecte": bool(config.get("access_token"))}


def deezer_etat():
    config = deezer_config()
    return {
        "configure": bool(config.get("app_id") and config.get("secret")),
        "connecte": bool(config.get("access_token")),
        "redirect": DEEZER_REDIRECT,
        "erreur": None if config.get("access_token") else ERREURS_CONNEXION.get("deezer"),
    }


def deezer_deconnecter():
    config = deezer_config()
    config.pop("access_token", None)
    if config:
        FICHIER_DEEZER.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    else:
        FICHIER_DEEZER.unlink(missing_ok=True)
    return {"connecte": False}


def deezer_demarrer_connexion():
    config = deezer_config()
    app_id = config.get("app_id") or os.environ.get("DEEZER_APP_ID", "").strip()
    secret = config.get("secret") or os.environ.get("DEEZER_SECRET", "").strip()
    if not app_id or not secret:
        raise Erreur("Configurez d’abord l’Application Deezer dans l’atelier.")
    state = secrets.token_urlsafe(24)
    ERREURS_CONNEXION["deezer"] = None

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("state", [""])[0] != state:
                ERREURS_CONNEXION["deezer"] = "Connexion Deezer refusée : état OAuth non valide."
                self._reponse("Connexion Deezer refusée : état OAuth non valide.")
                return
            code = query.get("code", [""])[0]
            if not code:
                detail = query.get("error_description", [""])[0]
                ERREURS_CONNEXION["deezer"] = "Connexion Deezer annulée." + (f" ({detail[:200]})" if detail else "")
                self._reponse("Connexion Deezer annulée.", detail)
                return
            params = urllib.parse.urlencode({
                "app_id": app_id,
                "secret": secret,
                "code": code,
            })
            try:
                with urllib.request.urlopen(
                    "https://connect.deezer.com/oauth/access_token.php?" + params, timeout=20
                ) as reponse:
                    texte = reponse.read().decode("utf-8", "replace")
                valeurs = urllib.parse.parse_qs(texte)
                token = valeurs.get("access_token", [""])[0]
                if not token:
                    raise Erreur("Deezer n’a pas renvoyé de jeton d’accès.")
                nouvelle = deezer_config()
                nouvelle.update({"app_id": app_id, "secret": secret,
                                 "redirect": DEEZER_REDIRECT, "access_token": token})
                FICHIER_DEEZER.write_text(json.dumps(nouvelle, ensure_ascii=False), encoding="utf-8")
                ERREURS_CONNEXION["deezer"] = None
                self._reponse("Deezer connecté. Vous pouvez fermer cette fenêtre.")
            except Exception as e:
                ERREURS_CONNEXION["deezer"] = f"Connexion Deezer échouée : {str(e)[:200]}"
                self._reponse("Connexion Deezer échouée. Retournez dans l’atelier.", e)

        def _reponse(self, message, detail=None):
            corps = page_connexion("Deezer", message, detail)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

    try:
        serveur = ThreadingHTTPServer(("127.0.0.1", 8766), Callback)
    except OSError as e:
        raise Erreur(f"Impossible d’ouvrir la redirection Deezer locale : {e}")

    threading.Thread(target=lambda: (serveur.handle_request(), serveur.server_close()), daemon=True).start()
    params = urllib.parse.urlencode({
        "app_id": app_id,
        "redirect_uri": DEEZER_REDIRECT,
        "perms": "basic_access,listening_history,manage_library",
        "state": state,
    })
    webbrowser.open("https://connect.deezer.com/oauth/auth.php?" + params)
    return {"autorisation": "ouverte"}


def deezer_api_utilisateur(chemin):
    token = (deezer_config().get("access_token") or "").strip()
    if not token:
        raise Erreur("Deezer n’est pas connecté.")
    url = f"{API}{chemin}{('&' if '?' in chemin else '?')}access_token={urllib.parse.quote(token)}"
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as reponse:
            data = json.loads(reponse.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise Erreur(f"Deezer a refusé la demande ({e.code}).")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Erreur(f"Impossible de joindre Deezer : {e}")
    if data.get("error"):
        raise Erreur(f"Deezer : {data['error'].get('message', 'erreur inconnue')}")
    return data


def deezer_lister_sources():
    user = deezer_api_utilisateur("/user/me")
    uid = user.get("id")
    if not uid:
        raise Erreur("Impossible de retrouver le compte Deezer.")
    playlists = deezer_api_utilisateur(f"/user/{uid}/playlists?limit=100").get("data") or []
    return {
        "playlists": [{
            "id": p["id"], "nom": p.get("title") or "Playlist Deezer",
            "titres": (p.get("nb_tracks") or 0),
        } for p in playlists if p.get("id")],
        "favoris": True,
    }


def deezer_lire_favoris(nombre=500):
    nombre = max(1, min(nombre, 500))
    pistes, index = [], 0
    while len(pistes) < nombre:
        limite = min(100, nombre - len(pistes))
        data = deezer_api_utilisateur(f"/user/me/tracks?limit={limite}&index={index}")
        nouvelles = data.get("data") or []
        if not nouvelles:
            break
        pistes.extend(nouvelles)
        index += len(nouvelles)
        if len(nouvelles) < limite:
            break
    if not pistes:
        raise Erreur("Aucun titre favori trouvé sur Deezer.")
    return pistes


def spotify_requete(chemin, token=None):
    if not token:
        raise Erreur("Spotify n’est pas connecté.")
    req = urllib.request.Request(
        f"https://api.spotify.com/v1{chemin}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as reponse:
            return json.loads(reponse.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        details = e.read().decode("utf-8", "replace")
        raise Erreur(f"Spotify a refusé la demande ({e.code}) : {details[:300]}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Erreur(f"Impossible de joindre Spotify : {e}")


def spotify_acces():
    config = spotify_config()
    tokens = config.get("tokens") or {}
    token = tokens.get("access_token")
    if token and time.time() < float(tokens.get("expires_at", 0)):
        return token
    refresh = tokens.get("refresh_token")
    client_id = config.get("client_id") or os.environ.get("SPOTIFY_CLIENT_ID", "").strip() or SPOTIFY_PUBLIC_CLIENT_ID
    if not refresh or not client_id:
        raise Erreur("Spotify n’est pas connecté.")
    data = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
    }).encode("ascii")
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as reponse:
            nouveau = json.loads(reponse.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise Erreur(f"Spotify n’a pas pu renouveler la connexion ({e.code}). Reconnectez-vous.")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Erreur(f"Impossible de renouveler Spotify : {e}")
    tokens["access_token"] = nouveau["access_token"]
    tokens["expires_at"] = time.time() + int(nouveau.get("expires_in", 3600)) - 60
    if nouveau.get("refresh_token"):
        tokens["refresh_token"] = nouveau["refresh_token"]
    config["tokens"] = tokens
    FICHIER_SPOTIFY.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return tokens["access_token"]


def spotify_lister_playlists(maximum=50):
    token = spotify_acces()
    items, offset = [], 0
    while offset < maximum:
        data = spotify_requete(f"/me/playlists?limit=50&offset={offset}", token)
        nouvelles = data.get("items") or []
        items.extend(nouvelles)
        if len(nouvelles) < 50 or not data.get("next"):
            break
        offset += 50
    return [{
        "id": p["id"],
        "nom": p.get("name") or "Playlist Spotify",
        "url": p.get("external_urls", {}).get("spotify"),
        # février 2026 : « tracks » est devenu « items » dans les réponses de Spotify
        "titres": (p.get("items") or p.get("tracks") or {}).get("total", 0),
        "privee": not bool(p.get("public")),
    } for p in items[:maximum] if p.get("id")]


# Spotify sépare les artistes d'un titre par une virgule suivie d'une espace insécable (page publique de la
# playlist). On garde la même convention pour les titres lus avec l'API : le premier artiste se retrouve alors
# sans couper un nom qui contient une virgule ou une barre (« Earth, Wind & Fire », « AC/DC », « Tyler, The Creator »).
SEPARATEUR_SPOTIFY = ",\u00a0"


def joindre_artistes_spotify(artistes):
    return SEPARATEUR_SPOTIFY.join(a.get("name", "") for a in artistes or [] if isinstance(a, dict))


def spotify_lire_playlist(pid, nombre=500, notes=None):
    """Playlist du compte. Depuis février 2026, Spotify a supprimé /playlists/{id}/tracks (refusé avec 403 : plus
    aucune playlist du compte ne se lisait) au profit de /items, où chaque titre est rangé sous « item ». Il ne
    donne plus le contenu que des playlists de l'utilisateur : pour les autres (mixes créés par Spotify...),
    on lit la page publique de la playlist, comme pour un lien collé."""
    token = spotify_acces()
    nom = spotify_requete(f"/playlists/{pid}?fields=name", token).get("name") or "Playlist Spotify"
    pistes, offset, refus = [], 0, None
    try:
        while offset < nombre:
            data = spotify_requete(f"/playlists/{pid}/items?limit=50&offset={offset}&market=from_token", token)
            elements = data.get("items") or []
            if not elements:
                break
            for element in elements:
                piste = element.get("item") or element.get("track")
                if not piste or piste.get("is_local") or piste.get("type", "track") != "track":
                    continue                             # fichier local, épisode de podcast
                artistes = joindre_artistes_spotify(piste.get("artists"))
                titre = piste.get("name")
                if titre:
                    pistes.append({"title": titre, "artists": artistes})
                if len(pistes) >= nombre:
                    break
            if len(pistes) >= nombre or not data.get("next"):
                break
            offset += 50
    except Erreur as e:
        if pistes:
            raise
        refus = e
    if pistes:
        return nom, pistes
    try:
        nom_public, publiques = lire_spotify(f"https://open.spotify.com/playlist/{pid}", notes)
    except Erreur:
        publiques = []
    if publiques:
        return nom_public or nom, [{"title": p.get("title"), "artists": p.get("subtitle") or ""} for p in publiques]
    raise Erreur("Cette playlist Spotify est vide, ou Spotify n'en donne pas le contenu : depuis 2026, il ne le donne "
                 "que pour vos propres playlists et pour les playlists publiques."
                 + (f" Détail : {refus}" if refus else ""))


def spotify_lire_collection(kind, nombre=500):
    token = spotify_acces()
    pistes, offset = [], 0
    if kind == "recommandations":
        elements = []
        for endpoint in ("me/tracks?limit=25", "me/player/recently-played?limit=25"):
            data = spotify_requete(f"/{endpoint}", token)
            elements.extend(data.get("items") or [])
    else:
        endpoint = "/me/tracks" if kind == "aimes" else "/me/player/recently-played"
        while offset < nombre:
            limit = min(50, nombre - offset)
            suffix = f"?limit={limit}&offset={offset}" if kind == "aimes" else f"?limit={limit}"
            data = spotify_requete(endpoint + suffix, token)
            elements = data.get("items") or []
            if not elements:
                break
            for item in elements:
                piste = item.get("track")
                if not piste:
                    continue
                artistes = joindre_artistes_spotify(piste.get("artists"))
                titre = piste.get("name")
                if titre:
                    pistes.append({"title": titre, "artists": artistes})
            if len(pistes) >= nombre or not data.get("next"):
                break
            if kind == "aimes":
                offset += limit
            else:
                break
        elements = []
    if kind == "recommandations":
        vus = set()
        for item in elements:
            piste = item.get("track")
            if not piste:
                continue
            titre = piste.get("name")
            artistes = joindre_artistes_spotify(piste.get("artists"))
            cle = (titre or "").lower(), artistes.lower()
            if titre and cle not in vus:
                vus.add(cle)
                pistes.append({"title": titre, "artists": artistes})
            if len(pistes) >= nombre:
                break
    if not pistes:
        libelle = "titres aimés" if kind == "aimes" else "écoutes récentes"
        raise Erreur(f"Spotify ne retourne aucun {libelle}.")
    return ("Titres aimés" if kind == "aimes" else "Écoutes récentes"), pistes


def spotify_demarrer_connexion():
    config = spotify_config()
    client_id = config.get("client_id") or os.environ.get("SPOTIFY_CLIENT_ID", "").strip() or SPOTIFY_PUBLIC_CLIENT_ID
    if not client_id:
        raise Erreur("Configurez d’abord le Spotify Client ID dans l’atelier.")
    if not re.fullmatch(r"[A-Za-z0-9]+", client_id):
        raise Erreur("Le Spotify Client ID n’est pas valide.")

    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)
    ERREURS_CONNEXION["spotify"] = None

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("state", [""])[0] != state:
                ERREURS_CONNEXION["spotify"] = "Connexion Spotify refusée : état OAuth non valide."
                self._reponse("Connexion Spotify refusée : état OAuth non valide.")
                return
            if query.get("error"):
                ERREURS_CONNEXION["spotify"] = f"Connexion Spotify annulée ({query['error'][0][:100]})."
                self._reponse("Connexion Spotify annulée.", query["error"][0])
                return
            code = query.get("code", [""])[0]
            if not code:
                ERREURS_CONNEXION["spotify"] = "Connexion Spotify échouée : Spotify n’a pas renvoyé de code."
                self._reponse("Connexion Spotify échouée.")
                return
            data = urllib.parse.urlencode({
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": SPOTIFY_REDIRECT,
                "client_id": client_id,
                "code_verifier": verifier,
            }).encode("ascii")
            req = urllib.request.Request(
                "https://accounts.spotify.com/api/token",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=20) as reponse:
                    tokens = json.loads(reponse.read().decode("utf-8"))
                nouvelle = spotify_config()
                nouvelle["client_id"] = client_id
                nouvelle["redirect"] = SPOTIFY_REDIRECT
                nouvelle["tokens"] = {
                    "access_token": tokens["access_token"],
                    "refresh_token": tokens.get("refresh_token"),
                    "expires_at": time.time() + int(tokens.get("expires_in", 3600)) - 60,
                }
                FICHIER_SPOTIFY.write_text(json.dumps(nouvelle, ensure_ascii=False), encoding="utf-8")
                ERREURS_CONNEXION["spotify"] = None
                self._reponse("Spotify connecté. Vous pouvez fermer cette fenêtre.")
            except Exception as e:
                ERREURS_CONNEXION["spotify"] = f"Connexion Spotify échouée : {str(e)[:200]}"
                self._reponse("Connexion Spotify échouée. Retournez dans l’atelier.", e)

        def _reponse(self, message, detail=None):
            corps = page_connexion("Spotify", message, detail)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

    try:
        serveur = ThreadingHTTPServer(("127.0.0.1", 8765), Callback)
    except OSError as e:
        raise Erreur(f"Impossible d’ouvrir la redirection Spotify locale : {e}")

    def attendre_callback():
        serveur.handle_request()
        serveur.server_close()

    threading.Thread(target=attendre_callback, daemon=True).start()
    params = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "scope": SPOTIFY_SCOPES,
        "redirect_uri": SPOTIFY_REDIRECT,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    })
    webbrowser.open("https://accounts.spotify.com/authorize?" + params)
    return {"en_cours": True}


class Erreur(Exception):
    """Erreur à afficher telle quelle à l'utilisateur."""


class Annule(Erreur):
    """Fabrication arrêtée à la demande de l'utilisateur (bouton « Annuler » de la page web)."""


class Introuvable(Exception):
    pass


class FichierVerrouille(Erreur):
    pass


# La page web s'abonne aux messages (journal de progression) et peut demander l'arrêt de la fabrication.
ECOUTEURS = []
ANNULATION = threading.Event()


def afficher(msg=""):
    try:
        print(msg, flush=True)
    except (OSError, ValueError):     # pas de console (lancé sans fenêtre)
        pass
    for f in list(ECOUTEURS):
        f(str(msg))


def verifier_annulation():
    if ANNULATION.is_set():
        raise Annule("Arrêté à votre demande.")


class verrou_generation:
    """Une seule fabrication à la fois (deux lancements se marcheraient dessus dans _travail).
    Verrou système : libéré automatiquement si le programme est fermé brutalement."""

    def __enter__(self):
        self.f = open(FICHIER_VERROU, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise Erreur("Un autre blind test est déjà en cours de fabrication (autre fenêtre ou page web). "
                         "Attendez qu'il se termine, puis relancez.")
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.f.close()


def musique_continue(duree):
    """Devinette de 25 s ou moins : pendant la réponse, la musique continue jusqu'au bout de l'extrait
    Deezer (30 s). Au-delà, il ne reste pas assez de musique : la réponse se fait en silence."""
    return duree <= DUREE_PREVIEW - DUREE_REPONSE


def nombre_par_defaut(duree):
    """Nombre d'extraits du format le plus proche (10 s -> 50, 20 s -> 35, 30 s -> 25)."""
    return min(FORMATS.values(), key=lambda f: (abs(f["duree"] - duree), f["duree"]))["nombre"]


DEBUT_MAX_LOCAL = 120    # dossier audio local : départ jusqu'à 2 min dans le morceau


def debut_maxi(duree):
    """Décalage de départ maximal dans l'extrait Deezer (on garde 5 s de musique pour la réponse)."""
    return max(0, DUREE_PREVIEW - duree - (DUREE_REPONSE if musique_continue(duree) else 0))


HOTES_YOUTUBE = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be")


def hote_lien(texte):
    """Nom de domaine d'un lien (« https://open.spotify.com/... », « www.youtube.com/... », « youtu.be/... »),
    sinon une chaîne vide."""
    bas = (texte or "").strip().lower()
    if not re.match(r"https?://", bas):
        if not re.match(r"(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}/", bas):
            return ""
        bas = "https://" + bas
    try:
        return (urllib.parse.urlsplit(bas).hostname or "").lower()
    except ValueError:
        return ""


def detecter_source(texte):
    """Champ unique de la page web : renvoie (type, valeur) selon la source choisie."""
    texte = (texte or "").strip()
    if texte.lower().startswith("local:"):
        dossier = texte[6:].strip().strip('"')
        if not dossier:
            raise Erreur("Indiquez le chemin du dossier audio local.")
        return "audio_dir", dossier
    lignes = [l.strip() for l in texte.splitlines() if l.strip() and not l.strip().startswith("#")]
    if len(lignes) > 1 or (len(lignes) == 1 and " - " in texte and not re.match(r"(https?://|www\.)", texte.lower())):
        return "lignes", lignes
    if not texte:
        raise Erreur("Indiquez un thème, un lien de playlist, une liste de titres ou un dossier audio local.")
    bas = texte.lower()
    if bas.startswith("spotify:"):
        return "spotify", texte
    hote = hote_lien(bas)
    if hote.endswith("spotify.com") or hote in ("spotify.link", "spotify.app.link"):
        return "spotify", texte
    # seulement un vrai lien YouTube : le thème « tubes youtube 2020 » reste un thème
    if hote in HOTES_YOUTUBE:
        return "youtube", texte if re.match(r"https?://", bas) else "https://" + texte
    if bas.startswith("deezer:aimes") or bas.startswith("deezer:favoris"):
        return "deezer_favoris", texte
    if re.fullmatch(r"deezer:\d+", bas):                # playlist du compte Deezer connecté (même privée)
        return "deezer_playlist", bas.split(":", 1)[1]
    # lien Deezer (seulement un vrai domaine Deezer : « https://autre.site/?deezer » n'est pas ouvert), ou numéro
    if est_hote_deezer(hote) or (texte.isdigit() and len(texte) >= 5):
        return "playlist", texte
    if re.match(r"(https?://|www\.)", bas):
        raise Erreur("Lien non reconnu : utilisez Deezer, Spotify ou YouTube.")
    return "theme", texte


def secondes(x):
    """3.5 -> '3,5' ; 5.0 -> '5'"""
    return f"{x:g}".replace(".", ",")


# ---------- Accès réseau (avec nouvelles tentatives et limite de débit) ----------

class Limiteur:
    """Deezer accepte environ 50 requêtes par 5 s : on reste en dessous."""

    def __init__(self, maxi=40, fenetre=5.0):
        self.maxi, self.fenetre = maxi, fenetre
        self.instants = deque()
        self.verrou = threading.Lock()

    def attendre(self):
        while True:
            with self.verrou:
                maintenant = time.monotonic()
                while self.instants and maintenant - self.instants[0] > self.fenetre:
                    self.instants.popleft()
                if len(self.instants) < self.maxi:
                    self.instants.append(maintenant)
                    return
                pause = self.fenetre - (maintenant - self.instants[0]) + 0.05
            time.sleep(pause)


LIMITEUR = Limiteur()
TENTATIVES = 6


def api(chemin):
    verifier_annulation()
    url = chemin if chemin.startswith("http") else API + chemin
    derniere = None
    for tentative in range(TENTATIVES):
        if tentative:
            time.sleep(min(2 ** tentative, 20))
        LIMITEUR.attendre()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            derniere = f"HTTP {e.code}"
            if e.code in (429, 500, 502, 503, 504):
                continue
            raise Erreur(f"Deezer a refusé la requête ({derniere}).")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
            derniere = str(getattr(e, "reason", e))
            continue
        if isinstance(data, dict) and "error" in data:
            err = data["error"] if isinstance(data["error"], dict) else {}
            code = err.get("code")
            if code in (4, 700):          # limite de requêtes / service occupé
                derniere = err.get("message", "limite de requêtes")
                time.sleep(5)
                continue
            if code == 800:
                raise Introuvable(err.get("message", "introuvable"))
            raise Erreur(f"Erreur Deezer : {err.get('message', 'inconnue')}")
        return data
    raise Erreur("Deezer ne répond pas après plusieurs tentatives "
                 f"({derniere}). Vérifiez la connexion Internet puis relancez.")


def telecharger(url, cible):
    """Télécharge un extrait. Renvoie False si le lien est expiré / refusé."""
    derniere = None
    for tentative in range(4):
        verifier_annulation()
        if tentative:
            time.sleep(2 ** tentative)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r, open(cible, "wb") as f:
                shutil.copyfileobj(r, f)
            if Path(cible).stat().st_size < 10_000:
                derniere = "fichier reçu trop petit"
                continue
            return True
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                return False
            derniere = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            derniere = str(getattr(e, "reason", e))
    raise Erreur(f"téléchargement impossible ({derniere})")


def lien_expire(url, marge=120):
    m = re.search(r"exp=(\d+)", url or "")
    return bool(m) and int(m.group(1)) < time.time() + marge


# ---------- Normalisation / dédoublonnage ----------

MOTS_VERSION = re.compile(
    r"\b(remaster\w*|version|edit|radio|mix|mono|stereo|live|single|album|"
    r"extended|original|acoustic|acoustique|deluxe|bonus|demo|explicit|clean|"
    r"from|b\.?o\.?|soundtrack|feat|ft)\b", re.I)


def sans_accents(s):
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def lettre_latine(c):
    return unicodedata.name(c, "").startswith("LATIN")


def normaliser(s):
    """Clé de comparaison : minuscules, sans accents ni ponctuation. Les noms en cyrillique, grec, chinois,
    japonais, coréen, arabe... gardent leurs lettres : avant, « Кино », « 米津玄師 » ou « 방탄소년단 » donnaient tous
    une clé vide (faux doublons, historique qui bloquait tous ces titres d'un coup). Les clés en lettres latines
    sont inchangées : l'historique déjà enregistré reste valable."""
    s = unicodedata.normalize("NFKC", s or "")
    if not any(c.isalpha() and not lettre_latine(c) for c in s):
        s = sans_accents(s).lower()
        s = s.replace("&", " and ").replace("’", "'")
        s = re.sub(r"[^a-z0-9]+", " ", s)
        return " ".join(s.split())
    s = "".join(sans_accents(c) if lettre_latine(c) else c for c in s.lower())
    s = s.replace("&", " and ")
    s = "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in s)
    return " ".join(s.split())


CYRILLIQUE = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяіїєґђјљњћџ",
                      ["a", "b", "v", "g", "d", "e", "yo", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s",
                       "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya", "i", "yi", "ye", "g",
                       "dj", "j", "lj", "nj", "c", "dz"]))
GREC = dict(zip("αβγδεζηθικλμνξοπρσςτυφχψωάέήίόύώϊϋΐΰ",
                ["a", "v", "g", "d", "e", "z", "i", "th", "i", "k", "l", "m", "n", "x", "o", "p", "r", "s", "s", "t",
                 "y", "f", "ch", "ps", "o", "a", "e", "i", "i", "o", "y", "o", "i", "y", "i", "y"]))


HANGUL_CHO = ("g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h")
HANGUL_JUNG = ("a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we",
               "wi", "yu", "eu", "ui", "i")
HANGUL_JONG = ("", "k", "kk", "ks", "n", "nj", "nh", "t", "l", "lk", "lm", "lb", "ls", "lt", "lp", "lh",
               "m", "p", "ps", "s", "ss", "ng", "c", "ch", "k", "t", "p", "h")
KANA = {
    "ア": "a", "イ": "i", "ウ": "u", "エ": "e", "オ": "o",
    "カ": "ka", "キ": "ki", "ク": "ku", "ケ": "ke", "コ": "ko",
    "サ": "sa", "シ": "shi", "ス": "su", "セ": "se", "ソ": "so",
    "タ": "ta", "チ": "chi", "ツ": "tsu", "テ": "te", "ト": "to",
    "ナ": "na", "ニ": "ni", "ヌ": "nu", "ネ": "ne", "ノ": "no",
    "ハ": "ha", "ヒ": "hi", "フ": "fu", "ヘ": "he", "ホ": "ho",
    "マ": "ma", "ミ": "mi", "ム": "mu", "メ": "me", "モ": "mo",
    "ヤ": "ya", "ユ": "yu", "ヨ": "yo", "ラ": "ra", "リ": "ri",
    "ル": "ru", "レ": "re", "ロ": "ro", "ワ": "wa", "ヲ": "o", "ン": "n",
    "ガ": "ga", "ギ": "gi", "グ": "gu", "ゲ": "ge", "ゴ": "go",
    "ザ": "za", "ジ": "ji", "ズ": "zu", "ゼ": "ze", "ゾ": "zo",
    "ダ": "da", "ヂ": "ji", "ヅ": "zu", "デ": "de", "ド": "do",
    "バ": "ba", "ビ": "bi", "ブ": "bu", "ベ": "be", "ボ": "bo",
    "パ": "pa", "ピ": "pi", "プ": "pu", "ペ": "pe", "ポ": "po",
    "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ッ": "", "ー": "",
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo", "ら": "ra", "り": "ri",
    "る": "ru", "れ": "re", "ろ": "ro", "わ": "wa", "を": "o", "ん": "n",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
}
ARABE = dict(zip("ابتثجحخدذرزسشصضطظعغفقكلمنهوي",
                 ["a", "b", "t", "th", "j", "h", "kh", "d", "th", "r", "z", "s", "sh", "s", "d", "t", "z",
                  "a", "gh", "f", "q", "k", "l", "m", "n", "h", "w", "y"]))
ARABE.update({"ى": "a", "ة": "ah", "ئ": "i", "ؤ": "u", "ء": "", "أ": "a", "إ": "i", "آ": "a",
              "َ": "a", "ُ": "u", "ِ": "i", "ْ": "", "ً": "an", "ٌ": "un", "ٍ": "in"})
HEBREU = dict(zip("אבגדהוזחטיכלמנסעפצקרשת",
                  ["a", "b", "v", "g", "d", "h", "v", "z", "h", "t", "y", "kh", "l", "m", "n", "s", "a",
                   "p", "ts", "k", "r", "sh", "t"]))
HEBREU.update({"ך": "kh", "ם": "m", "ן": "n", "ף": "p", "ץ": "ts"})
THAI = dict(zip("กขคฆงจฉชซฌญฎฏฐฑฒณดตถทธนบปผฝพฟภมยรลวศษสหฬอฮ",
                 ["k", "kh", "kh", "kh", "ng", "c", "ch", "s", "ch", "y", "d", "t", "th", "th", "th", "n",
                  "d", "t", "th", "th", "th", "n", "b", "p", "ph", "f", "ph", "f", "ph", "m", "y", "r",
                  "l", "w", "s", "s", "s", "h", "l", "o", "h"]))
THAI.update({"ะ": "a", "า": "a", "ิ": "i", "ี": "i", "ึ": "ue", "ื": "ue", "ุ": "u", "ู": "u",
             "เ": "e", "แ": "ae", "โ": "o", "ใ": "ai", "ไ": "ai", "ำ": "am", "่": "", "้": "", "๊": "",
             "๋": "", "์": "", "ๆ": "", "็": ""})


def translitterer_hangul(texte):
    sortie = []
    for ch in texte:
        o = ord(ch) - 0xAC00
        if 0 <= o < 11172:
            choix = o // 588
            jung = (o % 588) // 28
            jong = o % 28
            sortie.append(HANGUL_CHO[choix] + HANGUL_JUNG[jung] + HANGUL_JONG[jong])
        else:
            sortie.append(ch)
    return "".join(sortie)


def translitterer_japonais(texte):
    if _PYKAKASI is not None:
        try:
            return "".join(mot.get("hepburn") or mot.get("orig", "") for mot in _PYKAKASI.convert(texte))
        except (AttributeError, KeyError, TypeError):
            pass
    return "".join(KANA.get(ch, ch) for ch in texte)


def translitterer(texte):
    """Écrit les alphabets connus en lettres latines pour les propositions et les comparaisons."""
    sortie = []
    for ch in texte or "":
        bas = ch.lower()
        t = CYRILLIQUE.get(bas, GREC.get(bas))
        if t is None:
            sortie.append(ch)
        else:
            sortie.append(t.capitalize() if ch != bas else t)
    texte = "".join(sortie)
    texte = translitterer_hangul(texte)
    if any("\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff" for c in texte):
        texte = translitterer_japonais(texte)
    if _pinyin is not None:
        if any("\u4e00" <= c <= "\u9fff" for c in texte):
            texte = "".join(part[0] if part else "" for ch in texte
                            for part in (_pinyin(ch, style=Style.NORMAL) if "\u4e00" <= ch <= "\u9fff" else [ch]))
    texte = "".join(ARABE.get(ch, ch) for ch in texte)
    texte = "".join(HEBREU.get(ch, ch) for ch in texte)
    texte = "".join(THAI.get(ch, ch) for ch in texte)
    return texte


def ecriture_comparable(texte):
    """Lettres latines, ou d'un alphabet qu'on sait transcrire : « Кино » se compare à « Kino », pas « 米津玄師 »
    à « Kenshi Yonezu »."""
    return all(not c.isalpha() or lettre_latine(c) for c in unicodedata.normalize("NFKC", translitterer(texte)))


def cle_comparaison(texte):
    return normaliser(translitterer(texte))


def meme_artiste(voulu, trouve):
    """« Beatles » = « The Beatles », « Queen » = « Queen & David Bowie », « Kino » = « Кино » ; mais « M » n'est pas
    « Eminem » (comparaison par mots entiers, jamais avec un nom vide)."""
    voulu, trouve = cle_comparaison(voulu), cle_comparaison(trouve)
    if not voulu or not trouve:
        return False
    return f" {voulu} " in f" {trouve} " or f" {trouve} " in f" {voulu} "


def titre_equivalent(a, b):
    """Même titre, hors version (« - Remastered », « (feat. X) ») et alphabet (« Gruppa krovi » = « Группа крови »)."""
    na = normaliser_titre(translitterer(a or ""))
    return bool(na) and na == normaliser_titre(translitterer(b or ""))


def cle_artiste(nom):
    """Artiste principal, pour la limite de titres par artiste et l'ordre des extraits : « Calvin Harris & Dua
    Lipa » et « Calvin Harris feat. Rihanna » comptent pour Calvin Harris."""
    principal = re.split(r"\s+(?:feat\.?|ft\.?|featuring|with|avec|x|vs\.?)\s+|\s*[,&+;]\s*|\s+(?:et|and)\s+",
                         nom or "", maxsplit=1, flags=re.I)[0]
    return normaliser(principal) or normaliser(nom or "")


def normaliser_titre(titre):
    t = re.sub(r"\s*[\(\[].*?[\)\]]", " ", titre)            # (Remastered 2011), [Radio Edit], (feat. X)
    parties = re.split(r"\s+[-–—]\s+", t)
    while len(parties) > 1 and MOTS_VERSION.search(parties[-1]):  # "Titre - Remastered 2011"
        parties.pop()
    t = " - ".join(parties)
    t = re.split(r"\s+(?:feat\.?|ft\.?)\s+", t, flags=re.I)[0]
    return normaliser(t) or normaliser(titre)


def cle_titre(artiste, titre):
    return f"{normaliser(artiste)}|{normaliser_titre(titre)}"


def piste_vers_dict(p):
    return {
        "id": p.get("id"),
        "artiste": p["artist"]["name"],
        "titre": p.get("title_short") or p["title"],
        "preview": p.get("preview"),
        "rank": p.get("rank") or 0,
    }


# ---------- Sources de morceaux ----------

def est_hote_deezer(hote):
    """deezer.com et ses sous-domaines, liens courts de partage (link.deezer.com, deezer.page.link)."""
    hote = (hote or "").lower()
    return hote in ("deezer.com", "deezer.page.link") or hote.endswith(".deezer.com")


def deezer_lien_autorise(url):
    try:
        part = urllib.parse.urlsplit(url)
        return (part.scheme.lower() in ("http", "https") and not part.username and not part.password
                and est_hote_deezer(part.hostname))
    except ValueError:
        return False


def id_playlist(texte):
    """Accepte un numéro, un lien deezer.com/.../playlist/123 ou un lien court de partage."""
    texte = texte.strip().strip('"').strip()
    if texte.isdigit():
        return texte
    lien = texte if re.match(r"https?://", texte, re.I) else "https://" + texte
    if not deezer_lien_autorise(lien):
        raise Erreur(f"Lien non reconnu : {texte}\nExemple attendu : https://www.deezer.com/fr/playlist/867825522")
    m = re.search(r"playlist/(\d+)", texte)
    if m:
        return m.group(1)
    if re.match(r"https?://", texte, re.I):

        class RedirectionDeezer(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if not deezer_lien_autorise(newurl):      # un lien court ne doit mener qu'à Deezer
                    raise urllib.error.HTTPError(newurl, code, "Redirection hors de Deezer refusée", headers, fp)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        try:
            req = urllib.request.Request(texte, headers=UA)
            with urllib.request.build_opener(RedirectionDeezer()).open(req, timeout=20) as r:
                final = r.geturl()
                corps = r.read(200_000).decode("utf-8", "replace")
        except Exception as e:
            raise Erreur(f"Impossible d'ouvrir le lien : {texte} ({e})")
        for t in (final, corps):
            m = re.search(r"playlist/(\d+)", t)
            if m:
                return m.group(1)
    raise Erreur(f"Impossible de trouver un identifiant de playlist dans : {texte}\n"
                 "Exemple attendu : https://www.deezer.com/fr/playlist/867825522")


def charger_playlist(pid, titre=None, cache=True, lire=None):
    """Titres d'une playlist (avec cache de 6 h). `lire` : api (playlist publique) ou deezer_api_utilisateur
    (playlist du compte Deezer connecté, même privée)."""
    lire = lire or api
    DOSSIER_CACHE.mkdir(exist_ok=True)
    fichier = DOSSIER_CACHE / f"playlist_{pid}.json"
    if cache and fichier.exists():
        try:
            data = json.loads(fichier.read_text(encoding="utf-8"))
            if time.time() - data["date"] < CACHE_DUREE:
                return data["titre"], data["pistes"]
        except (ValueError, KeyError, OSError):
            pass
    if titre is None:
        try:
            titre = lire(f"/playlist/{pid}").get("title", f"playlist {pid}")
        except Introuvable:
            raise Erreur(f"Playlist {pid} introuvable (supprimée ou privée ?).")
    pistes, index = [], 0
    while index < 2000:
        data = lire(f"/playlist/{pid}/tracks?limit=100&index={index}")
        lot = data.get("data", [])
        pistes += [piste_vers_dict(p) for p in lot
                   if p.get("readable", True) and p.get("preview") and p.get("type", "track") == "track"]
        if not data.get("next") or not lot:
            break
        index += len(lot)
    try:
        tmp = fichier.with_suffix(".tmp")
        tmp.write_text(json.dumps({"date": time.time(), "titre": titre, "pistes": pistes},
                                  ensure_ascii=False), encoding="utf-8")
        remplacer_fichier(tmp, fichier)
    except OSError:
        pass
    return titre, pistes


def est_editoriale(pl):
    nom = normaliser(pl.get("user", {}).get("name", ""))
    return any(m in nom.split() for m in ("deezer", "editor", "editrice", "editeur"))


def decennies(texte):
    """Décennies citées : 'années 80', '80s', '1980', '2000' -> {'80', '00'}."""
    trouve = set()
    for m in re.finditer(r"\b(?:19|20)?(\d)0s?\b", normaliser(texte)):
        if len(m.group(0).rstrip("s")) in (2, 4):
            trouve.add(m.group(1) + "0")
    return trouve


def titre_colle_au_theme(titre, theme):
    """Le nom de la playlist contient tous les mots du thème (pluriels et '80s' tolérés)
    et ne cite pas d'autre décennie que celles du thème."""
    mots_titre = [m.rstrip("s") for m in normaliser(titre).split()]
    for mot in normaliser(theme).split():
        if len(mot) < 2 or mot in MOTS_VIDES:
            continue
        if not any(t.startswith(mot.rstrip("s")) for t in mots_titre):
            return False
    d_theme = decennies(theme)
    return not d_theme or decennies(titre) <= d_theme


MOTS_VIDES = {"de", "des", "du", "la", "le", "les", "et", "en", "the", "of", "and", "a"}


def paliers(nb):
    return sorted({n for n in PALIERS_PLAYLISTS if n < nb} | {min(nb, PALIERS_PLAYLISTS[-1])} - {0})


def dedoublonner(pistes):
    uniques = {}
    for p in pistes:
        k = cle_titre(p["artiste"], p["titre"])
        if k not in uniques or p["rank"] > uniques[k]["rank"]:
            uniques[k] = dict(p, cle=k)
    return list(uniques.values())


def candidats(pool, bloques, top, max_artiste, besoin=None):
    """Filtre de popularité, historique, tirage au sort, limite par artiste. Avec `besoin` : si la limite ne laisse
    pas assez de titres, ceux en trop restent à la fin, en remplaçants de dernier recours (voir diversifier_artistes).
    L'ordre reste celui du tirage : c'est l'ordre final des extraits qui sépare deux titres du même artiste."""
    tri = sorted(pool, key=lambda p: p["rank"], reverse=True)
    garde = tri[:max(1, math.ceil(len(tri) * top / 100))] if tri else []
    dispo = [p for p in garde if p["cle"] not in bloques]
    random.shuffle(dispo)
    return diversifier_artistes(dispo, max_artiste, besoin)


# ---------- Rester dans le thème : langue / pays ----------
# « chanson française » : jamais de titres en anglais pour compléter, même si les playlists n'en ont pas assez.
# 1) les playlists dont le nom cite une autre langue (« Pop française ET anglaise ») sont écartées ;
# 2) chaque titre est vérifié : langue du titre, sinon pays de l'artiste (MusicBrainz), sinon il doit
#    apparaître dans au moins deux playlists du thème (ou une playlist éditoriale Deezer).

GROUPES_LANGUE = {
    "fr": {"prefixes": ("francai", "francopho", "french", "france"), "mots": ("fr", "vf")},
    "en": {"prefixes": ("anglais", "anglopho", "english", "britanni", "british", "americai", "american",
                        "irlandai", "irish", "australi"), "mots": ("uk", "us", "usa", "brit")},
    "es": {"prefixes": ("espagnol", "spanish", "hispan", "latino", "espana"), "mots": ()},
    "it": {"prefixes": ("italie", "italian", "italia"), "mots": ()},
    "de": {"prefixes": ("allemand", "german", "deutsch"), "mots": ()},
    "pt": {"prefixes": ("portugai", "portugues", "bresil", "brasil", "brazil", "bossa"), "mots": ()},
    "kr": {"prefixes": ("coreen", "korean"), "mots": ("kpop",), "paires": (("k", "pop"),)},
    "jp": {"prefixes": ("japonai", "japanese"), "mots": ("jpop",), "paires": (("j", "pop"),)},
    "ar": {"prefixes": ("arabe", "arabic"), "mots": ()},
}
NOMS_LANGUES = {"fr": "français", "en": "anglais", "es": "espagnol", "it": "italien", "de": "allemand",
                "pt": "portugais", "kr": "coréen", "jp": "japonais", "ar": "arabe", "zh": "chinois",
                "ru": "russe", "el": "grec", "th": "thaï", "he": "hébreu"}
MOTS_GENERIQUES = {"chanson", "chansons", "musique", "musiques", "music", "hits", "hit", "tubes", "tube", "titres",
                   "songs", "song", "playlist", "best", "top", "meilleures", "meilleurs", "classiques",
                   "incontournables", "variete", "varietes", "essentials", "essentiels"}


def langues_citees(texte):
    """Langues ou pays cités : « pop anglaise » -> {'en'} ; « Rap FR & US » -> {'fr', 'en'}."""
    mots = normaliser(texte).split()
    trouve = set()
    for code, g in GROUPES_LANGUE.items():
        if any(m in g["mots"] or (len(m) >= 4 and m.startswith(g["prefixes"])) for m in mots):
            trouve.add(code)
        if any((a, b) in g.get("paires", ()) for a, b in zip(mots, mots[1:])):
            trouve.add(code)
    return trouve


# mots fréquents et propres à une langue (les mots partagés, comme « la » ou « me », sont laissés de côté)
MOTS_LANGUE = {
    "fr": set("""le les une des du et est je il elle nous vous ils elles mon mes ton tes ses moi toi lui pas ne plus
        qui quoi dans sur pour avec sans sous chez au aux ce cette ces mais ou quand tout tous toute rien jamais toujours
        encore amour coeur vie nuit jour monde homme femme fille garcon reve ciel soleil mer belle beau petit petite
        mieux bien chanson danse danser aimer aime aimes sais veux peux faut fait vais suis sommes etes sont ai avons
        ont etre avoir merci adieu bonjour ici enfants papa maman pourquoi comment notre votre leur demain hier vivre
        mourir partir revenir pense ensemble seul seule autre autres vers deja maison""".split()),
    "en": set("""the and is are was were be been you he she we they my your his our their him them this that these
        those what when where why how who not yes dont cant wont aint love heart life night day time world man woman
        girl boy baby dream sky sun beautiful little big good bad song want need know like feel make take give get go
        come say see look think tell call stay leave let just only never ever always still every everything nothing
        something more way home away back down up out over into from with without of on at by for to tonight tomorrow
        yesterday forever together alone again sweet look boys cry run high low live summer one""".split()),
    "es": set("""el los las y que por con para mi su como pero mas muy amor corazon vida noche dia tiempo mundo quiero
        puedo tengo eres soy estoy esta donde cuando porque sin bailar besame te quiero""".split()),
    "it": set("""il lo gli di che non per con sono sei amore cuore vita notte giorno tempo mondo voglio io lei noi voi
        quando perche senza sempre ancora piu bella ciao""".split()),
    "de": set("""der die das ein eine und ist ich du er wir ihr nicht mit fur auf im zu von liebe herz leben nacht tag
        zeit welt mein dein wenn warum ohne immer noch""".split()),
    "pt": set("""os um uma nao meu minha voce eu ele ela nos coracao vida noite dia tempo mundo quero sou estou
        quando porque sem sempre saudade""".split()),
}
_PARTAGES = {m for k, v in MOTS_LANGUE.items() for m in v
             if any(m in w for k2, w in MOTS_LANGUE.items() if k2 != k)}
for _code in MOTS_LANGUE:            # un mot présent dans deux listes ne prouve rien
    MOTS_LANGUE[_code] -= _PARTAGES
ACCENTS = {"fr": "èêëçùûôîïœ", "es": "ñáíóú¿¡", "it": "ìò", "pt": "ãõ", "de": "äöüß"}
ACCENTS_FAIBLES = {"fr": "éà"}       # aussi en espagnol, italien, portugais : un indice seulement
CONTRACTIONS = {"fr": re.compile(r"\b(?:j|l|d|qu|c|n|m|t|s)'\w", re.I),
                "en": re.compile(r"\w'(?:s|t|m|re|ll|ve|d)\b|\bi'm\b|\bain't\b", re.I)}
LANGUES_TITRE = {"fr", "en", "es", "it", "de", "pt"}      # langues reconnaissables au titre


def langue_titre(titre):
    """Langue d'un titre si elle est claire, sinon None (« Imagine », « Hallelujah », « Mamma Mia »)."""
    brut = re.sub(r"\s*[\(\[].*?[\)\]]", " ", titre or "").replace("’", "'").lower()
    brut = re.split(r"\s+(?:feat\.?|ft\.?)\s+|\s+-\s+", brut)[0]
    scores = Counter()
    # Alphabetes non latins : ils sont plus fiables qu'un mot isolé dans un titre.
    scripts = {
        "kr": lambda s: any("\uac00" <= c <= "\ud7a3" for c in s),
        "jp": lambda s: any("\u3040" <= c <= "\u30ff" for c in s),
        "zh": lambda s: any("\u4e00" <= c <= "\u9fff" for c in s),
        "ar": lambda s: any("\u0600" <= c <= "\u06ff" for c in s),
        "he": lambda s: any("\u0590" <= c <= "\u05ff" for c in s),
        "th": lambda s: any("\u0e00" <= c <= "\u0e7f" for c in s),
        "ru": lambda s: any("\u0400" <= c <= "\u052f" for c in s),
        "el": lambda s: any("\u0370" <= c <= "\u03ff" for c in s),
    }
    for code, detecter in scripts.items():
        if detecter(brut):
            scores[code] += 4
    if scores:
        return scores.most_common(1)[0][0]
    for code, signes in ACCENTS.items():
        if any(ch in brut for ch in signes):
            scores[code] += 2
    for code, signes in ACCENTS_FAIBLES.items():
        if any(ch in brut for ch in signes):
            scores[code] += 1
    for code, motif in CONTRACTIONS.items():
        if motif.search(brut):
            scores[code] += 2
    for mot in normaliser(brut).split():
        for code, mots in MOTS_LANGUE.items():
            if mot in mots:
                scores[code] += 1
    if not scores:
        return None
    (premier, s1), *reste = scores.most_common()
    return premier if s1 >= 1 and (not reste or s1 > reste[0][1]) else None


# pays (code ISO de MusicBrainz) -> langues probables de ses artistes ; ailleurs : surtout l'anglais
LANGUES_PAYS = {"FR": {"fr"}, "BE": {"fr"}, "LU": {"fr"}, "MC": {"fr"}, "CH": {"fr", "de", "it"},
                "CA": {"fr", "en"}, "GB": {"en"}, "US": {"en"}, "IE": {"en"}, "AU": {"en"}, "NZ": {"en"},
                "ES": {"es"}, "IT": {"it"}, "SM": {"it"}, "DE": {"de"}, "AT": {"de"}, "PT": {"pt"}, "BR": {"pt"},
                "KR": {"kr"}, "JP": {"jp"}, "MA": {"ar", "fr"}, "DZ": {"ar", "fr"}, "TN": {"ar", "fr"},
                "SN": {"fr"}, "CI": {"fr"}, "CM": {"fr"}, "CD": {"fr"}, "HT": {"fr"},
                "CN": {"zh"}, "TW": {"zh"}, "RU": {"ru"}, "UA": {"ru"}, "BY": {"ru"}, "GR": {"el"},
                "TH": {"th"}, "IL": {"he"}}
for _p in ("MX", "AR", "CO", "CL", "PE", "VE", "CU", "PR", "DO", "UY", "EC", "BO", "PA", "CR", "GT", "HN", "SV",
           "NI", "PY"):
    LANGUES_PAYS[_p] = {"es"}
for _p in ("EG", "LB", "SA", "AE", "IQ", "SY", "JO"):
    LANGUES_PAYS[_p] = {"ar"}

MB_API = "https://musicbrainz.org/ws/2/artist/"
# MusicBrainz demande que chaque application se présente (nom, version, contact) : mettez l'adresse de votre
# dépôt ou de votre site à la place de CONTACT si vous publiez le programme
APPLI, CONTACT = "BlindTestEntreAmis/1.0", "https://github.com"
MB_UA = {"User-Agent": f"{APPLI} ( {CONTACT} )", "Accept": "application/json"}
FICHIER_PAYS = DOSSIER_CACHE / "pays_artistes.json"
PAYS_MAX = 200           # vérifications MusicBrainz par fabrication (une par seconde ; mémorisées ensuite)


class PaysArtistes:
    """Pays d'un artiste d'après MusicBrainz, gardé en mémoire d'une fois sur l'autre (cache/pays_artistes.json)."""

    def __init__(self):
        try:
            self.connus = json.loads(FICHIER_PAYS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.connus = {}
        self.nouveaux, self.dernier = 0, 0.0

    def connu(self, nom):
        return normaliser(nom) in self.connus

    def __call__(self, nom):
        cle = normaliser(nom)
        if cle not in self.connus:
            pays = self._chercher(nom, cle)
            if pays is None:                       # MusicBrainz injoignable : on réessaiera une autre fois
                return None
            self.connus[cle] = pays
            self.nouveaux += 1
        return self.connus[cle] or None

    def _chercher(self, nom, cle):
        q = urllib.parse.quote('artist:"' + nom.replace('"', "") + '"')
        for _ in range(3):
            verifier_annulation()
            pause = 1.1 - (time.monotonic() - self.dernier)
            if pause > 0:
                time.sleep(pause)
            self.dernier = time.monotonic()
            try:
                req = urllib.request.Request(f"{MB_API}?query={q}&fmt=json&limit=6", headers=MB_UA)
                with urllib.request.urlopen(req, timeout=15) as r:
                    artistes = json.load(r).get("artists", [])
                break
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503):
                    return None
                time.sleep(2)
            except (OSError, ValueError):
                time.sleep(2)
        else:
            return None
        exacts = [a for a in artistes if a.get("score", 0) >= 90
                  and (normaliser(a.get("name", "")) == cle
                       or any(normaliser(x.get("name", "")) == cle for x in a.get("aliases") or []))]
        pays = {a.get("country") or ((a.get("area") or {}).get("iso-3166-1-codes") or [None])[0]
                for a in exacts[:3]} - {None, "XW", "XE"}
        return pays.pop() if len(pays) == 1 else ""      # homonymes de pays différents : on ne tranche pas

    def enregistrer(self):
        if self.nouveaux:
            DOSSIER_CACHE.mkdir(exist_ok=True)
            tmp = FICHIER_PAYS.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.connus, ensure_ascii=False, indent=0), encoding="utf-8")
            remplacer_fichier(tmp, FICHIER_PAYS)
            self.nouveaux = 0


class FiltreTheme:
    """Garde seulement les titres dans la langue du thème. Les décisions sont gardées d'une étape à l'autre."""

    def __init__(self, langues):
        self.langues = langues
        self.par_titre = langues <= LANGUES_TITRE        # K-pop : titres souvent en anglais, seul le pays compte
        self.pays = PaysArtistes()
        self.decisions = {}                               # clé du titre -> (gardé ?, raison)
        self.verifies = 0
        self.echecs = 0                                   # MusicBrainz injoignable : on arrête de le solliciter

    def choisir(self, pool, choix, presence, fiables, objectif):
        """Parcourt les titres tirés au sort (dans l'ordre) et garde ceux du thème jusqu'à en avoir `objectif` :
        on ne vérifie sur MusicBrainz que les artistes vraiment nécessaires."""
        langue_artiste = {}                       # langue déjà claire d'après d'autres titres de l'artiste
        if self.par_titre:
            for x in pool:
                lt = langue_titre(x["titre"])
                if lt:
                    langue_artiste.setdefault(normaliser(x["artiste"]), set()).add(lt)
        gardes = []
        for x in choix:
            if len(gardes) >= objectif:
                break
            if x["cle"] not in self.decisions:
                self._decider(x, langue_artiste, presence, fiables)
            if self.decisions[x["cle"]][0]:
                gardes.append(x)
        self.pays.enregistrer()
        return gardes

    def _decider(self, x, langue_artiste, presence, fiables):
        k, artiste = x["cle"], x["artiste"]
        lt = langue_titre(x["titre"]) if self.par_titre else None
        if lt:
            self.decisions[k] = (lt in self.langues, f"titre en {NOMS_LANGUES.get(lt, lt)}")
            return
        vues = langue_artiste.get(normaliser(artiste), set())
        if len(vues) == 1 and not self.pays.connu(artiste):
            lg = next(iter(vues))
            self.decisions[k] = (lg in self.langues, f"artiste qui chante en {NOMS_LANGUES.get(lg, lg)}")
            return
        if not self.pays.connu(artiste) and self.verifies < PAYS_MAX and self.echecs < 3:
            if not self.verifies:
                afficher("  Vérification de la langue des artistes sur MusicBrainz (une par seconde, "
                         "mémorisée ensuite)...")
            self.verifies += 1
            if self.verifies % 25 == 0:
                afficher(f"    {self.verifies} artistes vérifiés")
            if self.pays(artiste) is None and not self.pays.connu(artiste):
                self.echecs += 1
                if self.echecs == 3:
                    afficher("  MusicBrainz ne répond pas : les titres sans langue claire ne sont gardés que "
                             "s'ils sont dans plusieurs playlists du thème.")
            else:
                self.echecs = 0
        pays = self.pays(artiste) if self.pays.connu(artiste) else None
        ls = LANGUES_PAYS.get(pays, {"en"}) if pays else set()
        if ls and (len(ls) == 1 or not ls & self.langues):
            self.decisions[k] = (bool(ls & self.langues), f"artiste du pays {pays}")
        else:                                     # pays bilingue (Canada, Suisse...) ou inconnu : rien de sûr,
            # il faut que plusieurs playlists l'aient
            ok = presence.get(k, 0) >= 2 or k in fiables
            self.decisions[k] = (ok, "présent dans plusieurs playlists du thème" if ok
                                 else "langue incertaine, une seule playlist")

    def ecartes(self, pool):
        return [(p, self.decisions[p["cle"]][1]) for p in pool
                if p["cle"] in self.decisions and not self.decisions[p["cle"]][0]]


def variante_theme(theme):
    """« chanson française » <-> « chansons françaises » : d'autres playlists, plus confidentielles."""
    mots = theme.split()
    pluriel = any(m.lower().endswith(("s", "x")) and len(m) > 3 for m in mots)
    autres = [(m[:-1] if pluriel and m.lower().endswith("s") and len(m) > 3
               else m + "s" if not pluriel and len(m) > 3 and not m.isdigit() and normaliser(m) not in MOTS_VIDES
               else m) for m in mots]
    v = " ".join(autres)
    return v if v.lower() != theme.lower() else None


def colle_au_theme(titre, theme, langues, exiger_langue=True):
    """Avec une langue dans le thème, le nom de la playlist doit la citer (et aucune autre) ; les mots
    génériques (« chanson », « tubes »...) ne sont pas exigés : « Variété française » colle à « chanson française ».
    Playlist éditoriale Deezer : citer la langue n'est pas obligatoire (« Rap Hits » pour « rap français »)."""
    if not langues:
        return titre_colle_au_theme(titre, theme)
    citees = langues_citees(titre)
    if citees - langues or (exiger_langue and not citees & langues):
        return False
    mots_titre = [m.rstrip("s") for m in normaliser(titre).split()]
    for mot in normaliser(theme).split():
        if len(mot) < 2 or mot in MOTS_VIDES or mot in MOTS_GENERIQUES or langues_citees(mot):
            continue
        if not any(t.startswith(mot.rstrip("s")) for t in mots_titre):
            return False
    d_theme = decennies(theme)
    return not d_theme or decennies(titre) <= d_theme


def playlists_pour_theme(theme, langues=frozenset()):
    """Renvoie (éditoriales Deezer, autres playlists dont le nom colle au thème, autres, écartées).
    Recherche large (thème et sa variante, 200 résultats chacun) pour trouver aussi des playlists confidentielles."""
    vus, resultats = set(), []
    for q in filter(None, (theme, variante_theme(theme))):
        for index in (0, 100):
            for p in api(f"/search/playlist?limit=100&index={index}&q=" + urllib.parse.quote(q)).get("data", []):
                if p["id"] not in vus:
                    vus.add(p["id"])
                    resultats.append(p)
    resultats = [p for p in resultats if p.get("nb_tracks", 0) >= 15]
    ecartees = []
    if langues:                       # « Pop française et anglaise » pour « pop anglaise » : non
        ecartees = [p for p in resultats if langues_citees(p.get("title", "")) - langues]
        resultats = [p for p in resultats if p not in ecartees]
    editoriales = [p for p in resultats if est_editoriale(p)]
    if langues:                       # « Pop française » ne colle pas à « rap français »
        hors = [p for p in editoriales if not colle_au_theme(p.get("title", ""), theme, langues, False)]
        editoriales = [p for p in editoriales if p not in hors]
        ecartees += [dict(p, _raison="ne correspond pas au thème") for p in hors]
    autres = [p for p in resultats if not est_editoriale(p)]
    proches = [p for p in autres if colle_au_theme(p.get("title", ""), theme, langues)]
    return editoriales, proches, [p for p in autres if p not in proches], ecartees


def source_theme(theme, nombre, bloques, args, notes):
    afficher(f"Recherche de playlists pour « {theme} »...")
    langues = langues_citees(theme)
    exclues = {str(x) for x in (getattr(args, "exclure_playlists", None) or ())}
    editoriales, proches, autres, ecartees = playlists_pour_theme(theme, langues)
    retirees = [p for p in editoriales + proches + autres if str(p["id"]) in exclues]
    editoriales, proches, autres = ([p for p in liste if str(p["id"]) not in exclues]
                                    for liste in (editoriales, proches, autres))
    if not (editoriales or proches or autres):
        raise Erreur(f"Aucune playlist trouvée pour le thème « {theme} ».")
    if langues:
        afficher(f"  Thème en {', '.join(NOMS_LANGUES[l] for l in sorted(langues))} : les titres dans une autre "
                 "langue sont écartés, même s'il en manque.")
        if ecartees:
            afficher(f"  {len(ecartees)} playlists écartées (autre langue, ou autre style), ex. : "
                     + ", ".join(f"« {p['title']} »" for p in ecartees[:3]))
    besoin = math.ceil(nombre * MARGE)
    chargees = {}
    filtre = FiltreTheme(langues) if langues else None

    def charger(pls):
        a_faire = [pl for pl in pls if pl["id"] not in chargees]
        with ThreadPoolExecutor(PARALLELE) as ex:
            for pl, res in zip(a_faire, ex.map(
                    lambda pl: charger_playlist(pl["id"], pl["title"], not args.sans_cache), a_faire)):
                chargees[pl["id"]] = res[1]
                afficher(f"  Playlist : {pl['title']} ({pl['user']['name']}, {len(res[1])} titres)")

    # Ordre d'élargissement, pour rester dans le thème :
    #   1) playlists éditoriales Deezer, par paliers ;
    #   2) mêmes playlists, titres moins populaires (75 %, puis 100 %) ;
    #   3) ajout par paliers de playlists dont le nom correspond au thème (jusqu'à 45, même confidentielles) ;
    #   4) en dernier recours seulement (aucune des précédentes), les autres résultats.
    # Avec une langue dans le thème, chaque titre est vérifié à chaque étape : on n'élargit jamais à d'autres langues.
    tops = [args.top] + [t for t in POPULARITES if t > args.top]
    etapes = []
    base = editoriales[:PALIERS_PLAYLISTS[-1]]
    if base:
        etapes += [(editoriales[:n], args.top) for n in paliers(len(base))]
        etapes += [(base, t) for t in tops[1:]]
    ajout = proches if proches or base else autres
    if ajout is autres and autres:
        notes.append("Aucune playlist ne correspond clairement au thème : résultats de recherche "
                     "utilisés tels quels, vérifiez la fiche réponses.")
    for n in paliers(len(ajout)):
        etapes += [(base + ajout[:n], t) for t in tops]

    choix, utilisees, top, pool = [], [], args.top, []
    for utilisees, top in etapes:
        charger(utilisees)
        pool = dedoublonner([p for pl in utilisees for p in chargees[pl["id"]]])
        if filtre:
            presence, fiables = Counter(), set()
            for pl in utilisees:
                for k in {cle_titre(p["artiste"], p["titre"]) for p in chargees[pl["id"]]}:
                    presence[k] += 1
                    if est_editoriale(pl):
                        fiables.add(k)
        choix = candidats(pool, bloques, top, args.max_artiste)
        if filtre:
            choix = filtre.choisir(pool, choix, presence, fiables, besoin)
        if len(choix) >= besoin:
            break
        afficher(f"  Stock insuffisant : {len(choix)} titres disponibles pour {besoin} nécessaires "
                 f"({len(utilisees)} playlists, {top:g} % les plus populaires).")
    if len(choix) < besoin and pool:
        # dernier recours : plus de titres par artiste (la fiche problemes.txt le signalera s'ils servent)
        complet = candidats(pool, bloques, top, args.max_artiste, besoin)
        if filtre:
            complet = filtre.choisir(pool, complet, presence, fiables, besoin)
        if len(complet) > len(choix):
            choix = complet
    if top != args.top:
        notes.append(f"Filtre de popularité élargi à {top:g} % pour avoir assez de titres.")
    ajoutees = [pl["title"] for pl in utilisees if pl not in editoriales]
    if ajoutees and not editoriales:
        afficher("  Aucune playlist éditoriale Deezer pour ce thème : playlists d'utilisateurs utilisées.")
        notes.append("Aucune playlist éditoriale Deezer pour ce thème : playlists d'utilisateurs utilisées "
                     "(" + ", ".join(ajoutees) + "). Vérifiez la fiche réponses.")
    elif ajoutees:
        notes.append("Playlists non éditoriales ajoutées pour avoir assez de titres : " + ", ".join(ajoutees))
    hors = []
    if filtre:
        tous = dedoublonner([p for pl in utilisees for p in chargees.get(pl["id"], [])])
        hors = filtre.ecartes(tous)
        if hors:
            afficher(f"  {len(hors)} titres écartés car hors de la langue du thème.")
            notes.append(f"{len(hors)} titres écartés car hors de la langue du thème, ex. : "
                         + ", ".join(f"{p['artiste']} - {p['titre']} ({r})" for p, r in hors[:8]))
        if len(choix) < nombre:
            notes.append(f"Seulement {len(choix)} titres du thème trouvés : le blind test sera plus court plutôt "
                         "que de compléter avec d'autres langues.")
    # pour l'aperçu de la page web : playlists utilisées / écartées, titres écartés
    args._details = {
        "langues": [NOMS_LANGUES[l] for l in sorted(langues)],
        "playlists": [{"id": pl["id"], "titre": pl["title"], "auteur": pl.get("user", {}).get("name", ""),
                       "titres": len(chargees.get(pl["id"], [])), "editoriale": est_editoriale(pl)}
                      for pl in utilisees],
        "inutilisees": [{"id": pl["id"], "titre": pl["title"], "auteur": pl.get("user", {}).get("name", ""),
                         "editoriale": est_editoriale(pl)}
                        for pl in (editoriales + proches)[:60] if pl not in utilisees],
        "retirees": [{"id": pl["id"], "titre": pl["title"]} for pl in retirees],
        "ecartees": [{"id": pl["id"], "titre": pl["title"], "raison": pl.get("_raison", "cite une autre langue")}
                     for pl in ecartees[:30]],
        "hors_theme": [{"artiste": p["artiste"], "titre": p["titre"], "raison": r} for p, r in hors[:150]],
    }
    desc = f"thème « {theme} » ({len(utilisees)} playlists : " + ", ".join(pl["title"] for pl in utilisees) + ")"
    return choix, desc


def source_favoris(nombre, bloques, args, notes):
    """Favoris du compte Deezer : les titres eux-mêmes (extrait déjà connu), tirés au sort parmi tous les favoris,
    avec l'historique et la limite par artiste des playlists. Avant, seuls les plus récents étaient lus, puis
    recherchés à nouveau par leur nom (parfois une autre version), et les titres déjà joués revenaient.
    Pas de filtre de popularité : ce sont vos titres. Les titres joués récemment ne servent qu'en dernier recours."""
    afficher("Lecture des favoris Deezer...")
    pistes = [piste_vers_dict(p) for p in deezer_lire_favoris(500)
              if isinstance(p, dict) and p.get("preview") and p.get("readable", True) and p.get("artist")
              and p.get("title")]
    if not pistes:
        raise Erreur("Aucun titre favori écoutable sur Deezer.")
    pool = dedoublonner(pistes)
    afficher(f"  Favoris : {len(pool)} titres")
    besoin = math.ceil(nombre * MARGE)
    neufs = [p for p in pool if p["cle"] not in bloques]
    deja = [p for p in pool if p["cle"] in bloques]
    random.shuffle(neufs)
    random.shuffle(deja)
    if getattr(args, "sans_repetition", False):
        deja = []
    choix = diversifier_artistes(neufs + deja, args.max_artiste, besoin)
    utilises = sum(1 for p in choix[:nombre] if p["cle"] in bloques)
    if utilises:
        notes.append(f"{utilises} titres favoris déjà utilisés lors des derniers lancements ont été repris, faute "
                     "d'assez de favoris nouveaux.")
    return choix, f"favoris Deezer ({len(pool)} titres)"


def source_playlist(lien, nombre, bloques, args, notes, compte=False):
    pid = id_playlist(lien)
    afficher(f"Lecture de la playlist {pid}...")
    titre, pistes = charger_playlist(pid, cache=not args.sans_cache,
                                     lire=deezer_api_utilisateur if compte else api)
    afficher(f"  Playlist : {titre} ({len(pistes)} titres)")
    if not pistes:
        raise Erreur("Cette playlist ne contient aucun titre écoutable.")
    pool = dedoublonner(pistes)
    besoin = math.ceil(nombre * MARGE)
    for top in [args.top] + [t for t in POPULARITES if t > args.top]:
        choix = candidats(pool, bloques, top, args.max_artiste)
        if len(choix) >= besoin:
            break
        afficher(f"  Stock insuffisant : {len(choix)} titres disponibles pour {besoin} nécessaires "
                 f"({top:g} % les plus populaires).")
    else:
        # playlist peu variée (un seul artiste, un album) : plus de titres par artiste plutôt qu'un blind test court
        choix = candidats(pool, bloques, top, args.max_artiste, besoin)
    if top != args.top:
        notes.append(f"Filtre de popularité élargi à {top:g} % pour avoir assez de titres.")
    return choix, f"playlist « {titre} » ({pid})"


def lire_liste(chemin):
    brut = Path(chemin).read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            texte = brut.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        texte = brut.decode("latin-1")
    return [l.strip() for l in texte.splitlines() if l.strip() and not l.strip().startswith("#")]


def chercher_titre(ligne, indice=None):
    """Mode liste : meilleur résultat Deezer pour « Artiste - Titre », ou pour un titre seul (`indice` : un nom
    d'artiste probable, la chaîne d'une vidéo YouTube). Le résultat porte « correspondance » :
      exacte    artiste et titre retrouvés (aussi dans un autre alphabet : « Kino » = « Кино ») ;
      artiste   bon artiste, autre titre (faute de frappe dans la liste ?) : on affichera le titre trouvé ;
      reprise   même titre, autre artiste (reprise, nom mal orthographié) : on affichera l'artiste trouvé ;
      ecriture  artiste et titre écrits dans un alphabet qu'on ne sait pas comparer (chinois, japonais, arabe...),
                trouvés par la recherche stricte de Deezer (champs artiste ET titre) ;
      titre     ligne sans artiste : même titre.
    Jamais un morceau sans rapport : avant, faute de mieux, le premier résultat de la recherche était gardé (« Rik
    Astley - Never Gonna Give You Up » jouait « DJ Parodie - Rickrolled (Parody Mix) »)."""
    if " - " in ligne:
        artiste, titre = [s.strip() for s in ligne.split(" - ", 1)]
        requetes = [(f'artist:"{artiste}" track:"{titre}"', True), (f"{artiste} {titre}", False)]
    else:
        artiste, titre = (indice or "").strip() or None, ligne.strip()
        requetes = ([(f"{artiste} {titre}", False)] if artiste else []) + [(titre, False)]
    lisible = ecriture_comparable(artiste or "") and ecriture_comparable(titre)
    mots_titre = f" {normaliser(translitterer(titre))} "
    rangs = {"exacte": 2, "ecriture": 1, "artiste": 0}
    meilleur = secours = None
    for q, stricte in requetes:
        bons = []
        for p in api("/search?q=" + urllib.parse.quote(q)).get("data", []):
            if not p.get("preview") or not p.get("readable", True) or not p.get("artist"):
                continue
            d = piste_vers_dict(p)
            meme_titre = titre_equivalent(d["titre"], titre)
            autre_ecriture = stricte and lisible and not ecriture_comparable(d["titre"])
            if artiste and meme_artiste(artiste, d["artiste"]):
                bons.append(dict(d, correspondance="exacte" if meme_titre
                                 else "ecriture" if autre_ecriture else "artiste"))
            elif secours is None and meme_titre:
                secours = dict(d, correspondance="reprise" if artiste else "titre")
            elif secours is None and autre_ecriture and not ecriture_comparable(d["artiste"]):
                secours = dict(d, correspondance="ecriture")
        if bons:
            # titre exact d'abord (évite remix / feat.), puis même titre hors version, puis titre contenu
            # (« Ue O Muite Arukou (Sukiyaki) » pour « Sukiyaki »), puis popularité
            b = max(bons, key=lambda d: (normaliser(d["titre"]) == normaliser(titre), rangs[d["correspondance"]],
                                         mots_titre in f" {normaliser(translitterer(d['titre']))} ", d["rank"]))
            if b["correspondance"] != "artiste":
                return b
            meilleur = meilleur or b
    # même artiste mais autre titre plutôt qu'une reprise du même titre : « Kyu Sakamoto - Sukiyaki » ne doit pas
    # devenir la version anglaise de A Taste of Honey
    return meilleur or secours


def source_liste(chemin, nombre, bloques, args, notes):
    chemin = Path(str(chemin).strip().strip('"'))
    if not chemin.is_absolute():
        chemin = BASE / chemin
    if not chemin.exists():
        raise Erreur(f"Fichier liste introuvable : {chemin}")
    lignes = lire_liste(chemin)
    if not lignes:
        raise Erreur(f"Le fichier {chemin.name} ne contient aucun titre.")
    return source_lignes(lignes, f"liste « {chemin.name} »", nombre, bloques, args, notes)


EXTENSIONS_AUDIO = {".aac", ".aiff", ".alac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".wma"}
CHAMPS_TAG_AUDIO = {
    "title", "artist", "album_artist", "performer", "album", "genre", "date", "originaldate", "year",
    "composer", "work", "movie", "film", "tv_show", "tvshow", "series", "show", "grouping", "subtitle",
    "movement", "movementname", "composition", "conductor", "orchestra", "ensemble",
    "comment", "description", "language", "country", "artist_country", "track", "disc", "publisher",
}


def lire_metadonnees_audio(fichier):
    """Lit les étiquettes textuelles prises en charge par ffprobe."""
    if not OUTILS.get("ffprobe"):
        verifier_outils()
    r = executer(
        [OUTILS["ffprobe"], "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json",
         str(fichier)], 60, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        detail = (r.stderr.strip().splitlines() or ["erreur ffprobe inconnue"])[-1]
        raise Erreur(f"lecture des métadonnées impossible ({detail})")
    try:
        donnees = json.loads(r.stdout)
    except ValueError as e:
        raise Erreur(f"métadonnées illisibles ({e})")

    tags = {}
    flux = donnees.get("streams", [])
    for bloc in flux + [donnees.get("format", {})]:
        for cle, valeur in (bloc.get("tags") or {}).items():
            nom = re.sub(r"[^a-z0-9]+", "_", sans_accents(str(cle)).lower()).strip("_")
            if nom.startswith("txxx_"):
                nom = nom[5:]
            texte = str(valeur).strip()
            if nom in CHAMPS_TAG_AUDIO and texte:
                tags[nom] = texte[:500]
    return tags


def valeur_tag_audio(tags, *noms):
    return next((tags[n].strip() for n in noms if tags.get(n, "").strip()), None)


def oeuvre_tag_audio(tags, titre, album):
    oeuvre = valeur_tag_audio(tags, "work", "composition", "grouping",
                              "movie", "film", "tv_show", "tvshow", "series", "show", "grouping")
    if oeuvre:
        return oeuvre
    mouvement = valeur_tag_audio(tags, "movement", "movementname", "subtitle")
    if mouvement:
        oeuvre = titre
        if oeuvre and mouvement and mouvement.lower() not in oeuvre.lower():
            oeuvre = mouvement
        return oeuvre
    for texte in (tags.get("title"), album, titre):
        oeuvre = oeuvre_citee(texte or "")
        if oeuvre:
            return oeuvre
    genre = valeur_tag_audio(tags, "genre") or ""
    if album and tags.get("composer") and re.search(r"\b(classical|classique|baroque|romantic|romantique)\b",
                                                    f"{genre} {album}", re.I):
        return nettoyer_oeuvre(album) or album
    if album and (PREUVES_BO.search(album) or PREUVES_BO.search(genre)):
        return nettoyer_oeuvre(album)
    return None


BRUIT_TITRE = re.compile(r"\s*[\(\[][^\)\]]*\b(official|officiel(le)?|video|vid[ée]o|clip|audio|lyrics?|paroles|"
                         r"visuali[sz]er|hd|hq|4k|remaster\w*|lyric video|music video)\b[^\)\]]*[\)\]]", re.I)
SUFFIXE_VIDEO = re.compile(r"\s+[-–—|]\s*(official( music)? video|official audio|official|clip officiel|audio officiel|"
                           r"lyrics?|paroles|visuali[sz]er|hd|hq|4k)\b.*$", re.I)


def titre_de_video(titre):
    """Vrai pour un titre de vidéo téléchargée (« Eminem - Stan (Lyrics) ft. Dido », « X | Y | Chaîne »)
    plutôt qu'un vrai titre de chanson."""
    return bool(titre) and (" - " in titre or " | " in titre or bool(BRUIT_TITRE.search(titre))
                            or bool(SUFFIXE_VIDEO.search(titre)))


SEPARATEUR_NOM = re.compile(r"\s+[-–—]\s+")            # « Artiste - Titre », « Artiste – Titre »


def nettoyer_titre_local(titre, artiste=""):
    """« Eminem - Stan (Lyrics) ft. Dido » -> « Stan » : titres de fichiers téléchargés (YouTube...),
    qui se repéreraient au milieu de titres propres."""
    t = (titre or "").strip()
    a = normaliser(artiste)
    if " | " in t:
        t = t.split(" | ", 1)[0]
    if a and SEPARATEUR_NOM.search(t):
        tete, reste = (x.strip() for x in SEPARATEUR_NOM.split(t, 1))
        if normaliser(tete) == a:
            t = reste
        elif a and normaliser(reste).startswith(a):     # « Shut Up And Raise Your Glass - Moulin Rouge! (...) »
            t = tete
    t = BRUIT_TITRE.sub("", t)
    t = SUFFIXE_VIDEO.sub("", t)
    t = re.sub(r"\s*[\(\[]\s*(feat\.?|ft\.?|featuring)\b[^\)\]]*[\)\]]", "", t, flags=re.I)
    t = re.sub(r"\s+(feat\.?|ft\.?|featuring)\s+.*$", "", t, flags=re.I)
    t = re.sub(r'^"(.+)"\s+from\s+.*$', r"\1", t, flags=re.I)  # « "It's Quiet Uptown" from HAMILTON »
    return t.strip(" -|\t\"") or (titre or "").strip()


def source_audio_locale(chemin, nombre, bloques, args, notes):
    dossier = Path(str(chemin).strip().strip('"'))
    if not dossier.is_absolute():
        dossier = BASE / dossier
    if not dossier.is_dir():
        raise Erreur(f"Dossier audio introuvable : {dossier}")

    fichiers = sorted((f for f in dossier.iterdir()
                       if f.is_file() and f.suffix.lower() in EXTENSIONS_AUDIO),
                      key=lambda f: f.name.casefold())
    if not fichiers:
        raise Erreur(f"Aucun fichier audio pris en charge dans {dossier}.")

    choix, vus = [], set()
    for fichier in fichiers:
        nom = fichier.stem.strip()
        try:
            tags = lire_metadonnees_audio(fichier)
        except Erreur as e:
            tags = {}
            notes.append(f"Métadonnées non lues pour {fichier.name} : {e} ; nom du fichier utilisé.")
        # « 01 - Titre », « 01 - Artiste - Titre » : le numéro de piste n'est ni l'artiste ni une partie du titre
        # (avant, « 01 - Titre » sans étiquettes donnait la réponse « Artiste inconnu - 01 - Titre »)
        parties = SEPARATEUR_NOM.split(nom, 1)
        if len(parties) == 2 and re.fullmatch(r"[\d\s.]+", parties[0]) and parties[1].strip():
            nom = parties[1].strip()
        nom_valide = bool(SEPARATEUR_NOM.search(nom))
        if nom_valide:
            artiste_fichier, titre_fichier = (part.strip() for part in SEPARATEUR_NOM.split(nom, 1))
        else:
            artiste_fichier, titre_fichier = "Artiste inconnu", nom
        tag_artiste = valeur_tag_audio(tags, "artist", "album_artist", "performer")
        tag_titre = valeur_tag_audio(tags, "title")
        if tag_artiste and tag_titre and not titre_de_video(tag_titre):
            artiste, titre = tag_artiste, tag_titre            # étiquettes propres
        elif nom_valide:
            # étiquettes d'une vidéo téléchargée (titre « Eminem - Stan (Lyrics) », artiste = la chaîne
            # « 7clouds ») : le nom « Artiste - Titre » choisi pour le fichier fait foi
            artiste, titre = artiste_fichier, titre_fichier
        else:
            artiste, titre = tag_artiste or artiste_fichier, tag_titre or titre_fichier
        titre = nettoyer_titre_local(titre, artiste)
        if not artiste or not titre:
            notes.append(f"Nom de fichier ignoré (format attendu « Artiste - Titre ») : {fichier.name}")
            continue
        album = valeur_tag_audio(tags, "album")
        oeuvre = oeuvre_tag_audio(tags, titre, album)
        date = valeur_tag_audio(tags, "originaldate", "original_date", "year", "date")
        annee_match = re.search(r"(?<!\d)(?:18|19|20|21)\d{2}(?!\d)", date or "")
        annee = int(annee_match.group(0)) if annee_match else None
        reponse = f"{artiste} - {titre}"
        cle = cle_titre(artiste, titre)
        if cle in vus:
            notes.append(f"Fichier en double ignoré : {fichier.name}")
            continue
        vus.add(cle)
        if cle in bloques and getattr(args, "sans_repetition", False):
            continue
        if cle in bloques:
            notes.append(f"Déjà utilisé lors d'un des derniers lancements (gardé) : {reponse}")
        candidat = {"artiste": artiste, "titre": titre, "rank": 0, "cle": cle,
                    "reponse": reponse, "fichier_audio": str(fichier), "audio_local": True,
                    "audio_tags": tags}
        if album:
            candidat["album"] = album
        if tags.get("genre"):
            candidat["genre"] = tags["genre"]
        if annee:
            candidat["annee"] = annee
        if tags.get("composer"):
            candidat["composer"] = tags["composer"]
            candidat["compositeur"] = tags["composer"]
        if tags.get("language"):
            candidat["langue"] = tags["language"]
        if tags.get("artist_country") or tags.get("country"):
            candidat["pays"] = tags.get("artist_country") or tags.get("country")
        if oeuvre:
            candidat["oeuvre"] = oeuvre
            candidat["titre_court"] = titre_sans_oeuvre(titre, oeuvre)
            # sans étiquette « performer » : l'artiste du fichier, sauf troupe, distribution, compositeur ou artiste
            # inconnu, comme pour Deezer (identifier_oeuvre). Avant, la carte réponse n'avait pas d'interprète
            interprete = valeur_tag_audio(tags, "performer")
            compositeur = valeur_tag_audio(tags, "composer", "compositor")
            if not compositeur and est_compositeur(artiste, tags):
                compositeur = artiste
            if compositeur:
                candidat["compositeur"] = compositeur
                candidat["composer"] = compositeur
            if (not interprete and artiste != "Artiste inconnu" and not est_collectif(artiste, oeuvre)
                    and not est_compositeur(artiste, tags)):
                interprete = artiste
            candidat["interprete"] = interprete
        choix.append(candidat)

    if not choix:
        raise Erreur(f"Aucun fichier audio avec un nom exploitable dans {dossier}.")
    if getattr(args, "melanger", False):
        random.shuffle(choix)
    # tous les fichiers restent : ceux au-delà de la limite par artiste servent de remplaçants, puis de fausses
    # propositions (avant, un dossier d'un seul artiste donnait UNE question : 2 titres gardés, dont 3 en réserve...)
    choix = diversifier_artistes(choix, getattr(args, "max_artiste", 2), math.inf)
    return choix, f"dossier audio « {dossier.name} »"


def diversifier_artistes(choix, max_artiste, besoin=None):
    """Même règle pour toutes les sources : au plus `max_artiste` titres par artiste principal, dans l'ordre donné
    (une liste non mélangée garde son ordre). Les titres en trop ne sont gardés, à la fin, que si la limite ne laisse
    pas `besoin` titres : d'abord le 3e titre de chaque artiste, puis le 4e... La limite ne monte donc que si la source
    n'est pas assez variée (dossier d'un seul artiste, album), et seulement d'autant qu'il faut : la fiche
    problemes.txt le signale (noter_limite_artistes). `besoin` infini (listes, dossiers locaux) : tous les titres
    restent disponibles, comme remplaçants ou fausses propositions."""
    max_artiste = max(1, int(max_artiste or 1))
    gardes, reserve, compte = [], [], Counter()
    for c in choix:
        a = cle_artiste(c.get("artiste") or "")
        compte[a] += 1
        if compte[a] <= max_artiste:
            gardes.append(c)
        else:
            reserve.append((compte[a], len(reserve), c))
    if besoin is not None and len(gardes) < besoin:
        gardes += [c for _, _, c in sorted(reserve, key=lambda x: x[:2])]
    return gardes


def noter_limite_artistes(choisis, max_artiste, notes):
    """Signale les artistes au-delà de la limite (source trop peu variée pour le nombre d'extraits demandé)."""
    compte, noms = Counter(), {}
    for c in choisis:
        a = cle_artiste(c.get("artiste") or "")
        compte[a] += 1
        noms.setdefault(a, c.get("artiste") or "?")
    trop = sorted(((n, noms[a]) for a, n in compte.items() if n > max_artiste), key=lambda x: (-x[0], x[1]))
    if not trop:
        return
    msg = (f"Limite de {max_artiste} titres par artiste dépassée, faute de titres assez variés dans la source : "
           + ", ".join(f"{nom} ({n} titres)" for n, nom in trop) + ".")
    if msg not in notes:
        afficher("  " + msg)
        notes.append(msg)


def source_lignes(lignes, libelle, nombre, bloques, args, notes, titres_source=None, indices=None):
    """Titres donnés un par un (fichier liste ou playlist Spotify), cherchés sur Deezer."""
    titres_source = titres_source or [None] * len(lignes)
    # « Artiste - Titre | indication | famille » : l'indication (ex. la langue) s'affiche sur la carte
    # réponse ; deux titres de la même famille (ex. langues romanes) ne se suivront jamais
    parts = [[x.strip() for x in l.split(" | ")] for l in lignes]
    indications = [p[1] if len(p) > 1 else None for p in parts]
    familles = [p[2] if len(p) > 2 else None for p in parts]
    lignes = [p[0] for p in parts]
    afficher(f"Recherche de {len(lignes)} titres sur Deezer...")
    indices = indices or [None] * len(lignes)
    with ThreadPoolExecutor(PARALLELE) as ex:
        resultats = list(ex.map(chercher_titre, lignes, indices))
    choix, vues = [], set()
    for ligne, res, indication, famille, titre_source in zip(lignes, resultats, indications, familles,
                                                             titres_source):
        if not res:
            afficher(f"  INTROUVABLE : {ligne}")
            notes.append(f"Introuvable sur Deezer (aucun résultat de même artiste ou de même titre) : {ligne}")
            continue
        k = cle_titre(res["artiste"], res["titre"])
        if k in vues:
            notes.append(f"En double dans la liste, ignoré : {ligne}")
            continue
        vues.add(k)
        if k in bloques and getattr(args, "sans_repetition", False):
            ecartes = getattr(args, "_ecartes", 0) + 1
            args._ecartes = ecartes
            continue
        if k in bloques:
            afficher(f"  Déjà utilisé récemment (gardé) : {ligne}")
            notes.append(f"Déjà utilisé lors d'un des derniers lancements (gardé) : {ligne}")
        trouve = f"{res['artiste']} - {res['titre']}"
        # La fiche réponses reprend votre ligne telle quelle quand le morceau trouvé est bien le sien ; sinon elle
        # annonce ce qu'on entend vraiment (l'extrait et la réponse doivent toujours correspondre).
        reponse = trouve
        sorte = res.get("correspondance")
        if " - " in ligne:
            artiste_l, titre_l = [s.strip() for s in ligne.split(" - ", 1)]
            if sorte == "exacte":
                reponse = ligne
            elif sorte == "ecriture":
                reponse = ligne              # « Teresa Teng - ... » trouvé en chinois : votre écriture est gardée
                notes.append(f"À vérifier, écrit autrement sur Deezer : « {ligne} » -> trouvé « {trouve} »")
            elif sorte == "artiste":
                reponse = f"{artiste_l} - {res['titre']}"
                afficher(f"  AUTRE TITRE : « {ligne} » -> trouvé « {trouve} »")
                notes.append(f"À vérifier, autre titre de l'artiste : « {ligne} » -> joué « {trouve} »")
            else:
                reponse = f"{res['artiste']} - {titre_l}"
                afficher(f"  AUTRE ARTISTE : « {ligne} » -> trouvé « {trouve} »")
                notes.append(f"À vérifier, autre artiste (reprise, ou nom mal écrit dans la liste) : « {ligne} » "
                             f"-> joué « {trouve} »")
        choix.append(dict(res, cle=k, reponse=reponse, note=indication, famille=famille, titre_source=titre_source))
    if getattr(args, "_ecartes", 0):
        afficher(f"  {args._ecartes} titres déjà utilisés lors des derniers lancements : écartés.")
        notes.append(f"{args._ecartes} titres déjà utilisés lors des {args.blocage} derniers lancements "
                     "ont été écartés (--sans-repetition).")
    # 5) mélange facultatif (les titres joués récemment passent alors après les autres), puis limite par artiste :
    # les titres en trop restent à la fin, comme remplaçants
    if args.melanger:
        random.shuffle(choix)
        choix.sort(key=lambda c: c["cle"] in bloques)
    choix = diversifier_artistes(choix, getattr(args, "max_artiste", 2), math.inf)
    if len(lignes) > nombre:
        quoi = "tirés au sort" if args.melanger else "premiers titres valides"
        notes.append(f"La liste contient {len(lignes)} lignes : {nombre} {quoi} sont utilisés, "
                     "les autres servent de remplaçants.")
    return choix, libelle


# ---------- Playlist Spotify (lecture de la page publique, sans clé) ----------
# Spotify ne donne plus d'extraits : on lit seulement la liste des titres, puis on les cherche sur Deezer.
# Méthode non officielle : si Spotify change sa page, cette partie devra être adaptée.

MOTS_SUFFIXE = re.compile(r"\b(from|remaster\w*|live|extrait|version|soundtrack|radio edit|edit|mono|"
                          r"stereo|original|motion picture|cast|reprise de|mix|remix|full)\b", re.I)


def nettoyer_titre_spotify(titre):
    """« El Tango De Roxanne - From "Moulin Rouge" Soundtrack » -> « El Tango De Roxanne »."""
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", lambda m: "" if MOTS_SUFFIXE.search(m.group(0)) else m.group(0), titre)
    parties = re.split(r"\s+[-–—]\s+", t)
    while len(parties) > 1 and MOTS_SUFFIXE.search(parties[-1]):
        parties.pop()
    return " - ".join(parties).strip() or titre


SPOTIFY_MAX = 500          # au-delà, la lecture serait longue (une page Spotify par titre manquant)


def page_spotify(url):
    """Page « embed » publique de Spotify : renvoie (données de la page, jeton anonyme de la page)."""
    for tentative in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                page = r.read().decode("utf-8", "replace")
            break
        except Exception as e:
            derniere = e
            time.sleep(2 ** tentative)
    else:
        raise Erreur(f"Spotify ne répond pas ({derniere}).")
    donnees = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page, re.S)
    jeton = re.search(r'"accessToken":"([^"]+)"', page)
    try:
        entite = json.loads(donnees.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise Erreur("Impossible de lire cette page Spotify (playlist privée, ou page Spotify modifiée).")
    return entite, jeton.group(1) if jeton else None


def titre_spotify(uri):
    """Titre et artistes d'un morceau, lus sur sa page « embed » (même format que la liste de la playlist)."""
    verifier_annulation()
    entite, _ = page_spotify(f"https://open.spotify.com/embed/track/{uri.split(':')[-1]}")
    return {"uri": uri, "title": entite.get("name") or entite.get("title"),
            "subtitle": joindre_artistes_spotify(entite.get("artists"))}


def suite_spotify(pid, jeton, pistes):
    """La page publique ne donne que les 100 premiers titres. La liste complète (identifiants seulement) vient du
    service de playlists de Spotify, avec le jeton anonyme de la page ; on lit ensuite la page de chaque titre manquant.
    Méthode non officielle : en cas d'échec, on garde les 100 premiers. Renvoie (pistes, message éventuel)."""
    if len(pistes) < 100 or not jeton:
        return pistes, None
    try:
        req = urllib.request.Request(f"https://spclient.wg.spotify.com/playlist/v2/playlist/{pid}",
                                     headers={**UA, "Authorization": f"Bearer {jeton}", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            uris = [i["uri"] for i in json.load(r)["contents"]["items"] if i.get("uri", "").startswith("spotify:track:")]
    except Exception as e:
        return pistes, f"Seuls les 100 premiers titres de la playlist Spotify ont pu être lus ({e})."
    connus = {p.get("uri"): p for p in pistes}
    message = None
    if len(uris) > SPOTIFY_MAX:
        message = f"Playlist Spotify de {len(uris)} titres : seuls les {SPOTIFY_MAX} premiers sont utilisés."
        uris = uris[:SPOTIFY_MAX]
    manquants = [u for u in uris if u not in connus]
    if not manquants:
        return pistes, message
    afficher(f"  Playlist de plus de 100 titres : lecture des {len(manquants)} titres suivants...")
    lus = {}

    def un(uri):
        try:
            lus[uri] = titre_spotify(uri)
        except Annule:
            raise
        except Erreur:
            pass

    with ThreadPoolExecutor(PARALLELE) as ex:
        list(ex.map(un, manquants))
    if len(lus) < len(manquants):
        message = (message + " " if message else "") + \
            f"{len(manquants) - len(lus)} titres de la playlist Spotify n'ont pas pu être lus."
    return [connus.get(u) or lus[u] for u in uris if u in connus or u in lus], message


def spotify_hote_autorise(url):
    try:
        part = urllib.parse.urlsplit(url)
        if part.scheme.lower() != "https":
            return False
        if part.username or part.password:
            return False
        if part.port not in (None, 443):
            return False
        hote = (part.hostname or "").lower()
        if hote in ("open.spotify.com", "spotify.link", "spotify.app.link"):
            return True
        if hote.endswith(".spotify.com"):
            return True
    except (ValueError, UnicodeError):
        return False
    return False


def spotify_telecharger_lien_court(url):
    """Follow redirects only while staying on Spotify-owned hosts."""
    if not spotify_hote_autorise(url):
        raise Erreur("Lien Spotify court refusé : utilisez un lien officiel Spotify HTTPS.")

    class RedirectionSpotify(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not spotify_hote_autorise(newurl):
                raise urllib.error.HTTPError(newurl, code, "Redirection hors de Spotify refusée", headers, fp)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    try:
        ouverture = urllib.request.build_opener(RedirectionSpotify())
        with ouverture.open(urllib.request.Request(url, headers=UA), timeout=20) as reponse:
            final = reponse.geturl()
            contenu = reponse.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise Erreur(f"Impossible d’ouvrir le lien Spotify : {e}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Erreur(f"Impossible d’ouvrir le lien Spotify : {e}")
    if not spotify_hote_autorise(final):
        raise Erreur("Redirection Spotify hors domaine refusée.")
    return final + " " + contenu


def lire_spotify(lien, notes=None):
    lien = lien.strip().strip('"')
    lien_part = urllib.parse.urlsplit(lien)
    hote = (lien_part.hostname or "").lower()
    if hote in ("spotify.link", "spotify.app.link"):
        lien = spotify_telecharger_lien_court(lien)
    elif hote == "open.spotify.com" or hote.endswith(".spotify.com"):
        if not spotify_hote_autorise(lien):
            raise Erreur("Lien Spotify refusé : HTTPS requis.")
    elif lien_part.scheme:
        raise Erreur("Lien Spotify non reconnu : utilisez open.spotify.com ou les liens spotify.link.")
    m = re.search(r"playlist[/:]([A-Za-z0-9]{10,})", lien)
    if not m:
        raise Erreur("Lien Spotify non reconnu. Exemple : https://open.spotify.com/playlist/1eulR6Pz29spTdeXqvI4cr")
    entite, jeton = page_spotify(f"https://open.spotify.com/embed/playlist/{m.group(1)}")
    if not isinstance(entite.get("trackList"), list):
        raise Erreur("Impossible de lire cette playlist Spotify (privée, ou page Spotify modifiée).")
    pistes, message = suite_spotify(m.group(1), jeton, entite["trackList"])
    if message:
        afficher("  " + message)
        if notes is not None:
            notes.append(message)
    return entite.get("name", "Spotify"), pistes


def normaliser_artistes(chaine):
    """Premier artiste d'une mention Spotify « A,<espace insécable>B ». On ne coupe ni sur « / », ni sur une virgule
    suivie d'une espace normale, ni sur « x » : « AC/DC », « Earth, Wind & Fire », « Tyler, The Creator » et
    « Malcolm X Band » sont des noms complets (avant : « AC », « Earth », « Tyler », « Malcolm »)."""
    texte = (chaine or "").strip()
    partie = texte.split(SEPARATEUR_SPOTIFY, 1)[0]
    partie = re.split(r"\s+(?:feat\.?|ft\.?|featuring)\s+", partie, maxsplit=1, flags=re.I)[0]
    return partie.strip()


def source_spotify(lien, nombre, bloques, args, notes):
    afficher("Lecture de la playlist Spotify...")
    if lien.startswith("spotify:playlist:"):
        pid = lien.split(":", 2)[2]
        nom, pistes_api = spotify_lire_playlist(pid, notes=notes)
        pistes = [{"title": p["title"], "subtitle": p["artists"]} for p in pistes_api]
    elif lien == "spotify:aimes":
        nom, pistes_api = spotify_lire_collection("aimes")
        args.melanger = True       # titres aimés : tirage au sort (sinon toujours les mêmes, les plus récents)
        pistes = [{"title": p["title"], "subtitle": p["artists"]} for p in pistes_api]
    elif lien == "spotify:recent":
        nom, pistes_api = spotify_lire_collection("recent")
        args.melanger = True
        pistes = [{"title": p["title"], "subtitle": p["artists"]} for p in pistes_api]
    elif lien == "spotify:recommandations":
        nom, pistes_api = spotify_lire_collection("recommandations")
        args.melanger = True
        pistes = [{"title": p["title"], "subtitle": p["artists"]} for p in pistes_api]
    else:
        nom, pistes = lire_spotify(lien, notes)
    afficher(f"  Playlist Spotify : {nom} ({len(pistes)} titres)")
    lignes, titres_source = [], []
    for p in pistes:
        artiste = normaliser_artistes(p.get("subtitle") or "")
        titre = nettoyer_titre_spotify(p.get("title") or "")
        if artiste and titre:
            lignes.append(f"{artiste} - {titre}")
            titres_source.append(p.get("title"))
    if not lignes:
        raise Erreur("Cette playlist Spotify est vide.")
    return source_lignes(lignes, f"playlist Spotify « {nom} »", nombre, bloques, args, notes, titres_source)


def nettoyer_titre_youtube(titre):
    t = re.sub(r"\s*[\(\[][^\)\]]*(official|clip|audio|lyrics?|live|remaster|version|hd|4k)[^\)\]]*[\)\]]",
               "", titre, flags=re.I)
    t = re.sub(r"\s*[-–—]\s*(official|official video|official music video|clip officiel|audio officiel|lyrics?|"
               r"live|remastered?|hq|hd|4k)\b.*$", "", t, flags=re.I)
    return t.strip(" -\t")


def lire_youtube(lien, notes=None, avec_indices=False):
    """Titres d'une playlist YouTube : (nom, lignes, titres d'origine), plus les indices d'artiste (nom de la
    chaîne) avec `avec_indices`."""
    lien = lien.strip().strip('"')
    if not re.match(r"https?://", lien, re.I):
        raise Erreur("Lien YouTube invalide.")
    try:
        part = urllib.parse.urlsplit(lien)
    except ValueError:
        raise Erreur("Lien YouTube invalide.")
    hote = (part.hostname or "").lower()
    if hote not in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                    "youtu.be", "www.youtu.be"):
        raise Erreur("Lien non reconnu : utilisez une URL YouTube officielle.")
    winget = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet"
    yt_dlp = chercher_programme("yt-dlp", [winget / "Links" / "yt-dlp.exe"] if WINDOWS else [])
    data = None
    if yt_dlp:
        commande = [yt_dlp, "--dump-single-json", "--flat-playlist", "--skip-download", "--playlist-end", "500", lien]
        try:
            resultat = executer(commande, 180, annulable=True, text=True, encoding="utf-8", errors="replace")
        except OSError as e:
            raise Erreur(f"Impossible de lire la playlist YouTube : {e}")
        except Annule:
            raise
        except Erreur as e:
            raise Erreur(f"Impossible de lire la playlist YouTube : {e}")
        if resultat.returncode:
            detail = (resultat.stderr or resultat.stdout or "erreur yt-dlp").strip().splitlines()[-1]
            raise Erreur(f"Impossible de lire YouTube : {detail[:300]}")
        try:
            data = json.loads(resultat.stdout)
        except ValueError as e:
            raise Erreur(f"Réponse YouTube illisible : {e}")
    else:
        if YT_DLP is None:
            raise Erreur("Lire une playlist YouTube demande le programme gratuit yt-dlp : relancez l’installateur "
                         "(« Installer.bat » ou « Installer (Mac).command »), ou tapez « winget install yt-dlp.yt-dlp » "
                         "(Mac : « brew install yt-dlp »).")
        try:
            with YT_DLP.YoutubeDL({"quiet": True, "extract_flat": "in_playlist", "playlistend": 500}) as ydl:
                data = ydl.extract_info(lien, download=False)
        except Exception as e:
            raise Erreur(f"Impossible de lire YouTube : {e}")
    elements = data.get("entries") or ([data] if data.get("title") or data.get("id") else [])
    lignes, titres_source, indices = [], [], []
    for element in elements:
        if not isinstance(element, dict):
            continue
        titre = element.get("title") or element.get("track") or ""
        artiste = element.get("artist") or ""
        source = titre.strip()
        titre_nettoye = nettoyer_titre_youtube(titre)
        indice = None
        if not artiste and " - " in titre_nettoye:
            premier, reste = (part.strip() for part in titre_nettoye.split(" - ", 1))
            if premier and reste:
                artiste, titre_nettoye = premier, reste
        elif not artiste:
            # le nom de la chaîne n'est qu'un indice pour la recherche (« RickAstleyVEVO », « 7clouds » n'étaient pas
            # des artistes) : la réponse affichera l'artiste trouvé sur Deezer
            indice = artiste_de_chaine(element.get("channel") or element.get("uploader") or "")
        if artiste and titre_nettoye:
            ligne = f"{artiste} - {titre_nettoye}"
        else:
            ligne = titre_nettoye or source
        if ligne:
            lignes.append(ligne)
            titres_source.append(source)
            indices.append(indice)
    if not lignes:
        raise Erreur("Cette playlist YouTube est vide ou inaccessible.")
    message = f"Playlist YouTube « {data.get('title') or 'Sans titre'} » : {len(lignes)} titres lus."
    if notes is not None:
        notes.append(message)
    nom = data.get("title") or "Playlist YouTube"
    return (nom, lignes, titres_source, indices) if avec_indices else (nom, lignes, titres_source)


def artiste_de_chaine(chaine):
    """« RickAstleyVEVO » -> « RickAstley », « Rick Astley - Topic » -> « Rick Astley », « Official Rick Astley »
    -> « Rick Astley » ; None si rien ne reste."""
    nom = re.sub(r"\s*-\s*topic$", "", (chaine or "").strip(), flags=re.I)
    nom = re.sub(r"vevo$", "", nom, flags=re.I)
    nom = re.sub(r"\b(official|officiel(le)?|music|musique|channel|tv)\b", " ", nom, flags=re.I)
    nom = " ".join(nom.split()).strip(" -|")
    return nom or None


def source_youtube(lien, nombre, bloques, args, notes):
    afficher("Lecture de la source YouTube...")
    nom, lignes, titres_source, indices = lire_youtube(lien, notes, avec_indices=True)
    afficher(f"  Source YouTube : {nom} ({len(lignes)} titres)")
    return source_lignes(lignes, f"playlist YouTube « {nom} »", nombre, bloques, args, notes, titres_source,
                         indices)


# ---------- Traitement audio ----------

def verifier_outils():
    manquants = []
    winget = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet"
    for outil in ("ffmpeg", "ffprobe"):
        # installé à l'instant par winget : Windows ne le « voit » dans le PATH qu'après redémarrage
        autres = ([winget / "Links" / f"{outil}.exe"] + sorted(winget.glob(f"Packages/Gyan.FFmpeg*/**/bin/{outil}.exe"))
                  if WINDOWS else [])
        chemin = chercher_programme(outil, autres)
        if not chemin:
            manquants.append(outil)
        OUTILS[outil] = chemin
    if manquants and not WINDOWS:
        raise Erreur(f"Introuvable : {', '.join(manquants)}.\n"
                     "Installez ffmpeg : relancez « Installer (Mac).command », ou tapez dans le Terminal : "
                     "brew install ffmpeg")
    if manquants:
        raise Erreur(f"Introuvable : {', '.join(manquants)}.\n"
                     "Installez ffmpeg (par exemple : winget install Gyan.FFmpeg), fermez puis "
                     "rouvrez la fenêtre, ou copiez ffmpeg.exe et ffprobe.exe à côté du script.")


OUTILS = {}


DELAI_AUDIO = 300        # s : décoder ou découper un morceau, même long, prend bien moins ; au-delà, ffmpeg est bloqué
SEUIL_SILENCE = -50      # dB : en dessous, c'est du silence
SILENCE_MAX = 0.4        # part de silence au-delà de laquelle un extrait est refusé


def duree_audio(fichier):
    """Durée annoncée par l'en-tête du fichier (un MP3 tronqué peut annoncer plus que ce qu'il contient)."""
    r = executer([OUTILS["ffprobe"], "-v", "error", "-show_entries", "format=duration",
                  "-of", "default=nw=1:nk=1", str(fichier)], 60, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def mesures_audio(journal):
    """Lit dans le journal de ffmpeg la durée réellement décodée, le niveau maximal et les silences."""
    def derniere(motif):
        trouves = re.findall(motif, journal)
        return trouves[-1] if trouves else None

    n = derniere(r"n_samples:\s*(\d+)")
    niveau = derniere(r"max_volume:\s*(-?inf|-?[\d.]+) dB")
    silences, debut = [], None
    for m in re.finditer(r"silence_(start|end):\s*(-?[\d.]+)", journal):
        if m.group(1) == "start":
            debut = max(0.0, float(m.group(2)))
        elif debut is not None:
            silences.append((debut, float(m.group(2))))
            debut = None
    if debut is not None:                               # silence jusqu'à la fin du fichier
        silences.append((debut, None))
    return {"duree": int(n) / 44100 if n is not None else None,
            "max": float(niveau) if niveau is not None else None, "silences": silences}


# messages de ffmpeg -> explication lisible dans problemes.txt (avant : « [aost#0:0/pcm_s16le @ 0000021b62cf3300] Task
# finished with error code: -22 (Invalid argument) » pour un fichier abîmé)
ERREURS_FFMPEG = (
    ("Invalid data found when processing input", "contenu illisible : fichier abîmé, incomplet ou qui n'est pas un son"),
    ("matches no streams", "aucune piste audio dans ce fichier"),
    ("moov atom not found", "fichier incomplet (téléchargement interrompu ?)"),
    ("No such file or directory", "fichier introuvable"),
    ("Permission denied", "accès refusé (fichier ouvert dans un autre programme ?)"),
)


def explication_ffmpeg(journal):
    """Raison d'un échec de ffmpeg, en clair : une cause connue, sinon la dernière erreur sans préfixe technique."""
    journal = journal or ""
    for motif, texte in ERREURS_FFMPEG:
        if motif in journal:
            return texte
    lignes = []
    for ligne in journal.splitlines():
        if "Parsed_" in ligne:
            continue
        ligne = re.sub(r"^(\[[^\]]*\]\s*)+", "", ligne.strip())       # « [dec:mp3float @ 0000...] »
        if ligne and not ligne.startswith(("Task finished", "Terminating thread", "Conversion failed", "size=")):
            lignes.append(ligne)
    return next((l for l in reversed(lignes) if "rror" in l), lignes[-1] if lignes else "erreur de décodage inconnue")


def verifier_audio(fichier):
    """Décode tout le fichier : signale les erreurs que ffprobe ne détecte pas avec la seule durée, et mesure au
    passage (même lecture) la durée vraiment décodée, le niveau maximal et les silences. Renvoie ces mesures."""
    r = executer(
        [OUTILS["ffmpeg"], "-hide_banner", "-nostats", "-loglevel", "info", "-xerror", "-i", str(fichier),
         "-map", "0:a:0", "-af", f"aformat=sample_rates=44100:channel_layouts=mono,"
                                 f"silencedetect=n={SEUIL_SILENCE}dB:d=1,volumedetect", "-f", "null", "-"],
        DELAI_AUDIO, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise Erreur(f"fichier audio endommagé ou illisible ({explication_ffmpeg(r.stderr)})")
    return mesures_audio(r.stderr or "")


def silence_initial(mesures):
    """Secondes de silence au début du morceau (0 s'il commence tout de suite)."""
    for debut, fin in mesures.get("silences") or []:
        if debut < 0.1:
            return fin if fin is not None else (mesures.get("duree") or 0.0)
    return 0.0


def part_de_silence(mesures, longueur):
    total = 0.0
    for debut, fin in mesures.get("silences") or []:
        total += (longueur if fin is None else min(fin, longueur)) - min(debut, longueur)
    return total / longueur if longueur else 0.0


def decouper(source, cible, debut, eff, duree):
    """Découpe `eff` secondes, puis complète par du silence jusqu'à `duree` exactement."""
    fin_fondu = max(eff - FONDU, 0)
    filtre = (f"afade=t=in:st=0:d={FONDU},afade=t=out:st={fin_fondu:.3f}:d={FONDU},"
              f"loudnorm=I=-14:TP=-2:LRA=11,aresample=44100,apad=whole_dur={duree},atrim=0:{duree}")
    r = executer(
        [OUTILS["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y",
         "-ss", f"{debut:.3f}", "-t", f"{eff:.3f}", "-i", str(source),
         "-map", "0:a:0", "-map_metadata", "-1", "-af", filtre,
         "-ac", "2", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", str(cible)],
        DELAI_AUDIO, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise Erreur("ffmpeg : " + explication_ffmpeg(r.stderr))


def traiter(cand, cible, tmp, debut, duree):
    """Télécharge et découpe un extrait. Renvoie None si OK, sinon la raison du rejet (et le fichier découpé est
    alors effacé : avant, il restait dans le lot sous le nom cNNNN.mp3)."""
    brut = Path(tmp) / (cible.stem + "_brut.mp3")
    raison = "interrompu"
    try:
        raison = _traiter(cand, cible, brut, debut, duree)
    except Annule:
        raise
    except Introuvable:
        raison = "titre retiré de Deezer"
    except Erreur as e:
        raison = str(e)
    except Exception as e:  # on ne veut jamais bloquer tout le lot pour un morceau
        raison = f"erreur inattendue ({e})"
    finally:
        for f in (brut, Path(cible)) if raison is not None else (brut,):
            try:
                f.unlink()
            except OSError:
                pass
    return raison


def _traiter(cand, cible, brut, debut, duree):
    verifier_annulation()
    fichier_audio = cand.get("fichier_audio")
    if fichier_audio:
        source = Path(fichier_audio)
        if not source.is_file():
            return f"fichier audio introuvable ({source})"
    else:
        source = None
    url = cand.get("preview")
    if source is None and cand.get("id") and (not url or lien_expire(url)):
        url = api(f"/track/{cand['id']}").get("preview")
    if source is None and (not url or not telecharger(url, brut)):
        if not cand.get("id"):
            return "lien d'extrait refusé"
        url = api(f"/track/{cand['id']}").get("preview")     # lien expiré : on le redemande
        if not url or not telecharger(url, brut):
            return "extrait indisponible"
    if source is None:
        source = brut
    mesures = verifier_audio(source)
    mesures = mesures if isinstance(mesures, dict) else {}
    # durée vraiment décodée : un MP3 tronqué annonce parfois 30 s pour 15 s de son (l'extrait finissait en silence)
    total = mesures.get("duree")
    if total is None:
        total = duree_audio(source)
    if cand.get("audio_local"):
        # morceau complet : on saute un long silence du début (sinon l'extrait pouvait être muet) ; trop court pour
        # ce départ, il commence plus tôt
        debut = max(debut, silence_initial(mesures))
        debut = max(0.0, min(debut, total - duree))
    dispo = total - debut
    if dispo < duree - TOLERANCE:
        return f"extrait trop court ({max(dispo, 0):.1f} s disponibles)"
    eff = min(duree, dispo)
    decouper(source, cible, debut, eff, duree)
    mesures = verifier_audio(cible)
    mesures = mesures if isinstance(mesures, dict) else {}
    obtenu = mesures.get("duree")
    if obtenu is None:
        obtenu = duree_audio(cible)
    if obtenu < duree - TOLERANCE:
        return f"extrait trop court après découpe ({obtenu:.1f} s)"
    if mesures.get("max") is not None and mesures["max"] < SEUIL_SILENCE + 5:
        return "extrait silencieux"
    if part_de_silence(mesures, obtenu) > SILENCE_MAX:
        return f"extrait trop silencieux ({part_de_silence(mesures, obtenu):.0%} de silence)"
    return None


def produire(cands, nombre, dossier_lot, debut, duree, notes, rejetes=None):
    """Traite les candidats par vagues parallèles jusqu'à obtenir `nombre` extraits. La liste `rejetes`, si elle est
    donnée, reçoit les candidats refusés (muets, abîmés, trop courts...)."""
    ok, suivant = [], 0
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(PARALLELE) as ex:
        futurs = {}
        try:
            while len(ok) < nombre and suivant < len(cands):
                vague = list(range(suivant, min(len(cands), suivant + nombre - len(ok))))
                suivant = vague[-1] + 1
                futurs = {i: ex.submit(traiter, cands[i], dossier_lot / f"c{i:04d}.mp3", tmp, debut, duree)
                          for i in vague}
                for i in vague:
                    raison = futurs[i].result()
                    verifier_annulation()
                    c = cands[i]
                    if raison is None:
                        ok.append(i)
                        afficher(f"  [{len(ok):02d}/{nombre}] OK")
                    else:
                        afficher(f"  Rejeté : {c['artiste']} - {c['titre']} ({raison})")
                        notes.append(f"Rejeté et remplacé : {c['artiste']} - {c['titre']} ({raison})")
                        if rejetes is not None:
                            rejetes.append(c)
        except BaseException:
            # « Annuler » : les téléchargements pas encore commencés ne partent plus (avant, toute la vague
            # continuait en arrière-plan)
            for f in futurs.values():
                f.cancel()
            raise
    ok.sort()
    retenus = []
    for n, i in enumerate(ok, 1):
        remplacer_fichier(dossier_lot / f"c{i:04d}.mp3", dossier_lot / f"{n:02d}.mp3")
        retenus.append(cands[i])
    for reste in dossier_lot.glob("c[0-9][0-9][0-9][0-9].mp3"):     # jamais de fichier en trop dans le lot
        reste.unlink(missing_ok=True)
    return retenus


LEURRES_LOCAUX_MIN = 3   # dossier audio local : morceaux jamais joués, gardés comme fausses propositions
EXTRAITS_MIN = 3         # une partie demande au moins 3 questions


def reserver_leurres(cands, nombre, notes=None):
    """Dossier audio local : les fausses propositions viennent des autres fichiers du dossier. Sans fichiers en
    plus, les premières questions n'avaient qu'une proposition et les suivantes ne proposaient que des chansons
    déjà jouées (la bonne réponse était « celle qu'on n'a pas encore entendue »). On garde donc au moins 3
    morceaux qui ne seront jamais joués. Renvoie le nombre de questions à fabriquer."""
    if not cands or not all(c.get("audio_local") for c in cands):
        return nombre
    if len(cands) - nombre >= LEURRES_LOCAUX_MIN:
        return nombre
    garde = max(1, len(cands) - LEURRES_LOCAUX_MIN)
    if garde < nombre:
        msg = (f"Dossier audio : {len(cands) - garde} morceaux gardés comme fausses propositions (jamais joués), "
               f"donc {garde} questions au lieu de {nombre}. Ajoutez des fichiers au dossier pour en avoir plus.")
        afficher(msg)
        if notes is not None:
            notes.append(msg)
    return min(nombre, garde)


def ajouter_leurres_audio(cands, retenus, notes, exclus=()):
    """Fausses propositions d'un dossier local : les morceaux non joués, sauf ceux refusés à la découpe (`exclus` :
    avant, un fichier muet ou abîmé du dossier pouvait apparaître parmi les propositions)."""
    if not retenus or not any(c.get("audio_local") for c in retenus):
        return
    refuses = {id(c) for c in exclus}
    champs = ("artiste", "titre", "reponse", "oeuvre", "compositeur", "interprete", "titre_court", "album", "genre",
              "annee", "composer", "langue", "pays", "audio_tags", "audio_local")
    utilises = {c.get("cle") for c in retenus}
    leurres = [{k: c[k] for k in champs if k in c}
               for c in cands if c.get("audio_local") and c.get("cle") not in utilises and id(c) not in refuses]
    retenus[0]["audio_leurres"] = leurres
    if len(leurres) < 3:
        notes.append("Moins de trois morceaux locaux supplémentaires : certaines questions pourront avoir "
                     "moins de quatre propositions sans réutiliser les réponses à venir.")


# ---------- Remplacement sûr des anciens fichiers ----------

def est_fichier_lot(nom):
    # toute vidéo du dossier d'extraits appartient au lot : une ancienne vidéo ne doit jamais survivre
    # à côté d'extraits qui ne lui correspondent plus
    return (bool(re.fullmatch(r"\d+\.mp3", nom))
            or nom in ("reponses.txt", "problemes.txt", "lot.json", "quiz.json", "quiz_difficile.json",
                       "quiz_donnees.json", "propositions_a_verifier.txt", "atelier.json")
            or nom.lower().endswith(".mp4"))


CHAMPS_LOT = ("id", "artiste", "titre", "reponse", "note", "famille", "oeuvre", "compositeur", "interprete", "titre_court",
              "audio_local", "audio_tags", "audio_leurres", "album", "genre", "annee", "composer", "langue", "pays")


def voisins_semblables(a, b, cle_artiste, cle_famille):
    """Même artiste, ou même famille (seulement si les deux en ont une : une famille absente n'est la même que
    rien ; avant, tous les titres sans famille étaient « de la même famille », et l'ordre n'était jamais ajusté)."""
    fa, fb = cle_famille(a), cle_famille(b)
    return cle_artiste(a) == cle_artiste(b) or bool(fa and fa == fb)


def ordonner_sans_artistes_et_familles(items, cle_artiste, cle_famille, essais=500):
    """Ordre (aléatoire) où deux éléments consécutifs n'ont ni le même artiste ni la même famille, ou None si c'est
    impossible."""
    for _ in range(essais):
        reste, res, prec = list(items), [], None
        random.shuffle(reste)
        while reste:
            possibles = [x for x in reste
                         if prec is None or not voisins_semblables(x, prec, cle_artiste, cle_famille)]
            if not possibles:
                break
            compte_artistes = Counter(cle_artiste(x) for x in reste)
            compte_familles = Counter(cle_famille(x) for x in reste if cle_famille(x))
            limite = (len(reste) + 1) // 2        # un artiste ou une famille trop nombreux doit passer en priorité
            urgents = [x for x in possibles
                       if compte_artistes[cle_artiste(x)] >= limite
                       or (cle_famille(x) and compte_familles[cle_famille(x)] >= limite)]
            x = random.choice(urgents or possibles)
            reste.remove(x)
            res.append(x)
            prec = x
        if not reste:
            return res
    return None


def alterner_artistes_et_familles(retenus, dossier, notes):
    """Réordonne les extraits déjà découpés (01.mp3...) : jamais deux titres du même artiste ni de la même famille
    à la suite, puis renumérote. Toujours appelé (toutes les sources), une fois les rejets remplacés."""
    cle_a = lambda i: cle_artiste(retenus[i].get("artiste") or "")
    cle_f = lambda i: normaliser(retenus[i].get("famille") or "")
    indices = list(range(len(retenus)))
    if not any(voisins_semblables(i, i + 1, cle_a, cle_f) for i in indices[:-1]):
        return retenus
    ordre = ordonner_sans_artistes_et_familles(indices, cle_a, cle_f)
    quoi = "du même artiste ou de la même famille" if any(cle_f(i) for i in indices) else "du même artiste"
    if ordre is None and any(cle_f(i) for i in indices):
        ordre = ordonner_sans_artistes_et_familles(indices, cle_a, lambda i: "")
        quoi = "du même artiste"
        if ordre is not None:
            notes.append("Impossible d'éviter deux titres de la même famille à la suite : une famille est trop "
                         "représentée. Deux titres du même artiste ne se suivent jamais.")
    if ordre is None:
        notes.append("Impossible d'éviter deux titres du même artiste à la suite : un artiste est trop représenté.")
        return retenus
    for i in range(len(retenus)):
        remplacer_fichier(dossier / f"{i + 1:02d}.mp3", dossier / f"ancien_{i + 1:02d}.mp3")
    for n, i in enumerate(ordre, 1):
        remplacer_fichier(dossier / f"ancien_{i + 1:02d}.mp3", dossier / f"{n:02d}.mp3")
    afficher(f"  Ordre ajusté : jamais deux titres {quoi} à la suite.")
    return [retenus[i] for i in ordre]


def ecrire_lot(retenus, dossier):
    """lot.json : les réponses complètes, pour pouvoir refaire la vidéo plus tard sans nouveau tirage."""
    donnees = [{k: c.get(k) for k in CHAMPS_LOT if c.get(k) is not None} for c in retenus]
    tmp = dossier / "lot.json.tmp"
    tmp.write_text(json.dumps(donnees, ensure_ascii=False, indent=1), encoding="utf-8")
    remplacer_fichier(tmp, dossier / "lot.json")


def nom_video(nom):
    """Nom de fichier sûr pour Windows : 'blindtest musicals' -> 'blindtest musicals.mp4'."""
    nom = re.sub(r'[<>:"/\\|?*]', "", (nom or "").strip()).strip(" .") or "blindtest"
    return nom + ".mp4"


DOSSIER_ARCHIVES = BASE / "archives"


def nom_archive(dossier, dest):
    """Nom du dossier d'archive d'un ancien lot : celui de sa vidéo, sinon le format et la date du lot."""
    video = next(dossier.glob("*.mp4"), None)
    if video:
        nom = video.stem
    else:
        try:
            m = re.search(r"Blind test du (\d+)/(\d+)/(\d+) (\d+):(\d+)",
                          (dossier / "reponses.txt").read_text(encoding="utf-8"))
        except OSError:
            m = None
        nom = f"{dest.name} du {m[1]}-{m[2]}-{m[3]} {m[4]}h{m[5]}" if m else f"{dest.name} (ancien)"
    nom, n = re.sub(r'[<>:"/\\|?*]', "", nom).strip(" .") or "ancien lot", 2
    cible = DOSSIER_ARCHIVES / nom
    while cible.exists():
        cible = DOSSIER_ARCHIVES / f"{nom} ({n})"
        n += 1
    return cible


def recuperer_ancien(ancien, dest):
    """Un ancien lot resté dans _travail (programme coupé en pleine installation, panne de courant) n'est jamais
    effacé : il est rangé dans archives, où l'atelier le montre."""
    if not ancien.exists():
        return
    if not any(f.is_file() and est_fichier_lot(f.name) for f in ancien.iterdir()):
        shutil.rmtree(ancien, ignore_errors=True)
        return
    cible = nom_archive(ancien, dest)
    try:
        DOSSIER_ARCHIVES.mkdir(exist_ok=True)
        os.replace(ancien, cible)
        afficher(f"Lot d'une installation interrompue retrouvé et rangé dans : {cible}")
    except OSError as e:
        raise Erreur(f"Un ancien lot est resté dans {ancien} (installation interrompue) et n'a pas pu être rangé "
                     f"dans archives ({e}). Déplacez-le à la main, puis relancez.")


def installer(dossier_lot, dest, archiver=False):
    """Remplace l'ancien lot par le nouveau, sans rien casser si un fichier est verrouillé.
    Avec `archiver`, l'ancien lot (extraits, réponses, vidéo, jeu) est rangé dans archives au lieu d'être effacé.
    Renvoie le dossier d'archive, ou None."""
    dest.mkdir(exist_ok=True)
    ancien = DOSSIER_TRAVAIL / f"ancien_{dest.name}"
    recuperer_ancien(ancien, dest)
    ancien.mkdir(parents=True)
    anciens = [f for f in dest.iterdir() if f.is_file() and est_fichier_lot(f.name)]
    nouveaux = sorted(dossier_lot.iterdir())
    deplaces, installes = [], []
    try:
        for f in anciens:
            verifier_annulation()
            os.replace(f, ancien / f.name)
            deplaces.append(f.name)
        for f in nouveaux:
            verifier_annulation()
            os.replace(f, dest / f.name)
            installes.append(f.name)
    except BaseException as e:
        # retour à l'état initial (aussi après Ctrl+C : avant, les anciens fichiers restaient dans _travail et
        # étaient effacés au lancement suivant)
        for nom in reversed(installes):
            for essai in range(5):
                try:
                    os.replace(dest / nom, dossier_lot / nom)
                    break
                except OSError:
                    if essai == 4:
                        afficher(f"Rollback impossible pour {nom}.")
                    time.sleep(0.1)
        for nom in reversed(deplaces):
            for essai in range(5):
                try:
                    os.replace(ancien / nom, dest / nom)
                    break
                except OSError:
                    if essai == 4:
                        afficher(f"Rollback impossible pour {nom}.")
                    time.sleep(0.1)
        try:
            ancien.rmdir()          # seulement s'il est vide (tout a été remis en place)
        except OSError:
            pass
        if not isinstance(e, OSError):
            raise
        nom = Path(getattr(e, "filename", "") or "").name or "un fichier"
        raise FichierVerrouille(
            f"Impossible de remplacer {nom} dans {dest.name} : le fichier est utilisé par un autre "
            "programme (logiciel de montage ouvert ?).\nLes anciens fichiers n'ont pas été modifiés. "
            "Fermez le projet de montage (ou le lecteur audio) puis réessayez.")
    if archiver and any(re.fullmatch(r"\d+\.mp3", f.name) for f in ancien.iterdir()):
        cible = nom_archive(ancien, dest)
        try:
            DOSSIER_ARCHIVES.mkdir(exist_ok=True)
            os.replace(ancien, cible)            # même disque : instantané, même pour une grosse vidéo
            return cible
        except OSError:
            afficher(f"Attention : l'ancien lot n'a pas pu être rangé dans archives (il reste dans {ancien}).")
            return None
    shutil.rmtree(ancien, ignore_errors=True)
    return None


# ---------- Œuvres : film, série, comédie musicale d'où vient le morceau ----------
# Pour ces thèmes, le champ « artiste » de Deezer est peu fiable (troupe, personnage, spectacle,
# chef d'orchestre...). L'œuvre se lit dans l'album, mais seulement quand l'album est bien une
# bande originale : sinon on garderait le nom de l'album d'un chanteur en le faisant passer pour un film.

GENRES_BO = {173, 174, 175, 176}          # Films/Jeux vidéo, Musiques de films, Comédies musicales, B.O.
THEMES_OEUVRE = re.compile(
    r"\b(films?|cinema|series?|musicals?|comedies? musicales?|broadway|west end|disney|pixar|"
    r"bandes? originales?|b o|ost|soundtracks?|dessins? animes?|animes?|jeux? videos?|generiques?|"
    r"opera rock|operas?|spectacles?|classiques?|musiques? classiques?|ballets?|symphonies?|concertos?|"
    r"sonates?|orchestres?|oeuvres? classiques?)\b")
PREUVES_BO = re.compile(
    r"(soundtrack|motion picture|cast recording|original cast|broadway|west end|bande originale|"
    r"musique originale|musique du film|music from|music for the|original score|\bscore\b|musical|"
    r"com[ée]die musicale|spectacle|op[ée]ra (rock|urbain))", re.I)
CLASSIQUE = re.compile(
    r"(classical|classique|baroque|romantic|romantique|symphony|symphonie|concerto|sonata|sonate|"
    r"orchestra|orchestre|piano|quartet|quatuor|prelude|prélude|ballet|opéra|opera)",
    re.I)
MOTS_BO = re.compile(
    r"\b(cast|recording|soundtrack|motion picture|original|version|edition|deluxe|live|musical|musique|"
    r"music from|music for|bande originale|b\.?o\.?|ost|score|remaster\w*|int[ée]grale|anniversary|studio|"
    r"broadway|west end|company|from the|film|movie|s[ée]rie|series|highlights|selections|spectacle|"
    r"com[ée]die musicale|conte musical|op[ée]ra rock|standard|concept album|official)\b", re.I)
COMPILATIONS = re.compile(
    r"(^l'?int[ée]grale$|\b(best of|greatest hits|hits|compilation|mixtape|essentials?|the very best|anthology|"
    r"collection|tubes|plus grand(e)?s|meilleur(e)?s|giganten|number ones|top \d+)\b)", re.I)
COLLECTIFS = re.compile(r"\b(cast|ensemble|company|orchestra|orchestre|troupe|original|chorus|choeurs?|"
                        r"various|artistes divers|band|disney|records)\b", re.I)


def oeuvre_citee(texte):
    """« Granted (From "High School Musical: The Series") » -> « High School Musical: The Series »."""
    m = re.search(r"\b(?:from|extrait\s+d[eu]\s*(?:spectacle|film)?)\s+(?:the\s+)?(?:[\w'-]+\s+){0,3}?"
                  r"[\"“«]\s*([^\"”»]+?)\s*[\"”»]", texte or "", re.I)
    if not m:   # sans guillemets : « - from the series Arcane League of Legends »
        m = re.search(r"\bfrom the (?:series|tv series|film|movie|musical|game|video game)\s+([^()\[\]]+?)\s*$",
                      texte or "", re.I)
    if not m:   # « Cups (Pitch Perfect’s “When I’m Gone”) » -> « Pitch Perfect »
        m = re.search(r"[\(\[]\s*([^()\[\]\"“”«»]{3,60}?)['’]s\s+[\"“«]", texte or "")
    return m.group(1).strip() if m else None


def nettoyer_oeuvre(album):
    """« Hamilton (Original Broadway Cast Recording) » -> « Hamilton »."""
    t, avant = album or "", None
    while t != avant:        # parenthèses imbriquées : on retire d'abord les plus intérieures
        avant = t
        t = re.sub(r"\s*[\(\[][^\(\)\[\]]*[\)\]]",
                   lambda m: "" if MOTS_BO.search(m.group(0))
                   or re.fullmatch(r"\s*[\(\[][\d\s&,/–-]*\d{4}[\d\s&,/–-]*[\)\]]", m.group(0))   # (1936 & 1939)
                   else m.group(0), t)
    t = re.sub(r"^(original\s+)?(motion picture\s+)?soundtrack\s+", "", t, flags=re.I)
    parties = re.split(r"\s+[-–—]\s+|:\s+", t)
    while len(parties) > 1 and MOTS_BO.search(parties[-1]):
        parties.pop()
    t = ": ".join(parties)
    t = re.sub(r"\s+(the\s+)?(movie\s+|film\s+|original\s+)?soundtrack$", "", t, flags=re.I)
    t = re.sub(r"[:,]?\s*\b(season|saison|vol\.?|volume)\s*\d+.*$", "", t, flags=re.I).strip(" -:,")
    # « Notre Dame de Paris 1998 » -> « Notre Dame de Paris » (année de la version) ; mais « Blade Runner 2049 »
    # reste intact : on ne retire l'année que derrière un nom d'au moins 3 mots
    m = re.fullmatch(r"(.+?)\s+(?:19|20)\d{2}", t)
    if m and len(m.group(1).split()) >= 3:
        t = m.group(1)
    return None if not t or COMPILATIONS.search(album or "") else t


def mots_oeuvre(nom):
    return set(normaliser(nom).split()) - {"the", "le", "la", "les", "l", "de", "du", "des", "of", "a", "an", "live"}


MOTS_SUITE = {"ii", "iii", "iv", "again", "returns", "return", "retour", "reloaded", "part", "chapter", "chapitre",
              "sequel", "encore", "revolutions", "resurrection", "forever", "2", "3", "4", "5"}


def sous_titre_de(court, nom):
    """Vrai si `nom` est `court` suivi d'un sous-titre (« Le Roi Soleil: De Versailles à Monaco »,
    « Les Misérables - Live ») ou de « Live » seul ; faux pour un autre titre (« Annie Get Your Gun »)."""
    n_court, n_nom = normaliser(court), normaliser(nom)
    if not n_nom.startswith(n_court + " "):
        return False
    if set(n_nom[len(n_court):].split()) <= {"live"}:
        return True
    return any(normaliser(nom[:m.start()]) == n_court for m in re.finditer(r"\s*(?::|\s[-–—]\s|\()", nom))


def unifier_oeuvres(retenus):
    """Un seul nom par œuvre dans une partie : « Le Roi Soleil: De Versailles à Monaco » et « Le Roi Soleil »
    -> « Le Roi Soleil » ; « Les Misérables Live! » -> « Les Misérables ». Une suite reste à part
    (« Frozen 2 » n'est pas « Frozen », « Annie Get Your Gun » n'est pas « Annie »)."""
    noms = sorted({c["oeuvre"] for c in retenus if c.get("oeuvre")}, key=lambda n: (len(mots_oeuvre(n)), len(n)))
    remplace = {}
    for i, nom in enumerate(noms):
        m = mots_oeuvre(nom)
        for court in noms[:i]:                           # seulement vers un nom plus court
            mc = mots_oeuvre(court)
            if not mc or not mc <= m or not sous_titre_de(court, nom):
                continue
            if (m - mc) & MOTS_SUITE or any(x.isdigit() and len(x) < 4 for x in m - mc):   # suite : autre œuvre
                continue
            remplace[nom] = remplace.get(court, court)
            break
    for c in retenus:
        if c.get("oeuvre") in remplace:
            c["oeuvre"] = remplace[c["oeuvre"]]


def est_collectif(nom, oeuvre=None):
    n = normaliser(nom)
    if COLLECTIFS.search(n):
        return True
    o = normaliser(oeuvre or "")
    return bool(o) and (n == o or (len(n) > 3 and (n in o or o in n)))


def album_de_troupe(id_album):
    """Album de spectacle ou de film : ses chansons sont créditées à au moins 3 chanteurs différents
    (sur l'album d'un artiste, tout est à son nom, même avec des invités)."""
    pistes = api(f"/album/{id_album}/tracks?limit=100").get("data", [])
    return len({normaliser(p.get("artist", {}).get("name", "")) for p in pistes}) >= 3


def titre_sans_oeuvre(titre, oeuvre):
    """« West Side Story: Act I: America » -> « America » ; retire aussi « (From "...") »."""
    t = re.sub(r"\s*[\(\[]\s*from\b[^\)\]]*[\)\]]", "", titre, flags=re.I).strip()
    o_norm = normaliser(oeuvre)
    if o_norm:   # « Cups (Pitch Perfect’s “When I’m Gone”) » : la parenthèse qui cite l'œuvre donnerait la réponse
        t = re.sub(r"\s*[\(\[][^\(\)\[\]]*[\)\]]",
                   lambda m: "" if o_norm in normaliser(m.group(0)) else m.group(0), t).strip() or t
    parties = re.split(r"\s*:\s+", t)
    if len(parties) > 1:
        tete, o = normaliser(parties[0]), normaliser(oeuvre)
        if tete and (tete in o or o in tete):
            t = parties[-1]
    if len(t) > 40:     # « An Irish Party in Third Class (includes "John Ryan's Polka"...) »
        t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t).strip() or t
    return t or titre


def identifier_oeuvre(c, albums):
    c["oeuvre"], c["compositeur"], c["interprete"], c["titre_court"] = None, None, None, c["titre"]
    if not c.get("id"):
        return
    piste = api(f"/track/{c['id']}")
    id_album = piste.get("album", {}).get("id")
    if id_album not in albums:
        albums[id_album] = api(f"/album/{id_album}")
    album = albums[id_album]
    titre_album = album.get("title", "")
    genres = {g.get("id") for g in album.get("genres", {}).get("data", [])}
    artiste_album = album.get("artist", {}).get("name", "")
    divers = normaliser(artiste_album) in ("various artists", "artistes divers", "multi interpretes")

    oeuvre = (oeuvre_citee(piste.get("title", "")) or oeuvre_citee(titre_album)
              or oeuvre_citee(c.get("titre_source")))       # ex. titre Spotify « - From "Cinderella" »
    if not oeuvre:
        propre = nettoyer_oeuvre(titre_album)
        if propre and normaliser_titre(propre) == normaliser_titre(c["titre"]):
            pass           # single du même nom que la chanson : ce n'est pas l'œuvre
        elif propre is None or album.get("record_type") == "compile":
            # compilation ou « L'Intégrale » : l'artiste peut être le spectacle lui-même (Mozart Opera Rock)
            if genres & GENRES_BO and artiste_album and not divers:
                oeuvre = artiste_album
        elif (genres & GENRES_BO or PREUVES_BO.search(titre_album) or est_collectif(artiste_album)
              or divers or normaliser(artiste_album) == normaliser(propre)
              or album.get("record_type") == "album" and album_de_troupe(id_album)):
            oeuvre = propre
        elif propre and (
                CLASSIQUE.search(f"{titre_album} {artiste_album}")
                or est_compositeur(artiste_album)
                or any(est_compositeur(n) for n in [c["artiste"]] +
                       [x.get("name", "") for x in piste.get("contributors", [])])):
            oeuvre = propre
    if not oeuvre:
        return
    c["oeuvre"] = oeuvre
    c["titre_court"] = titre_sans_oeuvre(c["titre"], oeuvre)
    noms = [c["artiste"]] + [x.get("name", "") for x in piste.get("contributors", [])]
    c["compositeur"] = next((n for n in noms if n and est_compositeur(n)), None)
    c["interprete"] = next((n for n in noms if n and not est_collectif(n, oeuvre)
                            and not est_compositeur(n)), None)


def enrichir_oeuvres(retenus, notes):
    afficher("\nRecherche des œuvres (film, série, spectacle) sur Deezer...")
    albums = {}

    def un(c):
        try:
            identifier_oeuvre(c, albums)
        except (Erreur, Introuvable):
            c["oeuvre"], c["compositeur"], c["interprete"], c["titre_court"] = None, None, None, c["titre"]

    with ThreadPoolExecutor(PARALLELE) as ex:
        list(ex.map(un, retenus))
    unifier_oeuvres(retenus)
    trouves = sum(1 for c in retenus if c.get("oeuvre"))
    afficher(f"  Œuvre identifiée pour {trouves} titres sur {len(retenus)}.")
    for n, c in enumerate(retenus, 1):
        if not c.get("oeuvre"):
            notes.append(f"Œuvre non identifiée pour la réponse {n:02d} (affichée « {texte_reponse(c)} ») : "
                         "à vérifier.")


def texte_reponse(c):
    if c.get("oeuvre"):
        details = f" (compositeur : {c['compositeur']})" if c.get("compositeur") else ""
        return f"{c['oeuvre']} — « {c['titre_court']} »{details}"
    base = c.get("reponse") or f"{c['artiste']} - {c['titre']}"
    return base + (f" ({c['note']})" if c.get("note") else "")


def oeuvres_par_defaut(args, source):
    if getattr(args, "audio_dir", None):
        return False
    if args.oeuvre is not None:
        return args.oeuvre
    # le thème peut se lire dans la source ou dans le nom choisi pour la vidéo (« blindtest comedies musicales »)
    return not (args.liste or args.audio_dir or getattr(args, "lignes", None)) and bool(
        THEMES_OEUVRE.search(normaliser(f"{source} {getattr(args, 'nom', '')}")))


# ---------- Vidéo YouTube complète (extrait + décompte, puis carte réponse) ----------

VIDEO_L, VIDEO_H, VIDEO_FPS = 2560, 1440, 30   # 1440p : YouTube la diffuse avec un meilleur codec, même en 1080p
# Encodage final : qualité élevée, sans paliers de couleur dans les zones sombres (aq-mode=3)
ENCODAGE = ["-c:v", "libx264", "-preset", "slow", "-crf", "17", "-x264-params", "aq-mode=3",
            "-profile:v", "high", "-pix_fmt", "yuv420p"]
DUREE_REPONSE = 5
CYAN, VIOLET, BLANC = "0x46D2FF", "0xC7A2FF", "0xFFFFFF"
if WINDOWS:
    DOSSIERS_POLICES = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
else:                                     # Mac (puis Linux)
    DOSSIERS_POLICES = [Path("/System/Library/Fonts/Supplemental"), Path("/System/Library/Fonts"),
                        Path("/Library/Fonts"), Path.home() / "Library" / "Fonts",
                        Path("/usr/share/fonts/truetype/dejavu")]
# polices Windows absentes du Mac : la plus proche parmi celles livrées avec macOS
POLICES_MAC = {"bahnschrift.ttf": "DIN Alternate Bold.ttf", "seguibl.ttf": "Arial Black.ttf",
               "seguisb.ttf": "Arial Bold.ttf", "segoeui.ttf": "Arial.ttf", "segoeuil.ttf": "Arial.ttf"}
EXT_IMAGES = (".png", ".jpg", ".jpeg", ".webp")


def px(v):
    """Mise en page pensée pour du 1080p : s'adapte à la résolution choisie."""
    return int(round(v * VIDEO_H / 1080))


def pour_filtre(chemin):
    """Chemin utilisable à l'intérieur d'un filtre ffmpeg (C: -> C\\:), sans guillemets : deux niveaux
    d'échappement, celui de l'option (\\ ' :) puis celui du graphe de filtres (\\ ' [ ] , ;). Avant, l'apostrophe
    était retirée du chemin : un dossier « O'Neil » (compte Windows, dossier temporaire) empêchait toute vidéo."""
    s = str(chemin).replace("\\", "/")
    for c in "\\':":
        s = s.replace(c, "\\" + c)
    return "".join("\\" + c if c in "\\'[],;" else c for c in s)


def police(nom):
    for n in (nom, POLICES_MAC.get(nom), "arialbd.ttf", "arial.ttf", "Arial Bold.ttf", "Arial.ttf",
              "DejaVuSans-Bold.ttf"):
        for d in DOSSIERS_POLICES:
            if n and (d / n).exists():
                return pour_filtre(d / n)
    raise Erreur("Aucune police trouvée dans " + str(DOSSIERS_POLICES[0]))


# chinois, japonais, coréen : absents des polices des cartes (avant, le titre s'affichait en carrés vides).
# Polices livrées avec Windows, puis avec macOS.
POLICES_ASIE = [
    (r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]", ["malgunbd.ttf", "malgun.ttf", "AppleSDGothicNeo.ttc"]),
    (r"[\u3040-\u30ff]", ["YuGothB.ttc", "msgothic.ttc", "ヒラギノ角ゴシック W6.ttc", "Hiragino Sans GB.ttc"]),
    (r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]", ["msyhbd.ttc", "msyh.ttc", "YuGothB.ttc", "Hiragino Sans GB.ttc"]),
]


def police_texte(contenu, nom):
    """Police d'un texte de carte : `nom`, sauf pour un texte chinois, japonais ou coréen (si une police adaptée est
    installée)."""
    for motif, noms in POLICES_ASIE:
        if re.search(motif, contenu or ""):
            for n in noms:
                for d in DOSSIERS_POLICES:
                    if (d / n).exists():
                        return pour_filtre(d / n)
            break
    return police(nom)


EXT_VIDEOS = (".mp4", ".mov", ".webm")


def cite_duree(fichier, duree):
    """'countdown 20.mp4' cite 20 ; 'countdown(2).mp4' ne cite ni 10, ni 20, ni 30."""
    return re.search(rf"(?<!\d){duree}(?!\d)", fichier.stem) is not None


def trouver_fichier(noms_preferes, extensions, exclure=(), garder=lambda f: True):
    """fond.png / decompte.mp4 en priorité, sinon le seul fichier du bon type dans le dossier."""
    for nom in noms_preferes:
        for ext in extensions:
            if (BASE / (nom + ext)).exists() and garder(BASE / (nom + ext)):
                return BASE / (nom + ext)
    trouves = [f for f in BASE.iterdir() if f.is_file() and f.suffix.lower() in extensions and garder(f)
               and not any(f.name.lower().startswith(e) for e in exclure)]
    if len(trouves) == 1:
        return trouves[0]
    mots = [sans_accents(n).lower() for n in noms_preferes]
    avec_mot = [f for f in trouves if any(m in sans_accents(f.name).lower() for m in mots)]
    if len(avec_mot) == 1:
        return avec_mot[0]
    return trouves or None     # plusieurs candidats : c'est ambigu, l'appelant le signale


def fichiers_video(duree):
    """Renvoie (fond, décompte, message d'erreur éventuel).
    Décompte : celui qui cite la durée du format (« countdown 20 ») s'il existe, sinon le décompte général."""
    fond = trouver_fichier(["fond", "background"], EXT_IMAGES)
    dedies = [f for f in BASE.iterdir() if f.is_file() and f.suffix.lower() in EXT_VIDEOS
              and not f.name.lower().startswith("blindtest") and cite_duree(f, duree)]
    if len(dedies) == 1:
        decompte = dedies[0]
    else:
        decompte = trouver_fichier(["decompte", "countdown"], EXT_VIDEOS, exclure=("blindtest",),
                                   garder=lambda f: not any(cite_duree(f, d)
                                                            for d in range(DUREE_MIN, DUREE_MAX + 1)))
    erreurs = []
    for quoi, f, nom in (("image de fond", fond, "fond.png"), ("vidéo de décompte", decompte, "decompte.mp4")):
        if f is None:
            erreurs.append(f"{quoi} introuvable dans {BASE} (nommez-la {nom})")
        elif isinstance(f, list):
            erreurs.append(f"plusieurs fichiers possibles pour l'{quoi} ({', '.join(x.name for x in f)}) : "
                           f"renommez le bon en {nom}")
    if erreurs:
        return None, None, " ; ".join(erreurs)
    return fond, decompte, None


def ffmpeg(*args):
    verifier_annulation()
    # montage vidéo : « Annuler » arrête aussi l'encodage en cours (une séquence en 1440p prend du temps)
    r = executer([OUTILS["ffmpeg"], "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
                 3600, annulable=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise Erreur("ffmpeg : " + (r.stderr.strip().splitlines() or ["erreur inconnue"])[-1])


def calque_texte(tmp, nom, contenu, fonte, taille, couleur, y):
    """Texte centré, lu depuis un fichier : aucun caractère du titre ne peut casser la commande."""
    f = Path(tmp) / f"{nom}.txt"
    f.write_text(contenu, encoding="utf-8")
    return (f"drawtext=fontfile={police_texte(contenu, fonte)}:textfile={pour_filtre(f)}:expansion=none:"
            f"fontsize={taille}:fontcolor={couleur}:x=(w-text_w)/2:y={y}")


def largeur_visuelle(texte):
    """Longueur en caractères « moyens » : un caractère chinois, japonais ou coréen en occupe deux."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in texte)


def ajuster_ligne(texte, taille_max, taille_min, largeur, facteur):
    """(texte, taille) : même calcul de taille qu'avant (largeur / (facteur × longueur)), mais la longueur compte
    double les caractères larges ; si le texte déborde encore à la taille minimale, il est raccourci avec « … »
    (avant, il sortait de l'image)."""
    taille = max(taille_min, min(taille_max, int(largeur / (facteur * max(largeur_visuelle(texte), 1)))))
    place = int(largeur / (facteur * taille))
    if largeur_visuelle(texte) > place:
        while texte and largeur_visuelle(texte) + 1 > place:
            texte = texte[:-1]
        texte = texte.rstrip(" ,;:-") + "…"
    return texte, taille


def couper_titre(titre):
    large = largeur_visuelle(titre) / max(len(titre), 1)     # 2 pour un titre tout en caractères larges
    for largeur in (22, 28, 34, 42):
        lignes = textwrap.wrap(titre, max(8, int(largeur / large))) or [titre]
        if len(lignes) <= 2:
            break
    if len(lignes) > 3:                     # au-delà de 3 lignes, la coupure se voit (« … ») au lieu d'un titre tronqué
        lignes = lignes[:3]
        lignes[2] = lignes[2].rstrip(" ,;:-") + "…"
    _, taille = ajuster_ligne(max(lignes, key=largeur_visuelle), px(112), px(46), px(1500), 0.58)
    return [ajuster_ligne(l, taille, taille, px(1500), 0.58)[0] for l in lignes], taille


def fond_youtube(fond, sortie):
    """Image de fond -> format YouTube 16:9 (recadrée pour remplir l'écran)."""
    ffmpeg("-i", fond, "-vf",
           f"scale={VIDEO_L}:{VIDEO_H}:force_original_aspect_ratio=increase:flags=lanczos,"
           f"crop={VIDEO_L}:{VIDEO_H}:(iw-{VIDEO_L})/2:(ih-{VIDEO_H})*0.62,format=rgb24",
           "-frames:v", 1, sortie)


def carte_reponse(n, grand, moyen, petit, fond_png, sortie, tmp):
    """grand : titre (ou œuvre) ; moyen : artiste (ou « titre ») ; petit : compositeur, facultatif."""
    lignes, taille = couper_titre(grand)
    hl = int(taille * 1.12)
    moyen, t_moy = ajuster_ligne(moyen, px(58), px(34), px(1700), 0.52)   # texte long : plus petit, puis « … »
    petit, t_pet = ajuster_ligne(petit, px(40), px(28), px(1700), 0.5) if petit else (petit, px(40))
    bloc = px(100) + len(lignes) * hl + px(30) + t_moy + (px(22) + t_pet if petit else 0)
    y0 = (VIDEO_H - bloc) // 2
    y_titre = y0 + px(100)
    y_moy = y_titre + len(lignes) * hl + px(30)
    calques = [calque_texte(tmp, "lab", f"RÉPONSE  {n:02d}", "bahnschrift.ttf", px(46), CYAN, y0)]
    calques += [calque_texte(tmp, f"t{i}", l, "seguibl.ttf", taille, BLANC, y_titre + i * hl)
                for i, l in enumerate(lignes)]
    calques.append(calque_texte(tmp, "moy", moyen, "seguisb.ttf", t_moy, VIOLET, y_moy))
    if petit:
        calques.append(calque_texte(tmp, "pet", petit, "segoeui.ttf", t_pet, "0xB9C3E6", y_moy + t_moy + px(22)))
    deco = f"drawbox=x=(iw-{px(220)})/2:y={y0 + px(66)}:w={px(220)}:h={px(4)}:color={CYAN}@0.9:t=fill"
    halo = ",".join(c.replace(f"fontcolor={BLANC}", f"fontcolor={CYAN}") for c in calques)
    vide = f"color=c=black@0:s={VIDEO_L}x{VIDEO_H},format=rgba"
    filtre = (
        f"[0]eq=brightness=-0.08[bg];"
        f"{vide},drawbox=x=0:y={y0 - px(70)}:w=iw:h={bloc + px(140)}:color=0x05061A@0.6:t=fill,"
        f"gblur=sigma={px(40)}[bande];"
        f"{vide},{halo},{deco},gblur=sigma={px(14)}[halo];"
        f"[bg][bande]overlay=format=auto[b1];[b1][halo]overlay=format=auto,{deco},{','.join(calques)}[v]")
    ffmpeg("-i", fond_png, "-filter_complex", filtre, "-map", "[v]", "-frames:v", 1, sortie)


DOSSIER_SLIDES = BASE / "slides"
SLIDES = {
    "intro": {"duree": 8, "elements": [
        ("BLIND TEST", "bahnschrift.ttf", 46, CYAN, 0),
        ("Bonjour et bienvenue", "seguibl.ttf", 104, BLANC, 40),
        ("sur ce blind test !", "seguibl.ttf", 104, BLANC, 6),
        ("RÈGLES", "bahnschrift.ttf", 46, CYAN, 90),
        ("1 point par bonne réponse", "seguisb.ttf", 64, BLANC, 26),
        ("le titre  ·  l'artiste  ·  l'œuvre", "seguisb.ttf", 58, VIOLET, 16),
    ]},
    "fin": {"duree": 8, "elements": [
        ("BLIND TEST", "bahnschrift.ttf", 46, CYAN, 0),
        ("Merci d'avoir joué !", "seguibl.ttf", 112, BLANC, 40),
        ("N'hésitez pas à vous abonner", "seguisb.ttf", 62, VIOLET, 60),
        ("et à suivre la chaîne pour plus de blind tests", "seguisb.ttf", 52, VIOLET, 14),
        ("BOUTON:S'ABONNER", "bahnschrift.ttf", 54, BLANC, 70),
    ]},
}


def slide_png(elements, fond_png, sortie, tmp):
    """Texte centré sur le fond, avec le même halo néon que les cartes réponses."""
    hauteurs = [px(taille) + px(ecart) for _, _, taille, _, ecart in elements]
    bouton_h = px(110)
    total = sum(hauteurs) + sum(bouton_h - px(t) for txt, _, t, _, _ in elements if txt.startswith("BOUTON:"))
    y = (VIDEO_H - total) // 2
    calques, boites = [], []
    for i, (texte, fonte, taille, couleur, ecart) in enumerate(elements):
        y += px(ecart)
        if texte.startswith("BOUTON:"):
            texte, larg = texte[len("BOUTON:"):], px(460)
            boites.append(f"drawbox=x=(iw-{larg})/2:y={y}:w={larg}:h={bouton_h}:color=0xE62B4E@0.95:t=fill")
            calques.append(calque_texte(tmp, f"e{i}", texte, fonte, px(taille), couleur,
                                        y + (bouton_h - px(taille)) // 2 - px(4)))
            y += bouton_h
        else:
            calques.append(calque_texte(tmp, f"e{i}", texte, fonte, px(taille), couleur, y))
            y += px(taille)
    y_deco = (VIDEO_H - total) // 2 + px(elements[0][2]) + px(16)
    deco = f"drawbox=x=(iw-{px(220)})/2:y={y_deco}:w={px(220)}:h={px(4)}:color={CYAN}@0.9:t=fill"
    halo = ",".join(c.replace(f"fontcolor={BLANC}", f"fontcolor={CYAN}") for c in calques)
    vide = f"color=c=black@0:s={VIDEO_L}x{VIDEO_H},format=rgba"
    haut = (VIDEO_H - total) // 2
    filtre = (
        f"[0]eq=brightness=-0.08[bg];"
        f"{vide},drawbox=x=0:y={haut - px(90)}:w=iw:h={total + px(180)}:color=0x05061A@0.6:t=fill,"
        f"gblur=sigma={px(40)}[bande];"
        f"{vide},{','.join(boites + [halo, deco])},gblur=sigma={px(14)}[halo];"
        f"[bg][bande]overlay=format=auto[b1];[b1][halo]overlay=format=auto,"
        f"{','.join(boites + [deco] + calques)}[v]")
    ffmpeg("-i", fond_png, "-filter_complex", filtre, "-map", "[v]", "-frames:v", 1, sortie)


def creer_slides():
    """slides/intro.png + intro.mp4 et slides/fin.png + fin.mp4 (fondu d'entrée et de sortie)."""
    verifier_outils()
    fond = trouver_fichier(["fond", "background"], EXT_IMAGES)
    if not isinstance(fond, Path):
        raise Erreur("Image de fond introuvable ou ambiguë : nommez-la fond.png.")
    DOSSIER_SLIDES.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        fond_png = tmp / "fond.png"
        fond_youtube(fond, fond_png)
        for nom, s in SLIDES.items():
            png, mp4 = DOSSIER_SLIDES / f"{nom}.png", DOSSIER_SLIDES / f"{nom}.mp4"
            slide_png(s["elements"], fond_png, png, tmp)
            d = s["duree"]
            ffmpeg("-loop", 1, "-framerate", VIDEO_FPS, "-t", d, "-i", png,
                   "-f", "lavfi", "-t", d, "-i", "anullsrc=r=44100:cl=stereo",
                   "-vf", f"fade=t=in:st=0:d=0.6,fade=t=out:st={d - 0.6}:d=0.6,format=yuv420p",
                   "-map", "0:v", "-map", "1:a", "-t", d, *ENCODAGE, "-c:a", "aac", "-b:a", "128k",
                   "-movflags", "+faststart", mp4)
            afficher(f"Créé : {png}  et  {mp4.name} ({d} s)")


MARQUE_FOND_INCLUS = "blindtest:fond-inclus"


def fond_inclus(video):
    """Les décomptes créés par ce script portent une marque : ils contiennent déjà le fond."""
    r = executer([OUTILS["ffprobe"], "-v", "error", "-show_entries", "format_tags=comment",
                  "-of", "default=nw=1:nk=1", str(video)], 60, text=True)
    return r.stdout.strip() == MARQUE_FOND_INCLUS


def creer_decompte(duree, fond, sortie):
    """Décompte de `duree` secondes sur le fond : anneau néon qui se vide, chiffre qui pulse
    à chaque seconde, passage au rose pendant les 3 dernières secondes."""
    taille = px(700)
    c = taille // 2
    fin = f"gte(T,{duree - 3})"
    dist = f"hypot(X-{c},Y-{c})"
    angle = f"mod(atan2(X-{c},{c}-Y)+2*PI,2*PI)/(2*PI)"        # 0 en haut, sens horaire
    anneau = f"clip({px(10.5)}-abs({dist}-{px(270)}),0,1)"
    cercle = f"clip({px(2)}-abs({dist}-{px(318)}),0,1)"
    alpha = f"255*{anneau}*if(lte({angle},1-T/{duree}),1,0.22)+110*{cercle}"
    geq = f"geq=r='if({fin},255,70)':g='if({fin},110,210)':b='if({fin},215,255)':a='{alpha}'"
    pulse = "(1+0.14*max(0,1-5*(t-floor(t))))"

    def chiffre(couleur, bord, quand):
        return (f"drawtext=fontfile={police('segoeuil.ttf')}:text='%{{eif\\:ceil({duree}-t)\\:d}}':"
                f"fontsize='{px(250)}*{pulse}':x=(w-text_w)/2:y=(h-text_h)/2-{px(18)}:fontcolor={couleur}:"
                f"borderw={px(3)}:bordercolor={bord}@0.7:enable='{quand}'")

    filtre = (f"color=c=black@0:s={taille}x{taille}:r={VIDEO_FPS}:d={duree},format=rgba,{geq},"
              f"{chiffre('0xF4EAFF', CYAN, f'lt(t,{duree - 3})')},"
              f"{chiffre('0xFFE3F6', '0xFF6EC7', f'gte(t,{duree - 3})')},"
              f"split[a][b];[b]gblur=sigma={px(18)}[g];"
              f"[0:v]fps={VIDEO_FPS},format=rgba[bg];[bg][g]overlay=(W-w)/2:(H-h)/2[t1];"
              f"[t1][a]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]")
    with tempfile.TemporaryDirectory() as tmp:
        fond_png = Path(tmp) / "fond.png"
        fond_youtube(fond, fond_png)
        ffmpeg("-loop", 1, "-framerate", VIDEO_FPS, "-t", duree, "-i", fond_png,
               "-f", "lavfi", "-t", duree, "-i", "anullsrc=r=44100:cl=stereo",
               "-filter_complex", filtre, "-map", "[v]", "-map", "1:a", "-t", duree, *ENCODAGE,
               "-c:a", "aac", "-b:a", "128k", "-metadata", f"comment={MARQUE_FOND_INCLUS}",
               "-movflags", "+faststart", sortie)


def creer_decomptes(durees=(20, 30)):
    verifier_outils()
    fond = trouver_fichier(["fond", "background"], EXT_IMAGES)
    if not isinstance(fond, Path):
        raise Erreur("Image de fond introuvable ou ambiguë : nommez-la fond.png.")
    for d in durees:
        sortie = BASE / f"countdown {d}.mp4"
        afficher(f"Création de « {sortie.name} » ({d} s, fond : {fond.name})...")
        provisoire = BASE / f"_countdown {d}.tmp.mp4"
        try:
            creer_decompte(d, fond, provisoire)
            os.replace(provisoire, sortie)
        except OSError:
            raise Erreur(f"Impossible de remplacer {sortie.name} : fichier ouvert dans un autre programme ?")
        finally:
            provisoire.unlink(missing_ok=True)
    afficher("Décomptes créés. Ils seront utilisés automatiquement pour les options 2 (20 s) et 3 (30 s).")


def gabarit_extrait(fond_png, decompte, duree, sortie):
    """Fond + décompte pendant l'extrait. Le noir du décompte devient transparent (fusion « écran »).
    Décompte plus long que l'extrait : accéléré ; plus court : il démarre pour finir avec l'extrait."""
    dc = duree_audio(decompte)
    if dc <= 0:
        raise Erreur(f"vidéo de décompte illisible : {decompte.name}")
    inclus = fond_inclus(decompte)
    if duree <= dc + 0.05:
        cd = f"setpts=PTS*{min(1, duree / dc):.6f},fps={VIDEO_FPS},scale={VIDEO_L}:{VIDEO_H}:flags=lanczos"
    else:
        attente = "start_mode=clone" if inclus else "color=black"
        cd = (f"fps={VIDEO_FPS},scale={VIDEO_L}:{VIDEO_H}:flags=lanczos,"
              f"tpad=start_duration={duree - dc:.3f}:{attente}")
    if inclus:   # décompte créé par ce script : il contient déjà le fond, on le prend tel quel
        filtre = f"[1:v]{cd},tpad=stop_mode=clone:stop_duration=1,trim=duration={duree},format=yuv420p[v]"
    else:
        filtre = (f"[1:v]{cd},format=gbrp,trim=duration={duree}[cd];[0:v]format=gbrp[bg];"
                  f"[bg][cd]blend=all_mode=screen,format=yuv420p[v]")
    ffmpeg("-loop", 1, "-framerate", VIDEO_FPS, "-t", duree, "-i", fond_png, "-i", decompte,
           "-filter_complex", filtre, "-map", "[v]", "-t", duree, "-an",
           "-c:v", "libx264", "-preset", "veryfast", "-qp", 0, sortie)   # intermédiaire sans perte


def duree_reponse(dossier, duree):
    """Durée de la carte réponse : 5 s, ou plus quand la musique continue (fichier plus long que la devinette)."""
    longueur = duree_audio(dossier / "01.mp3") if (dossier / "01.mp3").exists() else duree
    return max(DUREE_REPONSE, round(longueur - duree))


def segment_video(n, gabarit, carte, duree, sortie, tmp, reponse=DUREE_REPONSE):
    """« N° 07 » + décompte pendant l'extrait, puis la carte réponse (`reponse` s, apparition en fondu)."""
    numero = calque_texte(tmp, f"num{n}", f"N° {n:02d}", "bahnschrift.ttf", px(78), BLANC, px(60))
    numero += f":borderw={px(3)}:bordercolor={CYAN}@0.55"
    filtre = (f"[0:v]{numero},setsar=1[a];"
              f"[1:v]fps={VIDEO_FPS},format=yuv420p,trim=duration={reponse},"
              f"fade=t=in:st=0:d=0.4,setsar=1[b];[a][b]concat=n=2:v=1:a=0[v]")
    ffmpeg("-i", gabarit, "-loop", 1, "-framerate", VIDEO_FPS, "-t", reponse, "-i", carte,
           "-filter_complex", filtre, "-map", "[v]", "-an", "-r", VIDEO_FPS, *ENCODAGE, sortie)


def artiste_titre(c):
    rep = c.get("reponse")
    if rep and " - " in rep:
        a, t = rep.split(" - ", 1)
        return a.strip(), t.strip()
    return c["artiste"], c["titre"]


def segment_slide(png, duree, sortie):
    """Slide d'intro ou de fin : image fixe avec fondu, encodée comme les autres séquences."""
    ffmpeg("-loop", 1, "-framerate", VIDEO_FPS, "-t", duree, "-i", png,
           "-vf", f"scale={VIDEO_L}:{VIDEO_H}:flags=lanczos,setsar=1,fade=t=in:st=0:d=0.6,"
                  f"fade=t=out:st={duree - 0.6}:d=0.6,format=yuv420p",
           "-an", "-r", VIDEO_FPS, *ENCODAGE, sortie)


def preparer_slides(fond_png, tmp):
    """slides/intro.png et slides/fin.png : ceux du dossier s'ils existent (modifiables), sinon créés."""
    DOSSIER_SLIDES.mkdir(exist_ok=True)
    for nom, s in SLIDES.items():
        png = DOSSIER_SLIDES / f"{nom}.png"
        if not png.exists():
            sous = tmp / f"slide_{nom}"
            sous.mkdir()
            slide_png(s["elements"], fond_png, png, sous)
    return DOSSIER_SLIDES / "intro.png", DOSSIER_SLIDES / "fin.png"


def fichiers_video_par_defaut(duree):
    """Première vidéo sur un PC neuf : sans image de fond ni décompte, on en crée (fond.png, « countdown N.mp4 »).
    Ils sont ensuite réutilisés ; on peut les remplacer par les siens (même nom)."""
    fond = trouver_fichier(["fond", "background"], EXT_IMAGES)
    if fond is None:
        afficher("Pas d'image de fond : création d'un fond par défaut (fond.png, remplaçable par la vôtre)...")
        ffmpeg("-f", "lavfi", "-i", f"gradients=s={VIDEO_L}x{VIDEO_H}:c0=0x2a1f6e:c1=0x05061a:x0={VIDEO_L // 2}:y0=0:"
               f"x1={VIDEO_L // 2}:y1={VIDEO_H}:nb_colors=2", "-frames:v", 1, "-vf", "vignette=PI/4", BASE / "fond.png")
        fond = BASE / "fond.png"
    if not isinstance(fond, Path):
        return                                           # plusieurs images possibles : fichiers_video() le signale
    _, decompte, _ = fichiers_video(duree)
    if decompte is None:
        afficher(f"Pas de vidéo de décompte : création de « countdown {duree}.mp4 » (une seule fois, environ 1 min)...")
        provisoire = BASE / f"_countdown {duree}.tmp.mp4"
        try:
            creer_decompte(duree, fond, provisoire)
            os.replace(provisoire, BASE / f"countdown {duree}.mp4")
        finally:
            provisoire.unlink(missing_ok=True)


def decompte_sur_mesure(duree):
    """Durée libre (ex. 15 s) plus longue que le décompte général : on crée une fois « countdown 15.mp4 »
    (même style que ceux de 20 et 30 s), réutilisé ensuite. Sinon le chiffre ne démarrerait qu'en cours d'extrait."""
    fond, decompte, erreur = fichiers_video(duree)
    if erreur or cite_duree(decompte, duree) or duree <= duree_audio(decompte) + 0.5:
        return
    sortie = BASE / f"countdown {duree}.mp4"
    provisoire = BASE / f"_countdown {duree}.tmp.mp4"
    afficher(f"Création du décompte de {duree} s (une seule fois, environ 1 min)...")
    try:
        creer_decompte(duree, fond, provisoire)
        os.replace(provisoire, sortie)
    finally:
        provisoire.unlink(missing_ok=True)


def monter_video(retenus, dossier_lot, duree, notes, sortie=None, slides=True):
    fichiers_video_par_defaut(duree)
    decompte_sur_mesure(duree)
    fond, decompte, erreur = fichiers_video(duree)
    if erreur:
        afficher(f"\nVidéo non créée : {erreur}.")
        notes.append(f"Vidéo non créée : {erreur}.")
        return
    afficher(f"\nMontage de la vidéo YouTube (fond : {fond.name}, décompte : {decompte.name})...")
    nb = len(retenus)
    reponse = duree_reponse(dossier_lot, duree)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        fond_png, gabarit = tmp / "fond.png", tmp / "gabarit.mp4"
        fond_youtube(fond, fond_png)
        gabarit_extrait(fond_png, decompte, duree, gabarit)

        def un(n):
            c = retenus[n - 1]
            sous = tmp / f"s{n}"
            sous.mkdir()
            if c.get("oeuvre"):
                details = f"Compositeur : {c['compositeur']}" if c.get("compositeur") else None
                carte_reponse(n, c["oeuvre"], f"« {c['titre_court']} »", details,
                              fond_png, sous / "carte.png", sous)
            else:
                artiste, titre = artiste_titre(c)
                carte_reponse(n, titre, artiste, c.get("note"), fond_png, sous / "carte.png", sous)
            segment_video(n, gabarit, sous / "carte.png", duree, tmp / f"seg{n:03d}.mp4", sous, reponse)

        faits = 0
        with ThreadPoolExecutor(3) as ex:
            for _ in ex.map(un, range(1, nb + 1)):
                faits += 1
                if faits % 10 == 0 or faits == nb:
                    afficher(f"  {faits}/{nb} séquences prêtes")

        d_intro = d_fin = 0
        fichiers = [f"seg{n:03d}.mp4" for n in range(1, nb + 1)]
        if slides:
            intro, fin = preparer_slides(fond_png, tmp)
            d_intro, d_fin = SLIDES["intro"]["duree"], SLIDES["fin"]["duree"]
            segment_slide(intro, d_intro, tmp / "slide_intro.mp4")
            segment_slide(fin, d_fin, tmp / "slide_fin.mp4")
            fichiers = ["slide_intro.mp4"] + fichiers + ["slide_fin.mp4"]
            afficher("  Slides d'intro et de fin ajoutées")

        # image : assemblage sans réencodage ; son : extrait (avec sa suite pendant la réponse, ou du silence)
        # calé à l'image près
        liste = tmp / "liste.txt"
        liste.write_text("".join(f"file '{f}'\n" for f in fichiers), encoding="utf-8")
        ffmpeg("-f", "concat", "-safe", 0, "-i", liste, "-c", "copy", tmp / "image.mp4")
        entrees = []
        for n in range(1, nb + 1):
            entrees += ["-i", dossier_lot / f"{n:02d}.mp3"]
        pistes = "".join(f"[{i}:a]apad=whole_dur={duree + reponse},atrim=0:{duree + reponse}[a{i}];"
                         for i in range(nb))
        filtre = pistes + "".join(f"[a{i}]" for i in range(nb)) + f"concat=n={nb}:v=0:a=1"
        if slides:   # silence pendant l'intro et la fin
            filtre += f",adelay={d_intro * 1000}:all=1,apad=pad_dur={d_fin}"
        filtre += "[a]"
        ffmpeg(*entrees, "-filter_complex", filtre, "-map", "[a]", "-c:a", "aac", "-b:a", "256k",
               "-ar", "44100", tmp / "son.m4a")
        ffmpeg("-i", tmp / "image.mp4", "-i", tmp / "son.m4a", "-map", "0:v", "-map", "1:a",
               "-c", "copy", "-movflags", "+faststart", "-shortest", sortie or dossier_lot / "blindtest.mp4")
    total = nb * (duree + reponse) + d_intro + d_fin
    afficher(f"  Vidéo prête ({total // 60} min {total % 60:02d} s)")


# ---------- Historique ----------

def lire_historique():
    for f in (FICHIER_HISTORIQUE, FICHIER_HISTORIQUE.with_suffix(".json.bak")):
        if f.exists():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(data.get("lancements"), list):
                    if f != FICHIER_HISTORIQUE:
                        afficher("Attention : historique abîmé, la copie de sauvegarde est utilisée.")
                    return data
            except (ValueError, OSError, AttributeError):
                afficher(f"Attention : fichier {f.name} illisible.")
    return {"lancements": []}


def ecrire_historique(data):
    tmp = FICHIER_HISTORIQUE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    if FICHIER_HISTORIQUE.exists():
        shutil.copy2(FICHIER_HISTORIQUE, FICHIER_HISTORIQUE.with_suffix(".json.bak"))
    remplacer_fichier(tmp, FICHIER_HISTORIQUE)


def titres_bloques(historique, blocage):
    derniers = historique["lancements"][-blocage:] if blocage > 0 else []
    return {t["cle"] for l in derniers for t in l["titres"]}


def lire_lot(dest):
    """Réponses d'un lot existant : lot.json s'il existe, sinon reponses.txt (anciens lots)."""
    fichier = dest / "reponses.txt"
    if not fichier.exists():
        raise Erreur(f"Pas de reponses.txt dans {dest} : lancez d'abord un blind test dans ce format.")
    texte = fichier.read_text(encoding="utf-8")
    source = next((l[len("Source : "):] for l in texte.splitlines() if l.startswith("Source : ")), "")
    if (dest / "lot.json").exists():
        return json.loads((dest / "lot.json").read_text(encoding="utf-8")), source, texte
    retenus = []
    for ligne in texte.splitlines():
        m = re.match(r"^(\d+)\.\s+(.+)$", ligne.strip())
        if m:
            t = m.group(2)
            a, ti = t.split(" - ", 1) if " - " in t else ("", t)
            retenus.append({"reponse": t, "artiste": a.strip(), "titre": ti.strip()})
    # identifiants Deezer retrouvés dans l'historique (même liste de titres, dans le même ordre)
    for lanc in reversed(lire_historique()["lancements"]):
        titres = lanc["titres"]
        if [f"{t['artiste']} - {t['titre']}" for t in titres] == [c["reponse"] for c in retenus]:
            for c, t in zip(retenus, titres):
                c["id"] = t.get("id")
            break
    return retenus, source, texte


# ---------- Retouches d'un lot existant (éditeur de réponses de la page web) ----------

COMPOSITEURS = {normaliser(n) for n in (
    "Andrew Lloyd Webber", "Stephen Sondheim", "Alan Menken", "Stephen Schwartz", "Claude-Michel Schönberg",
    "Richard Rodgers", "Oscar Hammerstein II", "Leonard Bernstein", "Hans Zimmer", "John Williams", "Howard Ashman",
    "Tim Rice", "Benj Pasek", "Justin Paul", "Pasek & Paul", "Kristen Anderson-Lopez", "Robert Lopez", "Frank Wildhorn",
    "Alain Boublil", "Luc Plamondon", "Gérard Presgurvic", "Cole Porter", "Irving Berlin", "George Gershwin",
    "Jerry Herman", "John Kander", "Fred Ebb", "Marvin Hamlisch", "Jule Styne", "Frank Loesser", "Harold Arlen",
    "Sherman Brothers", "Richard M. Sherman", "Michel Legrand", "Ennio Morricone", "Alexandre Desplat",
    "Johann Sebastian Bach", "J. S. Bach", "Wolfgang Amadeus Mozart", "Ludwig van Beethoven",
    "Frédéric Chopin", "Frederic Chopin", "Antonio Vivaldi", "Pyotr Ilyich Tchaikovsky",
    "Piotr Ilitch Tchaïkovski", "Claude Debussy", "Maurice Ravel", "George Frideric Handel",
    "Georg Friedrich Haendel", "Joseph Haydn", "Franz Schubert", "Robert Schumann",
    "Johannes Brahms", "Felix Mendelssohn", "Richard Wagner", "Giuseppe Verdi",
    "Giacomo Puccini", "Gustav Mahler", "Igor Stravinsky", "Sergei Rachmaninoff",
    "Serge Rachmaninov", "Camille Saint-Saens", "Camille Saint-Saëns", "Edvard Grieg",
    "Johann Strauss", "Johann Strauss II", "Franz Liszt", "Dmitri Shostakovich",
    "Aaron Copland", "Philip Glass")}


def est_compositeur(nom, tags=None):
    """Distingue un compositeur d'un interprète, y compris les compositeurs absents de la liste historique."""
    cle = normaliser(nom)
    if cle in COMPOSITEURS:
        return True
    texte_tags = " ".join(str(tags.get(k, "")).strip() for k in ("composer", "compositor", "author")
                         if isinstance(tags, dict)).strip()
    if not cle or not texte_tags:
        return False
    texte = normaliser(texte_tags)
    return cle in texte or texte in cle


def entete_reponses(dest):
    try:
        return (dest / "reponses.txt").read_text(encoding="utf-8").split("\n\n", 1)[0]
    except OSError:
        return f"Blind test du {datetime.now().strftime('%d/%m/%Y %H:%M')}"


def reecrire_reponses(dest, retenus, entete=None):
    """lot.json et reponses.txt après une retouche (l'en-tête du lot est conservé)."""
    entete = entete or entete_reponses(dest)
    ecrire_lot(retenus, dest)
    lignes = [f"{n:02d}. {texte_reponse(c)}" for n, c in enumerate(retenus, 1)]
    tmp = dest / "reponses.txt.tmp"
    tmp.write_text(entete + "\n\n" + "\n".join(lignes) + "\n", encoding="utf-8")
    remplacer_fichier(tmp, dest / "reponses.txt")


def debut_du_lot(dest):
    m = re.search(r"départ à ([\d,.]+) s", entete_reponses(dest))
    return float(m.group(1).replace(",", ".")) if m else 0.0


def longueur_du_lot(dest, n, duree, debut):
    """Longueur des fichiers du lot (devinette + suite pendant la réponse), mesurée sur un autre extrait : un lot local
    a des fichiers de duree + 5 s ; un extrait Deezer remplaçant de 30 s y allongeait toutes les cartes réponses."""
    for m in [m for m in range(1, 1000) if m != n][:3]:
        f = dest / f"{m:02d}.mp3"
        if f.exists():
            mesure = duree_audio(f)
            if mesure > 0:
                return max(float(duree), min(round(mesure, 1), DUREE_PREVIEW - debut))
    return DUREE_PREVIEW - debut if musique_continue(duree) else duree


def remplacer_extrait(dest, n, cand, duree, oeuvre=False):
    """Remplace l'extrait n° n par un autre morceau Deezer (même départ, même longueur que le reste du lot).
    Tout ou rien : le nouveau son n'est en place que si lot.json et reponses.txt le décrivent aussi. La vidéo n'est
    pas refaite ici (l'atelier la signale « à refaire ») : elle n'est jamais effacée."""
    with verrou_generation():
        verifier_outils()
        retenus = json.loads((dest / "lot.json").read_text(encoding="utf-8"))
        if not 1 <= n <= len(retenus):
            raise Erreur(f"Pas de question n° {n} dans ce lot.")
        debut = min(debut_du_lot(dest), debut_maxi(duree))    # lot local : départ choisi dans un morceau complet
        longueur = longueur_du_lot(dest, n, duree, debut)
        DOSSIER_TRAVAIL.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=DOSSIER_TRAVAIL) as tmp:
            cible = Path(tmp) / f"{n:02d}.mp3"
            afficher(f"Téléchargement et découpe de « {cand['artiste']} - {cand['titre']} »...")
            raison = traiter(cand, cible, tmp, debut, longueur)
            if raison:
                raise Erreur(f"Extrait impossible pour ce morceau : {raison}. Choisissez-en un autre.")
            nouveau = {k: cand.get(k) for k in ("id", "artiste", "titre")}
            nouveau["reponse"] = f"{cand['artiste']} - {cand['titre']}"
            # langue et famille d'une liste restent ; les fausses propositions d'un dossier local aussi
            for k in ("note", "famille", "audio_leurres"):
                if retenus[n - 1].get(k):
                    nouveau[k] = retenus[n - 1][k]
            if oeuvre:
                afficher("Recherche de l'œuvre (film, spectacle)...")
                try:
                    identifier_oeuvre(nouveau, {})
                except (Erreur, Introuvable):
                    pass
            nouveaux = list(retenus)
            nouveaux[n - 1] = {k: v for k, v in nouveau.items() if v is not None}
            son = dest / f"{n:02d}.mp3"
            sauvegarde = Path(tmp) / "ancien.mp3"
            anciens_textes = {f: (dest / f).read_bytes() for f in ("lot.json", "reponses.txt") if (dest / f).exists()}
            if son.exists():
                shutil.copy2(son, sauvegarde)
            try:
                remplacer_fichier(cible, son)
            except OSError:
                raise FichierVerrouille(f"{n:02d}.mp3 est ouvert dans un autre programme : "
                                        "fermez-le puis réessayez.")
            try:
                reecrire_reponses(dest, nouveaux)
            except BaseException as e:
                # lot.json ou reponses.txt bloqué : on remet l'ancien son et les anciennes réponses, sinon le quiz
                # annoncerait l'ancienne réponse sur le nouveau son
                for f, contenu in anciens_textes.items():
                    try:
                        (dest / f).write_bytes(contenu)
                    except OSError:
                        pass
                try:
                    if sauvegarde.exists():
                        remplacer_fichier(sauvegarde, son)
                except OSError:
                    pass
                if isinstance(e, OSError):
                    raise FichierVerrouille(f"lot.json ou reponses.txt est ouvert dans un autre programme : la "
                                            f"question {n:02d} n'a pas été remplacée. Fermez-le puis réessayez.")
                raise
        try:
            DOSSIER_TRAVAIL.rmdir()
        except OSError:
            pass
        if next(dest.glob("*.mp4"), None):
            afficher("La vidéo contient encore l'ancien extrait : refaites-la pour la mettre à jour.")
        afficher(f"Question {n:02d} remplacée : {texte_reponse(nouveaux[n - 1])}")
        return nouveaux[n - 1]


def garder_essai(essai, dest):
    """Un essai réussi devient le blind test officiel : l'ancien est archivé et les titres entrent dans l'historique."""
    with verrou_generation():
        retenus = json.loads((essai / "lot.json").read_text(encoding="utf-8"))
        entete = "\n".join(l for l in entete_reponses(essai).splitlines() if not l.startswith("Mode essai"))
        source = next((l[len("Source : "):] for l in entete.splitlines() if l.startswith("Source : ")), "essai")
        provisoire = DOSSIER_TRAVAIL / f"nouveau_{dest.name}"
        shutil.rmtree(provisoire, ignore_errors=True)
        DOSSIER_TRAVAIL.mkdir(exist_ok=True)
        try:
            os.replace(essai, provisoire)
        except OSError:
            raise FichierVerrouille(f"Un fichier de {essai.name} est ouvert dans un autre programme "
                                    "(lecteur audio ?) : fermez-le puis réessayez.")
        try:
            reecrire_reponses(provisoire, retenus, entete)
            archive = installer(provisoire, dest, archiver=True)
        except Exception:
            if provisoire.exists() and not essai.exists():
                os.replace(provisoire, essai)        # rien n'a bougé : l'essai reste un essai
            raise
        shutil.rmtree(provisoire, ignore_errors=True)
        try:
            DOSSIER_TRAVAIL.rmdir()
        except OSError:
            pass
        historique = lire_historique()
        historique["lancements"].append({
            "date": datetime.now().strftime("%d/%m/%Y %H:%M"), "option": None,
            "duree": int(dest.name[len("extraits_"):-1]), "source": source,
            "titres": [{"cle": cle_titre(c["artiste"], c["titre"]), "artiste": c["artiste"], "titre": c["titre"],
                        "id": c.get("id")} for c in retenus]})
        historique["lancements"] = historique["lancements"][-100:]
        ecrire_historique(historique)
        return archive


def video_seule(duree, nom=None, oeuvres=None, slides=True, dest=None):
    """Monte la vidéo à partir des extraits et des réponses déjà présents (sans tirage)."""
    with verrou_generation():
        return _video_seule(duree, nom, oeuvres, slides, dest)


def _video_seule(duree, nom, oeuvres, slides, dest):
    verifier_outils()
    dest = dest or BASE / f"extraits_{duree}s"
    retenus, source, texte = lire_lot(dest)
    manquants = [f"{n:02d}.mp3" for n in range(1, len(retenus) + 1) if not (dest / f"{n:02d}.mp3").exists()]
    if not retenus or manquants:
        raise Erreur(f"Extraits manquants dans {dest} : {', '.join(manquants) or 'aucune réponse lue'}.")
    afficher(f"{len(retenus)} extraits et réponses trouvés dans {dest.name}.")
    notes = []
    if oeuvres is None:   # lot déjà enrichi (œuvres trouvées ou corrigées à la main) : on les garde
        oeuvres = (any(c.get("oeuvre") for c in retenus)
                   or bool(THEMES_OEUVRE.search(normaliser(f"{source} {nom or ''}"))))
    if oeuvres and not any("oeuvre" in c for c in retenus):
        if not all(c.get("id") for c in retenus):
            raise Erreur("Impossible de retrouver les morceaux sur Deezer pour ce lot (lancement annulé ou "
                         "mode essai ?). Relancez sans --oeuvre, ou refaites un tirage.")
        enrichir_oeuvres(retenus, notes)
        # la fiche réponses doit correspondre à la vidéo : on la réécrit avec les œuvres
        entete = texte.split("\n\n", 1)[0]
        lignes = [f"{n:02d}. {texte_reponse(c)}" for n, c in enumerate(retenus, 1)]
        (dest / "reponses.txt.tmp").write_text(entete + "\n\n" + "\n".join(lignes) + "\n", encoding="utf-8")
        remplacer_fichier(dest / "reponses.txt.tmp", dest / "reponses.txt")
        ecrire_lot(retenus, dest)
    elif oeuvres is False:
        for c in retenus:
            c.pop("oeuvre", None)
    DOSSIER_TRAVAIL.mkdir(exist_ok=True)
    provisoire = DOSSIER_TRAVAIL / f"blindtest_{duree}s.mp4"
    try:
        monter_video(retenus, dest, duree, notes, sortie=provisoire, slides=slides)
        if not provisoire.exists():
            raise Erreur(notes[-1] if notes else "vidéo non créée")
        try:
            for ancienne in dest.glob("*.mp4"):     # une seule vidéo par dossier
                if ancienne.name != nom_video(nom):
                    ancienne.unlink()
            remplacer_fichier(provisoire, dest / nom_video(nom))
        except OSError:
            raise Erreur(f"Impossible de remplacer la vidéo dans {dest} : le fichier est ouvert dans un "
                         "autre programme (lecteur vidéo ?). Fermez-le puis relancez.")
    finally:
        provisoire.unlink(missing_ok=True)
        try:
            DOSSIER_TRAVAIL.rmdir()
        except OSError:
            pass
    afficher(f"\nVidéo : {dest / nom_video(nom)}")
    return dest / nom_video(nom)


def annuler_dernier():
    with verrou_generation():
        h = lire_historique()
        if not h["lancements"]:
            afficher("L'historique est vide : rien à annuler.")
            return
        l = h["lancements"].pop()
        ecrire_historique(h)
        format_ = f"{l['duree']} s" if l.get("duree") else f"option {l.get('option')}"
        afficher(f"Lancement annulé : {l['date']}, {format_}, {l['source']} "
                 f"({len(l['titres'])} titres libérés).")
        afficher("Remarque : les fichiers audio déjà générés ne sont pas modifiés.")


# ---------- Programme principal ----------

def reglages(**valeurs):
    """Réglages d'une fabrication, avec les mêmes valeurs par défaut que la ligne de commande.
    Ex. : lancer(reglages(duree=15, nombre=40, spotify="https://open.spotify.com/playlist/...", video=False))"""
    args = analyseur().parse_args([])
    for k, v in valeurs.items():
        if not hasattr(args, k) and k not in ("lignes", "selection", "exclure_playlists", "deezer_playlist"):
            raise TypeError(f"réglage inconnu : {k}")
        setattr(args, k, v)
    return args


def appliquer_graine(args):
    """--graine N (option cachée) : même tirage d'une fois sur l'autre, pour reproduire un problème."""
    if getattr(args, "graine", None) is not None:
        random.seed(args.graine)


def lancer(args, interactif=False):
    """Fabrique un lot. Renvoie un résumé (dossier, nombre d'extraits, vidéo, problèmes signalés...)."""
    with verrou_generation():
        appliquer_graine(args)
        return _lancer(args, interactif)


def _lancer(args, interactif):
    try:
        return _fabriquer(args, interactif)
    except Annule:
        raise Annule("Fabrication annulée : les anciens fichiers et l'historique n'ont pas été modifiés.")


def parametres(args):
    """Durée, nombre, départ et longueur réelle des fichiers, vérifiés. Renvoie (duree, nombre, debut, longueur)."""
    duree = getattr(args, "duree", None) or FORMATS[args.option]["duree"]
    if not (isinstance(duree, int) and DUREE_MIN <= duree <= DUREE_MAX):
        raise Erreur(f"Durée impossible : {duree} s (de {DUREE_MIN} à {DUREE_MAX} s, extraits Deezer de 30 s).")
    nombre = args.nombre or nombre_par_defaut(duree)
    audio_local = bool(getattr(args, "audio_dir", None))
    suite = musique_continue(duree)
    if audio_local:
        # morceaux complets : on peut passer l'intro (souvent la partie la moins reconnaissable) ; un morceau
        # trop court pour ce départ commence plus tôt (voir traiter)
        debut = float(args.debut or 0)
        if not 0 <= debut <= DEBUT_MAX_LOCAL:
            raise Erreur(f"Départ impossible : {secondes(debut)} s (de 0 à {DEBUT_MAX_LOCAL} s dans le morceau).")
        return duree, nombre, debut, duree + (DUREE_REPONSE if suite else 0)
    debut = args.debut if duree < DUREE_PREVIEW else 0.0
    if debut < 0 or debut > debut_maxi(duree):
        besoin = duree + (DUREE_REPONSE if suite else 0)   # au moins 5 s de musique pendant la réponse
        raise Erreur(f"Décalage impossible : {secondes(debut)} s + {besoin} s dépasse les {DUREE_PREVIEW} s "
                     f"de l'extrait Deezer (maximum {debut_maxi(duree)} s pour cette durée).")
    # durée réelle du fichier : la devinette, plus la suite de l'extrait jusqu'au bout pendant la réponse
    longueur = DUREE_PREVIEW - debut if suite else duree
    return duree, nombre, debut, longueur


def selectionner(args, nombre, bloques, notes):
    """Choisit les titres (sans rien télécharger). Renvoie (candidats dans l'ordre, description de la source)."""
    if getattr(args, "audio_dir", None):
        cands, source = source_audio_locale(args.audio_dir, nombre, bloques, args, notes)
    elif getattr(args, "youtube", None):
        cands, source = source_youtube(args.youtube, nombre, bloques, args, notes)
    elif getattr(args, "deezer_favoris", None):
        cands, source = source_favoris(nombre, bloques, args, notes)
    elif args.theme:
        cands, source = source_theme(args.theme, nombre, bloques, args, notes)
    elif getattr(args, "deezer_playlist", None):
        cands, source = source_playlist(args.deezer_playlist, nombre, bloques, args, notes, compte=True)
    elif args.playlist:
        cands, source = source_playlist(args.playlist, nombre, bloques, args, notes)
    elif args.spotify:
        cands, source = source_spotify(args.spotify, nombre, bloques, args, notes)
    elif getattr(args, "lignes", None):
        cands, source = source_lignes(args.lignes, f"liste collée ({len(args.lignes)} titres)", nombre,
                                      bloques, args, notes)
    else:
        cands, source = source_liste(args.liste, nombre, bloques, args, notes)
    if not cands:
        raise Erreur("Aucun titre disponible avec ces critères.")
    if len(cands) < nombre:
        afficher(f"Attention : seulement {len(cands)} titres disponibles pour {nombre} extraits.")
    return cands, source


def entete_lancement(args, duree, nombre, debut):
    historique = lire_historique()
    bloques = titres_bloques(historique, args.blocage)
    afficher(f"\nFormat : {nombre} extraits de {duree} s"
             + (f" (départ à {secondes(debut)} s)" if debut else "")
             + (" — MODE ESSAI (historique non modifié)" if args.essai else ""))
    if bloques and not (args.liste or args.audio_dir or getattr(args, "lignes", None)):
        afficher(f"{len(bloques)} titres bloqués par l'historique ({args.blocage} derniers lancements).")
    return bloques


def apercu(args):
    """Aperçu de la page web : les titres qui seraient retenus (puis les remplaçants), sans rien télécharger."""
    appliquer_graine(args)
    duree, nombre, debut, longueur = parametres(args)
    bloques = entete_lancement(args, duree, nombre, debut)
    notes = []
    cands, source = selectionner(args, nombre, bloques, notes)
    nombre = reserver_leurres(cands, nombre, notes)
    noter_limite_artistes(cands[:nombre], args.max_artiste, notes)
    return {"cands": cands, "source": source, "notes": notes, "details": getattr(args, "_details", None),
            "nombre": nombre, "duree": duree}


def _fabriquer(args, interactif):
    verifier_outils()
    duree, nombre, debut, longueur = parametres(args)
    selection = getattr(args, "selection", None)      # titres déjà choisis dans l'aperçu de la page web
    if selection:
        afficher(f"\nFormat : {nombre} extraits de {duree} s — sélection de l'aperçu ({len(selection['cands'])} titres)"
                 + (" — MODE ESSAI (historique non modifié)" if args.essai else ""))
        cands, source, notes = list(selection["cands"]), selection["source"], list(selection["notes"])
    else:
        bloques = entete_lancement(args, duree, nombre, debut)
        notes = []
        cands, source = selectionner(args, nombre, bloques, notes)

    voulu = nombre
    nombre = reserver_leurres(cands, nombre, notes)
    afficher(f"\nTéléchargement et découpe ({PARALLELE} à la fois)...")
    dest = BASE / (f"essai_{duree}s" if args.essai else f"extraits_{duree}s")  # l'essai ne touche pas au lot officiel
    dossier_lot = DOSSIER_TRAVAIL / f"nouveau_{dest.name}"
    shutil.rmtree(dossier_lot, ignore_errors=True)
    dossier_lot.mkdir(parents=True)
    try:
        rejetes = []
        retenus = produire(cands, nombre, dossier_lot, debut, longueur, notes, rejetes=rejetes)
        if not retenus:
            raise Erreur("Aucun extrait n'a pu être produit (voir les messages ci-dessus).")
        if len(retenus) < min(EXTRAITS_MIN, voulu):
            # avant : un blind test d'un seul extrait remplaçait l'ancien (rangé aux archives) et ne pouvait pas être joué
            raise Erreur(f"Seulement {len(retenus)} extrait(s) utilisable(s) pour {voulu} demandé(s) : trop peu pour "
                         f"jouer (au moins {EXTRAITS_MIN}). Rien n'a été remplacé. Ajoutez des titres à la source, ou "
                         "assouplissez les critères (sans répétition, titres par artiste...).")
        if len(retenus) < nombre:
            msg = (f"ATTENTION : seulement {len(retenus)} extraits produits sur {nombre} demandés "
                   "(pas assez de titres disponibles).")
            afficher("\n" + msg)
            notes.insert(0, msg)
        noter_limite_artistes(retenus, args.max_artiste, notes)

        verifier_annulation()
        retenus = alterner_artistes_et_familles(retenus, dossier_lot, notes)
        ajouter_leurres_audio(cands, retenus, notes, exclus=rejetes)
        if oeuvres_par_defaut(args, source):
            enrichir_oeuvres(retenus, notes)
        ecrire_lot(retenus, dossier_lot)

        verifier_annulation()
        if args.video:
            try:
                monter_video(retenus, dossier_lot, duree, notes, sortie=dossier_lot / nom_video(args.nom),
                             slides=args.slides)
            except Annule:
                raise
            except Erreur as e:
                afficher(f"\nVidéo non créée : {e}")
                notes.append(f"Vidéo non créée : {e}")

        date = datetime.now().strftime("%d/%m/%Y %H:%M")
        entete = [f"Blind test du {date}",
                  f"Format : {len(retenus)} extraits de {duree} s"
                  + (f" (départ à {secondes(debut)} s)" if debut else ""),
                  f"Source : {source}"]
        if args.essai:
            entete.append("Mode essai : non enregistré dans l'historique")
        if (dossier_lot / nom_video(args.nom)).exists():
            entete.insert(1, f"Vidéo : {nom_video(args.nom)}")
        lignes = [f"{n:02d}. {texte_reponse(c)}" for n, c in enumerate(retenus, 1)]
        (dossier_lot / "reponses.txt").write_text("\n".join(entete + [""] + lignes) + "\n", encoding="utf-8")
        if notes:
            (dossier_lot / "problemes.txt").write_text(
                "\n".join([f"Blind test du {date} — {source}", ""] + notes) + "\n", encoding="utf-8")

        verifier_annulation()          # dernier moment où l'on peut encore arrêter sans rien toucher
        archive = None
        while True:
            try:
                archive = installer(dossier_lot, dest, archiver=not args.essai)
                if archive:
                    afficher(f"\nAncien blind test conservé dans : {archive}")
                break
            except FichierVerrouille as e:
                afficher("\n" + str(e))
                if not interactif:
                    raise Erreur("Nouveau lot abandonné. Relancez une fois le fichier libéré.")
                rep = input("Appuyez sur Entrée pour réessayer, ou tapez A puis Entrée pour abandonner : ")
                if rep.strip().lower().startswith("a"):
                    raise Erreur("Nouveau lot abandonné : les anciens fichiers sont intacts.")
    finally:
        shutil.rmtree(dossier_lot, ignore_errors=True)
        try:
            DOSSIER_TRAVAIL.rmdir()
        except OSError:
            pass

    if not args.essai:
        historique = lire_historique()   # relu juste avant l'écriture : un autre lancement a pu écrire entre-temps
        historique["lancements"].append({
            "date": date, "option": args.option, "duree": duree, "source": source,
            "titres": [{"cle": c["cle"], "artiste": c["artiste"], "titre": c["titre"], "id": c.get("id")}
                       for c in retenus]})
        historique["lancements"] = historique["lancements"][-100:]
        try:
            ecrire_historique(historique)
        except (OSError, ValueError) as e:
            # le nouveau blind test est installé et complet : on le garde (le défaire pouvait échouer à son tour et
            # annonçait « lot annulé » même quand il restait en place) ; seul l'historique manque
            msg = (f"Historique impossible à enregistrer ({e}) : les titres de ce blind test pourront ressortir aux "
                   "prochains lancements.")
            afficher("\nAttention : " + msg)
            notes.append(msg)
            try:
                with open(dest / "problemes.txt", "a", encoding="utf-8") as f:
                    f.write(msg + "\n")
            except OSError:
                pass

    afficher(f"\nTerminé : {len(retenus)} extraits dans {dest}")
    afficher(f"Réponses : {dest / 'reponses.txt'}")
    if (dest / nom_video(args.nom)).exists():
        afficher(f"Vidéo : {dest / nom_video(args.nom)}")
    if notes:
        afficher(f"Problèmes signalés : {dest / 'problemes.txt'}")
    if args.essai:
        afficher(f"Mode essai : l'historique n'a pas été modifié et {dest.name.replace('essai_', 'extraits_')} "
                 "n'a pas été touché.")
    video = dest / nom_video(args.nom)
    return {"dossier": dest, "duree": duree, "nombre": len(retenus), "demandes": nombre, "source": source,
            "video": video if video.exists() else None, "archive": archive, "notes": notes}


def demander(question, choix=None, defaut=None):
    while True:
        rep = input(question).strip()
        if not rep and defaut is not None:
            return defaut
        if choix is None or rep in choix:
            if rep:
                return rep
        afficher("  Réponse non valide.")


def question_oeuvre():
    rep = demander("Afficher le film / la série / le spectacle dans les réponses ? "
                   "(o/n, Entrée = automatique selon le thème) : ", {"o", "n", "O", "N"}, defaut="auto")
    return None if rep == "auto" else rep.lower() == "o"


def menu(args):
    afficher("=" * 50)
    afficher("   BLIND TEST — générateur d'extraits Deezer")
    afficher("=" * 50)
    nb = len(lire_historique()["lancements"])
    afficher(f"Historique : {nb} lancement(s) enregistré(s).\n")
    afficher("1) Nouveau blind test")
    afficher("2) Annuler le dernier lancement de l'historique")
    afficher("3) Refaire seulement la vidéo à partir des extraits existants")
    afficher("4) Quitter")
    action = demander("Votre choix : ", {"1", "2", "3", "4"})
    if action == "4":
        return
    if action == "3":
        lots = sorted(d for d in BASE.glob("extraits_*s") if (d / "reponses.txt").exists())
        if not lots:
            afficher("Aucun lot d'extraits : lancez d'abord un nouveau blind test.")
            return
        afficher("\nLot :")
        for n, d in enumerate(lots, 1):
            afficher(f"  {n}) {d.name}")
        d = lots[int(demander("Votre choix : ", {str(n) for n in range(1, len(lots) + 1)})) - 1]
        nom = demander("Nom de la vidéo [blindtest] : ", defaut="blindtest")
        video_seule(int(d.name[len("extraits_"):-1]), nom, question_oeuvre(), dest=d)
        return
    if action == "2":
        annuler_dernier()
        return
    afficher("\nFormat :")
    for n, f in FORMATS.items():
        afficher(f"  {n}) {f['nombre']} extraits de {f['duree']} s")
    afficher(f"  4) Autre durée ({DUREE_MIN} à {DUREE_MAX} s)")
    choix = demander("Votre choix : ", {"1", "2", "3", "4"})
    if choix == "4":
        args.duree = int(demander(f"Durée en secondes ({DUREE_MIN} à {DUREE_MAX}) : ",
                                  {str(d) for d in range(DUREE_MIN, DUREE_MAX + 1)}))
        nb = nombre_par_defaut(args.duree)
        args.nombre = int(demander(f"Nombre d'extraits [{nb}] : ", {str(n) for n in range(1, 201)}, defaut=str(nb)))
    else:
        args.option = int(choix)
        args.duree = FORMATS[args.option]["duree"]
    afficher("\nSource des morceaux :")
    afficher("  1) Thème libre (ex. années 80, rap français)")
    afficher("  2) Playlist Deezer précise (lien ou numéro)")
    afficher("  3) Ma liste de titres (fichier texte « Artiste - Titre »)")
    afficher("  4) Playlist Spotify (lien) : titres retrouvés sur Deezer")
    afficher("  5) Dossier de fichiers audio complets (noms « Artiste - Titre »)")
    afficher("  6) Playlist YouTube (lien)")
    afficher("  7) Favoris Deezer du compte connecté")
    src = demander("Votre choix : ", {"1", "2", "3", "4", "5", "6", "7"})
    if src == "1":
        args.theme = demander("Thème : ")
    elif src == "2":
        args.playlist = demander("Lien ou numéro de la playlist : ")
    elif src == "4":
        args.spotify = demander("Lien de la playlist Spotify : ")
    elif src == "5":
        args.audio_dir = demander("Dossier audio (vous pouvez le glisser dans la fenêtre) : ")
    elif src == "6":
        args.youtube = demander("Lien de la playlist ou de la vidéo YouTube : ")
    elif src == "7":
        args.deezer_favoris = True
    else:
        args.liste = demander("Fichier liste (vous pouvez le glisser dans la fenêtre) [liste.txt] : ",
                              defaut="liste.txt")
    if src != "5" and debut_maxi(args.duree) > 0:
        maxi = debut_maxi(args.duree)
        while True:
            rep = demander(f"Décalage de départ en secondes, de 0 à {maxi} [0] : ", defaut="0")
            try:
                args.debut = float(rep.replace(",", "."))
                if 0 <= args.debut <= maxi:
                    break
            except ValueError:
                pass
            afficher("  Réponse non valide.")
    if args.liste or args.spotify or args.youtube or args.audio_dir:      # favoris Deezer : toujours tirés au sort
        args.melanger = demander("Mélanger l'ordre des titres de la liste ? (o/N) : ",
                                 defaut="n").lower().startswith("o")
    fond, decompte, erreur = fichiers_video(args.duree)
    erreur = erreur if erreur and "plusieurs fichiers" in erreur else None    # absents : créés au montage
    if erreur:
        afficher(f"\n(Vidéo YouTube impossible : {erreur}.)")
        args.video = False
    else:
        args.video = not demander("Monter aussi la vidéo YouTube complète ? (O/n) : ",
                                  defaut="o").lower().startswith("n")
        if args.video:
            args.nom = demander("Nom de la vidéo [blindtest] : ", defaut="blindtest")
    if not (args.liste or args.audio_dir):
        args.oeuvre = question_oeuvre()
    args.essai = demander("Mode essai (dossier essai_..., sans historique) ? (o/N) : ",
                          defaut="n").lower().startswith("o")
    lancer(args, interactif=True)


def entier_positif(valeur):
    nombre = int(valeur)
    if nombre < 1:
        raise argparse.ArgumentTypeError("la valeur doit être un entier supérieur ou égal à 1")
    return nombre


def pourcentage(valeur):
    nombre = float(valeur)
    if nombre < 1 or nombre > 100:
        raise argparse.ArgumentTypeError("la valeur doit être comprise entre 1 et 100")
    return nombre


def entier_naturel(valeur):
    nombre = int(valeur)
    if nombre < 0:
        raise argparse.ArgumentTypeError("la valeur doit être un entier positif ou nul")
    return nombre


def analyseur():
    p = argparse.ArgumentParser(description="Générateur de blind test")
    p.add_argument("fichier", nargs="?", help="fichier liste 'Artiste - Titre' (équivaut à --liste)")
    p.add_argument("--option", type=int, choices=[1, 2, 3], help="1 = 50×10 s, 2 = 35×20 s, 3 = 25×30 s")
    p.add_argument("--duree", type=int, choices=range(DUREE_MIN, DUREE_MAX + 1), metavar="N",
                   help=f"durée libre de la devinette ({DUREE_MIN} à {DUREE_MAX} s), à la place de --option")
    p.add_argument("--theme", help="thème libre, ex. 'années 80'")
    p.add_argument("--playlist", help="lien ou numéro de playlist Deezer")
    p.add_argument("--spotify", help="lien de playlist Spotify (titres retrouvés sur Deezer)")
    p.add_argument("--youtube", help="lien de playlist ou de vidéo YouTube")
    p.add_argument("--deezer-favoris", action="store_true", help="titres favoris du compte Deezer connecté")
    p.add_argument("--liste", help="fichier texte, une ligne 'Artiste - Titre' par morceau")
    p.add_argument("--audio-dir", help="dossier local de fichiers audio complets, nommés 'Artiste - Titre'")
    p.add_argument("--essai", action="store_true", help="écrire dans essai_XXs, sans toucher à l'historique")
    p.add_argument("--creer-slides", action="store_true",
                   help="créer les slides d'intro et de fin (dossier slides)")
    p.add_argument("--creer-decomptes", action="store_true",
                   help="créer 'countdown 20.mp4' et 'countdown 30.mp4' sur l'image de fond")
    p.add_argument("--video-seule", action="store_true",
                   help="monter la vidéo à partir des extraits existants (avec --option)")
    p.add_argument("--annuler", action="store_true", help="annuler le dernier lancement de l'historique")
    p.add_argument("--debut", type=float, default=0,
                   help="décalage de départ en s : dans l'extrait Deezer, ou jusqu'à 120 s dans un morceau local")
    p.add_argument("--max-artiste", type=entier_positif, default=2, help="titres max par artiste (défaut 2)")
    p.add_argument("--top", type=pourcentage, default=50, help="garder les X %% plus populaires (défaut 50)")
    p.add_argument("--blocage", type=entier_naturel, default=2,
                    help="lancements pendant lesquels un titre est bloqué (défaut 2)")
    p.add_argument("--nombre", type=entier_positif, help="forcer le nombre d'extraits (tests)")
    p.add_argument("--sans-slides", dest="slides", action="store_false",
                   help="ne pas ajouter les slides d'intro et de fin à la vidéo")
    p.add_argument("--sans-video", dest="video", action="store_false",
                   help="ne pas monter la vidéo YouTube")
    p.add_argument("--nom", default="blindtest", help="nom de la vidéo (défaut : blindtest)")
    p.add_argument("--oeuvre", dest="oeuvre", action="store_true", default=None,
                   help="afficher le film / la série / le spectacle dans les réponses (automatique pour ces thèmes)")
    p.add_argument("--sans-oeuvre", dest="oeuvre", action="store_false",
                   help="ne pas chercher l'œuvre, afficher « Artiste - Titre »")
    p.add_argument("--melanger", action="store_true", help="mode liste : mélanger l'ordre des titres")
    p.add_argument("--sans-repetition", action="store_true",
                   help="liste / Spotify : écarter les titres utilisés lors des derniers lancements "
                        "(pour découper une grande playlist en plusieurs vidéos)")
    p.add_argument("--sans-cache", action="store_true", help="ignorer le cache des playlists")
    p.add_argument("--graine", type=int, help=argparse.SUPPRESS)      # tirage reproductible (diagnostic)
    return p


def main():
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    p = analyseur()
    args = p.parse_args()
    if args.fichier and not args.liste:
        args.liste = args.fichier

    interactif = len(sys.argv) == 1 or (args.liste and args.option is None and args.duree is None
                                       and not (args.theme or args.playlist or args.spotify or args.youtube
                                                or args.deezer_favoris or args.audio_dir))
    code = 0
    try:
        if len(sys.argv) == 1:
            menu(args)
        elif args.creer_slides:
            creer_slides()
        elif args.creer_decomptes:
            creer_decomptes()
        elif args.video_seule:
            if args.option is None and args.duree is None:
                p.error("indiquez le format : --video-seule --option 1, 2 ou 3 (ou --duree N).")
            video_seule(args.duree or FORMATS[args.option]["duree"], args.nom, args.oeuvre, args.slides)
        elif args.annuler:
            annuler_dernier()
        else:
            if sum(bool(x) for x in (args.liste, args.theme, args.playlist, args.spotify,
                                      args.youtube, args.deezer_favoris, args.audio_dir)) != 1:
                p.error("indiquez une seule source : --theme, --playlist, --spotify, --youtube, "
                        "--deezer-favoris, --liste ou --audio-dir.")
            if args.option is None and args.duree is None:
                if not interactif:
                    p.error("indiquez le format : --option 1, 2 ou 3 (ou --duree N).")
                afficher("Format : 1) 50 × 10 s   2) 35 × 20 s   3) 25 × 30 s")
                args.option = int(demander("Votre choix : ", {"1", "2", "3"}))
            if args.nombre is not None and args.nombre < 1:
                p.error("--nombre doit être au moins 1.")
            lancer(args, interactif=interactif)
    except Erreur as e:
        afficher(f"\nERREUR : {e}")
        code = 1
    except KeyboardInterrupt:
        afficher("\nInterrompu : si le nouveau lot n'était pas encore installé, les anciens fichiers et l'historique "
                 "n'ont pas été modifiés.")
        code = 1
    except Exception as e:
        afficher(f"\nERREUR inattendue : {type(e).__name__} : {e}")
        code = 1
    if interactif:
        try:
            input("\nAppuyez sur Entrée pour fermer cette fenêtre...")
        except EOFError:
            pass
    sys.exit(code)


if __name__ == "__main__":
    main()
