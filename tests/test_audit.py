"""Tests de non-régression de l'audit de décembre 2026 : sélection et limite par artiste, recherche des titres
d'une liste, extraits silencieux ou tronqués, remplacement d'un extrait, installation interrompue, atelier occupé,
tunnel Internet, robustesse des routes. Sans Internet ; les tests qui ont besoin de ffmpeg sont ignorés sans lui."""
import io
import json
import random
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import blindtest as bt
import jeu

FFMPEG = shutil.which("ffmpeg")


def piste(ident, artiste, titre, rank=100):
    return {"id": ident, "title": titre, "artist": {"id": ident, "name": artiste}, "rank": rank,
            "preview": f"https://cdn.example/{ident}.mp3", "readable": True}


def deezer(*pistes):
    """Faux /search de Deezer : toujours les mêmes résultats."""
    return lambda chemin: {"data": list(pistes)}


class SelectionTests(unittest.TestCase):
    def test_source_trop_peu_variee_atteint_le_nombre_demande_et_le_signale(self):
        pool = [{"cle": f"q{i}", "artiste": "Queen", "titre": f"Q{i}", "rank": 10 - i} for i in range(4)]
        pool.append({"cle": "abba", "artiste": "ABBA", "titre": "Waterloo", "rank": 1})
        random.seed(1)
        choix = bt.candidats(pool, set(), 100, 2, besoin=5)
        self.assertEqual(len(choix), 5)
        self.assertEqual([c["artiste"] for c in choix[3:]], ["Queen", "Queen"])   # en dernier recours
        notes = []
        bt.noter_limite_artistes(choix, 2, notes)
        self.assertEqual(len(notes), 1)
        self.assertIn("Queen (4 titres)", notes[0])
        # sans besoin : la limite tient
        self.assertEqual(len(bt.candidats(pool, set(), 100, 2)), 3)

    def test_dossier_local_d_un_seul_artiste_garde_tous_ses_morceaux(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            for i in range(6):
                (dossier / f"Queen - Chanson {i}.mp3").write_bytes(b"son")
            args = bt.reglages(option=1, audio_dir=str(dossier), nombre=6, video=False)
            with patch.object(bt, "lire_metadonnees_audio", return_value={}):
                choix, _ = bt.source_audio_locale(str(dossier), 6, set(), args, [])
            self.assertEqual(len(choix), 6)          # avant : 2 (limite par artiste), donc une seule question

    def test_artiste_principal_pour_la_limite(self):
        cle = bt.cle_artiste("Calvin Harris")
        for nom in ("Calvin Harris feat. Rihanna", "Calvin Harris & Dua Lipa", "Calvin Harris, Sam Smith",
                    "Calvin Harris x Disciples"):
            self.assertEqual(bt.cle_artiste(nom), cle, nom)
        self.assertEqual(bt.cle_artiste(""), "")

    def test_artistes_spotify_ne_sont_plus_coupes_au_milieu_d_un_nom(self):
        for nom in ("AC/DC", "Earth, Wind & Fire", "Tyler, The Creator", "Malcolm X Band"):
            self.assertEqual(bt.normaliser_artistes(nom), nom)
        mention = bt.joindre_artistes_spotify([{"name": "Daft Punk"}, {"name": "Pharrell Williams"}])
        self.assertEqual(bt.normaliser_artistes(mention), "Daft Punk")
        self.assertEqual(bt.normaliser_artistes("Stromae feat. Pomme"), "Stromae")

    def test_normalisation_des_alphabets_non_latins_sans_changer_les_cles_latines(self):
        # mêmes clés qu'avant pour l'alphabet latin : l'historique des titres déjà joués reste valable
        attendu = {"Été Indien": "ete indien", "Beyoncé": "beyonce", "Motörhead": "motorhead",
                   "Ça plane pour moi": "ca plane pour moi", "AC/DC": "ac dc", "Sigur Rós": "sigur ros"}
        for texte, cle in attendu.items():
            self.assertEqual(bt.normaliser(texte), cle)
        # avant : « » pour tout titre en cyrillique, en grec ou en japonais (tous « en double » entre eux)
        self.assertTrue(bt.normaliser("Кино"))
        self.assertNotEqual(bt.normaliser("Кино"), bt.normaliser("Ария"))
        self.assertNotEqual(bt.normaliser("千と千尋"), bt.normaliser("いつも何度でも"))
        self.assertEqual(bt.cle_comparaison("Кино"), bt.cle_comparaison("Kino"))

    def test_meme_tirage_avec_la_meme_graine(self):
        args = bt.analyseur().parse_args(["--graine", "7"])
        tirages = []
        for _ in range(2):
            bt.appliquer_graine(args)
            tirages.append([random.random() for _ in range(3)])
        self.assertEqual(tirages[0], tirages[1])


class RechercheListeTests(unittest.TestCase):
    def test_resultat_sans_rapport_est_refuse(self):
        with patch.object(bt, "api", deezer(piste(1, "DJ Parodie", "Rickrolled (Parody Mix)"))):
            self.assertIsNone(bt.chercher_titre("Rick Astley - Never Gonna Give You Up"))

    def test_reprise_annonce_l_artiste_entendu(self):
        args = bt.reglages(melanger=False)
        notes = []
        with patch.object(bt, "api", deezer(piste(2, "Cover Band", "Never Gonna Give You Up"))):
            choix, _ = bt.source_lignes(["Rick Astley - Never Gonna Give You Up"], "liste", 1, set(), args, notes)
        self.assertEqual(choix[0]["correspondance"], "reprise")
        self.assertEqual(choix[0]["reponse"], "Cover Band - Never Gonna Give You Up")    # ce qu'on entend
        self.assertTrue(any("autre artiste" in n for n in notes))

    def test_meme_artiste_dans_un_autre_alphabet(self):
        with patch.object(bt, "api", deezer(piste(3, "Кино", "Группа крови"))):
            res = bt.chercher_titre("Kino - Gruppa krovi")
        self.assertEqual((res["artiste"], res["correspondance"]), ("Кино", "exacte"))

    def test_meme_artiste_prefere_a_une_reprise_du_meme_titre(self):
        resultats = deezer(piste(4, "A Taste of Honey", "Sukiyaki", 900),
                           piste(5, "Kyu Sakamoto", "Ue O Muite Arukou (Sukiyaki)", 500))
        with patch.object(bt, "api", resultats):
            res = bt.chercher_titre("Kyu Sakamoto - Sukiyaki")
        self.assertEqual(res["artiste"], "Kyu Sakamoto")

    def test_chaine_youtube_sert_seulement_d_indice(self):
        self.assertEqual(bt.artiste_de_chaine("Rick Astley - Topic"), "Rick Astley")
        self.assertEqual(bt.artiste_de_chaine("RickAstleyVEVO"), "RickAstley")
        self.assertIsNone(bt.artiste_de_chaine("Official Music"))


class LiensTests(unittest.TestCase):
    def test_liens_deezer_verifies(self):
        self.assertEqual(bt.detecter_source("https://www.deezer.com/fr/playlist/1234567")[0], "playlist")
        with self.assertRaises(bt.Erreur):                   # avant : tout lien contenant « deezer » était ouvert
            bt.detecter_source("https://exemple.org/deezer.com/playlist/1234567")
        self.assertTrue(bt.deezer_lien_autorise("https://link.deezer.com/s/abc"))
        for lien in ("https://deezer.com.exemple.org/x", "https://moi@deezer.com/", "file:///deezer.com/x",
                     "ftp://deezer.com/x"):
            self.assertFalse(bt.deezer_lien_autorise(lien), lien)

    def test_page_de_connexion_echappe_le_detail(self):
        page = bt.page_connexion("Spotify", "Échec.", "<script>alert(1)</script>").decode("utf-8")
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)


