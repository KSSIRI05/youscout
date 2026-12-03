# YouScout - Réseau social de talents du football

YouScout est une plateforme de découverte des talents du football. Elle permet de partager des vidéos, de mettre en valeur ses compétences et d'échanger avec la communauté.

**État réel :** Flutter connecté utilise les profils, le catalogue, l'upload, la lecture privée, le fil paginé et les interactions Social persistées. Le backend comprend User, Skill/Hashtag, Video, Feed, Social, Rating, Chat, Notification, Analytics, Kafka et le worker média. User propage les suivis/blocages via outbox Kafka ; Feed les projette dans Redis et met en cache ses pages. Video utilise désormais MongoDB pour ses documents, métadonnées, traitements et outbox ; Social utilise encore PostgreSQL ; ses écritures vérifient auprès de Video que la vidéo est publiée et auprès de User qu'aucun blocage ne s'applique.

## Lancer le socle backend

```sh
python infra/compose/init-env.py
docker compose -f infra/compose/compose.yml up -d --build --wait --wait-timeout 300
python scripts/apply-keycloak.py
python scripts/smoke-backend.py
```

Docker doit être démarré. Le générateur de secrets est exécuté une seule fois. Sur un environnement existant, utiliser `python infra/compose/init-env.py --upgrade` pour ajouter les secrets manquants sans changer les anciens. Lire [le guide backend](docs/BACKEND.md) pour les ports, les tests, Keycloak et les limites, et [le guide Video](services/video/README.md) pour activer le profil Compose Video et l'accès S3 temporaire. Flutter propose aussi un mode connecté pour le profil et le catalogue ; voir [le guide mobile](apps/mobile/README.md).

## Architecture retenue

La chaîne [VideoUploaded → outbox → Kafka](docs/VIDEO_OUTBOX.md) est implémentée et activable via `infra/compose/compose.kafka.yml`. Elle conserve les événements en cas de panne du broker et reprend leur publication après redémarrage. Le traitement FFmpeg est disponible via un profil optionnel.

Le [worker média](services/media-worker/README.md) consomme les uploads dans sa propre base, avec déduplication durable et acquittement après commit. Son [profil de traitement](docs/MEDIA_PROCESSING.md) ajoute les leases, FFmpeg, les miniatures et le retour de résultat. Le service [Feed](services/feed/README.md) consomme `VideoPublished`, stocke une projection indépendante et expose le fil paginé ; Flutter permet de parcourir les publications et de lire celles-ci via des URL signées temporaires. La [lecture privée dans Flutter](docs/PRIVATE_PLAYBACK.md) est intégrée.

Microservices orientés événements derrière une API Gateway, avec Flutter pour le mobile, Kafka pour les événements, S3/CDN pour les médias et Kubernetes pour l'orchestration. La cible comporte 11 services logiques, dont Auth fourni par Keycloak, plus des workers FFmpeg. Le MVP commence avec Auth, User, Video, Feed, Interaction et Skill/Hashtag, sans fusionner leurs responsabilités.

Le backend recommandé est Java / Spring Boot ; l'admin utilise React. PostgreSQL, MongoDB et Redis répondent à des usages différents et restent sous la responsabilité exclusive de chaque service. OpenSearch et le multi-région arrivent après le socle.

Pour démarrer le fil local avec Redis et Kafka, ajouter les deux fichiers Compose et le profil Feed :

```sh
docker compose -f infra/compose/compose.yml -f infra/compose/compose.kafka.yml --profile feed up -d --build --wait --wait-timeout 300
```

Pile complète sans AWS (vidéo, worker, fil, notifications, analytics) :

```sh
docker compose -f infra/compose/compose.yml -f infra/compose/compose.kafka.yml -f infra/compose/compose.worker.yml --profile video --profile worker --profile feed up -d --build --wait --wait-timeout 900
```

