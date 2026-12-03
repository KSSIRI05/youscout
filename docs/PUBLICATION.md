# Publication des images

La CI peut publier une image par service sur GitHub Container Registry : `ghcr.io/<propriétaire>/youscout/<service>:<commit>`. **Elle est désactivée.** Le staging local (kind) n'en dépend pas.

## Pourquoi elle est désactivée

Le dépôt est public. Le 30 novembre 2026, un premier paquet publié par le workflow avec `GITHUB_TOKEN` est devenu **public** : il hérite de la visibilité du dépôt. Rendre un paquet public est **irréversible**. Le garde-fou du workflow a arrêté la publication avant les images des services ; seule l'image témoin `visibility-check`, une ligne de texte, est restée publique. Supprimez-la dans ses réglages de paquet.

## Interrupteur et garde-fou

- Le job `publish` de `.github/workflows/backend.yml` ne s'exécute que sur `main`, après la vérification, et seulement si la **variable de dépôt** `PUBLISH_IMAGES` vaut `true`. Absente ou différente : job ignoré, CI verte.
- À chaque exécution, il publie d'abord l'image témoin `publish-check` et vérifie qu'un lecteur anonyme est refusé (401, 403 ou 404). Sinon, il s'arrête **avant** toute image de service. Il vérifie ensuite chaque image publiée de la même façon et en compte 11.

## Activer la publication privée

1. **Créer les paquets privés depuis votre poste.** Avec un jeton personnel (`write:packages`) :

   ```sh
   docker login ghcr.io -u <votre-compte>
   python scripts/create-private-packages.py --dry-run   # ce qu'un lecteur anonyme voit aujourd'hui
   python scripts/create-private-packages.py
   docker logout ghcr.io
   ```

   Le script pousse une image d'une ligne dans chacun des 12 paquets (`publish-check` et les 11 services), **sans** le label du dépôt, puis vérifie après chaque envoi qu'un lecteur anonyme est refusé. Il s'arrête au premier paquet lisible.

2. **Donner au dépôt l'accès en écriture**, pour chacun des 12 paquets : page du paquet → *Package settings* → *Manage Actions access* → *Add repository* → `youscout`, rôle **Write**. Sans cet accès, `GITHUB_TOKEN` ne peut pas publier dans un paquet créé ailleurs.

3. **Vérifier la visibilité** : chaque paquet doit afficher **Private** (*Package settings* → *Danger Zone*). Ne pas cliquer sur *Change visibility*.

4. **Activer** : *Settings* → *Secrets and variables* → *Actions* → onglet *Variables* → *New repository variable* : `PUBLISH_IMAGES` = `true`.

5. **Contrôler la première publication** : après le prochain push backend sur `main`, le résumé du job `publish` liste les 11 images et leurs empreintes ; l'annotation indique « 11 images published and private ».

Pour désactiver : supprimer la variable ou lui donner une autre valeur.

## Ce que contiennent les images

Le JRE, le jar du service et, pour le worker, FFmpeg. `.dockerignore` exclut `.env`, `.aws`, l'état Terraform, `apps` et les dossiers `target`. Aucun secret n'est intégré : ils sont fournis à l'exécution.
