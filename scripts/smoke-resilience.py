"""Authorization, duplicates, late events, outages (Kafka, Redis, PostgreSQL), lost Redis and full restore.

DESTRUCTIVE: it stops services, empties Redis and, with --restore, deletes every volume of its Compose project. It
therefore runs only when COMPOSE_PROJECT_NAME starts with "youscout-disposable", never on the development stack, and
checks that the running containers belong to that project. See docs/SAUVEGARDE.md.
"""
import argparse
import importlib.util
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from keycloak_admin import KeycloakAdmin, ROOT

PROJECT = os.environ.get("COMPOSE_PROJECT_NAME", "")
if not re.fullmatch(r"youscout-disposable[a-z0-9-]*", PROJECT):
    raise SystemExit("Refused: set COMPOSE_PROJECT_NAME to a disposable project (youscout-disposable...). See docs/SAUVEGARDE.md.")


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


accounts = load("smoke_accounts", "smoke-accounts.py")
backup = load("backup", "backup.py")
COMPOSE, REALM = backup.COMPOSE, accounts.REALM
KAFKA = "/opt/kafka/bin/"


def compose(*args, stdin=None, timeout=300, check=True):
    result = subprocess.run([*COMPOSE, *args], cwd=ROOT, input=stdin, text=True, encoding="utf-8", capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"Compose command failed: {' '.join(args[:3])}: {result.stderr[-300:]}")
    return result.stdout.strip()


def call(method, path, token, body=None):
    """Comme accounts.call, mais une connexion refusée ou expirée vaut 0 au lieu d'arrêter le script."""
    try:
        return accounts.call(method, path, token, body)
    except (OSError, urllib.error.URLError):
        return 0, None


def gateway_up():
    try:
        with urllib.request.urlopen(accounts.API + "/actuator/health", timeout=10) as response:
            return response.status == 200
    except OSError:
        return False


def until(predicate, message, timeout=90):
    accounts.wait_for(predicate, message, timeout)


def ok(text):
    print(f"PASS: {text}", flush=True)


def sql(service, statement):
    database = backup.POSTGRES[service]
    return compose("exec", "-T", service, "psql", "-U", database, "-d", database, "-At", "-v", "ON_ERROR_STOP=1", stdin=statement)


def produce(topic, key, event):
    compose("exec", "-T", "kafka", KAFKA + "kafka-console-producer.sh", "--bootstrap-server", "kafka:9092", "--topic", topic,
            "--property", "parse.key=true", "--property", "key.separator=\t", stdin=f"{key}\t{json.dumps(event)}\n")


def envelope(kind, version, producer, at, data):
    return {"eventId": str(uuid.uuid4()), "eventType": kind, "eventVersion": version, "occurredAt": at, "producer": producer, "data": data}


def published(video, owner):
    at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return envelope("VideoPublished", 2, "video-service", at, {"videoId": video, "ownerSubject": owner, "title": "Clip", "publishedAt": at,
                                                             "skills": [], "hashtags": []})


def deleted(video, owner):
    at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return envelope("VideoDeleted", 1, "video-service", at, {"videoId": video, "ownerSubject": owner, "deletedAt": at, "wasPublished": True})


def feed_count(token, video):
    status, page = call("GET", "/v1/feed?offset=0", token)
    return sum(item["videoId"] == video for item in page["items"]) if status == 200 else None


def feed_ready(token):
    return call("GET", "/v1/feed?offset=0", token)[0] == 200


def healthy(*services):
    compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "180", *services)


def contract_routes():
    """Toutes les routes des contrats OpenAPI : (méthode, chemin avec des identifiants factices)."""
    routes = set()
    for file in sorted((ROOT / "contracts/openapi").iterdir()):
        text = file.read_text(encoding="utf-8")
        if file.suffix == ".json":
            found = [(method, path) for path, item in json.loads(text)["paths"].items() for method in item]
        else:
            found, path = [], None
            for line in text.splitlines():
                if re.match(r"  /\S+:\s*$", line):
                    path = line.strip()[:-1]
                elif path and (method := re.match(r"    (get|post|put|patch|delete):", line)):
                    found.append((method[1], path))
                elif re.match(r"\S", line):
                    path = None
        routes |= {(method.upper(), re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)) for method, path in found
                   if method in ("get", "post", "put", "patch", "delete") and path.startswith("/v1/")}
    return sorted(routes)


