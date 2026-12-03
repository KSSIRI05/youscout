# YouScout - Réseau social de talents du football

YouScout est une plateforme de découverte des talents du football. Les joueurs y publient des vidéos de leurs gestes, mettent en avant leurs compétences et échangent avec la communauté ; les administrateurs modèrent les contenus et suivent l'activité.

## État au 3 décembre 2026

**Livré et vérifié sur la pile intégrée** (Docker Compose, bucket S3 réel pour la vidéo) :

- **Joueurs (U01-U22, sauf U02)** : inscription et connexion Keycloak, profils, publication de vidéos depuis la galerie avec description, compétences et hashtags, transcodage FFmpeg, fil, likes, commentaires et réponses, notes par compétence, signalements, suivis et blocages, messagerie instantanée avec états « Envoyé », « Reçu » et « Lu », notifications dans l'application, fermeture du compte (connexion de moins de 5 minutes exigée).
- **Administration (A01-A06)** : console React (`apps/admin`) avec listes des comptes, vidéos et commentaires, file des signalements, retrait et rétablissement, désactivation de comptes et de hashtags, catalogue des compétences et tableau de bord.
- **Exploitation** : CI GitHub Actions, sauvegarde et restauration, tests de panne, mesure de charge, staging Kubernetes local (Helm sur kind).

**Reste à faire :**

| Sujet | Bloqué par |
| --- | --- |
| Connexion Google/Facebook (U02) | Applications OAuth Google et Meta à créer |
| Caméra (U06), connexion et lecture sur Android/iOS : code livré, non vérifié | Essais sur appareils réels |
| Notifications push | Projet Firebase (le code est prêt, désactivé) |
| Durées de rétention des données et des sauvegardes | Décision produit |
| Staging cloud, accès et retours des parties prenantes | Choix d'hébergement |
| Publication des images Docker | Désactivée ([publication](docs/PUBLICATION.md)) |

Le détail par exigence est dans la [validation fonctionnelle](docs/validation/functional-2026-11-22.md), l'avancement dans la [roadmap](docs/ROADMAP.md).

## Architecture

Microservices orientés événements derrière une API Gateway (Spring Cloud Gateway), identité Keycloak (OIDC, PKCE), événements Kafka écrits par outbox transactionnelle, une base par service. Dix services logiques sont livrés au lieu des onze de la cible : la modération reste chez les services propriétaires ([ADR-012](docs/adr/ADR-012-moderation-dans-les-services-proprietaires.md)).

| Service | Rôle | Stockage |
| --- | --- | --- |
| `gateway` | Point d'entrée unique, contrôle des jetons et des rôles | — |
| `user` | Profils, suivis, blocages, comptes, fermeture de compte | PostgreSQL |
| `skill` | Catalogue des compétences et hashtags | PostgreSQL |
| `video` | Uploads S3 signés, publication, lecture, retrait | MongoDB (replica set), S3 |
| `media-worker` | Transcodage FFmpeg et miniatures | PostgreSQL, S3 |
| `feed` | Fil des publications, projection des suivis et blocages | PostgreSQL, Redis |
| `social` | Likes, commentaires, signalements, file de modération | PostgreSQL |
| `rating` | Notes de 1 à 5 par compétence | PostgreSQL |
| `chat` | Messagerie WebSocket, historique, accusés | MongoDB, Redis |
| `notification` | Boîte de notifications, appareils, push FCM | PostgreSQL |
| `analytics` | Activité quotidienne du tableau de bord | PostgreSQL |

Flutter (`apps/mobile`) pour l'application des joueurs, React (`apps/admin`) pour l'administration. Les contrats sont dans `contracts/` (OpenAPI et JSON Schema).

## Lancer la pile locale

Prérequis : Docker, Python 3 ; Java 21 pour les tests Maven (qui utilisent aussi Docker), Node.js 22 pour la console. Depuis la racine :

```sh
python infra/compose/init-env.py
docker compose -f infra/compose/compose.yml -f infra/compose/compose.kafka.yml -f infra/compose/compose.worker.yml --profile video --profile worker --profile feed up -d --build --wait --wait-timeout 900
python scripts/apply-keycloak.py
python scripts/smoke-backend.py
```

`init-env.py` génère une seule fois les secrets dans `infra/compose/.env` (ignoré par Git) ; sur un environnement existant, `--upgrade` ajoute les secrets manquants sans changer les autres. Gateway sur http://localhost:8080, Keycloak sur http://localhost:8180. Sans AWS, tout fonctionne sauf l'upload vidéo ; le parcours avec S3 réel est décrit dans [la démonstration](docs/DEMO.md).

Une pile réduite (profils et catalogue seulement) démarre avec `docker compose -f infra/compose/compose.yml up -d --build --wait`. Ces commandes ont été exécutées depuis un clone neuf le 29 novembre 2026.

