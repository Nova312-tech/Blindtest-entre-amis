# Nouveautés

## Version 2.5.3

- **Accès Internet plus fiable** : Tailscale reste prioritaire, mais son adresse publique est désormais vérifiée
  avant et pendant la partie. Si Tailscale devient indisponible, l’application bascule automatiquement vers
  Cloudflare Quick Tunnel.

## Version 2.5.2

- **Installation Windows sans erreur au démarrage** : les dictionnaires japonais de `pykakasi` sont maintenant
  inclus dans le paquet, ce qui évite l'erreur `kanwadict4.db` introuvable au lancement de l'application.

## Version 2.5.1

- **Reconstruction de l'installateur Windows** : la création d'une nouvelle version ferme automatiquement
  l'application Blind test déjà ouverte depuis le dossier de build, évitant un verrouillage des fichiers DLL
  empêchant de remplacer le package.

## Version 2.5.0

- **Base de relations musicales** : 42 reprises, samples, interpolations et proches musicaux servent désormais
  de leurres prioritaires, par exemple « Anxiety » / « Somebody That I Used to Know ».
- **Mode difficile des œuvres** : les comédies musicales, ballets et œuvres classiques proposent d'abord plusieurs
  titres de la même œuvre, puis une grille ou des œuvres proches, avec des quiz difficiles séparés du classique.
- **Œuvres classiques** : les métadonnées locales distinguent maintenant l'œuvre, le compositeur
  (tag `composer`) et l'interprète en interne ; seule l'œuvre, le titre et le compositeur sont affichés.
- **Propositions en alphabet étranger** : les réponses coréennes, japonaises, chinoises, arabes, hébraïques ou
  thaïes sont désormais affichées en écriture latine dans les propositions afin de rester lisibles et homogènes.
- **Plus de fenêtres noires sous Windows** : pendant une fabrication, l'application ouvrait une fenêtre noire à
  chaque passage de ffmpeg (environ 5 par titre). Un ffmpeg bloqué est maintenant arrêté au lieu de bloquer toute
  la fabrication, et « Annuler » arrête aussi le montage vidéo en cours.
- **Extraits muets ou tronqués refusés** : un extrait silencieux, à moitié silencieux ou plus court que prévu
  (fichier MP3 tronqué) est remplacé par un autre titre. Dans un morceau local, un long silence au début est sauté.
  Un fichier abîmé est expliqué en clair dans problemes.txt.
- **Sources peu variées** : un dossier d'un seul artiste, un album ou une playlist peu variée donne le nombre
  d'extraits demandé (avant : parfois une seule question), et problemes.txt signale les artistes au-delà de la
  limite. La limite compte l'artiste principal (« Calvin Harris & Dua Lipa » compte pour Calvin Harris), et deux
  titres du même artiste ne se suivent plus, quelle que soit la source.
- **Listes de titres, playlists Spotify et YouTube** : un titre introuvable n'est plus remplacé par un morceau sans
  rapport. Quand Deezer ne trouve qu'une reprise ou un autre titre de l'artiste, la réponse annonce ce qu'on entend
  vraiment. « AC/DC », « Earth, Wind & Fire » ou « Tyler, The Creator » ne sont plus coupés, et les artistes écrits
  en cyrillique, grec, chinois, japonais ou coréen sont reconnus.
- **Favoris** : les favoris Deezer sont tirés au sort parmi tous les favoris, en tenant compte de l'historique
  (avant : toujours les plus récents). Les titres aimés, récents et recommandés de Spotify sont mélangés.
- **Dossier audio local** : « 01 - Titre » ne donne plus la réponse « Artiste inconnu - 01 - Titre », un fichier
  refusé n'apparaît plus parmi les fausses propositions, et l'interprète d'une musique de film est affiché.
- **Vidéo** : les titres longs sont raccourcis avec « … » au lieu de sortir de l'image, les titres chinois,
  japonais et coréens s'affichent (avant : des carrés vides), et un dossier avec une apostrophe (« O'Neil »)
  n'empêche plus la vidéo.
- **Mode année** : quand MusicBrainz ne répond pas, plus de date de réédition à la place de l'année (Thriller :
  2008) ; ces titres sont recherchés de nouveau au lancement suivant, avec un message clair.
- **Blind tests protégés** : une fabrication de moins de 3 extraits ne remplace plus l'ancien blind test. Une
  installation interrompue (PC éteint, programme coupé) remet l'ancien blind test au lieu de l'effacer. Remplacer
  une question garde la vidéo (à refaire) et n'est fait qu'en entier. Pendant qu'une tâche modifie un blind test,
  l'éditeur n'y enregistre rien et aucune partie ne démarre dessus ; une correction ne peut plus viser un morceau
  remplacé entre-temps.
- **Pendant la partie** : un téléphone ne reçoit plus le code secret des autres joueurs. Si le téléphone de
  l'animateur s'éteint, le joueur arrivé ensuite prend la main. Les joueurs absents ne comptent plus dans les taux
  de réussite, et leurs questions manquées ne leur font plus gagner de pouvoir. Par Internet, les codes faux sont
  comptés téléphone par téléphone (avant : 10 erreurs bloquaient toute la salle une minute). Deux blind tests
  locaux de même longueur ne se confondent plus à la reprise d'une partie.
- **Atelier** : une connexion Spotify ou Deezer échouée est expliquée dans l'atelier, et les clés d'accès sont
  masquées dans journal.txt.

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