def authorization(player):
    routes = contract_routes()
    assert len(routes) > 50, f"Only {len(routes)} contract routes found"
    exposed = [(m, p) for m, p in routes if call(m, p, "invalid", {} if m != "GET" else None)[0] != 401]
    assert not exposed, f"Routes reachable with an invalid token: {exposed}"
    admin = [(m, p) for m, p in routes if "/admin" in p or p.startswith("/v1/analytics")]
    allowed = [(m, p) for m, p in admin if call(m, p, player, {} if m != "GET" else None)[0] != 403]
    assert len(admin) > 15 and not allowed, f"Admin routes open to a player: {allowed}"
    ok(f"all {len(routes)} contract routes refuse an invalid token (401) and all {len(admin)} admin routes refuse a player (403).")


def duplicates_and_late_events(player):
    video, owner = str(uuid.uuid4()), str(uuid.uuid4())
    event = published(video, owner)
    for _ in range(3):
        produce("video.published.v2", video, event)
    until(lambda: feed_count(player, video) == 1, "publication in the feed")
    late = str(uuid.uuid4())
    produce("video.deleted.v1", late, deleted(late, owner))
    until(lambda: sql("feed-db", f"SELECT count(*) FROM feed_deleted_videos WHERE video_id = '{late}';") == "1", "early deletion recorded")
    produce("video.published.v2", late, published(late, owner))
    until(lambda: sql("feed-db", f"SELECT count(*) FROM feed_event_inbox WHERE video_id = '{late}';") == "1", "late publication consumed")
    assert sql("feed-db", f"SELECT count(*) FROM feed_entries WHERE video_id = '{late}';") == "0"
    assert sql("feed-db", f"SELECT count(*) FROM feed_entries WHERE video_id = '{video}';") == "1"
    produce("video.published.v2", "not-a-video", {"eventType": "VideoPublished"})
    until(lambda: int(sql("feed-db", "SELECT count(*) FROM feed_rejected_messages;")) >= 1, "unreadable event quarantined")
    after = str(uuid.uuid4())
    produce("video.published.v2", after, published(after, owner))
    until(lambda: feed_count(player, after) == 1, "consumption continues after a bad message")
    ok("three deliveries give one entry, a deletion read first wins, and an unreadable event does not stop consumption.")


def kafka_outage(tokens, ids):
    compose("stop", "kafka")
    try:
        assert call("PUT", f"/v1/users/{ids['alice']}/follow", tokens["bob"])[0] == 200, "Follow refused while Kafka is down"
        assert call("POST", f"/v1/conversations/{ids['alice']}/messages", tokens["bob"],
                    {"clientMessageId": "resilience-kafka", "body": "Salut"})[0] == 201, "Message refused while Kafka is down"
        assert call("GET", "/v1/users/me", tokens["alice"])[0] == 200
    finally:
        healthy("kafka")
    until(lambda: sorted(n["type"] for n in call("GET", "/v1/notifications", tokens["alice"])[1] or []) == ["FOLLOWED", "MESSAGE"],
          "events written during the outage were not delivered", 180)
    time.sleep(5)
    assert [n["occurrences"] for n in call("GET", "/v1/notifications", tokens["alice"])[1]] == [1, 1], "Event delivered twice"
    until(lambda: feed_ready(tokens["bob"]), "Feed recovered after Kafka", 120)
    ok("with Kafka down, follows and messages are accepted; after its return each event is delivered once.")


def redis_outage(tokens):
    compose("stop", "feed-redis")
    try:
        status = call("GET", "/v1/feed?offset=0", tokens["bob"])[0]
        assert status == 503, f"Feed must fail closed without Redis (HTTP {status})"
        assert call("GET", "/v1/users/me", tokens["bob"])[0] == 200, "Redis outage reached User"
    finally:
        healthy("feed-redis")
    until(lambda: feed_ready(tokens["bob"]), "Feed recovered after Redis", 120)
    compose("stop", "chat-redis")
    try:
        assert call("POST", "/v1/conversations/" + subject(tokens["alice"]) + "/messages", tokens["bob"],
                    {"clientMessageId": "resilience-redis", "body": "Encore"})[0] == 201, "Message refused without Chat's Redis"
    finally:
        healthy("chat-redis")
    ok("without Redis, Feed answers 503 and recovers by itself; Chat still stores messages.")


