# Validation fonctionnelle U01-U22 et A01-A06 — 22 novembre 2026

> **Corrections du 28 novembre 2026.** La première version de ce compte rendu surestimait le résultat :
> - U07 était marquée vérifiée alors que les vidéos n'avaient qu'un titre ; le test avait mis une phrase dans le titre.
> - L'annulation d'un like (U14), les refus après blocage (U18), l'arrêt du suivi d'un utilisateur (U20) et la désactivation d'un hashtag (A04) reposaient sur des tests d'intégration, sans exécution sur la pile.
> - Le nettoyage n'avait été contrôlé que pour les comptes, les signalements et les commentaires.
>
> Les lignes concernées sont corrigées ci-dessous. « À exécuter » signifie que le contrôle existe mais n'a pas encore tourné sur la pile avec S3 réel.

Vérification de chaque exigence de [REQUIREMENTS.md](../REQUIREMENTS.md) sur la pile Docker locale complète (26 conteneurs sains), à partir de `main` au commit `1be130f` : Gateway, Keycloak, les onze services, Kafka, les workers FFmpeg et le vrai bucket S3 privé du projet. Chaque script crée ses propres comptes temporaires et supprime ses données à la fin ; aucun jeton, mot de passe ni URL signée n'est conservé ici.

## Scripts exécutés

| Script | Résultat | Prérequis |
| --- | --- | --- |
| `smoke-backend.py` (et `--verify-persisted-profile`) | Réussi | Pile locale |
| `smoke-video.py`, `smoke-outbox.py`, `smoke-worker.py`, `smoke-deletion.py` | Réussis | Pile locale |
| `smoke-identity.py`, `smoke-accounts.py`, `smoke-closure.py` | Réussis | Pile locale ; `ACCOUNT_CLOSURE_PURGE_DELAY=PT10S` pour la fermeture |
| `smoke-notifications.py`, `smoke-admin.py` | Réussis | Pile locale |
| `demo-e2e.py` | Réussi (7 étapes) | Session AWS, extensions S3 ([DEMO.md](../DEMO.md)) |
| `smoke-social-video.py` (nouveau) | Réussi (8 étapes) | Session AWS, extensions S3 |

La console d'administration a en outre été parcourue dans un navigateur réel le 19 novembre 2026 (connexion PKCE, tableau de bord, listes, comptes, déconnexion Keycloak).

## Résultat par exigence