## Application mobile et console

Flutter **3.47.7** / Dart **3.13.5** (version de la CI) :

```sh
cd apps/mobile
flutter pub get
flutter run -d web-server --web-port 7357
```

L'application a deux modes : **connecté** (Keycloak et la pile ci-dessus) et **démo** (données en mémoire, rien n'est envoyé). Les builds Android et iOS sont générés mais pas encore validés sur appareil. Voir [le guide mobile](apps/mobile/README.md).

Console d'administration, sur http://localhost:7358 (un compte avec le rôle `admin` est nécessaire) :

```sh
cd apps/admin
npm ci
npm run dev
```

## Vérifier

| Commande | Vérifie |
| --- | --- |
| `./mvnw verify` | Tests Java des services, avec PostgreSQL, MongoDB, Redis et Kafka réels (Testcontainers) |
| `flutter analyze && flutter test` (dans `apps/mobile`) | Application mobile |
| `npm run typecheck && npm test` (dans `apps/admin`) | Console d'administration |
| `python scripts/smoke-*.py` | Parcours sur la pile démarrée, comme en CI |
| `python scripts/demo-e2e.py`, `smoke-social-video.py` | Parcours vidéo avec S3 réel ([démonstration](docs/DEMO.md)) |
| `scripts/smoke-resilience.py`, `load-test.py`, `smoke-staging.py` | Pannes et restauration, charge, staging : sur un projet jetable ou le cluster kind uniquement |

La CI exécute les tests Java et les smoke tests de la pile à chaque modification du backend, et les vérifications Flutter et console à chaque modification de leur dossier.

## Documentation

| Document | Contenu |
| --- | --- |
| [Projet](docs/PROJECT.md) et [exigences](docs/REQUIREMENTS.md) | Vision, périmètre, exigences U01-U22 et A01-A06 |
| [Roadmap](docs/ROADMAP.md) | Avancement vérifié, phase par phase |
| [Validation fonctionnelle](docs/validation/functional-2026-11-22.md) | Résultat de chaque exigence sur la pile intégrée |
| [Architecture](docs/ARCHITECTURE.md) et [explication pas à pas](docs/EXPLICATION_ARCHITECTURE.md) | Style retenu, diagramme et composants |
| [État de l'implémentation](docs/ETAT_IMPLEMENTATION_ARCHITECTURE.md) | Écarts entre la cible et le code |
| [Services et données](docs/SERVICES.md) | Frontières et propriété des données |
| [Contrats et événements](docs/CONTRATS_ET_EVENEMENTS.md) | API, Kafka, outbox et reprise |
| [Identité et droits](docs/IDENTITE_ET_AUTORISATIONS.md) | Keycloak, PKCE, rôles et sessions |
| [Sécurité et modération](docs/SECURITE_ET_MODERATION.md) | Blocage, retrait, fermeture de compte |
| [Caractéristiques](docs/QUALITY_ATTRIBUTES.md) et [mesure de charge](docs/validation/charge-2026-11-30.md) | Priorités de qualité et résultats mesurés |
| [Backend local](docs/BACKEND.md) et [lire le backend](docs/LECTURE_BACKEND.md) | Lancement, ports, tests et code commenté |
| [Frontend](docs/FRONTEND.md) | État de l'application Flutter |
| [Démonstration](docs/DEMO.md) | Parcours complet avec S3 réel |
| [Sauvegarde et reprise](docs/SAUVEGARDE.md) | Sauvegarder, restaurer, reconstruire Feed, tests de panne |
| [Staging Kubernetes](docs/STAGING.md) | Chart Helm, cluster kind, mises à jour et retour arrière |
| [Déploiement](docs/DEPLOYMENT.md) et [publication des images](docs/PUBLICATION.md) | Cible cloud, registre d'images désactivé |
| [Outils et alternatives](docs/OUTILS_ET_ALTERNATIVES.md) et [ADR](docs/adr/README.md) | Choix techniques ; douze décisions (ADR-001 à ADR-012) |
| [Contribution](CONTRIBUTING.md) | Organisation et vérifications |

Chaque service a son propre README dans `services/<service>/`. La [maquette Figma](https://www.figma.com/design/SZIskR01SeNgOsSrAwiB9p) guide les couleurs, composants et parcours.

## Arborescence

```
apps/mobile      application Flutter des joueurs
apps/admin       console React d'administration
services/        gateway et dix services Spring Boot (dont media-worker)
contracts/       contrats OpenAPI et événements JSON Schema
infra/           Compose, Dockerfiles, Keycloak, chart Helm, Terraform (S3), IAM
scripts/         initialisation, smoke tests, démonstration, sauvegarde, charge
docs/            documentation, ADR et comptes rendus de validation
```