def subject(token):
    return call("GET", "/v1/users/me", token)[1]["subject"]


def redis_lost(tokens, ids):
    relations = lambda: call("GET", "/v1/feed?offset=0&following=true", tokens["bob"])  # noqa: E731
    video = str(uuid.uuid4())
    produce("video.published.v2", video, published(video, ids["alice"]))
    until(lambda: feed_count(tokens["bob"], video) == 1, "followed publication visible")
    assert call("PUT", f"/v1/users/{ids['bob']}/block", tokens["carol"])[0] == 200
    hidden = str(uuid.uuid4())
    produce("video.published.v2", hidden, published(hidden, ids["carol"]))
    until(lambda: sql("feed-db", f"SELECT count(*) FROM feed_entries WHERE video_id = '{hidden}';") == "1", "blocked author's publication stored")
    until(lambda: feed_count(tokens["bob"], hidden) == 0, "blocked author hidden")
    notified = len(call("GET", "/v1/notifications", tokens["alice"])[1])

    compose("exec", "-T", "feed-redis", "redis-cli", "FLUSHALL")
    until(lambda: call("GET", "/v1/feed?offset=0", tokens["bob"])[0] == 503, "Feed must not serve an empty projection")
    time.sleep(20)
    assert call("GET", "/v1/feed?offset=0", tokens["bob"])[0] == 503, "Feed served without its relations"
    status, snapshot = call("POST", "/v1/users/admin/relationship-snapshot", tokens["moderator"])
    assert status == 202 and snapshot["events"] >= 3
    until(lambda: feed_ready(tokens["bob"]), "Feed rebuilt from the snapshot", 120)
    assert feed_count(tokens["bob"], hidden) == 0, "A block was lost with Redis"
    assert [i["videoId"] for i in relations()[1]["items"]] == [video], "A follow was lost with Redis"
    time.sleep(5)
    assert len(call("GET", "/v1/notifications", tokens["alice"])[1]) == notified, "The snapshot announced old follows again"
    assert call("DELETE", f"/v1/users/{ids['bob']}/block", tokens["carol"])[0] == 200
    ok("after losing Redis, Feed stays closed until User's snapshot restores follows and blocks, without new notifications.")


def database_outage(tokens):
    paths = {"user-db": "/v1/users/me", "skill-db": "/v1/skills", "social-db": f"/v1/social/videos/{uuid.uuid4()}/likes",
             "rating-db": f"/v1/ratings/videos/{uuid.uuid4()}"}
    for database, path in paths.items():
        compose("stop", database)
        try:
            status = call("GET", path, tokens["bob"])[0]
            assert status == 503, f"{path} without {database}: HTTP {status} instead of 503"
            others = {p: call("GET", p, tokens["bob"])[0] for d, p in paths.items() if d != database}
            assert set(others.values()) == {200} and feed_ready(tokens["bob"]), f"{database} outage reached other reads: {others}"
        finally:
            healthy(database)
        until(lambda: call("GET", path, tokens["bob"])[0] == 200, f"{path} recovered", 120)
    ok("with User's, Skill's, Social's or Rating's database stopped, that service alone answers 503, then recovers.")


def state(tokens, ids):
    return {"profile": call("GET", "/v1/users/me", tokens["bob"])[1], "following": call("GET", "/v1/users/me/following", tokens["bob"])[1],
            "messages": sorted(m["body"] for m in call("GET", f"/v1/conversations/{ids['alice']}/messages", tokens["bob"])[1]["messages"]),
            "notifications": sorted((n["type"], n["occurrences"]) for n in call("GET", "/v1/notifications", tokens["alice"])[1]),
            "skills": sorted(s["name"] for s in call("GET", "/v1/skills?limit=100", tokens["bob"])[1]["items"]),
            "feed": sorted(i["videoId"] for i in call("GET", "/v1/feed?offset=0", tokens["bob"])[1]["items"])}


