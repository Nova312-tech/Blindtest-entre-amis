# Nouveautés

## Version 2.4.0

- **Mode de jeu choisi dès la fabrication** : nouveau champ « Mode de jeu » sous le nombre d'extraits. Les
  réponses sont préparées pour ce mode seulement : le jour J, la partie démarre tout de suite, et la fenêtre
  « Jouer » reprend ce mode (un autre reste possible, avec une préparation en plus).
- **Année, langue, pays sans propositions inutiles** : ces modes ne préparent plus les 4 propositions du mode
  classique, dont ils ne se servent pas (1 à 3 minutes de gagnées), ni à la fabrication ni au lancement.
- **Corrections de réponses** : en mode Difficile, seule la question corrigée est refaite ; en mode année,
  langue ou pays, l'éditeur montre ce que les joueurs devront trouver.

## Version 2.3.2

- **Playlists Spotify du compte de nouveau lisibles** : depuis le changement de Spotify de février 2026, le
  programme ne pouvait plus lire les titres d'aucune playlist du compte (refus de Spotify). Il utilise maintenant
  la nouvelle méthode de Spotify, et la liste de l'atelier affiche de nouveau le nombre de titres.
- **Playlists d'un autre compte** (mixes créés par Spotify...) : Spotify n'en donne plus le contenu ; elles sont
  lues par leur page publique, avec un message clair si c'est impossible.

## Version 2.3.1

- **Quitter arrête vraiment le blind test** : fermer ses onglets (atelier et écran de jeu) l'arrête de lui-même
  30 secondes plus tard, après la fin d'une fabrication en cours. Avant, l'application Windows, qui n'a pas de
  fenêtre, continuait de tourner en arrière-plan jusqu'à l'arrêt du PC. « Quitter » arrête tout, fabrication comprise.
- **Mises à jour propres** : l'installateur ferme le blind test s'il est ouvert et désinstalle l'ancienne version
  avant d'installer la nouvelle. Les blind tests, l'historique et les comptes sont gardés.
- **Corrections** : la page s'ouvrait sur « réservé à ce PC » quand un autre blind test (ancienne version encore
  ouverte, copie lancée depuis le code source) occupait la même adresse ; deux blind tests ouverts en même temps
  se partageaient cette adresse au lieu d'en prendre chacun une.

## Version 2.3.0

- **Nouvelles sources** : playlists YouTube (avec yt-dlp, posé par les installateurs), et compte Deezer
  (favoris et playlists privées) dans le bloc « Comptes musicaux (facultatif) » de l’atelier.
- **Mode Difficile** : il faut trouver la chanson précise parmi des artistes et des œuvres proches. Ses
  propositions sont gardées à part et ne remplacent plus celles du mode classique.
- **Propositions plus justes** : au plus une réponse déjà jouée parmi les leurres (avant, la bonne réponse était
  parfois « la seule qu’on n’a pas encore entendue ») ; titres nettoyés (« Finale: », « ["Chariot"] ») ;
  pour « Qui chante ? », le titre n’est plus écrit sur les 4 cartes mais donné avec la réponse.
  L’éditeur montre les 4 propositions et peut en tirer de nouvelles pour une question.
- **Dossier audio local** : 3 morceaux gardés en réserve pour les fausses propositions (plus de question à une
  seule réponse), départ à 30 s dans le morceau (réglable jusqu’à 2 min), titres de vidéos nettoyés
  (« (Official Video) », « [Lyrics] »), tags complets préférés au nom de fichier.
- **Pendant la partie** : un joueur peut être retiré à tout moment (clic sur son pseudo) ; un téléphone sans
  nouvelles depuis 40 s n’est plus attendu ; la barre d’espace ne saute plus les résultats par mégarde ; chaque
  joueur voit la réponse qu’il a donnée ; l’écran du téléphone reste allumé.
- **Équipes** : à chaque question, une équipe gagne la moyenne de ses joueurs présents (plus de chute quand
  quelqu’un arrive ou s’en va).
- **Soirées en plusieurs manches** : option « garder les scores » en relançant une partie ; « Rejouer » change
  l’ordre des questions et la place des réponses.
