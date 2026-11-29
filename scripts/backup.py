"""Back up and restore every PostgreSQL and MongoDB database of the local stack.

create   Writes one dump per database and a manifest with checksums. The Gateway is stopped meanwhile, so no user
         request changes data between two dumps; it is restarted afterwards. --keep N then removes the oldest backups.
restore  Verifies every checksum, then loads the dumps. Refused unless every target database is EMPTY: it never
         replaces existing data. Start only the databases first (see docs/SAUVEGARDE.md).

Not included: S3 objects, Kafka records, Redis (rebuilt by POST /v1/users/admin/relationship-snapshot) and the .env
file, whose secrets must be kept separately: without NOTIFICATION_DEVICE_KEY the device tokens are unreadable.
Dumps contain personal data: keep them encrypted and outside the repository.
"""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "infra/compose/compose.yml"), "-f", str(ROOT / "infra/compose/compose.kafka.yml"),
           "-f", str(ROOT / "infra/compose/compose.worker.yml"), "--profile", "video", "--profile", "worker", "--profile", "feed"]
POSTGRES = {"keycloak-db": "keycloak", "user-db": "youscout_user", "skill-db": "youscout_skill", "social-db": "youscout_social",
            "rating-db": "youscout_rating", "feed-db": "youscout_feed", "notification-db": "youscout_notification",
            "analytics-db": "youscout_analytics", "worker-db": "youscout_media_worker"}
MONGO = {"video-mongo": "youscout_video", "chat-mongo": "youscout_chat"}
NAME = re.compile(r"\d{8}T\d{6}Z")


def run(*args, stdin=None, stdout=subprocess.PIPE):
    result = subprocess.run([*COMPOSE, *args], cwd=ROOT, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, timeout=600)
    if result.returncode:
        raise RuntimeError(f"Command failed: {' '.join(args[:4])}: {result.stderr.decode(errors='replace').strip()[-300:]}")
    return result.stdout.decode(errors="replace").strip() if result.stdout else ""


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def outside_repository(directory):
    path = Path(directory).resolve()
    if path == ROOT or ROOT in path.parents:
        raise SystemExit("Refused: backups contain personal data and must stay outside the repository.")
    return path


def create(directory, keep):
    destination = outside_repository(directory)
    target = destination / datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    partial = destination / (target.name + ".partial")
    partial.mkdir(parents=True)
    run("stop", "gateway")
    try:
        files = {}
        for service, database in POSTGRES.items():
            files[service] = partial / f"{service}.dump"
            with files[service].open("wb") as output:
                run("exec", "-T", service, "pg_dump", "-U", database, "-d", database, "-Fc", stdout=output)
        for service, database in MONGO.items():
            files[service] = partial / f"{service}.archive.gz"
            with files[service].open("wb") as output:
                run("exec", "-T", service, "mongodump", "--quiet", "--db", database, "--archive", "--gzip", stdout=output)
    finally:
        run("start", "gateway")
    manifest = {"createdAt": target.name, "files": {service: {"file": path.name, "sha256": sha256(path)} for service, path in files.items()}}
    (partial / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    partial.rename(target)
    print(f"Backup written: {target} ({len(files)} databases)")
    if keep:
        # Seuls les dossiers horodatés portant un manifeste sont des sauvegardes ; rien d'autre n'est supprimé.
        backups = sorted(p for p in destination.iterdir() if p.is_dir() and NAME.fullmatch(p.name) and (p / "manifest.json").is_file())
        for old in backups[:-keep]:
            shutil.rmtree(old)
            print(f"Expired backup removed: {old.name}")


def occupied():
    """Bases cibles qui contiennent déjà des tables ou des collections."""
    found = []
    for service, database in POSTGRES.items():
        if run("exec", "-T", service, "psql", "-U", database, "-d", database, "-At", "-c",
               "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')") != "0":
            found.append(service)
    for service, database in MONGO.items():
        if run("exec", "-T", service, "mongosh", "--quiet", database, "--eval", "print(db.getCollectionNames().length)") != "0":
            found.append(service)
    return found


def restore(directory):
    source = Path(directory).resolve()
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))["files"]
    if set(manifest) != {*POSTGRES, *MONGO}:
        raise SystemExit("Refused: the manifest does not list exactly the expected databases.")
    for service, entry in manifest.items():
        if Path(entry["file"]).name != entry["file"] or sha256(source / entry["file"]) != entry["sha256"]:
            raise SystemExit(f"Refused: {service} does not match its checksum.")
    taken = occupied()
    if taken:
        raise SystemExit("Refused: these databases are not empty: " + ", ".join(taken))
    for service, database in POSTGRES.items():
        with (source / manifest[service]["file"]).open("rb") as dump:
            run("exec", "-T", service, "pg_restore", "-U", database, "-d", database, "--no-owner", "--exit-on-error", "--single-transaction", stdin=dump)
    for service, database in MONGO.items():
        with (source / manifest[service]["file"]).open("rb") as dump:
            run("exec", "-T", service, "mongorestore", "--quiet", "--nsInclude", database + ".*", "--archive", "--gzip", stdin=dump)
    print(f"Restored {len(manifest)} databases from {source.name}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("create")
    new.add_argument("directory")
    new.add_argument("--keep", type=int, default=0, help="Keep only the N most recent backups (0 keeps all)")
    commands.add_parser("restore").add_argument("directory")
    options = parser.parse_args()
    if options.command == "create":
        if options.keep < 0:
            parser.error("--keep must be positive")
        create(options.directory, options.keep)
    else:
        restore(options.directory)


if __name__ == "__main__":
    main()