Les commandes de lancement du backend ci-dessus, celles de vérification de Flutter et de la console ont été exécutées depuis un clone neuf le 29 novembre 2026 (Windows 11, Docker 28.5.1, cache d'images Docker déjà rempli).

User applique alors ses migrations d'outbox et de verrouillage des relations ; Feed reste non prêt jusqu'au rattrapage initial et à l'activation de son consommateur Kafka.

## Lire la documentation

| Document | Contenu |
| --- | --- |
| [Compétences et hashtags](docs/SKILL_HASHTAG.md) | Catalogue, administration des compétences et abonnements personnels |
| [Identité et droits](docs/IDENTITE_ET_AUTORISATIONS.md) | Inscription Keycloak, PKCE, rôles user/admin et sessions |
| [Backend local](docs/BACKEND.md) | Lancement du socle, JWT, migration et vérifications |
| [Projet](docs/PROJECT.md) | Vision produit, périmètre et questions ouvertes |
| [Vidéo et S3](services/video/README.md) | Uploads signés, confirmation, persistance et configuration AWS locale |
| [Feed](services/feed/README.md) | Consommation de `VideoPublished`, inbox dédupliquée et projection PostgreSQL |
| [Notification](services/notification/README.md) | Boîte de notifications, événements consommés, appareils et push FCM |
| [Analytics](services/analytics/README.md) | Activité quotidienne du tableau de bord d'administration |
| [Exigences](docs/REQUIREMENTS.md) | Tous les besoins et leur service responsable |
| [Caractéristiques](docs/QUALITY_ATTRIBUTES.md) | Exigences explicites, déductions et priorités |
| [Architecture](docs/ARCHITECTURE.md) | Comparaison des styles et diagramme de la cible |
| [Explication pas à pas](docs/EXPLICATION_ARCHITECTURE.md) | Comprendre chaque composant avec des exemples |
| [Outils et alternatives](docs/OUTILS_ET_ALTERNATIVES.md) | Choix recommandés, alternatives et compromis |
| [Services et données](docs/SERVICES.md) | Frontières et propriété des données |
| [Contrats et événements](docs/CONTRATS_ET_EVENEMENTS.md) | API, Kafka, outbox et reprise |
| [Sécurité et modération](docs/SECURITE_ET_MODERATION.md) | Authentification, blocage, retrait et fermeture de compte |
| [Roadmap](docs/ROADMAP.md) | MVP, phases suivantes et critères de démonstration |
| [Déploiement](docs/DEPLOYMENT.md) | Compose, Kubernetes et cible cloud |
| [Publication des images](docs/PUBLICATION.md) | Registre GHCR désactivé, activation privée |
| [Staging Kubernetes](docs/STAGING.md) | Chart Helm, cluster local kind, mises à jour et retour arrière |
| [Sauvegarde et reprise](docs/SAUVEGARDE.md) | Sauvegarder, restaurer, reconstruire Feed et vérifier la résilience |
| [Démonstration](docs/DEMO.md) | Parcours complet du MVP sur la pile locale avec S3 réel |
| [ADRs](docs/adr/README.md) | Douze décisions retenues (ADR-001 à ADR-012), dont la stack de référence |
| [Contribution](CONTRIBUTING.md) | Organisation et vérifications |

## Lancer le projet

Le frontend utilise Flutter **3.47.7** / Dart **3.13.5** (version de validation et de CI).

```sh
cd apps/mobile
flutter pub get
flutter run -d web-server --web-port 7357
```

Ouvrir ensuite l’adresse affichée dans le navigateur. Les cibles Android et iOS sont générées mais nécessitent leurs SDK et une validation sur appareil.

```sh
flutter analyze
flutter test
flutter build web --release
```

L'application a deux modes. Le **mode démo** couvre le fil, la découverte, les profils, les interactions, la publication et les messages en mémoire : les données disparaissent au rechargement et rien n'est envoyé à un serveur. Le **mode connecté** utilise Keycloak et le backend décrit plus haut : profils, catalogue, upload S3, traitement, lecture privée, fil, likes, commentaires avec réponses, notes, messagerie instantanée et notifications dans l'application. Voir [le guide mobile](apps/mobile/README.md) et [l’état du frontend](docs/FRONTEND.md).

La [maquette Figma](https://www.figma.com/design/SZIskR01SeNgOsSrAwiB9p) guide les couleurs, composants et parcours.

Arborescence actuelle : `apps/mobile/`, `apps/admin/`, `services/gateway/`, `services/user/`, `services/skill/`, `services/video/`, `services/feed/`, `services/media-worker/`, `infra/`, `contracts/`, `scripts/`, `docs/` et les workflows mobile/backend/admin. `apps/admin/` contient la console React d'administration du catalogue (A05) ; voir [son guide](apps/admin/README.md).

## Livraison du produit

Chaque livraison doit fournir le code source, les décisions d'architecture, des instructions de lancement vérifiées et les résultats des tests. La roadmap distingue le MVP, les fonctionnalités suivantes et la préparation du lancement public.