- **Joueurs à distance** : bouton « 🔇 Son » sur le téléphone pour entendre l’extrait chez soi.
- **Corrections** : Mac de nouveau pris en charge (outils, polices, corbeille, veille) ; connexion des comptes
  Spotify et Deezer qui échouait ; enregistrement du quiz qui échouait parfois sous Windows (fichier occupé) ;
  « The Greatest Showman » et « Pitch Perfect » reconnus comme œuvres ; un thème contenant « youtube » n’est
  plus pris pour un lien ; mode « Trouver l’année » : curseur adapté aux années du blind test.

## Version 2.2.0

- **Dossier audio local** : nouvelle source dans l’atelier pour utiliser vos propres fichiers (MP3, M4A, WAV,
  FLAC, OGG, AAC, OPUS, WMA, AIFF, ALAC), qui restent sur le PC. Aussi disponible avec l’option `--audio-dir`.
- **Tags lus automatiquement** : titre, artiste, album, année, langue, pays et œuvre (tags « work » ou bande
  originale) ; à défaut, le nom de fichier `Artiste - Titre` est utilisé. Un quiz déjà préparé à partir de
  fichiers locaux est reconnu comme prêt.
- **Son plus fiable** : chaque extrait est entièrement décodé pour écarter les fichiers endommagés, la
  normalisation garde plus de marge, et l’écran de jeu affiche un message clair si un extrait ne peut pas être lu.
- **Tomate renforcée** : l’éclaboussure masque la majorité des réponses pendant 7 secondes.

## Version 2.1.0

- **Installation Windows autonome** : nouvel installateur avec FFmpeg, ffprobe, Cloudflare et les pages du jeu
  inclus. Une empreinte SHA-256 est publiée avec chaque fichier de release.
- **Spotify prêt à l’emploi** : le Client ID public est inclus dans l’application ; les données personnelles
  restent locales et les jetons ne sont jamais publiés dans le dépôt.

## Version 2.0.0

- **Connexion Spotify OAuth** : playlists privées, titres aimés et écoutes récentes disponibles depuis l’atelier,
  avec autorisation révoquable et stockage local des jetons sans Client secret.
- **Pouvoirs équilibrables** : après deux erreurs consécutives, un joueur peut choisir un adversaire et lui
  transmettre un effet pour la question suivante.
- **Effets disponibles** : révélation au ralenti, tomate, brouillard et rideau de cinéma.
- **Suivi personnel** : graphique d'évolution du score sur le téléphone.
- **Windows autonome** : scripts de compilation PyInstaller/Inno Setup, fichiers tiers intégrés et données
  utilisateur dans `%LOCALAPPDATA%\BlindTest`.
- **Fabrication dédiée au quiz** : les lots sont préparés pour le jeu sur téléphones.

## Version 1.1.0

- **Compatible Mac** : `Installer (Mac).command` (Homebrew, Python, ffmpeg, raccourci sur le bureau) et
  `Blind test (Mac).command`. Polices de la vidéo, corbeille, ouverture des dossiers, mise en veille,
  Cloudflare et Tailscale adaptés au Mac.

## Version 1.0.0

Première version publique.

- **Atelier** (page web) : fabriquer un blind test à partir d'un thème, d'une playlist Deezer ou Spotify,
  ou d'une liste de chansons ; aperçu des titres avant fabrication ; éditeur de réponses ; archives.
- **Thèmes fidèles** : un thème avec une langue (« chanson française ») ne prend que des chansons dans
  cette langue.
- **Jeu sur téléphones** façon Kahoot : QR code, 4 propositions, points selon la rapidité, séries, questions ×2,
  « le plus rapide », pochettes, classement animé, podium et statistiques.
- **Modes** : classique, lettre par lettre, trouver l'année, quelle langue, quel pays ; **équipes** (2 à 4).
- **Animateur** : le premier joueur inscrit pilote la partie depuis son téléphone.
- **Vidéo YouTube** toute prête (décompte, réponses, intro et fin), fond et décomptes créés automatiquement.
- **Jeu à distance** par Internet (Cloudflare ou Tailscale).
- **Reprise** d'une partie interrompue, journal des événements (`journal.txt`).
