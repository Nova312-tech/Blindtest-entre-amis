# 🎵 Blind test entre amis

Un blind test façon **Kahoot**, pour jouer en soirée : la musique passe sur la télé ou l'ordinateur,
chacun répond sur **son téléphone**, et un classement s'affiche après chaque chanson.

Vous choisissez un thème (« années 80 », « comédies musicales »…), une playlist Deezer, Spotify ou YouTube, votre
propre liste de chansons ou un dossier de fichiers audio : le programme prépare les extraits et les questions.

**En bref :** un atelier pour créer et gérer les quiz, un jeu en direct sur grand écran et téléphone, et un
atelier de quiz réservé aux téléphones. Le projet fonctionne sur **Windows et Mac** ; les joueurs
rejoignent la partie depuis le navigateur de leur téléphone, sans installer d'application.

### Ce que le projet permet de faire

- Créer un quiz depuis un thème, une playlist Deezer, Spotify ou YouTube, une liste de chansons personnelle ou
  un dossier de fichiers audio.
- Préécouter et retirer des titres avant fabrication, puis corriger les réponses ou remplacer une chanson.
- Jouer sur le même Wi-Fi ou à distance, avec QR code, équipes, plusieurs modes de jeu et classement.
- Archiver les anciens quiz, faire un essai sans remplacer le quiz courant et reprendre une partie interrompue.
- Gagner un pouvoir après deux erreurs consécutives, puis choisir un adversaire et lui infliger un malus
  pour la question suivante.

| L'écran principal (télé, PC) | Le téléphone de chaque joueur |
|---|---|
| ![Réponse et classement](docs/captures/ecran_resultats.png) | ![Les 4 propositions sur le téléphone](docs/captures/telephone_question.png) |

**Aucune application à installer sur les téléphones** : on scanne un QR code et on joue dans le navigateur.

---

## Sommaire

