"""Tests des corrections de l'audit : propositions, parties (joueurs absents ou retirés, équipes, manches),
dossiers audio locaux, robustesse des fichiers et des routes de l'atelier."""
import json
import os
import random
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import blindtest as bt
import jeu


def question(bonne=0, n=1):
    return {"numero": n, "audio": f"{n:02d}.mp3", "bonne": bonne,
            "choix": [{"titre": f"Titre {i}", "artiste": f"Artiste {i}"} for i in range(4)]}


class PartieDeTest:
    """Partie dans un dossier temporaire, sans sauvegarde sur le vrai disque."""

    def __init__(self, questions, **kwargs):
        self.tmp = tempfile.TemporaryDirectory()
        self.dossier = Path(self.tmp.name)
        (self.dossier / "lot.json").write_text(json.dumps([{"id": i} for i in range(len(questions))]),
                                               encoding="utf-8")
        self.patch = patch.object(jeu, "FICHIER_PARTIE", self.dossier / "partie.json")

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()
        self.tmp.cleanup()

    def partie(self, questions, **kwargs):
        return jeu.Partie({"questions": questions}, 10, self.dossier, "id", "123456", **kwargs)


def inscrire(partie, *pseudos):
    jetons = []
    for p in pseudos:
        j, erreur = partie.rejoindre(p, code="123456")
        assert erreur is None
        jetons.append(j["jeton"])
    return jetons


