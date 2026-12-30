import json
from http.server import ThreadingHTTPServer
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import blindtest as bt
import jeu
import donnees_quiz as dq


class JeuTests(unittest.TestCase):
    def test_sources_youtube_deezer_et_favoris(self):
        kind, value = bt.detecter_source("https://www.youtube.com/playlist?list=PL123")
        self.assertEqual(kind, "youtube")
        self.assertIn("youtube.com", value)
        with self.assertRaises(bt.Erreur):
            bt.detecter_source("https://evil.example/?next=youtube.com")
        kind, value = bt.detecter_source("deezer:aimes")
        self.assertEqual((kind, value), ("deezer_favoris", "deezer:aimes"))
        kind, value = bt.detecter_source("deezer:867825522")       # playlist du compte : lue avec le jeton
        self.assertEqual((kind, value), ("deezer_playlist", "867825522"))
        # un thème qui contient le mot « youtube » reste un thème
        self.assertEqual(bt.detecter_source("musique youtube années 2010")[0], "theme")
        self.assertEqual(bt.detecter_source("youtu.be/abc")[0], "youtube")

    def test_mode_difficile_est_disponible_et_produit_des_leurres_proches(self):
        self.assertIn("difficile", jeu.MODES)
        self.assertNotIn("meme_titre", jeu.FORMES_DIFFICILES)          # le titre n'est jamais donné
        essayees = []

        def fabriques(*args, **kwargs):
            return {f: (lambda f=f: essayees.append(f)) for f in jeu.FORMES}

        c = {"id": 1, "artiste": "A", "titre": "T"}
        with patch.object(jeu, "choix_artistes", side_effect=fabriques):
            jeu.proposer(c, [c], None, set(), "grille", 0, difficile=True)
        self.assertEqual(essayees[0], "grille")
        self.assertEqual(essayees[-1], "meme_titre")                   # seulement en dernier recours
        # propositions à part : le mode difficile n'écrase pas celles du mode classique
        with tempfile.TemporaryDirectory() as temporaire:
            self.assertEqual(jeu.fichier_quiz(Path(temporaire)).name, "quiz.json")
            self.assertEqual(jeu.fichier_quiz(Path(temporaire), True).name, "quiz_difficile.json")

    def test_relations_titres_pour_samples_et_interpolations(self):
        proches = jeu.relations_titres("Doja Cat", "Anxiety")
        self.assertEqual(proches[0][0:2],
                         ("Gotye feat. Kimbra", "Somebody That I Used to Know"))
        inverse = jeu.relations_titres("Gotye", "Somebody That I Used to Know")
        self.assertEqual(inverse[0][0:2], ("Doja Cat", "Anxiety"))
        self.assertGreaterEqual(len(dq.RELATIONS_TITRES), 40)
        for gauche, _relation, droite in dq.RELATIONS_TITRES:
            candidats = jeu.relations_titres(gauche[0], gauche[1])
            inverse = jeu.relations_titres(droite[0], droite[1])
            self.assertTrue(any(n == droite[0] and t == droite[1] for n, t, _ in candidats))
            self.assertTrue(any(n == gauche[0] and t == gauche[1] for n, t, _ in inverse))

    def test_mode_difficile_oeuvre_priorise_les_titres_de_la_meme_oeuvre(self):
        essayees = []

        def fabriques(*args, **kwargs):
            return {
                "meme_artiste": lambda: [("Les Misérables", "I Dreamed a Dream"),
                                         ("Les Misérables", "On My Own"),
                                         ("Les Misérables", "Castle on a Cloud"),
                                         ("Les Misérables", "Bring Him Home")],
                "grille": lambda: [("Les Misérables", "I Dreamed a Dream"),
                                   ("Les Misérables", "On My Own"),
                                   ("Notre-Dame de Paris", "I Dreamed a Dream"),
                                   ("Notre-Dame de Paris", "On My Own")],
                "differents": lambda: [("Les Misérables", "I Dreamed a Dream"),
                                       ("Notre-Dame de Paris", "Le Temps des Cathédrales"),
                                       ("Hamilton", "My Shot"),
                                       ("Frozen", "Let It Go")],
                "meme_titre": lambda: None,
            }

        c = {"oeuvre": "Les Misérables", "titre": "I Dreamed a Dream", "titre_court": "I Dreamed a Dream"}
        with patch.object(jeu, "choix_oeuvres", side_effect=fabriques):
            resultat = jeu.proposer(c, [c], None, set(), rang=0, difficile=True)
        self.assertEqual(resultat["forme"], "meme_artiste")

    def test_oeuvre_prioritaire_sans_repli_sur_artiste(self):
        source = Path(jeu.__file__).read_text(encoding="utf-8")
        self.assertIn('ordre = ["meme_titre", "differents", "grille", "meme_artiste"]', source)
        debut = source.index("    if c.get(\"oeuvre\"):\n", source.index("def proposer"))
        fin = source.index("    for mode, bonne, fabrique in essais:", debut)
        bloc = source[debut:fin]
        self.assertIn('essais.append(("oeuvre"', bloc)
        self.assertIn('if c.get("oeuvre"):\n        essais.append(("oeuvre"', source[source.index("def proposer"):fin])
        self.assertIn('else:\n        essais.append(("artiste"', bloc)

    def test_liens_spotify_courts_sont_valides_strictement(self):
        self.assertTrue(bt.spotify_hote_autorise("https://spotify.link/abc"))
        self.assertTrue(bt.spotify_hote_autorise("https://open.spotify.com/playlist/1234567890"))
        self.assertFalse(bt.spotify_hote_autorise("http://127.0.0.1:8765/callback"))
        self.assertFalse(bt.spotify_hote_autorise("http://evil.test/?spotify.link"))
        self.assertFalse(bt.spotify_hote_autorise("https://open.spotify.com@evil.test/playlist/1234567890"))
        with self.assertRaises(bt.Erreur):
            bt.lire_spotify("http://evil.test/?spotify.link")

    def test_titre_est_toujours_affiche_avant_artiste(self):
        dossier = Path(jeu.__file__).parent / "jeu"
        joueur = (dossier / "joueur.html").read_text(encoding="utf-8")
        ecran = (dossier / "ecran.html").read_text(encoding="utf-8")
        self.assertIn("<span><span class=\"t\">${echapper(c.titre)}</span><span class=\"artiste\">${echapper(c.artiste)}</span></span>", joueur)
        self.assertIn('<span><span class="titre">${echapper(c.titre)}</span><span class="artiste">${echapper(c.artiste)}</span></span>', ecran)
        self.assertNotIn('e.forme === "meme_titre"', joueur)
        self.assertNotIn('const qui = forme === "meme_titre"', ecran)
        self.assertNotIn('c.artiste}</span></span><span class="artiste">${echapper(c.titre)', ecran)

    def test_spotify_configurable_sans_secret_et_sans_connexion(self):
        with tempfile.TemporaryDirectory() as temporaire:
            fichier = Path(temporaire) / "spotify.json"
            with patch.object(bt, "FICHIER_SPOTIFY", fichier):
                etat = bt.spotify_etat()
                self.assertTrue(etat["configure"])
                self.assertFalse(etat["connecte"])
                bt.spotify_configurer("AbCdEf123456")
                etat = bt.spotify_etat()
                self.assertTrue(etat["configure"])
                self.assertFalse(etat["connecte"])
                bt.spotify_deconnecter()
                self.assertTrue(fichier.exists())
                self.assertFalse(bt.spotify_etat()["connecte"])

    def test_extrait_illisible_est_rejete_avec_erreur_de_decodage(self):
        with tempfile.TemporaryDirectory() as temporaire:
            cible = Path(temporaire) / "01.mp3"
            with patch.object(bt, "OUTILS", {"ffmpeg": "ffmpeg"}):
                with patch.object(bt, "lien_expire", return_value=False):
                    with patch.object(bt, "telecharger", return_value=True):
                        with patch.object(bt.subprocess, "run",
                                          return_value=SimpleNamespace(returncode=1, stderr="decode error")) as commande:
                            raison = bt.traiter(
                                {"id": "123", "preview": "https://audio.example/preview.mp3"},
                                cible, temporaire, 0, 10)

            self.assertIn("fichier audio endommagé ou illisible", raison)
            self.assertIn("-xerror", commande.call_args.args[0])

    def test_dossier_audio_local_est_decoupe_des_0_et_continue_pendant_la_reponse(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            source = dossier / "Artiste - Chanson.mp3"
            source.write_bytes(b"fichier audio local")
            args = bt.reglages(option=1, audio_dir=str(dossier), nombre=1, video=False)
            notes = []

            candidats, description = bt.selectionner(args, 1, set(), notes)
            duree, nombre, debut, longueur = bt.parametres(args)
            cible = dossier / "01.mp3"

            with patch.object(bt, "verifier_audio"), patch.object(bt, "duree_audio",
                                                                  side_effect=[180, 15]), \
                    patch.object(bt, "decouper") as decouper:
                raison = bt.traiter(candidats[0], cible, dossier, debut, longueur)

            self.assertEqual((duree, nombre, debut, longueur), (10, 1, 0, 15))
            self.assertEqual(description, f"dossier audio « {dossier.name} »")
            self.assertEqual(candidats[0]["reponse"], "Artiste - Chanson")
            self.assertIsNone(raison)
            decouper.assert_called_once_with(source, cible, 0, 15, 15)

    def test_dossier_audio_local_accepte_un_depart_apres_l_intro(self):
        with tempfile.TemporaryDirectory() as temporaire:
            args = bt.reglages(option=1, audio_dir=temporaire, debut=30)
            duree, _, debut, longueur = bt.parametres(args)
            self.assertEqual(debut, 30)
            self.assertEqual(longueur, duree + (bt.DUREE_REPONSE if bt.musique_continue(duree) else 0))
            args = bt.reglages(option=1, audio_dir=temporaire, debut=bt.DEBUT_MAX_LOCAL + 1)
            with self.assertRaisesRegex(bt.Erreur, "Départ impossible"):
                bt.parametres(args)

    def test_atelier_accepte_un_dossier_audio_local(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            (dossier / "Artiste - Chanson.mp3").write_bytes(b"fichier audio local")
            app = object.__new__(jeu.Application)

            args, duree, nombre, libelle = app.reglages_depuis({
                "duree": 10, "nombre": 1, "debut": 0, "source": f"local:{dossier}",
                "oeuvre": "auto",
            })
            candidats, description = bt.selectionner(args, nombre, set(), [])

            self.assertEqual((duree, nombre), (10, 1))
            self.assertEqual(libelle, "fichiers audio locaux")
            self.assertEqual(description, f"dossier audio « {dossier.name} »")
            self.assertEqual(candidats[0]["titre"], "Chanson")

    def test_metadonnees_locales_prennent_le_pas_sur_le_nom_du_fichier(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            (dossier / "Nom fichier - Titre fichier.mp3").write_bytes(b"audio")
            resultat = SimpleNamespace(returncode=0, stderr="", stdout=json.dumps({
                "format": {"tags": {
                    "title": "Titre tag", "artist": "Artiste tag", "album": "Album tag",
                    "date": "1998", "work": "Œuvre tag",
                }},
                "streams": [],
            }))
            args = SimpleNamespace(sans_repetition=False, melanger=False)

            with patch.object(bt, "OUTILS", {"ffprobe": "ffprobe"}), \
                    patch.object(bt.subprocess, "run", return_value=resultat):
                candidats, _ = bt.source_audio_locale(dossier, 1, set(), args, [])

            piste = candidats[0]
            self.assertEqual((piste["artiste"], piste["titre"]), ("Artiste tag", "Titre tag"))
            self.assertEqual(piste["oeuvre"], "Œuvre tag")
            self.assertEqual(piste["album"], "Album tag")
            self.assertEqual(piste["annee"], 1998)

    def test_quiz_local_est_prepare_sans_deezer_et_sans_reveler_les_titres_suivants(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            pistes = [{
                "artiste": f"Artiste {n}", "titre": f"Titre {n}", "reponse": f"Artiste {n} - Titre {n}",
                "audio_local": True,
            } for n in range(1, 5)]
            pistes[0]["audio_leurres"] = [{
                "artiste": f"Leurre {n}", "titre": f"Chanson {n}", "audio_local": True,
            } for n in range(1, 5)]
            (dossier / "lot.json").write_text(json.dumps(pistes, ensure_ascii=False), encoding="utf-8")

            quiz = jeu.preparer_quiz(dossier)

            self.assertEqual(len(quiz["questions"]), 4)
            for index, question in enumerate(quiz["questions"]):
                self.assertEqual(len(question["choix"]), 4)
                prochains_titres = {p["titre"] for p in pistes[index + 1:]}
                self.assertFalse(prochains_titres & {choix["titre"] for choix in question["choix"]})
                self.assertEqual(
                    question["choix"][question["bonne"]]["titre"],
                    f"Titre {index + 1}",
                )
            jeu.actualiser_quiz(dossier, [1])

    def test_infos_lot_reconnait_un_quiz_local_deja_prepare(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire) / "extraits_20s"
            dossier.mkdir()
            lot = [{
                "artiste": "Artiste local", "titre": "Chanson locale", "audio_local": True,
            }]
            quiz = {
                "version": jeu.VERSION_QUIZ,
                "empreinte": [jeu.empreinte_piste(lot[0])],
                "questions": [{"numero": 1, "audio": "01.mp3"}],
            }
            (dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            (dossier / "quiz.json").write_text(json.dumps(quiz), encoding="utf-8")
            (dossier / "reponses.txt").write_text(
                "Blind test du 12/12/2026 12:00\n\nFormat : 1 extraits de 20 s\nSource : fichiers locaux\n",
                encoding="utf-8",
            )

            infos = jeu.infos_lot(dossier)

            self.assertTrue(infos["quiz"])
            self.assertEqual(infos["a_verifier"], 0)

    def test_enrichissement_local_utilise_annee_pays_et_langue_des_tags(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            piste = {
                "artiste": "Artiste", "titre": "Chanson", "reponse": "Artiste - Chanson",
                "audio_local": True, "annee": 1987, "pays": "FR", "langue": "French",
            }
            quiz = {"questions": [{"audio": "01.mp3"}]}
            (dossier / "lot.json").write_text(json.dumps([piste]), encoding="utf-8")
            (dossier / "quiz.json").write_text(json.dumps(quiz), encoding="utf-8")

            jeu.enrichir_quiz(dossier, quiz, {"annee", "pays", "langue"})

            self.assertEqual(quiz["questions"][0]["annee"], 1987)
            self.assertEqual(quiz["questions"][0]["pays"], "FR")
            self.assertEqual(quiz["questions"][0]["langue"], "fr")

    def test_vote_recu_est_confirme_et_score_calcule(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}]), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                question = {
                    "audio": "01.mp3",
                    "bonne": 1,
                    "choix": [{"titre": "Mauvais", "artiste": "X"}, {"titre": "Bon", "artiste": "Y"}],
                }
                partie = jeu.Partie({"questions": [question]}, 10, dossier, "partie", "123456")
                joueur = jeu.joueur_neuf("jeton", "Camille", time.time())
                partie.joueurs[joueur["jeton"]] = joueur
                partie.phase = "question"
                partie.idx = 0
                partie.debut = time.monotonic() - 2

                self.assertTrue(partie.voter("jeton", 1))
                self.assertFalse(partie.voter("jeton", 1))
                self.assertEqual(partie.phase, "resultats")
                self.assertGreater(joueur["score"], 0)
                self.assertEqual(partie.etat("jeton")["moi"]["a_vote"], True)

    def test_deux_erreurs_de_suite_donnent_un_pouvoir_et_le_malus_touche_sa_cible(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            questions = [{"audio": f"{n:02d}.mp3", "bonne": 0,
                          "choix": [{"titre": "Bon", "artiste": "A"}, {"titre": "Faux", "artiste": "B"}]}
                         for n in range(1, 4)]
            (dossier / "lot.json").write_text(json.dumps([{"id": f"track-{n}"} for n in range(1, 4)]),
                                               encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                partie = jeu.Partie({"questions": questions}, 10, dossier, "partie", "123456")
                joueurs = [jeu.joueur_neuf(jeton, pseudo, time.time())
                           for jeton, pseudo in (("a", "Alice"), ("b", "Bob"))]
                partie.joueurs = {j["jeton"]: j for j in joueurs}

                for numero in (0, 1):
                    partie.idx = numero
                    partie.phase = "question"
                    partie.votes.clear()
                    partie.debut = time.monotonic()
                    self.assertTrue(partie.voter("a", 1))
                    self.assertTrue(partie.voter("b", 0))

                alice = partie.joueurs["a"]
                self.assertTrue(alice["pouvoir_charge"])
                self.assertEqual(alice["rates_consecutifs"], 0)
                self.assertTrue(partie.etat("a")["moi"]["pouvoir_gagne"])
                self.assertEqual(len(partie.etat("a")["moi"]["pouvoirs"]), 4)
                score_avant_pouvoir = alice["score"]

                self.assertFalse(partie.choisir_pouvoir("a", "inconnu", "b"))
                self.assertFalse(partie.choisir_pouvoir("a", "tomate", "a"))
                self.assertTrue(partie.choisir_pouvoir("a", "tomate", "b"))
                self.assertFalse(alice["pouvoir_charge"])
                self.assertEqual(alice["score"], score_avant_pouvoir)
                self.assertEqual(partie.etat("a")["moi"]["pouvoir_utilise"],
                                 {"nom": "Tomate à l’écran", "cible": "Bob"})
                self.assertFalse(partie.choisir_pouvoir("a", "brouillard", "b"))

                partie.lancer_question(2)
                partie.minuteur.cancel()
                self.assertEqual(partie.etat("b")["moi"]["malus"]["id"], "tomate")
                self.assertIsNone(partie.etat("a")["moi"]["malus"])

    def test_pouvoirs_en_mode_annee_et_cibles_dans_les_equipes(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            questions = [{"audio": "01.mp3", "type": "annee", "annee": 2000},
                         {"audio": "02.mp3", "type": "annee", "annee": 2001}]
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}, {"id": "track-2"}]),
                                               encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                partie = jeu.Partie({"questions": questions}, 10, dossier, "partie", "123456", equipes=2)
                joueurs = [jeu.joueur_neuf(jeton, pseudo, time.time())
                           for jeton, pseudo in (("a", "Alice"), ("b", "Bob"), ("c", "Chloé"))]
                partie.joueurs = {j["jeton"]: j for j in joueurs}
                partie.joueurs["a"]["equipe"] = 0
                partie.joueurs["b"]["equipe"] = 0
                partie.joueurs["c"]["equipe"] = 1
                partie._equilibrer()
                partie.joueurs["a"]["pouvoir_charge"] = True
                partie.phase = "resultats"
                partie.idx = 0
                partie.resultats = {"comptes": [], "rapide": None, "proches": [], "gains": {}}

                moi = partie.etat("a")["moi"]
                self.assertEqual([p["id"] for p in moi["pouvoirs"]],
                                 ["tomate", "brouillard", "ecran_cinema"])
                # les autres téléphones ne reçoivent qu'un identifiant public, jamais le jeton
                self.assertEqual(moi["cibles"], [{"id": jeu.identifiant_public("c"), "pseudo": "Chloé"}])
                self.assertFalse(partie.choisir_pouvoir("a", "brouillard", jeu.identifiant_public("b")))
                self.assertTrue(partie.choisir_pouvoir("a", "brouillard", jeu.identifiant_public("c")))

    def test_pouvoir_et_cible_en_attente_sont_restaurees_apres_reprise(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            questions = [{"audio": "01.mp3", "bonne": 0, "choix": [{"titre": "Titre", "artiste": "Artiste"}]}]
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}]), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                partie = jeu.Partie({"questions": questions}, 10, dossier, "partie", "123456")
                sauvegarde = {
                    "suite": 0,
                    "questions": questions,
                    "joueurs": [
                        {"jeton": "a", "pseudo": "Alice", "arrivee": 1, "pouvoir_charge": True,
                         "rates_consecutifs": 1},
                        {"jeton": "b", "pseudo": "Bob", "arrivee": 2,
                         "malus_suivant": {"id": "tomate", "nom": "Tomate à l’écran"}},
                    ],
                }
                partie.reprendre(sauvegarde)

                self.assertTrue(partie.joueurs["a"]["pouvoir_charge"])
                self.assertEqual(partie.joueurs["a"]["rates_consecutifs"], 1)
                self.assertEqual(partie.joueurs["b"]["malus_suivant"]["id"], "tomate")

    def test_route_http_pouvoir_transmet_la_cible_et_le_malus(self):
        partie = SimpleNamespace(choisir_pouvoir=lambda jeton, pouvoir, cible: (jeton, pouvoir, cible) ==
                                 ("alice", "brouillard", "bob"))
        serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(SimpleNamespace(partie=partie)))
        fil = threading.Thread(target=serveur.serve_forever)
        fil.start()
        try:
            demande = urllib.request.Request(
                f"http://127.0.0.1:{serveur.server_port}/pouvoir",
                data=json.dumps({"jeton": "alice", "pouvoir": "brouillard", "cible": "bob"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(demande) as reponse:
                resultat = json.load(reponse)
            self.assertTrue(resultat["ok"])
        finally:
            serveur.shutdown()
            fil.join()
            serveur.server_close()

    def test_evolution_score_est_personnelle_et_inclut_les_questions_sans_points(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            questions = [
                {"audio": "01.mp3", "bonne": 0, "choix": [
                    {"titre": "Bon", "artiste": "A"}, {"titre": "Faux", "artiste": "B"}]},
                {"audio": "02.mp3", "bonne": 1, "choix": [
                    {"titre": "Faux", "artiste": "A"}, {"titre": "Bon", "artiste": "B"}]},
            ]
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}, {"id": "track-2"}]), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                partie = jeu.Partie({"questions": questions}, 10, dossier, "partie", "123456")
                joueurs = [jeu.joueur_neuf(jeton, pseudo, time.time())
                           for jeton, pseudo in (("a", "Alice"), ("b", "Bob"))]
                partie.joueurs = {j["jeton"]: j for j in joueurs}
                partie.idx = 0
                partie.phase = "question"
                partie.debut = time.monotonic()

                self.assertTrue(partie.voter("a", 0))
                self.assertTrue(partie.voter("b", 1))
                score_alice = partie.joueurs["a"]["score"]
                self.assertGreater(score_alice, 0)
                self.assertEqual(partie.stats[0]["scores"], {"a": score_alice, "b": 0})

                partie.idx = 1
                partie.votes.clear()
                partie.phase = "question"
                partie.debut = time.monotonic()
                self.assertTrue(partie.voter("a", 0))
                self.assertTrue(partie.voter("b", 1))
                partie.suivant()

                evolution_alice = partie.etat("a")["moi"]["evolution"]
                evolution_bob = partie.etat("b")["moi"]["evolution"]
                self.assertEqual([p["score"] for p in evolution_alice], [0, score_alice, score_alice])
                self.assertEqual([p["score"] for p in evolution_bob], [0, 0, joueurs[1]["score"]])
                self.assertEqual(evolution_alice[-1]["numero"], 2)

    def test_evolution_indisponible_si_reprise_sans_anciens_scores(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            questions = [{"audio": "01.mp3", "bonne": 0, "choix": [{"titre": "Bon"}]}]
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}]), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                partie = jeu.Partie({"questions": questions}, 10, dossier, "partie", "123456")
                joueur = jeu.joueur_neuf("jeton", "Camille", time.time())
                partie.joueurs["jeton"] = joueur
                partie.stats = [{"numero": 1, "reponse": "Bon", "taux": 0}]
                partie.phase = "fin"

                self.assertEqual(partie.etat("jeton")["moi"]["evolution"], [])

    def test_reprise_restaure_scores_et_progression(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            questions = [{"audio": "01.mp3", "bonne": 0, "choix": [{"titre": "Titre", "artiste": "Artiste"}]}]
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}]), encoding="utf-8")
            sauvegarde = {
                "dossier": str(dossier),
                "empreinte": ["track-1"],
                "questions": questions,
                "joueurs": [{"jeton": "jeton", "pseudo": "Camille", "arrivee": 1, "score": 750}],
                "suite": 0,
                "id": "partie",
                "code": "123456",
            }
            fichier = dossier / "partie.json"
            fichier.write_text(json.dumps(sauvegarde), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", fichier):
                reprise = jeu.lire_sauvegarde()
                self.assertIsNotNone(reprise)
                partie = jeu.Partie({"questions": questions}, 10, dossier, "autre", "000000")
                partie.reprendre(reprise)

            self.assertEqual(partie.idx, -1)
            self.assertEqual(partie.joueurs["jeton"]["score"], 750)
            self.assertEqual(partie.joueurs["jeton"]["pseudo"], "Camille")

    def test_quiz_deja_prepare_ne_refait_pas_les_recherches(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            empreinte = ["track-1"]
            quiz = {"version": jeu.VERSION_QUIZ, "empreinte": empreinte, "questions": [{"numero": 1}]}
            (dossier / "lot.json").write_text(json.dumps([{"id": "track-1"}]), encoding="utf-8")
            (dossier / "quiz.json").write_text(json.dumps(quiz), encoding="utf-8")
            with patch.object(jeu, "proposer", side_effect=AssertionError("le quiz devait être réutilisé")):
                resultat = jeu.preparer_quiz(dossier)

            self.assertEqual(resultat, quiz)

    def test_remplacement_extrait_met_a_jour_audio_et_lot(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            dossier = racine / "extraits_10s"
            dossier.mkdir()
            lot = [{"id": "ancien", "artiste": "Ancien", "titre": "Titre", "reponse": "Ancien - Titre",
                    "famille": "Pop"}]
            (dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            (dossier / "reponses.txt").write_text("Départ à 0 s\n\n01. Ancien - Titre\n", encoding="utf-8")
            travail = racine / "_travail"

            def traiter(candidat, cible, repertoire, debut, longueur):
                Path(cible).write_bytes(b"nouvel audio")
                return None

            with patch.object(bt, "DOSSIER_TRAVAIL", travail):
                with patch.object(bt, "FICHIER_VERROU", racine / "_generation.lock"):
                    with patch.object(bt, "verifier_outils"):
                        with patch.object(bt, "traiter", side_effect=traiter):
                            with patch.object(bt, "musique_continue", return_value=False):
                                resultat = bt.remplacer_extrait(
                                    dossier, 1, {"id": "nouveau", "artiste": "Nouvel", "titre": "Morceau"}, 10
                                )

            lot_apres = json.loads((dossier / "lot.json").read_text(encoding="utf-8"))
            self.assertEqual(resultat["id"], "nouveau")
            self.assertEqual(lot_apres[0]["famille"], "Pop")
            self.assertEqual((dossier / "01.mp3").read_bytes(), b"nouvel audio")

    def test_generateur_qr_est_sert_par_le_serveur_local(self):
        serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(SimpleNamespace()))
        fil = threading.Thread(target=serveur.serve_forever)
        fil.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{serveur.server_port}/qrcode.min.js") as reponse:
                contenu = reponse.read().decode("utf-8")
            self.assertIn("QRCode", contenu)
        finally:
            serveur.shutdown()
            fil.join()
            serveur.server_close()

    def test_audio_hote_sert_une_plage_partielle(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            (dossier / "01.mp3").write_bytes(b"0123456789")
            app = SimpleNamespace(cle_hote="cle-test", partie=SimpleNamespace(dossier=dossier))
            serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(app))
            fil = threading.Thread(target=serveur.serve_forever)
            fil.start()
            try:
                demande = urllib.request.Request(
                    f"http://127.0.0.1:{serveur.server_port}/audio/01.mp3?cle=cle-test",
                    headers={"Range": "bytes=2-5"},
                )
                with urllib.request.urlopen(demande) as reponse:
                    self.assertEqual(reponse.status, 206)
                    self.assertEqual(reponse.headers["Content-Range"], "bytes 2-5/10")
                    self.assertEqual(reponse.read(), b"2345")
            finally:
                serveur.shutdown()
                fil.join()
                serveur.server_close()

    def test_test_connexion_atelier_interroge_deezer(self):
        app = SimpleNamespace(
            cle_atelier="cle-test",
            apercu=None,
            modifier_lot=None,
            remplacer=None,
            nouvelles_propositions=None,
            garder_essai=None,
            renommer=None,
            supprimer=None,
        )
        serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(app))
        fil = threading.Thread(target=serveur.serve_forever)
        fil.start()
        try:
            demande = urllib.request.Request(
                f"http://127.0.0.1:{serveur.server_port}/atelier/connexion?cle=cle-test",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with patch.object(bt, "api", return_value={"data": []}) as api:
                with urllib.request.urlopen(demande) as reponse:
                    resultat = json.load(reponse)
            self.assertTrue(resultat["ok"])
            api.assert_called_once_with("/search?q=Daft%20Punk&limit=1")
        finally:
            serveur.shutdown()
            fil.join()
            serveur.server_close()


if __name__ == "__main__":
    unittest.main()