1. [Installer](#1-installer-5-minutes-une-seule-fois)
2. [Fabriquer un blind test](#2-fabriquer-un-blind-test)
3. [Jouer](#3-jouer)
4. [Les modes de jeu](#4-les-modes-de-jeu)
5. [Corriger les réponses](#5-corriger-les-réponses)
6. [Jouer à distance (4G, autre maison)](#6-jouer-à-distance)
7. [En cas de problème](#7-en-cas-de-problème)
8. [Bon à savoir](#8-bon-à-savoir)

---

## 1. Installer (5 minutes, une seule fois)

Il faut un **PC sous Windows 10 ou 11** ou un **Mac**, relié à Internet.

### Sur Windows

1. Sur la page **« Releases »**, téléchargez `Blind-test-v2-FR-Setup.exe` depuis la dernière version.
2. Double-cliquez sur l’installeur et acceptez l’emplacement proposé. Pour une mise à jour, l’installeur ferme
   le blind test s’il est ouvert et désinstalle l’ancienne version ; vos blind tests et votre historique sont gardés.
3. Lancez **Blind test** depuis le menu Démarrer ou le raccourci de bureau.

Le paquet Windows contient Python, FFmpeg, ffprobe, Cloudflared et les pages nécessaires :
aucune installation technique séparée n’est requise.

Alternative depuis les sources : téléchargez le ZIP, décompressez-le, puis lancez `Installer.bat`.

> Windows peut afficher « Windows a protégé votre ordinateur » : cliquez sur **« Informations complémentaires »**
> puis **« Exécuter quand même »**. C'est normal pour un programme téléchargé qui n'est pas vendu en magasin.

### Sur Mac

1. **Téléchargez** le programme (bouton vert **« Code »** puis **« Download ZIP »**, ou **« Releases »**) ;
   le Mac le décompresse tout seul (sinon, double-cliquez sur le ZIP).
2. Dans le dossier obtenu, faites un **clic droit sur `Installer (Mac).command` → « Ouvrir »**, puis confirmez
   **« Ouvrir »**. Si le Mac refuse : **Réglages Système → Confidentialité et sécurité**, tout en bas,
   **« Ouvrir quand même »**. C'est normal pour un programme qui ne vient pas de l'App Store.
3. Il installe ce qui manque (Homebrew, Python, ffmpeg et yt-dlp : le mot de passe du Mac est demandé, rien ne
   s'affiche pendant la frappe) et crée un raccourci **« Blind test »** sur le bureau. Comptez 5 à 15 minutes.

> Si le Mac demande d'**accepter les connexions entrantes** pour Python : cliquez sur **« Autoriser »**.

### Ensuite

Il suffit de **double-cliquer sur « Blind test »** sur le bureau : la page de l'**atelier** s'affiche dans votre
navigateur. Pour arrêter, bouton **« Quitter »** de l'atelier, ou fermez simplement ses onglets (atelier et écran
de jeu) : le blind test s'arrête de lui-même 30 secondes plus tard, après la fin d'une fabrication en cours.
Rien ne reste en arrière-plan.

> **Au premier lancement sur Windows**, Windows demande l'autorisation du pare-feu : cochez **« Réseaux privés »**
> (et « Réseaux publics » si votre box est en réseau public) puis **« Autoriser »**. Sans cela, les téléphones
> ne pourront pas se connecter.

---

## 2. Fabriquer un blind test

![L'atelier](docs/captures/atelier.png)

Dans l'atelier :

1. **Temps pour deviner** : 10, 20 ou 30 secondes (ou une autre durée de 5 à 30 s).
2. **Thème ou playlist**, au choix :
   - un **thème** : « années 80 », « rap français », « comédies musicales »… Les playlists Deezer
     correspondantes sont trouvées automatiquement. Un thème avec une langue (« chanson française »,
     « pop anglaise ») ne prend **que** des chansons dans cette langue ;
   - un **lien de playlist Deezer, Spotify ou YouTube** (copier-coller depuis l'application). Pour YouTube, il
     faut le programme gratuit **yt-dlp** : les installateurs le posent (sinon `winget install yt-dlp.yt-dlp`,
     ou sur Mac `brew install yt-dlp`) ;
   - une **liste de chansons**, une par ligne : `Artiste - Titre` (voir le dossier [`exemples`](exemples)).

   Pour utiliser des fichiers audio complets que vous possédez, sélectionnez **Dossier audio local** dans
   l'atelier et indiquez le chemin du dossier sur ce PC (par exemple `C:\Musique\Blindtest`). Les fichiers
   doivent être directement dans le dossier (formats MP3, M4A, WAV, FLAC, OGG, AAC, OPUS, WMA, AIFF et ALAC).
   Ils restent sur le PC. Cette option est aussi disponible avec
   `python blindtest.py --option 1 --audio-dir "C:\Musique\Blindtest"`.
   - **Artiste et titre** : les tags du fichier s'ils sont complets, sinon le nom `Artiste - Titre.mp3`. Les
     ajouts des fichiers tirés de vidéos (« (Official Video) », « [Lyrics] », « feat. … ») sont retirés.
     L'album, l'année, la langue, le pays et l'œuvre des tags sont aussi utilisés.
   - **Départ** : l'extrait commence par défaut à **30 s** dans le morceau, pour passer l'intro (réglable de
     0 à 120 s dans « Options avancées » ; un morceau trop court commence plus tôt).
   - **Fausses propositions** : elles viennent des autres morceaux du dossier. Au moins **3 morceaux sont
     gardés en réserve** (jamais joués) : prévoyez donc quelques fichiers de plus que de questions.

   Le bloc **Comptes musicaux (facultatif)** de l'atelier permet de piocher dans **vos** titres aimés, écoutes
   ou playlists privées. Spotify : cliquez sur **Se connecter** (l'application utilisée est déjà configurée dans
   le paquet). Deezer : il faut l'identifiant et la clé secrète d'une application créée sur
   developers.deezer.com (Deezer n'en accepte pas toujours de nouvelles).
   Cette intégration utilise la redirection locale `http://127.0.0.1:8765/callback`,
   ne demande aucun mot de passe ni Client secret et conserve les jetons hors du dépôt.
3. **Mode de jeu** (sous le nombre d'extraits) : classique, difficile, année, langue… Les réponses sont
   préparées pour ce mode seulement, pendant la fabrication : le jour J, la partie démarre tout de suite.
   « Trouver l'année », « Quelle langue ? » et « Quel pays ? » ne préparent pas de propositions, dont ils
   n'ont pas besoin. Un autre mode reste possible au moment de jouer (préparation en plus).
4. **Voir la sélection** : vous écoutez les titres retenus, vous retirez ceux qui ne vous plaisent pas,
   puis **« Fabriquer avec cette sélection »**. Comptez quelques minutes.

Vos blind tests apparaissent dans **« Mes blind tests »**. Un nouveau blind test de la même durée remplace
l'actuel, qui est rangé dans les **archives** (toujours jouable). Le **mode essai** (options avancées) fabrique
à part, sans rien remplacer ; un bon essai se garde avec **« Garder cet essai »**.

---

## 3. Jouer

1. Dans « Mes blind tests », cliquez sur **« Jouer »**, choisissez le **mode de jeu** et éventuellement des
   **équipes**, puis **« Lancer la partie »**.
2. Cliquez sur **« Ouvrir l'écran de jeu »** : mettez cette page sur la télé (ou en plein écran avec la touche **F**).
3. Les joueurs **scannent le QR code** avec l'appareil photo de leur téléphone et choisissent un pseudo.
4. Lancez la partie : bouton **« Lancer la partie »** sur l'écran… ou depuis le téléphone de l'**animateur**.

| Salle d'attente | Fin de partie |
|---|---|
| ![Salle d'attente avec le QR code](docs/captures/ecran_salle.png) | ![Podium et statistiques](docs/captures/ecran_podium.png) |

- **👑 L'animateur** : le premier joueur inscrit peut piloter la partie depuis son téléphone
  (lancer, pause, révéler, question suivante, rejouer). Pratique quand l'ordinateur est loin.
- **Points** : de 1 000 (réponse immédiate) à 500 (dernière seconde). **Séries** 🔥 : +100 points par bonne
  réponse de suite. Certaines questions valent **×2**.
- **Sur l'écran** : pause (**P**), réécouter l'extrait (**R**), révéler (**barre d'espace**), plein écran (**F**).
  Un deuxième appui sur la barre d'espace juste après la révélation est ignoré : on ne saute pas les résultats
  par mégarde.
- **Joueur parti ?** Cliquez sur son pseudo (dans la salle d'attente ou dans le classement des résultats) pour le
  retirer, à tout moment. Un téléphone sans nouvelles depuis 40 s (écran éteint, réseau coupé) n'est plus
  attendu : la réponse est révélée dès que tous les joueurs présents ont répondu.
- **Plusieurs manches** : en relançant une partie, cochez « garder les scores » pour additionner les manches.
  « Rejouer » (fin de partie) remet les scores à zéro et change l'ordre des questions et des réponses.
- **Les résultats sur téléphone** : chaque joueur voit si sa réponse est juste, son score et son classement.
  En fin de partie, un résumé personnel affiche ses statistiques et permet à l'animateur de rejouer avec le même groupe.

<p align="center">
  <a href="docs/captures/ecran_question.png"><img src="docs/captures/ecran_question.png" width="520" alt="Question et quatre propositions affichées sur l'écran principal"></a>
  <a href="docs/captures/telephone_resultat.png"><img src="docs/captures/telephone_resultat.png" width="190" alt="Résultat d'une réponse sur le téléphone"></a>
  <a href="docs/captures/telephone_fin.png"><img src="docs/captures/telephone_fin.png" width="190" alt="Résumé personnel de fin de partie sur le téléphone"></a>
</p>

- **Le son** : la première fois, cliquez n'importe où sur l'écran de jeu si un bandeau jaune vous le demande
  (les navigateurs bloquent le son tant qu'on n'a pas cliqué sur la page).
- **Si l'ordinateur s'éteint en pleine partie**, l'atelier propose de la **reprendre** au prochain lancement,
  avec les mêmes scores.

---

## 4. Les modes de jeu

| Mode | Principe |
|---|---|
| **Classique** | 4 propositions (titre, artiste ou film / spectacle selon le blind test). Pour « Qui chante ? », les cartes ne montrent que les artistes : le titre est donné avec la réponse |
| **Difficile** | il faut trouver la chanson précise (titre et artiste), parmi des artistes et des œuvres proches |
| **Lettre par lettre** | les 4 propositions s'écrivent lettre par lettre pendant l'extrait : répondre tôt rapporte plus, avec moins d'indices |
| **Trouver l'année** | chacun propose une année de sortie avec un curseur ; plus on est proche, plus on marque |
| **Quelle langue ?** | dans quelle langue la chanson est-elle chantée ? (idéal avec [`exemples/Langues du monde`](exemples)) |
| **Quel pays ?** | de quel pays vient l'artiste ? |

Le mode se choisit dès la fabrication (voir plus haut) ; la fenêtre « Jouer » le reprend, et permet d'en changer.

Le mode **équipes** (2 à 4) fonctionne avec tous les modes : chacun choisit son équipe sur son téléphone.
À chaque question, une équipe gagne la moyenne des points de ses joueurs présents : un joueur qui arrive en
cours de partie ou qui s'en va ne fait pas chuter son équipe.

---

## 5. Corriger les réponses

Le programme se trompe parfois (un film mal reconnu, une version live…). Dans « Mes blind tests », le bouton
**« Réponses »** ouvre l'éditeur : vous **écoutez** chaque extrait, vous **corrigez** le texte, ou vous
**remplacez** le morceau (recherche Deezer intégrée). Le quiz se met à jour tout seul.
Sous chaque question, l'éditeur montre les **4 propositions** du quiz (la bonne en vert) ; si elles ne vous
plaisent pas, **« Nouvelles propositions »** en tire d'autres pour cette question seulement.
Le bouton **« À vérifier »** liste les questions que le programme juge douteuses.

---

## 6. Jouer à distance

Par défaut, les téléphones doivent être sur **le même Wi-Fi** que l'ordinateur. Pour jouer en 4G ou depuis
une autre maison, choisissez **« Internet »** dans la fenêtre « Jouer ». Il faut pour cela l'un de ces deux
programmes gratuits (à installer une fois) :

- **Cloudflare** (le plus simple) : ouvrez « Invite de commandes » et tapez
  `winget install Cloudflare.cloudflared`
  (sur Mac, dans le Terminal : `brew install cloudflared`). L'adresse change à chaque partie.
- **Tailscale** (adresse fixe d'une soirée à l'autre) : installez Tailscale, créez un compte gratuit et
  activez « Funnel ». Le blind test l'utilise automatiquement s'il est connecté.

Les joueurs à distance n'entendent pas votre télé : sur leur téléphone, le bouton **« 🔇 Son »** (en haut)
fait passer l'extrait chez eux, calé sur l'écran. Le téléphone reste allumé pendant la partie (si le
navigateur le permet).

---

## 7. En cas de problème

| Problème | Solution |
|---|---|
| Les téléphones ne trouvent pas la partie | Ils doivent être sur le **même Wi-Fi** que le PC (pas le Wi-Fi « invité » de la box, qui isole les appareils). Vérifiez l'autorisation du pare-feu (voir l'installation), ou choisissez le mode **Internet**. |
| Pas de son sur l'écran | Cliquez une fois n'importe où sur la page de l'écran de jeu. Vérifiez le volume du PC / de la télé. |
| Un extrait est déformé | Recréez le blind test pour remplacer un éventuel fichier audio illisible. Si le même titre reste déformé, le défaut est probablement déjà présent dans l'extrait Deezer fourni. |
| « Python est introuvable » | Relancez `Installer.bat` (ou `Installer (Mac).command`), ou redémarrez l'ordinateur après l'installation. |
| Mac : « impossible d'ouvrir … développeur non identifié » | Clic droit sur le fichier → « Ouvrir », ou Réglages Système → Confidentialité et sécurité → « Ouvrir quand même ». |
| « Introuvable : ffmpeg » | Relancez `Installer.bat` (Mac : `Installer (Mac).command`), ou copiez `ffmpeg.exe` et `ffprobe.exe` dans le dossier du blind test. |
| Une chanson manque ou une réponse est fausse | Éditeur de réponses (bouton « Réponses »). |
| Le programme s'est arrêté | Ouvrez `journal.txt` dans le dossier : la dernière ligne indique ce qui s'est passé. Joignez-le si vous signalez un problème. |

Pour signaler un problème ou proposer une idée : onglet **« Issues »** de cette page.

---

## 8. Bon à savoir

- **Windows 10 / 11 ou Mac** pour l'ordinateur qui anime (les téléphones peuvent être des iPhone ou des Android,
  même anciens). La version Mac est récente : n'hésitez pas à signaler tout souci (onglet « Issues »).
- **Usage privé** : le programme utilise les extraits de 30 secondes que Deezer met librement à disposition,
  pour jouer entre amis. Les playlists Spotify sont lues par une méthode non officielle qui peut cesser de
  fonctionner.
- **Données** : années de sortie, pays des artistes et profils viennent de [MusicBrainz](https://musicbrainz.org),
  base musicale libre ; la première préparation d'un blind test peut donc prendre une ou deux minutes.
- **Rien n'est envoyé ailleurs** que vers Deezer, Spotify et YouTube (lecture des playlists) et MusicBrainz.
  Tout reste sur votre PC.

### Pour les curieux

| Fichier | Rôle |
|---|---|
| `jeu.py` | le programme principal : atelier, serveur de jeu, modes, équipes |
| `blindtest.py` | la fabrication : recherche des chansons et découpe des extraits |
| `donnees_quiz.py` | les langues, pays et œuvres utilisés comme fausses propositions |
| `jeu/*.html` | les pages : atelier, écran de jeu, téléphone |
| `*.bat` / `*.command` | installation et lancement sur Windows / sur Mac |

En ligne de commande : `python blindtest.py --help` et `python jeu.py --help`. Aucune bibliothèque Python à
installer (Python 3.9 ou plus récent, et ffmpeg ; yt-dlp seulement pour les playlists YouTube).

## Licence

[MIT](LICENSE) : libre d'utiliser, de modifier et de partager, sans garantie.