class PropositionsTests(unittest.TestCase):
    def test_build_windows_emballe_les_donnees_pykakasi(self):
        source = (Path(jeu.__file__).parent / "build-windows.ps1").read_text(encoding="utf-8")
        self.assertIn('"--collect-data", "pykakasi"', source)

    def test_themes_classiques_ballets_activation_auto_des_oeuvres(self):
        args = SimpleNamespace(oeuvre=None, liste=None, audio_dir=None, lignes=None, nom="")
        self.assertTrue(bt.oeuvres_par_defaut(args, "Musique classique"))
        self.assertTrue(bt.oeuvres_par_defaut(args, "Ballets célèbres"))
        self.assertTrue(bt.oeuvres_par_defaut(args, "Symphonies"))
        self.assertFalse(bt.oeuvres_par_defaut(args, "Rock des années 80"))

    def test_langues_etrangeres_reconnues_dans_les_titres(self):
        self.assertEqual(bt.langue_titre("방탄소년단"), "kr")
        self.assertEqual(bt.langue_titre("君が代"), "jp")
        self.assertEqual(bt.langue_titre("月亮代表我的心"), "zh")
        self.assertEqual(bt.langue_titre("يا ليلى"), "ar")
        self.assertEqual(bt.langue_titre("Тихо"), "ru")

    def test_alphabets_etrangers_romanises(self):
        self.assertEqual(bt.translitterer("방탄소년단"), "bangtansonyeondan")
        self.assertTrue(bt.ecriture_comparable("방탄소년단"))
        self.assertEqual(bt.translitterer("アニメ"), "anime")
        self.assertEqual(bt.translitterer("يا ليلى"), "ya lyla")

    def test_propositions_etrangeres_homogenes_acceptees(self):
        self.assertTrue(jeu.propositions_ecriture_coherente([
            ("BTS", "작은 것들을 위한 시"),
            ("BLACKPINK", "뚜두뚜두"),
            ("TWICE", "LIKE OHH-AHH"),
            ("EXO", "첫 사랑니"),
        ]) is False)  # une proposition latine reste incompatible avec des titres coréens
        self.assertTrue(jeu.propositions_ecriture_coherente([
            ("방탄소년단", "작은 것들을 위한 시"),
            ("블랙핑크", "뚜두뚜두"),
            ("트와이스", "라이크 오아아"),
            ("엑소", "첫 사랑니"),
        ]))

    def test_compositeurs_classiques_absents_des_interpretes(self):
        self.assertTrue(bt.est_compositeur("Wolfgang Amadeus Mozart"))
        self.assertTrue(bt.est_compositeur("Mozart", {"composer": "Mozart"}))
        self.assertFalse(bt.est_compositeur("Lang Lang"))

    def test_roles_classiques_distincts_dans_les_reponses_locales(self):
        tags = {
            "work": "Clavier bien tempéré",
            "composer": "Johann Sebastian Bach",
            "performer": "Lang Lang",
        }
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            fichier = dossier / "Lang Lang - Prélude en ut majeur.mp3"
            fichier.write_bytes(b"")
            with patch.object(bt, "lire_metadonnees_audio", return_value=tags):
                candidats, _ = bt.source_audio_locale(dossier, 1, set(), bt.reglages(), [])
        candidat = candidats[0]
        self.assertEqual(candidat["oeuvre"], "Clavier bien tempéré")
        self.assertEqual(candidat["compositeur"], "Johann Sebastian Bach")
        self.assertEqual(candidat["interprete"], "Lang Lang")
        self.assertIn("compositeur : Johann Sebastian Bach", bt.texte_reponse(candidat))
        self.assertNotIn("interprète", bt.texte_reponse(candidat))

    def test_titres_affiches_sans_prefixe_ni_citation(self):
        self.assertEqual(jeu.propre('Finale: I Will Follow Him ["Chariot"]'), "I Will Follow Him")
        self.assertEqual(jeu.propre("Cups (Pitch Perfect’s “When I’m Gone”)"), "Cups")
        self.assertEqual(jeu.propre("Reprise: Wait for Me"), "Wait for Me")
        self.assertEqual(jeu.propre("Hey Jude - Remastered 2015"), "Hey Jude")
        self.assertEqual(jeu.propre("(I've Had) The Time Of My Life"), "(I've Had) The Time Of My Life")
        self.assertEqual(jeu.propre("Overture"), "Overture")

    def test_dossier_local_jamais_plus_d_une_reponse_deja_jouee(self):
        lot = [{"artiste": f"Joué {i}", "titre": f"Chanson {i}", "audio_local": True} for i in range(6)]
        leurres = [{"artiste": f"Réserve {i}", "titre": f"Inédit {i}", "audio_local": True} for i in range(3)]
        for _ in range(50):
            for rang in range(len(lot)):
                r = jeu.proposer_local(lot[rang], lot, leurres, rang)
                self.assertEqual(len(r["choix"]), 4, "jamais une question à une seule proposition")
                deja = [a for a, _ in r["choix"] if a.startswith("Joué") and a != r["bonne"][0]]
                self.assertLessEqual(len(deja), 1)
                a_venir = {x["artiste"] for x in lot[rang + 1:]}
                self.assertFalse(a_venir & {a for a, _ in r["choix"]}, "réponse d'une question suivante")

    def test_qui_chante_ne_donne_plus_le_titre(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            (dossier / "lot.json").write_text(json.dumps([{"artiste": "Adele", "titre": "Hello"}]),
                                              encoding="utf-8")
            q = {"numero": 1, "audio": "01.mp3", "forme": "meme_titre", "mode": "artiste", "bonne": 2,
                 "consigne": "Qui chante ?",
                 "choix": [{"artiste": n, "titre": "Hello"} for n in ("Duffy", "Birdy", "Adele", "Lorde")]}
            x = jeu.questions_du_mode({"questions": [q]}, dossier, "classique")[0]
            self.assertEqual([c["titre"] for c in x["choix"]], ["Duffy", "Birdy", "Adele", "Lorde"])
            self.assertTrue(all(c["artiste"] == "" for c in x["choix"]))
            self.assertEqual(x["reponse"], {"titre": "Hello", "artiste": "Adele"})
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                p = jeu.Partie({"questions": [x]}, 10, dossier, "id", "123456")
                (jeton,) = inscrire(p, "Camille")
                p.lancer_question(0)
                self.assertIsNone(p.etat(jeton).get("reponse"))       # rien pendant la question
                p.voter(jeton, 2)
                e = p.etat(jeton)
                self.assertEqual(e["reponse"]["titre"], "Hello")
                self.assertEqual(p.stats[0]["reponse"], "Hello — Adele")
                p.minuteur.cancel()

    def test_mode_difficile_garde_ses_propositions_a_part(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            lot = [{"artiste": f"A{i}", "titre": f"T{i}", "audio_local": True, "genre": "Pop"} for i in range(5)]
            lot[0]["audio_leurres"] = [{"artiste": f"R{i}", "titre": f"L{i}", "audio_local": True} for i in range(3)]
            (dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            classique = jeu.preparer_quiz(dossier)
            difficile = jeu.preparer_quiz(dossier, difficile=True)
            self.assertTrue((dossier / "quiz.json").exists())
            self.assertTrue((dossier / "quiz_difficile.json").exists())
            self.assertFalse(json.loads((dossier / "quiz.json").read_text(encoding="utf-8")).get("difficile"))
            self.assertEqual(jeu.lire_quiz_pret(dossier)["questions"], classique["questions"])
            self.assertEqual(jeu.lire_quiz_pret(dossier, True)["questions"], difficile["questions"])

    def test_revanche_melange_questions_et_reponses_sans_perdre_la_bonne(self):
        random.seed(3)
        qs = [question(bonne=n % 4, n=n) for n in range(1, 9)]
        bonnes = {q["audio"]: q["choix"][q["bonne"]]["titre"] for q in qs}
        melangees = jeu.melanger_questions([dict(q, choix=list(q["choix"])) for q in qs])
        self.assertNotEqual([q["audio"] for q in melangees], [q["audio"] for q in qs])
        for q in melangees:
            self.assertEqual(q["choix"][q["bonne"]]["titre"], bonnes[q["audio"]])


class PartieTests(unittest.TestCase):
    def test_joueur_absent_ne_declenche_pas_de_pouvoir(self):
        qs = [question(), question(n=2)]
        with PartieDeTest(qs) as t:
            p = t.partie(qs)
            (a,) = inscrire(p, "Absent")
            p.lancer_question(0)
            p.vus[a] = time.monotonic() - jeu.PRESENCE_MAX - 1
            with p.verrou:
                p._reveler()
            self.assertTrue(p.joueurs[a]["dernier"]["absent"])
            self.assertEqual(p.joueurs[a]["rates_consecutifs"], 0)
            self.assertFalse(p.joueurs[a]["pouvoir_charge"])
            p.minuteur.cancel()

    def test_sauvegarde_malformed_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            lot = dossier / "lot.json"
            lot.write_text(json.dumps([{"id": "1"}]), encoding="utf-8")
            fichier = dossier / "partie.json"
            fichier.write_text(json.dumps({"dossier": str(dossier), "empreinte": "pas-une-liste",
                                           "questions": [], "joueurs": {}}), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", fichier):
                self.assertIsNone(jeu.lire_sauvegarde())

    def test_joueur_retire_en_pleine_question_n_est_plus_attendu(self):
        with PartieDeTest([question()]) as t:
            p = t.partie([question()])
            a, b = inscrire(p, "Alex", "Bea")
            p.lancer_question(0)
            self.assertTrue(p.voter(a, 0))
            self.assertEqual(p.phase, "question")                  # on attend Bea
            self.assertTrue(p.retirer(b))
            self.assertEqual(p.phase, "resultats")                 # plus personne à attendre
            self.assertIsNone(p.etat(b)["moi"])                    # son téléphone revient à l'inscription

    def test_telephone_silencieux_n_est_plus_attendu(self):
        with PartieDeTest([question()]) as t:
            p = t.partie([question()])
            a, b = inscrire(p, "Alex", "Bea")
            p.lancer_question(0)
            p.vus[b] = time.monotonic() - jeu.PRESENCE_MAX - 1     # écran éteint depuis longtemps
            self.assertEqual(p.etat(hote=True)["nb_presents"], 1)
            self.assertTrue(p.voter(a, 0))
            self.assertEqual(p.phase, "resultats")

    def test_score_d_equipe_ne_chute_pas_quand_quelqu_un_arrive(self):
        qs = [question(n=1), question(n=2)]
        with PartieDeTest(qs) as t:
            p = t.partie(qs, equipes=2)
            a, b = inscrire(p, "Alex", "Bea")                      # une équipe chacun
            p.lancer_question(0)
            p.voter(a, 0)
            p.voter(b, 1)
            eq_a = p.joueurs[a]["equipe"]
            score_avant = p.scores_equipes[eq_a]
            self.assertGreater(score_avant, 0)
            (c,) = inscrire(p, "Chris")                             # arrive en cours de partie
            p.joueurs[c]["equipe"] = eq_a
            equipe = next(x for x in p.etat(hote=True)["equipes"] if x["indice"] == eq_a)
            self.assertEqual(equipe["score"], score_avant)          # avant : moyenne des totaux, divisée par 2
            p.minuteur and p.minuteur.cancel()

    def test_manche_suivante_peut_garder_les_scores(self):
        qs = [question()]
        with PartieDeTest(qs) as t:
            p1 = t.partie(qs)
            (a,) = inscrire(p1, "Alex")
            p1.lancer_question(0)
            p1.voter(a, 0)
            score = p1.joueurs[a]["score"]
            p2 = t.partie(qs, precedente=p1, cumuler=True)
            self.assertEqual(p2.joueurs[a]["score"], score)
            self.assertTrue(p2.etat(hote=True)["cumul"])
            p2.lancer_question(0)
            p2.voter(a, 1)                                          # raté : le score ne bouge pas
            p2.suivant()
            self.assertEqual(p2.etat(a)["moi"]["evolution"][0], {"numero": 0, "score": score})
            p3 = t.partie(qs, precedente=p2)                        # sans cumul : retour à zéro
            self.assertEqual(p3.joueurs[a]["score"], 0)

    def test_bornes_du_curseur_annee_suivent_le_blind_test(self):
        qs = [{"type": "annee", "annee": 1932, "audio": "01.mp3"}, {"type": "annee", "annee": 2001, "audio": "02.mp3"}]
        self.assertEqual(jeu.bornes_annees(qs)[0], 1930)
        self.assertGreaterEqual(jeu.bornes_annees(qs)[1], 2026)
        self.assertEqual(jeu.bornes_annees([])[0], 1940)

    def test_son_reserve_aux_joueurs_pendant_la_question(self):
        with PartieDeTest([question()]) as t:
            p = t.partie([question()])
            (a,) = inscrire(p, "Alex")
            self.assertIsNone(p.son(a))                             # salle d'attente
            p.lancer_question(0)
            self.assertEqual(p.son(a).name, "01.mp3")
            self.assertIsNone(p.son("inconnu"))
            p.minuteur.cancel()


class FabricationTests(unittest.TestCase):
    def test_arguments_nombre_top_blocage_sont_bornes(self):
        analyseur = bt.analyseur()
        for option in ("--nombre", "--top", "--blocage"):
            valeur = "-1" if option != "--top" else "101"
            with self.assertRaises(SystemExit):
                analyseur.parse_args([option, valeur])

    def test_alternance_combinee_evite_artistes_et_familles(self):
        retenus = [
            {"artiste": "A", "titre": "1", "famille": "X"},
            {"artiste": "A", "titre": "2", "famille": "X"},
            {"artiste": "B", "titre": "3", "famille": "Y"},
            {"artiste": "C", "titre": "4", "famille": "Z"},
        ]
        random.seed(3)
        ordre = bt.ordonner_sans_artistes_et_familles(
            list(range(len(retenus))),
            lambda i: bt.normaliser(retenus[i]["artiste"]),
            lambda i: bt.normaliser(retenus[i]["famille"]),
        )
        self.assertIsNotNone(ordre)                       # A1 B A2 C existe : avant, le test passait sans rien vérifier
        candidats = [retenus[i] for i in ordre]
        self.assertTrue(all(a["artiste"] != b["artiste"] for a, b in zip(candidats, candidats[1:])))
        self.assertTrue(all(a["famille"] != b["famille"] for a, b in zip(candidats, candidats[1:])))
        # titres sans famille : jamais considérés « de la même famille » entre eux
        sans = [{"artiste": "A"}, {"artiste": "B"}, {"artiste": "C"}]
        self.assertEqual(bt.alterner_artistes_et_familles(sans, Path("."), []), sans)

    def test_titres_sont_diversifies_par_artiste_dans_les_listes(self):
        candidats = [
            {"artiste": "A", "titre": "A1"},
            {"artiste": "A", "titre": "A2"},
            {"artiste": "A", "titre": "A3"},
            {"artiste": "B", "titre": "B1"},
            {"artiste": "C", "titre": "C1"},
        ]
        # même règle pour toutes les sources : au plus 2 titres par artiste, dans l'ordre de la liste
        diversifies = bt.diversifier_artistes(candidats, 2)
        self.assertEqual([c["titre"] for c in diversifies], ["A1", "A2", "B1", "C1"])
        # source trop peu variée pour le nombre demandé : le titre en trop revient, en dernier recours
        self.assertEqual([c["titre"] for c in bt.diversifier_artistes(candidats, 2, besoin=5)],
                         ["A1", "A2", "B1", "C1", "A3"])
        self.assertEqual(len(bt.diversifier_artistes(candidats, 2, besoin=4)), 4)

    def test_selection_deezer_ne_met_plus_tous_les_titres_d_un_artiste_ensemble(self):
        pool = [
            {"cle": "a|a1", "artiste": "A", "titre": "A1", "rank": 4},
            {"cle": "a|a2", "artiste": "A", "titre": "A2", "rank": 3},
            {"cle": "b|b1", "artiste": "B", "titre": "B1", "rank": 2},
            {"cle": "c|c1", "artiste": "C", "titre": "C1", "rank": 1},
        ]
        # c'est l'ordre final des extraits (après les rejets) qui sépare deux titres du même artiste
        random.seed(5)
        for _ in range(20):
            choix = bt.candidats(pool, set(), 100, 2)
            with tempfile.TemporaryDirectory() as temporaire:
                dossier = Path(temporaire)
                for n, c in enumerate(choix, 1):
                    (dossier / f"{n:02d}.mp3").write_text(c["titre"], encoding="utf-8")
                ordre = bt.alterner_artistes_et_familles(choix, dossier, [])
                artistes = [p["artiste"] for p in ordre]
                self.assertTrue(all(a != b for a, b in zip(artistes, artistes[1:])), artistes)
                # chaque son suit sa réponse
                self.assertEqual([(dossier / f"{n:02d}.mp3").read_text(encoding="utf-8")
                                  for n in range(1, len(ordre) + 1)], [c["titre"] for c in ordre])

    def test_max_artiste_refuse_zero_et_les_valeurs_negatives(self):
        for valeur in ("0", "-1"):
            with self.assertRaises(Exception):
                bt.entier_positif(valeur)

    def test_remplacement_de_fichier_reessaie_si_windows_le_bloque(self):
        with tempfile.TemporaryDirectory() as temporaire:
            source, cible = Path(temporaire) / "a.tmp", Path(temporaire) / "a.json"
            source.write_text("{}", encoding="utf-8")
            vrai, essais = os.replace, []

            def replace(a, b):
                essais.append(1)
                if len(essais) < 3:
                    raise PermissionError("Accès refusé")
                vrai(a, b)

            with patch.object(bt.os, "replace", side_effect=replace), patch.object(bt.time, "sleep"):
                bt.remplacer_fichier(source, cible)
            self.assertEqual(len(essais), 3)
            self.assertTrue(cible.exists())

    def test_titres_de_fichiers_locaux_nettoyes(self):
        self.assertEqual(bt.nettoyer_titre_local("Eminem - Stan (Official Video) ft. Dido", "Eminem"), "Stan")
        self.assertEqual(bt.nettoyer_titre_local("Queen – Bohemian Rhapsody [Official Lyric Video]", "Queen"),
                         "Bohemian Rhapsody")
        self.assertTrue(bt.titre_de_video("Stan (Official Music Video)"))
        self.assertFalse(bt.titre_de_video("Stan"))

    def test_dossier_local_garde_trois_morceaux_en_reserve(self):
        cands = [{"audio_local": True} for _ in range(10)]
        notes = []
        self.assertEqual(bt.reserver_leurres(cands, 10, notes), 7)
        self.assertTrue(notes)
        self.assertEqual(bt.reserver_leurres([{"audio_local": True}] * 15, 10), 10)
        self.assertEqual(bt.reserver_leurres([{"id": 1}] * 10, 10), 10)        # Deezer : rien à garder

    def test_oeuvres_de_comedies_musicales_reconnues(self):
        self.assertEqual(bt.oeuvre_citee("Cups (Pitch Perfect’s “When I’m Gone”)"), "Pitch Perfect")
        self.assertFalse(bt.COMPILATIONS.search(bt.normaliser("The Greatest Showman")))

    def test_playlists_spotify_du_compte_au_format_de_fevrier_2026(self):
        # /tracks est refusé (403) depuis février 2026 : /items, avec chaque titre rangé sous « item »
        def requete(chemin, token=None):
            if "/tracks" in chemin:
                raise bt.Erreur("Spotify a refusé la demande (403)")
            if chemin.startswith("/me/playlists"):
                return {"items": [{"id": "p1", "name": "Ma playlist", "public": False, "items": {"total": 2}}]}
            if "/items" in chemin:
                return {"items": [{"item": {"type": "track", "name": "Titre", "artists": [{"name": "Artiste"}]}},
                                  {"item": {"type": "episode", "name": "Podcast", "artists": []}}], "next": None}
            return {"name": "Ma playlist"}
        with patch.object(bt, "spotify_acces", return_value="jeton"), patch.object(bt, "spotify_requete", requete):
            self.assertEqual(bt.spotify_lister_playlists()[0]["titres"], 2)
            self.assertEqual(bt.spotify_lire_playlist("p1"),
                             ("Ma playlist", [{"title": "Titre", "artists": "Artiste"}]))

    def test_playlist_spotify_sans_contenu_lue_par_sa_page_publique(self):
        # playlist d'un autre compte (mix créé par Spotify...) : l'API ne donne plus son contenu
        def requete(chemin, token=None):
            if "/items" in chemin:
                raise bt.Erreur("Spotify a refusé la demande (403)")
            return {"name": "Daily Mix 1"}
        publique = ("Daily Mix 1", [{"title": "Titre", "subtitle": "Artiste"}])
        with patch.object(bt, "spotify_acces", return_value="jeton"), patch.object(bt, "spotify_requete", requete):
            with patch.object(bt, "lire_spotify", return_value=publique):
                self.assertEqual(bt.spotify_lire_playlist("p2"),
                                 ("Daily Mix 1", [{"title": "Titre", "artists": "Artiste"}]))
            with patch.object(bt, "lire_spotify", side_effect=bt.Erreur("privée")):
                with self.assertRaisesRegex(bt.Erreur, "vos propres playlists"):
                    bt.spotify_lire_playlist("p2")

    def test_tunnel_tailscale_inaccessible_basculer_vers_cloudflare(self):
        app = object.__new__(jeu.Application)
        app.port = 8000
        app.funnel = False
        app.tunnel = None
        app._url_tunnel = None
        app.url_joueur = app.url_locale if hasattr(app, "url_locale") else "http://192.168.1.10:8000/"
        app.alerte = None
        proces = object()
        with patch.object(jeu, "adresse_tailscale", return_value="https://pc.example.ts.net/"), \
                patch.object(jeu, "ouvrir_funnel", return_value=None), \
                patch.object(jeu, "lancer_tunnel",
                             return_value=(proces, "https://abc.trycloudflare.com/")):
            app.ouvrir_internet()
        self.assertFalse(app.funnel)
        self.assertIs(app.tunnel, proces)
        self.assertEqual(app.url_joueur, "https://abc.trycloudflare.com/")
        self.assertEqual(app._url_tunnel, app.url_joueur)

    def test_adresse_public_vivante_refuse_une_url_inaccessible(self):
        with patch.object(jeu.urllib.request, "urlopen", side_effect=OSError("introuvable")), \
                patch.object(jeu.time, "sleep"):
            self.assertFalse(jeu.adresse_public_vivante("https://pc.example.ts.net/", tentatives=2, attente=0))

    def test_tunnel_tailscale_vivant_nutilise_pas_cloudflare(self):
        app = object.__new__(jeu.Application)
        app.port = 8000
        app.funnel = False
        app.tunnel = None
        app._url_tunnel = None
        app.url_joueur = "http://192.168.1.10:8000/"
        app.alerte = None
        with patch.object(jeu, "adresse_tailscale", return_value="https://pc.example.ts.net/"), \
                patch.object(jeu, "ouvrir_funnel", return_value="https://pc.example.ts.net/"), \
                patch.object(jeu, "lancer_tunnel", side_effect=AssertionError("Cloudflare ne doit pas démarrer")):
            app.ouvrir_internet()
        self.assertTrue(app.funnel)
        self.assertEqual(app.url_joueur, "https://pc.example.ts.net/")

    def test_tunnel_tailscale_deja_ouvert_mort_basculer_vers_cloudflare(self):
        app = object.__new__(jeu.Application)
        app.port = 8000
        app.funnel = True
        app.tunnel = None
        app._url_tunnel = "https://pc.example.ts.net/"
        app.url_joueur = app._url_tunnel
        app.alerte = None
        proces = object()
        with patch.object(jeu, "adresse_public_vivante", return_value=False), \
                patch.object(jeu, "fermer_funnel") as fermer, \
                patch.object(jeu, "adresse_tailscale", return_value="https://pc.example.ts.net/"), \
                patch.object(jeu, "ouvrir_funnel", return_value=None), \
                patch.object(jeu, "lancer_tunnel",
                             return_value=(proces, "https://abc.trycloudflare.com/")):
            app.ouvrir_internet()
        fermer.assert_called_once()
        self.assertFalse(app.funnel)
        self.assertIs(app.tunnel, proces)
        self.assertEqual(app.url_joueur, "https://abc.trycloudflare.com/")

    def test_routes_comptes_musicaux_repondent(self):
        app = SimpleNamespace(cle_atelier="cle-test", apercu=None, modifier_lot=None, remplacer=None,
                              nouvelles_propositions=None, garder_essai=None, renommer=None, supprimer=None)
        serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(app))
        fil = threading.Thread(target=serveur.serve_forever)
        fil.start()
        try:
            def poster(chemin):
                demande = urllib.request.Request(f"http://127.0.0.1:{serveur.server_port}{chemin}?cle=cle-test",
                                                 data=b"{}", headers={"Content-Type": "application/json"},
                                                 method="POST")
                with urllib.request.urlopen(demande) as reponse:
                    return json.load(reponse)

            with patch.object(bt, "spotify_lister_playlists", return_value=[{"id": "x"}]):
                self.assertEqual(poster("/atelier/spotify/playlists"), {"playlists": [{"id": "x"}], "ok": True})
            with patch.object(bt, "deezer_lister_sources", return_value={"playlists": []}):
                self.assertEqual(poster("/atelier/deezer/sources"), {"playlists": [], "ok": True})
        finally:
            serveur.shutdown()
            fil.join()
            serveur.server_close()


def lot_local(dossier, n=5):
    """Lot de fichiers locaux avec leurs tags (année, langue, pays) : tout se prépare sans Internet."""
    lot = [{"artiste": f"A{i}", "titre": f"T{i}", "audio_local": True, "genre": "Pop", "annee": 1980 + i,
            "langue": "fr", "pays": "FR"} for i in range(n)]
    lot[0]["audio_leurres"] = [{"artiste": f"R{i}", "titre": f"L{i}", "audio_local": True} for i in range(3)]
    (Path(dossier) / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
    return lot


class ModeChoisiAvantTests(unittest.TestCase):
    def test_trouver_l_annee_ne_prepare_aucune_proposition(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot_local(d)
            with patch.object(jeu, "preparer_quiz", side_effect=AssertionError("propositions faites pour rien")):
                partie = jeu.Application.preparer_partie(d, "annee")
                self.assertEqual([q["annee"] for q in partie["questions"]], [1980, 1981, 1982, 1983, 1984])
                self.assertEqual(jeu.Application.preparer_partie(d, "annee")["questions"][0]["annee"], 1980)
            self.assertFalse((d / "quiz.json").exists())
            self.assertTrue((d / "quiz_donnees.json").exists())
            self.assertEqual(jeu.modes_prets(d), ["annee"])

    def test_trouver_l_annee_reprend_un_quiz_classique_deja_pret(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot_local(d)
            jeu.preparer_quiz(d)
            with patch.object(jeu, "preparer_quiz", side_effect=AssertionError("propositions refaites")):
                jeu.Application.preparer_partie(d, "pays")
            self.assertFalse((d / "quiz_donnees.json").exists())
            self.assertEqual(jeu.modes_prets(d), ["classique", "progressif", "pays"])

    def test_fabrication_prepare_le_mode_choisi_et_le_retient(self):
        with tempfile.TemporaryDirectory() as temporaire, patch.object(bt, "BASE", Path(temporaire)), \
                patch.object(jeu, "lire_sauvegarde", return_value=None), \
                patch.object(jeu, "ip_locale", return_value="127.0.0.1"):
            d = Path(temporaire) / "extraits_20s"
            d.mkdir()
            source = Path(temporaire) / "musique"
            source.mkdir()

            def lancer(args):
                lot_local(d)
                return {"dossier": d, "nombre": 5, "demandes": 5, "notes": [], "archive": None}
            app = jeu.Application(8000, None)
            with patch.object(bt, "lancer", lancer), \
                    patch.object(jeu, "preparer_quiz", side_effect=AssertionError("propositions faites pour rien")):
                app.fabriquer({"duree": 20, "nombre": 5, "source": f"local:{source}", "mode": "langue"})
                for _ in range(100):
                    if not app.fabrication.occupee():
                        break
                    time.sleep(0.05)
            tache = app.fabrication.tache
            self.assertEqual(tache["etat"], "termine", tache.get("erreur"))
            self.assertTrue(tache["resultat"]["quiz"])
            infos = jeu.infos_lot(d)
            # la langue se déduit aussi du pays de l'artiste : « Quel pays ? » est prêt du même coup
            self.assertEqual((infos["mode"], infos["quiz"], infos["prets"]), ("langue", True, ["langue", "pays"]))
            # l'éditeur montre la donnée que la partie demandera
            detail = app.lot_detail(jeu.chemin_relatif(d))
            self.assertEqual(detail["questions"][0]["donnee"], {"libelle": "Langue", "valeur": "Français"})
            self.assertEqual(detail["questions"][0]["propositions"], [])

    def test_retouche_en_mode_difficile_refait_seulement_la_question(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot = lot_local(d, 6)
            avant = jeu.preparer_quiz(d, difficile=True)
            lot[2]["titre"] = "Titre corrigé"
            (d / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            apres = jeu.actualiser_quiz(d, [3], difficile=True, creer=False)
            self.assertEqual(apres["questions"][0], avant["questions"][0])
            self.assertIn("Titre corrigé", json.dumps(apres["questions"][2], ensure_ascii=False))
            self.assertTrue(jeu.lire_quiz_pret(d, True))
            self.assertFalse((d / "quiz.json").exists())        # le mode classique n'a rien préparé pour rien

    def test_quiz_perime_efface_au_lieu_d_etre_refait_pour_rien(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot_local(d)
            (d / "quiz_difficile.json").write_text(json.dumps({"version": 1, "questions": []}), encoding="utf-8")
            with patch.object(jeu, "preparer_quiz", side_effect=AssertionError("tout refait")):
                self.assertIsNone(jeu.actualiser_quiz(d, [1], difficile=True, creer=False))
            self.assertFalse((d / "quiz_difficile.json").exists())

    def test_retouche_oublie_les_donnees_de_la_question(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot_local(d)
            quiz = jeu.preparer_donnees(d)
            jeu.enrichir_quiz(d, quiz, {"pochette", "annee"})
            jeu.oublier_donnees(d, [2])
            qs = jeu.lire_quiz_pret(d, donnees=True)["questions"]
            self.assertEqual((qs[0]["annee"], "annee" in qs[1]), (1980, False))
            self.assertNotIn("annee", jeu.modes_prets(d))      # recherchée à nouveau au lancement


class ArretTests(unittest.TestCase):
    def test_arret_quand_atelier_et_ecran_sont_fermes(self):
        with patch.object(jeu, "lire_sauvegarde", return_value=None), \
                patch.object(jeu, "ip_locale", return_value="127.0.0.1"):
            app = jeu.Application(8000, None)
        t = time.monotonic()
        self.assertFalse(app.doit_s_arreter(t))                       # le navigateur a le temps d'ouvrir la page
        self.assertTrue(app.doit_s_arreter(t + jeu.PREMIERE_PAGE_MAX + 1))
        app.page_attend()                                             # atelier ouvert : attente longue en cours
        self.assertFalse(app.doit_s_arreter(t + 1000))
        app.page_servie()
        self.assertFalse(app.doit_s_arreter(t + 1000 + jeu.SANS_PAGE_MAX - 1))   # rechargement, changement d'onglet
        self.assertTrue(app.doit_s_arreter(t + 1000 + jeu.SANS_PAGE_MAX + 1))
        app.fabrication.tache = {"etat": "en_cours"}                  # onglet fermé pendant une fabrication
        self.assertFalse(app.doit_s_arreter(t + 2000))
        app.fabrication.tache["etat"] = "terminee"                    # délai compté depuis la fin de la fabrication
        self.assertFalse(app.doit_s_arreter(t + 2000 + jeu.SANS_PAGE_MAX - 1))
        self.assertTrue(app.doit_s_arreter(t + 2000 + jeu.SANS_PAGE_MAX + 1))

    def test_ecran_de_jeu_garde_le_blind_test_ouvert_pas_les_telephones(self):
        appels = []
        app = SimpleNamespace(cle_hote="hote", partie=None, id="x", changement=threading.Condition(),
                              page_attend=lambda: appels.append("attend"), page_servie=lambda: appels.append("servie"))
        serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(app))
        fil = threading.Thread(target=serveur.serve_forever)
        fil.start()
        try:
            for requete in ("/etat?jeton=telephone&version=0", "/etat?cle=hote&version=0"):
                with urllib.request.urlopen(f"http://127.0.0.1:{serveur.server_port}{requete}") as r:
                    self.assertEqual(json.load(r)["phase"], "aucune")
        finally:
            serveur.shutdown()
            fil.join()
            serveur.server_close()
        self.assertEqual(appels, ["attend", "servie"])                 # seul l'écran de jeu compte


class DemarrageTests(unittest.TestCase):
    def test_deux_blind_tests_ne_partagent_pas_le_meme_port(self):
        premier, port1 = jeu.ouvrir_serveur(8750)
        try:
            second, port2 = jeu.ouvrir_serveur(port1)
            second.server_close()
        finally:
            premier.server_close()
        self.assertNotEqual(port1, port2)

    def test_relance_ne_rouvre_pas_la_page_d_un_autre_blind_test(self):
        # l'application installée a laissé l'adresse de son atelier ; entre-temps, une autre copie du blind test
        # (lancée depuis le code source) a pris le même port : sa page refuserait la clé (« réservé à ce PC »)
        app = SimpleNamespace(cle_atelier="cle-de-l-autre", url_joueur="", id="x")
        serveur, port = jeu.ouvrir_serveur(8760)
        serveur.RequestHandlerClass = jeu.fabriquer_gestionnaire(app)
        fil = threading.Thread(target=serveur.serve_forever)
        fil.start()
        try:
            with tempfile.TemporaryDirectory() as dossier, patch.object(bt, "BASE", Path(dossier)):
                fichier = Path(dossier) / jeu.FICHIER_ATELIER
                fichier.write_text(f"http://localhost:{port}/atelier?cle=ancienne-cle", encoding="utf-8")
                self.assertIsNone(jeu.atelier_deja_ouvert())
                fichier.write_text(f"http://localhost:{port}/atelier?cle=cle-de-l-autre", encoding="utf-8")
                self.assertEqual(jeu.atelier_deja_ouvert(), f"http://localhost:{port}/atelier?cle=cle-de-l-autre")
        finally:
            serveur.shutdown()
            fil.join()
            serveur.server_close()


if __name__ == "__main__":
    unittest.main()
