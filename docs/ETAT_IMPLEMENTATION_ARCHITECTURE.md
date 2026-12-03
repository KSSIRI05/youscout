# Etat de l'implementation par rapport a l'architecture cible

Date de reference : 3 decembre 2026.

L'architecture cible reste celle de [ARCHITECTURE.md](ARCHITECTURE.md), a une exception decidee : la moderation reste chez les services proprietaires ([ADR-012](adr/ADR-012-moderation-dans-les-services-proprietaires.md)). Ce tableau distingue ce qui est livre de ce qui reste pour la cible.

| Domaine cible | Implementation actuelle | Reste pour la cible |
| --- | --- | --- |
| Auth, Gateway, User | Keycloak (OIDC, PKCE), Gateway, profils, suivis, blocages, desactivation et fermeture de compte (connexion de moins de 5 minutes exigee) ; outbox Kafka ordonnee ; republication de l'etat pour reconstruire une projection perdue | Connexion Google/Facebook ; relais d'outbox a une seule replique (deux relais pourraient inverser deux evenements) |
| Skill/Hashtag | Catalogue, recherche, suivi de hashtags, administration des competences et desactivation des hashtags | Evenements catalogue |
| Video et media-worker | MongoDB en replica set (metadonnees, etats, outbox) ; upload S3 prive, description, traitement FFmpeg, publication, suppression, retrait et retablissement par la moderation, liens de lecture de 120 s | HLS, CDN, reconciliation des objets orphelins, plusieurs workers |
| Feed | Projection des publications (PostgreSQL), projection Redis des suivis, blocages et comptes inactifs, cache de pages versionne, reconstruction apres perte de Redis | Fan-out par utilisateur, classement |
| Chat | Service dedie, MongoDB, WebSocket via la Gateway, relais Redis entre instances, etats « Recu » et « Lu », evenements MessageAccepted et MessageDelivered | — |
| Interaction, Moderation | Social : likes, commentaires et reponses, signalements, file d'administration, decisions journalisees ; commentaires des comptes inactifs masques ; signalements fermes par le retrait d'une video | Migration vers MongoDB prevue par la cible, non faite |
| Rating | Notes par competence (U15) | Evenement RatingChanged et prise en compte dans le classement du fil |
| Notification | Consommation Kafka de User, Video, Social et Chat, boite et badge dans Flutter, appareils chiffres, envoi FCM pret | Projet Firebase et jeton FCM dans Flutter, preferences |
| Admin/Analytics | Console React complete (A01-A06) ; listes et totaux servis par chaque proprietaire ; Analytics compte l'activite quotidienne depuis Kafka | Historique anterieur au premier demarrage non reconstruit (retention Kafka 7 jours) |
| Exploitation | Compose, CI, S3 par Terraform, sauvegarde et restauration ([procedure](SAUVEGARDE.md)), tests de panne, mesure de charge, chart Helm verifie sur kind ([staging](STAGING.md)) | Staging cloud, metriques, logs et traces, publication des images (desactivee), durees de retention |

## Decisions de persistance

La cible conserve PostgreSQL pour User, Skill, Rating, Moderation, Notification et Analytics ; MongoDB pour Video, Interaction et Chat ; Redis pour les projections Feed et compteurs Interaction ; S3 pour les binaires ; OpenSearch pour la recherche derivee.

Le code utilise PostgreSQL pour User, Skill, Feed, Social, Rating, Notification, Analytics et le worker ; MongoDB pour Video et Chat. Video utilise MongoDB en replica set ; PostgreSQL reste disponible pour l'import/sauvegarde. Redis porte les relations projetees et un cache de pages Feed versionne, tandis que la projection durable des publications reste dans PostgreSQL. Social n'a pas encore migre vers MongoDB.

## Fil personnalise

Feed projette les publications et les relations via Kafka. User persiste chaque changement avec son outbox transactionnel ; un backfill termine par un marqueur avant que Feed serve des pages. Redis conserve les ensembles de relations et met en cache les pages par versions de relation/publication. Une modification invalide les pages logiquement en incrementant les versions ; les anciennes cles expirent. La projection est eventuelle ; si Redis est perdu, Feed repond 503 jusqu'a ce qu'un administrateur republie l'etat depuis User ([procedure](SAUVEGARDE.md#redis-de-feed-perdu)). La lecture video reste autorisee par Video, independamment de cette projection.