class AudioTests(unittest.TestCase):
    def test_mesures_lues_dans_le_journal_de_ffmpeg(self):
        journal = ("[Parsed_volumedetect_2] n_samples: 0\nsilence_start: 0\nsilence_end: 5.000045 | silence_"
                   "duration: 5\n[Parsed_volumedetect_2] n_samples: 661500\n[Parsed_volumedetect_2] "
                   "max_volume: -3.1 dB\nsilence_start: 12.5\n")
        m = bt.mesures_audio(journal)
        self.assertEqual(m["duree"], 15.0)                    # la dernière valeur, pas le « 0 » du début
        self.assertEqual(m["max"], -3.1)
        self.assertEqual(m["silences"], [(0.0, 5.000045), (12.5, None)])
        self.assertAlmostEqual(bt.silence_initial(m), 5.000045)
        self.assertAlmostEqual(bt.part_de_silence(m, 15.0), (5.000045 + 2.5) / 15)

    def test_extrait_refuse_ne_laisse_aucun_fichier_dans_le_lot(self):
        with tempfile.TemporaryDirectory() as temporaire:
            cible = Path(temporaire) / "c0001.mp3"

            def rejet(cand, cible, brut, debut, duree):
                Path(cible).write_bytes(b"son")
                return "extrait silencieux"
            with patch.object(bt, "_traiter", side_effect=rejet):
                self.assertEqual(bt.traiter({}, cible, temporaire, 0, 10), "extrait silencieux")
            self.assertFalse(cible.exists())

    def test_fichiers_provisoires_effaces_apres_production(self):
        with tempfile.TemporaryDirectory() as temporaire:
            lot = Path(temporaire)
            (lot / "c0099.mp3").write_bytes(b"reste d'un lancement coupe")

            def traiter(cand, cible, tmp, debut, duree):
                Path(cible).write_bytes(cand["titre"].encode())
                return None
            cands = [{"artiste": "A", "titre": f"T{i}"} for i in range(3)]
            with patch.object(bt, "traiter", side_effect=traiter):
                retenus = bt.produire(cands, 2, lot, 0, 10, [])
            self.assertEqual(len(retenus), 2)
            self.assertEqual(sorted(f.name for f in lot.iterdir()), ["01.mp3", "02.mp3"])


