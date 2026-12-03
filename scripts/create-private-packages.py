"""Create the GitHub Container Registry packages of YouScout as PRIVATE, before CI publishes into them.

Run it yourself once, after `docker login ghcr.io` with your own token (scope write:packages). It never reads or
prints that token. For each package it pushes a one-line placeholder image, WITHOUT the repository label: a package
pushed from a public repository's workflow inherits its public visibility, which can never be undone. After each push it
checks, as an anonymous reader, that the package is refused, and stops at the first one that is readable.
Then follow docs/PUBLICATION.md: give the repository write access to each package and set PUBLISH_IMAGES=true.
"""
import argparse
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PACKAGES = ["publish-check", "gateway", "user", "skill", "video", "feed", "social", "rating", "chat", "notification", "analytics", "media-worker"]
TAG = "private-placeholder"


def anonymous(repository, package):
    """Code HTTP d'un lecteur anonyme : 401, 403 ou 404 signifient que le paquet n'est pas public."""
    try:
        with urllib.request.urlopen(f"https://ghcr.io/token?scope=repository:{repository}/{package}:pull", timeout=20) as response:
            token = json.load(response).get("token", "")
    except urllib.error.HTTPError as refused:
        return refused.code  # Paquet privé ou absent : même le jeton anonyme est refusé.
    # La liste des tags répond pour tout paquet public, quels que soient ses tags.
    request = urllib.request.Request(f"https://ghcr.io/v2/{repository}/{package}/tags/list", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--owner", default="kssiri05", help="GitHub account that owns the packages (lowercase)")
    parser.add_argument("--dry-run", action="store_true", help="Only report what anonymous readers see today")
    options = parser.parse_args()
    repository = f"{options.owner.lower()}/youscout"
    if options.dry_run:
        for package in PACKAGES:
            print(f"{package}: anonymous read {anonymous(repository, package)}")
        return
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "placeholder.txt").write_text("YouScout private package placeholder\n", encoding="utf-8")
        Path(directory, "Dockerfile").write_text("FROM scratch\nCOPY placeholder.txt /\n", encoding="utf-8")
        for package in PACKAGES:
            if anonymous(repository, package) == 200:
                sys.exit(f"{package} is already public; it cannot be made private. Delete it in its package settings, then rerun.")
            image = f"ghcr.io/{repository}/{package}:{TAG}"
            subprocess.run(["docker", "build", "-q", "-t", image, directory], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["docker", "push", "-q", image], check=True, stdout=subprocess.DEVNULL)
            time.sleep(5)
            code = anonymous(repository, package)
            if code not in (401, 403, 404):
                sys.exit(f"STOP: {package} answered {code} to an anonymous reader. Do not continue; check its package settings.")
            print(f"{package}: created, anonymous read refused ({code})", flush=True)
    print("All packages exist and are private. Next steps: docs/PUBLICATION.md.")


if __name__ == "__main__":
    main()
