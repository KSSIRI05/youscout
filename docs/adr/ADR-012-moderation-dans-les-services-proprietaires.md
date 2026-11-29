# ADR-012 : Modération dans les services propriétaires

Statut : retenu le 29 novembre 2026, décision du responsable du projet. Modifie ADR-005 sur le seul point de la base Moderation.

## Contexte

La cible décrit un service Moderation avec sa base et deux événements (`ModerationActionRequested`, `ModerationActionApplied`). U16, U17, A03 et A04 sont aujourd'hui livrées et vérifiées sans lui.

## Alternatives

- **Service dédié** : journal unique, suivi `PENDING` jusqu'à confirmation du propriétaire et relance automatique. Coût : nouveau service et base, migration des signalements, commandes dans quatre services, routes, console, contrats et effacement de compte à modifier.
- **Services propriétaires** : chaque propriétaire applique et journalise ses décisions ; Social tient la file des signalements.

## Décision et justification

Conserver la modération chez les propriétaires : Social (signalements, file, commentaires), Video (retrait et rétablissement), User (comptes), Skill (hashtags et compétences). Dix services logiques sont livrés au lieu de onze. Le service dédié n'ajouterait aucune exigence fonctionnelle, et l'état est décidé dans la transaction du propriétaire puis propagé par événement.

## Conséquences et limites

- Le journal est réparti : pas de vue unique de toutes les décisions.
- La console appelle le propriétaire directement : si celui-ci est indisponible, l'administrateur recommence ; aucun état `PENDING` ni relance automatique.
- Le retrait d'une vidéo ferme ses signalements par `VideoModerated`, sans dépendre d'un second appel de la console.
- Les documents décrivant le service Moderation (`SERVICES.md`, `ARCHITECTURE.md`, `SECURITE_ET_MODERATION.md`) restent la cible initiale et renvoient à cet ADR.

## Validation et réexamen

Vérifié par `smoke-accounts.py`, `smoke-identity.py`, `smoke-social-video.py` et les tests d'intégration. Réexaminer si plusieurs équipes de modération, des recours, des délais légaux ou un journal unique deviennent nécessaires.