| Exigence | État | Preuve sur la pile intégrée |
| --- | --- | --- |
| U01 Créer un compte | Vérifiée | `smoke-identity` : inscription publique Keycloak, rôle `user` par défaut, PKCE |
| U02 Connexion Google, Facebook ou autre tiers | **Non livrée** | Aucun fournisseur d'identité dans le realm ; nécessite des applications OAuth Google et Meta |
| U03 Voir et modifier son profil | Vérifiée | `smoke-backend` : lecture, modification, persistance après redémarrage |
| U04 Consulter les autres profils | Vérifiée | `smoke-social-video` : profil public d'un autre compte, sujet inconnu en 404 |
| U05 Publier une vidéo de la galerie | Vérifiée | `demo-e2e` : PUT S3 signé, transcodage FFmpeg, publication |
| U06 Filmer et publier depuis l'application | **Partielle** | Caméra ajoutée à l'envoi connecté le 28 novembre (Android et iOS), couverte par les tests Flutter ; à vérifier sur un appareil réel |
| U07 Description et hashtags | **À exécuter** (description) | Hashtag vérifié par `smoke-social-video` le 22 novembre ; description ajoutée le 28, couverte par les tests Video, Feed, console et Flutter |
| U08 Compétences démontrées | Vérifiée | `smoke-social-video` : compétence visible dans le fil et notée |
| U09 Supprimer ses vidéos | Vérifiée | `demo-e2e` : suppression idempotente, retrait du fil, objets S3 effacés |
| U10 Consulter le feed | Vérifiée | `demo-e2e`, `smoke-social-video` : la vidéo apparaît chez un autre compte, sans abonnement |
| U11 Commenter | Vérifiée | `demo-e2e`, `smoke-social-video` |
| U12 Répondre aux commentaires | Vérifiée | `smoke-social-video` : réponse acceptée, réponse à une réponse refusée (400) |
| U13 Supprimer ses commentaires ou ceux de ses vidéos | Vérifiée | `smoke-social-video` : le propriétaire supprime le commentaire d'un autre ; l'inverse est refusé |
| U14 Liker et annuler | Like vérifié ; annulation **à exécuter** | `demo-e2e` : like compté une fois ; annulation ajoutée à `smoke-social-video` |
| U15 Noter et modifier son évaluation | Vérifiée | `smoke-social-video` : note puis modification, une seule note ; auto-notation refusée |
| U16 Signaler une publication | Vérifiée | `smoke-social-video` : signalement répété sans doublon |
| U17 Signaler un commentaire | Vérifiée | `smoke-social-video` |
| U18 Bloquer un utilisateur | Messages vérifiés ; interactions vidéo **à exécuter** | `smoke-notifications` : notifications et suivi retirés, messages refusés dans les deux sens (28 novembre) ; like, commentaire, note et fil ajoutés à `smoke-social-video` |
| U19 Suivre un utilisateur ou hashtag | Vérifiée | `smoke-notifications` (utilisateur), `smoke-identity` (hashtag) |
| U20 Ne plus suivre | Vérifiée | `smoke-identity` (hashtag), `smoke-notifications` (utilisateur, 28 novembre) |
| U21 Messages instantanés | Vérifiée | `smoke-identity` : REST et WebSocket via la Gateway |
| U22 Fermer son compte | Vérifiée | `smoke-closure` : effets immédiats puis effacement confirmé par chaque service |
| A01 Voir tous les utilisateurs | Vérifiée | `smoke-admin`, parcours navigateur |
| A02 Vidéos, commentaires et auteurs | Vérifiée | `smoke-admin`, parcours navigateur |
| A03 Vidéos signalées et motifs | Vérifiée | `smoke-social-video` : file avec nombre et motifs ; joueur refusé |
| A04 Désactiver utilisateur, vidéo, commentaire ou hashtag | Vérifiée | `smoke-accounts` (compte), `smoke-social-video` (commentaire, vidéo), `smoke-identity` (hashtag, 28 novembre) |
| A05 Ajouter, désactiver et modifier les skills | Vérifiée par API | `smoke-identity` ; dans le navigateur, seul l'affichage du catalogue a été vérifié |
| A06 Tableau de bord | Vérifiée | `smoke-admin`, parcours navigateur ; historique limité à la rétention Kafka (7 jours) |

## Écarts

- **U02** : connexion par Google ou Facebook absente. Keycloak le permet par configuration, mais il faut créer les applications OAuth chez Google et Meta et fournir leurs secrets.
- **U06** : vérifier la caméra sur un appareil réel.
- **U07, U14, U18** : exécuter `smoke-social-video.py` avec une session AWS valide.
- **A05** : cycle ajout/modification/désactivation à refaire depuis le navigateur ; une compétence ne pouvant pas être supprimée, l'essai laisse une entrée désactivée dans le catalogue local.
- **A04, retrait d'une vidéo** : la console appelle Video puis enregistre la décision dans Social ; si le second appel échoue, la vidéo est retirée mais ses signalements restent ouverts jusqu'à une nouvelle décision.

## Corrections faites pendant la validation

- `AdminVideoController.java` contenait un octet NUL littéral : Git et `grep` traitaient le fichier comme binaire. Remplacé par l'échappement `'\0'`, de comportement identique.
- `demo-e2e.py` expose désormais l'envoi de clip, l'attente du traitement et le nettoyage d'une vidéo, réutilisés par `smoke-social-video.py`.
