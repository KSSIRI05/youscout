# Staging local sur Kubernetes (kind)

Chart Helm `infra/helm/youscout` sur un cluster kind à un nœud. Il prouve les manifests, les sondes, les mises à jour et le retour arrière ; il ne prouve ni haute disponibilité ni performance de production. Les ports 8080 et 8180 sont ceux de la pile Compose : arrêter celle-ci d'abord (`docker compose -p youscout-dev stop` garde ses données).

## Installer

Prérequis : Docker, kubectl, kind 0.33, Helm 4. Images construites par Compose, étiquetées par version, puis chargées dans kind.

```sh
export KUBECONFIG=$HOME/youscout-staging.kubeconfig
kind create cluster --config infra/helm/kind.yaml --wait 180s
for s in user skill video feed social rating chat notification analytics media-worker gateway; do
  docker tag youscout-dev-$s youscout/$s:staging-1
  kind load docker-image youscout/$s:staging-1 --name youscout-staging
done
kubectl create namespace youscout-staging
kubectl -n youscout-staging create secret generic youscout-secrets --from-env-file=infra/compose/.env
helm install youscout infra/helm/youscout -n youscout-staging --set image.tag=staging-1 --set-file realm=infra/keycloak/youscout-realm.json
python scripts/apply-keycloak.py
```

Les secrets restent hors du chart et des values. `kind delete cluster --name youscout-staging` supprime le cluster **et ses données**.

## Vérifier

```sh
docker tag youscout/skill:staging-1 youscout/skill:staging-2
kind load docker-image youscout/skill:staging-2 --name youscout-staging
STAGING_TAG=staging-2 python scripts/smoke-staging.py
```

Avec `STAGING_MIGRATION_TAG` et `STAGING_BROKEN_TAG` (deux images de Skill construites avec une migration supplémentaire, l'une compatible, l'autre en échec), le script vérifie aussi les retours arrière avec changement de schéma.

Le script ne vise que le contexte `kind-youscout-staging` ; il supprime des pods, jamais de volumes.

Résultat du 30 novembre 2026 (kind 0.33.0, Kubernetes 1.37.0, Helm 4.3.2) : réussi.

| Contrôle | Résultat |
| --- | --- |
| Connexion, rôles, catalogue, suivi, message WebSocket, notifications, analytics, totaux d'administration | Réussi |
| Chaque base réservée à son service (NetworkPolicy) ; pods non root, système de fichiers en lecture seule, sans capabilities | Réussi (règle contrôlée de Social vers sa base et vers celle de User) |
| Perte d'un pod Gateway | 0 échec sur 103 lectures |
| Perte des pods PostgreSQL (User), MongoDB (Chat) et Kafka | Données conservées, événements repris |
| Redémarrage progressif de Gateway, Skill et Rating | 0 échec sur 1224 lectures |
| Mise à jour de la Gateway vers une image absente | Retour arrière automatique, 0 échec sur 886 lectures |
| Mise à jour de Skill puis `helm rollback` | Réussi ; les deux étiquettes désignaient la même image |
| Mise à jour de Skill avec une migration en échec | Schéma inchangé, retour arrière automatique, 0 échec sur 1715 lectures |
| Mise à jour de Skill avec une colonne ajoutée, puis `helm rollback` | L'ancienne version fonctionne sur le nouveau schéma, 0 échec sur 654 lectures |
| Redémarrage complet du nœud | Tout revient prêt. Corrigé ce jour : MongoDB, démarré avant le DNS, quittait son replica set |

## Choix et limites

- **Une réplique pour les services `ordered`** (User, Video, Feed, Social, Chat, Notification, Analytics, worker), remplacée sans chevauchement (`Recreate`) : leur mise à jour les interrompt brièvement. Pour User et Social, deux relais d'outbox (`SKIP LOCKED`) pourraient inverser deux événements ; les autres sont gardés à une réplique par prudence. Lever cette limite demande un verrou d'élection ou un partitionnement par clé.
- **Migrations Flyway** au démarrage, vers l'avant seulement : `helm rollback` ne défait pas un schéma. Une migration doit rester compatible avec la version précédente.
- **Bases, Kafka et Redis à une instance** sur des volumes locaux ; pas de sauvegarde dans le cluster.
- **Sans AWS** : les uploads répondent 503, le worker FFmpeg reçoit mais ne traite pas. **Sans TLS** : Keycloak en mode développement.
- **Registre** : la CI publie une image par service sur GHCR (`ghcr.io/<propriétaire>/youscout/<service>:<commit>`) après chaque vérification réussie sur `main`. Les paquets doivent rester privés : une image témoin `visibility-check` est publiée d'abord, et rien d'autre si un lecteur anonyme peut la lire (rendre un paquet public est irréversible). Le staging kind n'en dépend pas.
- Ni HPA, ni métriques, ni déploiement par la CI.