@unittest.skipUnless(FFMPEG, "ffmpeg absent")
class AudioFfmpegTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dossier = Path(self.tmp.name)
        self.outils = patch.object(bt, "OUTILS", {"ffmpeg": FFMPEG, "ffprobe": shutil.which("ffprobe") or FFMPEG})
        self.outils.start()

    def tearDown(self):
        self.outils.stop()
        self.tmp.cleanup()

    def son(self, nom, *morceaux):
        """morceaux : (« sine » ou « silence », secondes)."""
        entrees, filtres = [], []
        for i, (sorte, s) in enumerate(morceaux):
            source = "sine=frequency=440:sample_rate=44100" if sorte == "sine" else "anullsrc=r=44100:cl=mono"
            entrees += ["-f", "lavfi", "-t", str(s), "-i", source]
            filtres.append(f"[{i}]")
        f = self.dossier / nom
        subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *entrees, "-filter_complex",
                        "".join(filtres) + f"concat=n={len(morceaux)}:v=0:a=1", "-c:a", "libmp3lame", str(f)],
                       check=True, capture_output=True)
        return f

    def traiter(self, f, local=False, duree=10):
        cand = {"artiste": "A", "titre": "T", "fichier_audio": str(f), "audio_local": local}
        return bt.traiter(cand, self.dossier / "01.mp3", self.dossier, 0, duree)

    def test_extrait_silencieux_refuse(self):
        self.assertEqual(self.traiter(self.son("muet.mp3", ("silence", 30))), "extrait silencieux")

    def test_extrait_a_moitie_silencieux_refuse(self):
        raison = self.traiter(self.son("moitie.mp3", ("sine", 5), ("silence", 25)))
        self.assertIn("trop silencieux", raison)

    def test_morceau_local_saute_le_silence_du_debut(self):
        f = self.son("intro.mp3", ("silence", 8), ("sine", 20))
        self.assertIsNone(self.traiter(f, local=True))
        mesures = bt.verifier_audio(self.dossier / "01.mp3")
        self.assertAlmostEqual(mesures["duree"], 10, delta=0.1)          # durée exacte
        self.assertLess(bt.part_de_silence(mesures, 10), 0.2)

    def test_extrait_trop_court_refuse(self):
        self.assertIn("trop court", self.traiter(self.son("court.mp3", ("sine", 8)), duree=15))

    def test_texte_video_dans_un_dossier_avec_apostrophe(self):
        try:
            police = bt.police("seguibl.ttf")
        except bt.Erreur:
            self.skipTest("aucune police")
        d = self.dossier / "O'Neil, [x]; é"
        d.mkdir()
        calque = bt.calque_texte(d, "t", "Titre d'essai", "seguibl.ttf", 40, "white", 10)
        self.assertIn(police, calque)
        for option, filtre in (("-vf", calque), ("-filter_complex", f"[0]{calque}[v]")):
            sortie = d / f"image{option}.png"
            r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                                "color=c=black:s=320x80", option, filtre]
                               + (["-map", "[v]"] if option == "-filter_complex" else [])
                               + ["-frames:v", "1", str(sortie)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(sortie.exists())


class VideoTexteTests(unittest.TestCase):
    def test_chemin_echappe_pour_les_filtres(self):
        # niveau option (\\ ' :) puis niveau graphe (\\ ' [ ] , ;), sans guillemets
        self.assertEqual(bt.pour_filtre("C:/a/O'Neil, [x]; y/t.txt"), r"C\\:/a/O\\\'Neil\, \[x\]\; y/t.txt")

    def test_titres_longs_et_caracteres_larges_tiennent_dans_l_image(self):
        lignes, taille = bt.couper_titre("Bohemian Rhapsody")
        self.assertEqual((lignes, taille), (["Bohemian Rhapsody"], bt.px(112)))       # inchangé
        long = " ".join(["mot"] * 60)
        lignes, taille = bt.couper_titre(long)
        self.assertEqual(len(lignes), 3)
        self.assertTrue(lignes[-1].endswith("…"))                                     # la coupure se voit
        japonais = "千と千尋の神隠し いつも何度でも 映画主題歌 オリジナル・サウンドトラック 完全版"
        lignes, taille = bt.couper_titre(japonais)
        for l in lignes:                                       # largeur utile : px(1500) / (0.58 × taille)
            self.assertLessEqual(bt.largeur_visuelle(l) * 0.58 * taille, bt.px(1500) + taille)
        texte, t = bt.ajuster_ligne("A" * 300, bt.px(58), bt.px(34), bt.px(1700), 0.52)
        self.assertTrue(texte.endswith("…"))
        self.assertLessEqual(bt.largeur_visuelle(texte) * 0.52 * t, bt.px(1700))


    def test_police_adaptee_aux_titres_asiatiques(self):
        try:
            latine = bt.police("seguibl.ttf")
        except bt.Erreur:
            self.skipTest("aucune police")
        self.assertEqual(bt.police_texte("Queen", "seguibl.ttf"), latine)
        japonaises = bt.POLICES_ASIE[1][1]
        if any((d / n).exists() for n in japonaises for d in bt.DOSSIERS_POLICES):
            self.assertNotEqual(bt.police_texte("千と千尋の神隠し", "seguibl.ttf"), latine)   # avant : des carrés vides


class LotTests(unittest.TestCase):
    def preparer(self, racine):
        dossier = racine / "extraits_10s"
        dossier.mkdir()
        lot = [{"id": "ancien", "artiste": "Ancien", "titre": "Titre", "reponse": "Ancien - Titre"}]
        (dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
        (dossier / "reponses.txt").write_text("Départ à 0 s\n\n01. Ancien - Titre\n", encoding="utf-8")
        (dossier / "01.mp3").write_bytes(b"ancien audio")
        (dossier / "blindtest.mp4").write_bytes(b"video")
        return dossier

    def remplacer(self, racine, dossier, **patches):
        def traiter(candidat, cible, repertoire, debut, longueur):
            Path(cible).write_bytes(b"nouvel audio")
        with patch.object(bt, "DOSSIER_TRAVAIL", racine / "_travail"), \
                patch.object(bt, "FICHIER_VERROU", racine / "_generation.lock"), \
                patch.object(bt, "verifier_outils"), patch.object(bt, "traiter", side_effect=traiter), \
                patch.object(bt, "musique_continue", return_value=False), \
                patch.object(bt, "longueur_du_lot", return_value=10):
            with patch.multiple(bt, **patches) if patches else patch.object(bt, "afficher"):
                return bt.remplacer_extrait(dossier, 1, {"id": "nouveau", "artiste": "Nouvel", "titre": "Morceau"}, 10)

    def test_remplacement_garde_la_video(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            dossier = self.preparer(racine)
            self.remplacer(racine, dossier)
            self.assertEqual((dossier / "01.mp3").read_bytes(), b"nouvel audio")
            self.assertTrue((dossier / "blindtest.mp4").exists())      # avant : effacée si le montage échouait

    def test_remplacement_annule_si_lot_json_est_bloque(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            dossier = self.preparer(racine)
            avant = (dossier / "lot.json").read_bytes()
            with self.assertRaises(bt.FichierVerrouille):
                self.remplacer(racine, dossier, reecrire_reponses=lambda *a: (_ for _ in ()).throw(
                    PermissionError(13, "Accès refusé", "lot.json")))
            self.assertEqual((dossier / "01.mp3").read_bytes(), b"ancien audio")   # son et réponse restent liés
            self.assertEqual((dossier / "lot.json").read_bytes(), avant)

    def test_installation_interrompue_remet_l_ancien_lot(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            dest, nouveau = racine / "extraits_10s", racine / "nouveau"
            dest.mkdir()
            nouveau.mkdir()
            (dest / "01.mp3").write_bytes(b"ancien")
            (nouveau / "01.mp3").write_bytes(b"nouveau")
            (nouveau / "02.mp3").write_bytes(b"nouveau 2")
            appels = []

            def interrompre():
                appels.append(1)
                if len(appels) == 3:
                    raise KeyboardInterrupt
            with patch.object(bt, "DOSSIER_TRAVAIL", racine / "_travail"), \
                    patch.object(bt, "verifier_annulation", side_effect=interrompre):
                with self.assertRaises(KeyboardInterrupt):
                    bt.installer(nouveau, dest)
            self.assertEqual(sorted(f.name for f in dest.iterdir()), ["01.mp3"])
            self.assertEqual((dest / "01.mp3").read_bytes(), b"ancien")

    def test_historique_impossible_garde_le_nouveau_lot(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            cands = [{"cle": f"a{i}|t{i}", "artiste": f"A{i}", "titre": f"T{i}", "id": i, "reponse": f"A{i} - T{i}"}
                     for i in range(2)]
            args = bt.reglages(duree=10, nombre=2, video=False, nom="essai")
            args.selection = {"cands": cands, "source": "test", "notes": []}

            def produire(cands, nombre, dossier_lot, debut, duree, notes, rejetes=None):
                for n in range(1, nombre + 1):
                    (dossier_lot / f"{n:02d}.mp3").write_bytes(b"son")
                return cands[:nombre]
            with patch.object(bt, "BASE", racine), patch.object(bt, "DOSSIER_TRAVAIL", racine / "_travail"), \
                    patch.object(bt, "DOSSIER_ARCHIVES", racine / "archives"), patch.object(bt, "verifier_outils"), \
                    patch.object(bt, "produire", side_effect=produire), \
                    patch.object(bt, "lire_historique", return_value={"lancements": []}), \
                    patch.object(bt, "ecrire_historique", side_effect=PermissionError("historique.json verrouillé")), \
                    patch.object(bt, "afficher"):
                res = bt._fabriquer(args, False)
            dest = racine / "extraits_10s"
            self.assertEqual(res["dossier"], dest)
            self.assertTrue((dest / "01.mp3").exists() and (dest / "02.mp3").exists())
            self.assertIn("Historique impossible", (dest / "problemes.txt").read_text(encoding="utf-8"))

    def test_ancien_lot_oublie_dans_le_travail_est_archive(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            dest = racine / "extraits_10s"
            dest.mkdir()
            ancien = racine / "_travail" / "ancien_extraits_10s"
            ancien.mkdir(parents=True)
            (ancien / "01.mp3").write_bytes(b"seule copie")
            with patch.object(bt, "DOSSIER_ARCHIVES", racine / "archives"), patch.object(bt, "afficher"):
                bt.recuperer_ancien(ancien, dest)
            self.assertFalse(ancien.exists())
            archives = list((racine / "archives").iterdir())
            self.assertEqual(len(archives), 1)
            self.assertEqual((archives[0] / "01.mp3").read_bytes(), b"seule copie")


def application(racine):
    with patch.object(jeu, "lire_sauvegarde", return_value=None), patch.object(jeu, "ip_locale",
                                                                                return_value="127.0.0.1"):
        return jeu.Application(8000, None)


class AtelierOccupeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.racine = Path(self.tmp.name)
        self.base = patch.object(bt, "BASE", self.racine)
        self.base.start()
        self.dossier = self.racine / "extraits_20s"
        self.dossier.mkdir()
        lot = [{"id": 1, "artiste": "A", "titre": "Un", "reponse": "A - Un"},
               {"id": 2, "artiste": "B", "titre": "Deux", "reponse": "B - Deux"}]
        (self.dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
        (self.dossier / "reponses.txt").write_text("Blind test : extraits de 20 s\n", encoding="utf-8")
        self.app = application(self.racine)
        self.ident = jeu.chemin_relatif(self.dossier)

    def tearDown(self):
        self.base.stop()
        self.tmp.cleanup()

    def tache_qui_ecrit(self):
        fin = threading.Event()
        self.assertTrue(self.app.fabrication.lancer("Remplacement de la question 01", fin.wait,
                                                    ecrit=[self.dossier]))
        return fin

    def attendre_fin(self):
        for _ in range(100):
            if not self.app.fabrication.occupee():
                return
            time.sleep(0.02)

    def test_pas_de_partie_ni_de_retouche_pendant_qu_une_tache_reecrit_le_lot(self):
        fin = self.tache_qui_ecrit()
        try:
            self.assertTrue(self.app.lot_detail(self.ident)["occupe"])
            self.assertEqual(self.app.fabrication.etat()["lots"], [self.ident])
            with self.assertRaisesRegex(bt.Erreur, "modifie ce blind test"):
                self.app.installer_partie({"questions": []}, 20, self.dossier)
            modif = {"lot": self.ident, "modifs": [{"n": 1, "artiste": "A", "titre": "Corrigé"}]}
            with self.assertRaisesRegex(bt.Erreur, "modifie ce blind test"):
                self.app.modifier_lot(modif)
        finally:
            fin.set()
            self.attendre_fin()
        self.assertFalse(self.app.lot_detail(self.ident)["occupe"])

    def test_correction_refusee_si_le_morceau_a_change_depuis_l_ouverture(self):
        piste_vue = self.app.lot_detail(self.ident)["questions"][0]["piste"]
        lot = json.loads((self.dossier / "lot.json").read_text(encoding="utf-8"))
        lot[0] = {"id": 99, "artiste": "Z", "titre": "Remplacé", "reponse": "Z - Remplacé"}
        (self.dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
        modif = {"n": 1, "artiste": "A", "titre": "Corrigé", "oeuvre": "", "interprete": "", "note": "",
                 "piste": piste_vue}
        with self.assertRaisesRegex(bt.Erreur, "le morceau a changé"):
            self.app.modifier_lot({"lot": self.ident, "modifs": [modif]})
        modif["piste"] = self.app.lot_detail(self.ident)["questions"][0]["piste"]
        self.assertEqual(self.app.modifier_lot({"lot": self.ident, "modifs": [modif]})["modifiees"], [1])
        self.attendre_fin()


class ServeurTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dossier = Path(self.tmp.name)
        (self.dossier / "lot.json").write_text(json.dumps([{"id": 1}]), encoding="utf-8")
        (self.dossier / "01.mp3").write_bytes(b"son")
        self.patch = patch.object(jeu, "FICHIER_PARTIE", self.dossier / "partie.json")
        self.patch.start()
        q = {"numero": 1, "audio": "01.mp3", "bonne": 0, "choix": [{"titre": "T", "artiste": "A"}] * 4}
        self.partie = jeu.Partie({"questions": [q]}, 10, self.dossier, "id", "123456")
        app = SimpleNamespace(partie=self.partie, cle_hote="cle-test", id="id")
        self.serveur = ThreadingHTTPServer(("127.0.0.1", 0), jeu.fabriquer_gestionnaire(app))
        self.fil = threading.Thread(target=self.serveur.serve_forever)
        self.fil.start()

    def tearDown(self):
        self.serveur.shutdown()
        self.fil.join()
        self.serveur.server_close()
        self.patch.stop()
        self.tmp.cleanup()

    def requete(self, chemin, corps=None, entetes=None):
        donnees = corps if isinstance(corps, bytes) else (json.dumps(corps).encode() if corps is not None else None)
        demande = urllib.request.Request(f"http://127.0.0.1:{self.serveur.server_port}{chemin}", data=donnees,
                                         headers=dict({"Content-Type": "application/json"}, **(entetes or {})),
                                         method="POST" if donnees is not None else "GET")
        try:
            with urllib.request.urlopen(demande) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def test_codes_faux_comptes_par_joueur_derriere_le_tunnel(self):
        for _ in range(jeu.ESSAIS_CODE_MAX):
            self.requete("/rejoindre", {"pseudo": "X", "code": "000000"}, {"Cf-Connecting-Ip": "203.0.113.1"})
        code, corps = self.requete("/rejoindre", {"pseudo": "X", "code": "000000"},
                                   {"Cf-Connecting-Ip": "203.0.113.1"})
        self.assertIn("Trop d'essais", json.loads(corps)["erreur"])
        # un autre téléphone passé par le même tunnel n'est pas bloqué (avant : toute la salle l'était)
        code, corps = self.requete("/rejoindre", {"pseudo": "Y", "code": "123456"},
                                   {"Cf-Connecting-Ip": "203.0.113.2"})
        self.assertEqual(code, 200, corps)

    def test_corps_invalides_refuses_proprement(self):
        self.assertEqual(self.requete("/rejoindre", b"[1, 2]")[0], 400)
        self.assertEqual(self.requete("/rejoindre", b"{pas du json")[0], 400)
        with patch.object(jeu.traceback, "print_exc"):            # trace attendue : pas dans la sortie des tests
            code, corps = self.requete("/rejoindre", {"pseudo": "X", "jeton": [1], "code": "123456"})
        self.assertEqual((code, json.loads(corps)["erreur"]), (400, "Requête invalide."))

    def test_audio_ne_sert_que_les_extraits(self):
        self.assertEqual(self.requete("/audio/01.mp3?cle=cle-test")[0], 200)
        for nom in ("lot.json", "x.mp3", "..%2Flot.json", "01.mp3.json"):
            self.assertEqual(self.requete(f"/audio/{nom}?cle=cle-test")[0], 404, nom)


class PartieTests(unittest.TestCase):
    def test_animateur_present_taux_parmi_les_presents_empreinte_locale(self):
        with tempfile.TemporaryDirectory() as temporaire:
            dossier = Path(temporaire)
            lot = [{"artiste": "A", "titre": "T", "audio_local": True}]
            (dossier / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            with patch.object(jeu, "FICHIER_PARTIE", dossier / "partie.json"):
                q = {"numero": 1, "audio": "01.mp3", "bonne": 0,
                     "choix": [{"titre": f"T{i}", "artiste": "A"} for i in range(4)]}
                p = jeu.Partie({"questions": [q]}, 10, dossier, "id", "123456")
                self.assertTrue(p.empreinte[0].startswith("local:"))
                jetons = [p.rejoindre(n, code="123456")[0]["jeton"] for n in ("Premier", "Deux", "Trois")]
                self.assertEqual(p.animateur(), jetons[0])
                p.vus[jetons[0]] = time.monotonic() - jeu.PRESENCE_MAX - 1      # téléphone éteint
                self.assertEqual(p.animateur(), jetons[1])
                p.lancer_question(0)
                p.voter(jetons[1], 0)
                p.voter(jetons[2], 1)
                if p.minuteur:
                    p.minuteur.cancel()
                self.assertEqual(p.stats[0]["taux"], 0.5)                     # 1 bonne sur 2 présents


class JournalTests(unittest.TestCase):
    def test_cles_masquees_dans_le_fichier_journal(self):
        fichier, console = io.StringIO(), io.StringIO()
        double = jeu.Double(console, fichier)
        double.write("Atelier : http://localhost:8000/atelier?cle=AbC-12_xyz\n")
        self.assertIn("cle=***", fichier.getvalue())
        self.assertNotIn("AbC-12_xyz", fichier.getvalue())
        self.assertIn("AbC-12_xyz", console.getvalue())        # la fenêtre garde l'adresse à copier


def lot_deezer(dossier, albums):
    """Lot Deezer (identifiants) et fausses réponses de /track/N : album et date de chaque titre."""
    lot = [{"id": i + 1, "artiste": f"Artiste {i}", "titre": f"Titre {i}", "reponse": f"Artiste {i} - Titre {i}"}
           for i in range(len(albums))]
    (Path(dossier) / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
    pistes = {i + 1: {"album": {"title": t, "type": "album", "cover_big": "https://cdn.example/p.jpg"},
                      "release_date": f"{annee}-01-01"} for i, (t, annee) in enumerate(albums)}
    return lambda chemin: pistes[int(chemin.rsplit("/", 1)[1])]


class RecetteTests(unittest.TestCase):
    """Anomalies trouvées par la recette de bout en bout (décembre 2026)."""

    ALBUMS = [("Thriller 25 Super Deluxe Edition", 2008), ("Organisation", 1980), ("The Best Of OMD", 2003),
              ("Premier album", 1999)]

    def test_annee_ni_reedition_ni_date_deezer_quand_musicbrainz_ne_repond_pas(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            api = lot_deezer(d, self.ALBUMS)
            quiz = jeu.preparer_donnees(d)
            with patch.object(jeu, "FICHIER_ANNEES", d / "annees.json"), patch.object(bt, "DOSSIER_CACHE", d), \
                    patch.object(bt, "api", side_effect=api), patch.object(jeu.Annees, "_chercher", return_value=None), \
                    patch.object(jeu, "afficher") as afficher:
                jeu.enrichir_quiz(d, quiz, {"pochette", "annee"})
            qs = quiz["questions"]
            self.assertFalse([q["annee"] for q in qs if "annee" in q])      # rien d'enregistré : à rechercher plus tard
            self.assertIn("MusicBrainz ne répond pas", " ".join(str(c.args[0]) for c in afficher.call_args_list))
            self.assertNotIn("annee", jeu.modes_prets(d))
            self.assertEqual([q["annee_deezer"] for q in qs], [None, 1980, None, 1999])   # rééditions écartées
            # MusicBrainz répond : année trouvée, sinon date Deezer (si ce n'est pas une réédition)
            reponses = {"Titre 0": 1982, "Titre 1": 0, "Titre 2": 0, "Titre 3": 0}
            with patch.object(jeu, "FICHIER_ANNEES", d / "annees.json"), patch.object(bt, "DOSSIER_CACHE", d), \
                    patch.object(jeu.Annees, "_chercher", side_effect=lambda artiste, titre: reponses[titre]), \
                    patch.object(jeu, "afficher"):
                jeu.enrichir_quiz(d, quiz, {"pochette", "annee"})
            self.assertEqual([q["annee"] for q in quiz["questions"]], [1982, 1980, None, 1999])
            self.assertIn("annee", jeu.modes_prets(d))

    def test_mode_annee_dit_que_musicbrainz_ne_repond_pas(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            api = lot_deezer(d, self.ALBUMS)
            with patch.object(jeu, "FICHIER_ANNEES", d / "annees.json"), patch.object(bt, "DOSSIER_CACHE", d), \
                    patch.object(bt, "api", side_effect=api), patch.object(jeu.Annees, "_chercher", return_value=None), \
                    patch.object(jeu, "afficher"):
                with self.assertRaises(bt.Erreur) as erreur:
                    jeu.Application.preparer_partie(d, "annee")
            self.assertIn("MusicBrainz", str(erreur.exception))

    def test_numero_de_piste_ni_artiste_ni_titre(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            for nom in ("01 - Piste sans artiste.mp3", "02 - Queen - Bohemian Rhapsody.mp3", "Rho - Pop.mp3"):
                (d / nom).write_bytes(b"")
            with patch.object(bt, "lire_metadonnees_audio", return_value={}):
                cands, _ = bt.source_audio_locale(d, 3, set(), bt.reglages(), [])
            self.assertEqual(sorted((c["artiste"], c["titre"]) for c in cands),
                             [("Artiste inconnu", "Piste sans artiste"), ("Queen", "Bohemian Rhapsody"), ("Rho", "Pop")])

    def test_interprete_d_une_musique_de_film_locale(self):
        bo = {"album": "Frozen (Original Motion Picture Soundtrack)"}
        etiquettes = {"Idina Menzel - Let It Go": bo,
                      "Hans Zimmer - Time": {"album": "Inception (Original Motion Picture Soundtrack)"},
                      "Cast of Frozen - Fixer Upper": bo,
                      "Choeur - For the First Time": {**bo, "performer": "Kristen Bell"},
                      "Queen - Bohemian Rhapsody": {"album": "A Night at the Opera"}}
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            for nom in etiquettes:
                (d / f"{nom}.mp3").write_bytes(b"")
            with patch.object(bt, "lire_metadonnees_audio", side_effect=lambda f: etiquettes[f.stem]):
                cands, _ = bt.source_audio_locale(d, 5, set(), bt.reglages(), [])
        par_titre = {c["titre"]: c for c in cands}
        self.assertEqual(par_titre["Let It Go"]["oeuvre"], "Frozen")
        self.assertEqual(par_titre["Let It Go"]["interprete"], "Idina Menzel")     # avant : aucun interprète
        self.assertEqual(bt.texte_reponse(par_titre["Let It Go"]), "Frozen — « Let It Go » (Idina Menzel)")
        self.assertIsNone(par_titre["Time"]["interprete"])                           # compositeur
        self.assertIsNone(par_titre["Fixer Upper"]["interprete"])                    # distribution du film
        self.assertEqual(par_titre["For the First Time"]["interprete"], "Kristen Bell")   # l'étiquette d'abord
        self.assertNotIn("interprete", par_titre["Bohemian Rhapsody"])               # pas une musique de film

    def test_pas_de_message_de_pochettes_pour_des_fichiers_locaux(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot = [{"artiste": f"A{i}", "titre": f"T{i}", "audio_local": True} for i in range(3)]
            (d / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            quiz = {"questions": [{"numero": i + 1} for i in range(3)]}
            with patch.object(bt, "api") as api, patch.object(jeu, "afficher") as afficher:
                jeu.enrichir_quiz(d, quiz, {"pochette"})
            self.assertFalse(api.called)
            self.assertNotIn("Pochettes", " ".join(str(c.args[0]) for c in afficher.call_args_list))
            self.assertEqual([q["pochette"] for q in quiz["questions"]], [None, None, None])
            # lot mêlé (question remplacée par un titre Deezer) : seule la pochette à télécharger est comptée
            lot[1] = {"id": 7, "artiste": "B", "titre": "U"}
            (d / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            quiz = {"questions": [{"numero": i + 1} for i in range(3)]}
            with patch.object(bt, "api", return_value={"album": {"cover_big": "https://cdn.example/p.jpg"}}), \
                    patch.object(jeu, "afficher") as afficher:
                jeu.enrichir_quiz(d, quiz, {"pochette"})
            self.assertIn("Pochettes des albums (1)...", [c.args[0] for c in afficher.call_args_list])
            self.assertEqual([q["pochette"] for q in quiz["questions"]], [None, "https://cdn.example/p.jpg", None])

    def test_message_clair_pour_un_fichier_abime(self):
        journal = ("[aist#0:0/mp3 @ 0000013c18c4e940] [dec:mp3float @ 0000013c18c510c0] Task finished with error code: "
                   "-1094995529 (Invalid data found when processing input)\n"
                   "[aost#0:0/pcm_s16le @ 0000013c1ab42700] Task finished with error code: -22 (Invalid argument)\n"
                   "Conversion failed!\n")
        self.assertEqual(bt.explication_ffmpeg(journal),
                         "contenu illisible : fichier abîmé, incomplet ou qui n'est pas un son")
        self.assertEqual(bt.explication_ffmpeg("[mp3 @ 0x1] Header missing\n[out#0 @ 0x2] Error while decoding\n"),
                         "Error while decoding")
        self.assertEqual(bt.explication_ffmpeg(""), "erreur de décodage inconnue")

    @unittest.skipUnless(FFMPEG, "ffmpeg absent")
    def test_fichier_abime_reel(self):
        bt.verifier_outils()
        with tempfile.TemporaryDirectory() as temporaire:
            f = Path(temporaire) / "abîmé.mp3"
            f.write_bytes(random.Random(1).randbytes(50_000))
            with self.assertRaises(bt.Erreur) as erreur:
                bt.verifier_audio(f)
        self.assertIn("fichier audio endommagé ou illisible (contenu illisible", str(erreur.exception))
        self.assertNotIn("@ 0", str(erreur.exception))

    def test_morceaux_refuses_exclus_des_fausses_propositions(self):
        with tempfile.TemporaryDirectory() as temporaire:
            lot = Path(temporaire)
            cands = [{"artiste": f"A{i}", "titre": f"T{i}", "cle": f"a{i}|t{i}", "reponse": f"A{i} - T{i}",
                      "audio_local": True} for i in range(6)]

            def traiter(cand, cible, tmp, debut, duree):
                if cand["titre"] == "T1":
                    return "extrait silencieux"
                Path(cible).write_bytes(b"son")
                return None
            rejetes = []
            with patch.object(bt, "traiter", side_effect=traiter), patch.object(bt, "afficher"):
                retenus = bt.produire(cands, 2, lot, 0, 10, [], rejetes=rejetes)
            self.assertEqual([c["titre"] for c in retenus], ["T0", "T2"])
            self.assertEqual([c["titre"] for c in rejetes], ["T1"])
            bt.ajouter_leurres_audio(cands, retenus, [], exclus=rejetes)
            self.assertEqual(sorted(x["titre"] for x in retenus[0]["audio_leurres"]), ["T3", "T4", "T5"])

    def test_trop_peu_d_extraits_ne_remplace_pas_l_ancien_blind_test(self):
        with tempfile.TemporaryDirectory() as temporaire:
            racine = Path(temporaire)
            dest = racine / "extraits_10s"
            dest.mkdir()
            (dest / "01.mp3").write_bytes(b"ancien")
            cands = [{"cle": f"a{i}|t{i}", "artiste": f"A{i}", "titre": f"T{i}", "id": i, "reponse": f"A{i} - T{i}"}
                     for i in range(14)]

            def produire(cands, nombre, dossier_lot, debut, duree, notes, rejetes=None):
                (dossier_lot / "01.mp3").write_bytes(b"son")
                return cands[:1]                              # un seul extrait utilisable
            with patch.object(bt, "BASE", racine), patch.object(bt, "DOSSIER_TRAVAIL", racine / "_travail"), \
                    patch.object(bt, "DOSSIER_ARCHIVES", racine / "archives"), patch.object(bt, "verifier_outils"), \
                    patch.object(bt, "produire", side_effect=produire), \
                    patch.object(bt, "lire_historique", return_value={"lancements": []}), \
                    patch.object(bt, "ecrire_historique", side_effect=AssertionError("historique modifié")), \
                    patch.object(bt, "afficher"):
                args = bt.reglages(duree=10, nombre=14, video=False, nom="essai")
                args.selection = {"cands": cands, "source": "test", "notes": []}
                with self.assertRaises(bt.Erreur) as erreur:
                    bt._fabriquer(args, False)
                self.assertIn("trop peu pour jouer", str(erreur.exception))
                self.assertEqual(sorted(f.name for f in dest.iterdir()), ["01.mp3"])
                self.assertEqual((dest / "01.mp3").read_bytes(), b"ancien")
                self.assertFalse((racine / "archives").exists())
                # --nombre 1 (tests) reste possible
                args = bt.reglages(duree=10, nombre=1, video=False, nom="essai", essai=True)
                args.selection = {"cands": cands, "source": "test", "notes": []}
                self.assertEqual(bt._fabriquer(args, False)["nombre"], 1)

    def test_partie_de_moins_de_3_questions_message_adapte(self):
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            lot = [{"artiste": f"A{i}", "titre": f"T{i}", "audio_local": True} for i in range(2)]
            lot[0]["audio_leurres"] = [{"artiste": f"R{i}", "titre": f"L{i}", "audio_local": True} for i in range(3)]
            (d / "lot.json").write_text(json.dumps(lot), encoding="utf-8")
            with patch.object(jeu, "afficher"), self.assertRaises(bt.Erreur) as erreur:
                jeu.Application.preparer_partie(d, "classique")
            self.assertIn("il en faut au moins 3", str(erreur.exception))
            self.assertNotIn("donnée sûre", str(erreur.exception))

    def test_aucun_telephone_ne_recoit_le_jeton_d_un_autre(self):
        # le jeton permet de voter, d'utiliser un pouvoir ou d'animer à la place de son propriétaire
        with tempfile.TemporaryDirectory() as temporaire:
            d = Path(temporaire)
            (d / "lot.json").write_text(json.dumps([{"id": i} for i in range(1, 4)]), encoding="utf-8")
            qs = [{"numero": i + 1, "audio": f"{i + 1:02d}.mp3", "bonne": 0,
                   "choix": [{"artiste": "A", "titre": str(k)} for k in range(4)]} for i in range(3)]
            with patch.object(jeu, "FICHIER_PARTIE", d / "partie.json"), patch("builtins.print"):
                p = jeu.Partie({"questions": qs}, 10, d, "id", "123456")
                a = p.rejoindre("Alice", code="123456")[0]["jeton"]
                b = p.rejoindre("Bob", code="123456")[0]["jeton"]
                vu_par_alice, vu_par_bob = [], []
                for i in range(3):
                    p.lancer_question(i)
                    p.voter(a, 0)
                    p.voter(b, 1)                             # Bob rate deux fois : il gagne un pouvoir
                    if p.phase == "question":
                        p.reveler()
                    if p.minuteur:
                        p.minuteur.cancel()
                    if i == 1:
                        cibles = p.etat(b)["moi"]["cibles"]
                        self.assertEqual([c["pseudo"] for c in cibles], ["Alice"])
                        vu_par_alice.append(json.dumps(p.etat(a)))
                        vu_par_bob.append(json.dumps(p.etat(b)))
                        self.assertTrue(p.choisir_pouvoir(b, "tomate", cibles[0]["id"]))
                    vu_par_alice.append(json.dumps(p.etat(a)))
                    vu_par_bob.append(json.dumps(p.etat(b)))
                    p.suivant()
                self.assertEqual(p.phase, "fin")
                vu_par_alice.append(json.dumps(p.etat(a)))
                vu_par_bob.append(json.dumps(p.etat(b)))
                self.assertIn("plus_ratee", vu_par_alice[-1])            # le podium a bien ses statistiques
                for etat in vu_par_alice:
                    self.assertNotIn(b, etat)
                for etat in vu_par_bob:
                    self.assertNotIn(a, etat)
                self.assertEqual(len(p.etat(a)["moi"]["evolution"]), 4)  # la courbe du score reste là
                self.assertIn(b, json.dumps(p.etat(hote=True)))           # l'écran principal peut retirer un joueur


if __name__ == "__main__":
    unittest.main()
