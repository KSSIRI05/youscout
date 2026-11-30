# Sauvegarde, restauration et reprise

Procédures de la pile Compose. Elles ne définissent ni RPO ni RTO de production : à fixer avec l'hébergement retenu.

## Sauvegarder

```sh
python scripts/backup.py create ../youscout-sauvegardes --keep 7
```

Une archive par base (Keycloak, User, Skill, Social, Rating, Feed, Notification, Analytics, worker, Video, Chat) et un `manifest.json` avec les sommes SHA-256. La Gateway est arrêtée pendant l'opération puis redémarrée. `--keep N` ne garde que les N sauvegardes les plus récentes.

| Non sauvegardé | Pourquoi |
| --- | --- |
| Objets S3 | Protection à configurer dans le bucket (versions, réplication) |
| Kafka | Les événements non publiés restent dans les outbox sauvegardées ; ceux déjà publiés ne sont pas rejoués |
| Redis de Feed et Chat | Feed se reconstruit (voir plus bas) ; Chat n'y garde que du temps réel |
| `infra/compose/.env` | Secrets à conserver à part. Sans `NOTIFICATION_DEVICE_KEY`, les jetons d'appareils sont illisibles |

Les archives contiennent des données personnelles et ne sont pas chiffrées par le script : les placer hors du dépôt (imposé), sur un support chiffré à accès restreint. Un compte fermé (U22) reste présent dans les sauvegardes antérieures jusqu'à leur expiration ; après une restauration, les fermetures effectuées depuis la sauvegarde sont à refaire.

## Restaurer

La restauration vérifie les sommes et **refuse toute base non vide** : elle ne remplace jamais de données. Avec le même `.env` et des volumes neufs, démarrer d'abord les seules bases :

```sh
C="docker compose -f infra/compose/compose.yml -f infra/compose/compose.kafka.yml -f infra/compose/compose.worker.yml --profile video --profile worker --profile feed"
$C up -d --wait keycloak-db user-db skill-db social-db rating-db feed-db notification-db analytics-db worker-db video-mongo chat-mongo
$C up video-mongo-init chat-mongo-init
python scripts/backup.py restore ../youscout-sauvegardes/AAAAMMJJTHHMMSSZ
$C up -d
```

Feed reste non prêt jusqu'à la republication de l'état des relations.

## Redis de Feed perdu

Feed répond 503 plutôt que de servir un fil sans blocages. Un administrateur republie l'état complet :

```
POST /v1/users/admin/relationship-snapshot
```

User réécrit suivis, blocages, comptes inactifs et marqueur de fin dans son outbox. L'appel peut être répété ; les suivis gardent leur date et ne sont pas annoncés de nouveau. Après un arrêt brutal de Docker, Redis peut refuser de démarrer (fichier AOF endommagé, constaté le 30 novembre 2026) : supprimer le seul conteneur et le seul volume `feed-redis-data`, redémarrer, puis republier. Vider Redis avant l'appel si son contenu est douteux : la republication ajoute l'état, elle ne retire pas d'anciennes entrées.

## Vérifier

`scripts/smoke-resilience.py` arrête des services, vide Redis et, avec `--restore`, supprime tous les volumes de son projet. Il refuse tout projet Compose dont le nom ne commence pas par `youscout-disposable`. Utiliser un clone séparé ; les ports étant communs, arrêter d'abord la pile de développement (`docker compose -p youscout-dev stop` conserve ses données).

```sh
git clone . ../youscout-jetable && cd ../youscout-jetable
export COMPOSE_PROJECT_NAME=youscout-disposable
python infra/compose/init-env.py
docker compose -f infra/compose/compose.yml -f infra/compose/compose.kafka.yml -f infra/compose/compose.worker.yml --profile video --profile worker --profile feed up -d --build --wait --wait-timeout 900
python scripts/apply-keycloak.py
python scripts/smoke-resilience.py --restore
docker compose -p youscout-disposable down -v
```