def restore(names, password, tokens, ids):
    before = state(tokens, ids)
    assert before["following"] and before["messages"] and before["notifications"] and before["feed"] and before["skills"]
    with tempfile.TemporaryDirectory(prefix="youscout-backup-") as directory:
        backup.create(directory, 0)
        until(lambda: call("GET", "/v1/users/me", tokens["bob"])[0] == 200, "Gateway back after the backup", 120)
        saved = next(p for p in backup.Path(directory).iterdir())
        try:
            backup.restore(saved)
            raise AssertionError("Restore accepted on databases that contain data")
        except SystemExit as refused:
            assert "not empty" in str(refused)
        damaged = saved / "user-db.dump"
        original = damaged.read_bytes()
        damaged.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        try:
            backup.restore(saved)
            raise AssertionError("Restore accepted a damaged dump")
        except SystemExit as refused:
            assert "checksum" in str(refused)
        damaged.write_bytes(original)
        ok("a restore is refused on existing data and on a damaged dump.")

        compose("down", "-v", "--remove-orphans")
        compose("up", "-d", "--wait", "--wait-timeout", "180", *backup.POSTGRES, *backup.MONGO)
        compose("up", "video-mongo-init", "chat-mongo-init")
        backup.restore(saved)
        # Feed reste non prêt tant que son état n'est pas republié : ne pas attendre toute la pile ici.
        compose("up", "-d", "--no-build", timeout=600)
    until(gateway_up, "Gateway after the restore", 300)
    time.sleep(5)
    admin = accounts.login(names["moderator"], password)
    assert admin, "The restored Keycloak refused a saved account"
    until(lambda: call("GET", "/v1/users/me", admin["access_token"])[0] == 200, "User after the restore", 180)
    assert call("POST", "/v1/users/admin/relationship-snapshot", admin["access_token"])[0] == 202
    again = {key: accounts.login(name, password)["access_token"] for key, name in names.items()}
    until(lambda: feed_ready(again["bob"]), "Feed ready after the restore", 180)
    after = state(again, ids)
    assert after == before, {key: (before[key], after[key]) for key in before if before[key] != after[key]}
    assert call("POST", f"/v1/conversations/{ids['alice']}/messages", again["bob"], {"clientMessageId": "after-restore", "body": "Repris"})[0] == 201
    until(lambda: max(n["occurrences"] for n in call("GET", "/v1/notifications", again["alice"])[1] if n["type"] == "MESSAGE")
          == max(c for t, c in before["notifications"] if t == "MESSAGE") + 1, "events flow after the restore", 120)
    ok("after deleting every volume, accounts, profiles, follows, messages, notifications, catalogue and feed are restored and events flow.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--restore", action="store_true", help="Also delete every volume of this disposable project and restore a backup")
    options = parser.parse_args()
    running = json.loads("[" + ",".join(compose("ps", "--format", "json").splitlines()) + "]")
    assert running and {c["Project"] for c in running} == {PROJECT}, "The running containers do not belong to the disposable project"
    keycloak, password = KeycloakAdmin(), "Aa1!" + secrets.token_urlsafe(24)
    suffix = secrets.token_hex(4)
    names = {key: f"resilience-{key}-{suffix}" for key in ("alice", "bob", "carol", "moderator")}
    ids = {key: accounts.create_user(keycloak, name, password, "admin" if key == "moderator" else None) for key, name in names.items()}

    def login():
        tokens = {key: accounts.login(name, password)["access_token"] for key, name in names.items()}
        # Juste après la recréation d'un service, la Gateway garde brièvement des connexions vers l'ancien conteneur.
        until(lambda: all(call("GET", "/v1/users/me", token)[0] == 200 for token in tokens.values()), "profiles readable through the Gateway")
        return tokens

    # Chaque étape reprend des jetons neufs : une panne peut durer plus que leur durée de vie.
    authorization(login()["bob"])
    duplicates_and_late_events(login()["bob"])
    kafka_outage(login(), ids)
    redis_outage(login())
    redis_lost(login(), ids)
    database_outage(login())
    if options.restore:
        restore(names, password, login(), ids)
    print("RESILIENCE COMPLETE. The disposable project keeps its test data until: docker compose ... down -v", flush=True)


if __name__ == "__main__":
    main()
