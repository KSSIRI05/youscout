"""Declared load on the local stack: API latency (p95) and real-time chat delivery, without any extra dependency.

It creates accounts, messages and feed entries, so it runs only on a disposable Compose project (docs/SAUVEGARDE.md).
Client and servers share one machine: the figures compare versions on that machine, they do not predict production.
"""
import argparse
import http.client
import importlib.util
import json
import os
import random
import re
import secrets
import socket
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from keycloak_admin import KeycloakAdmin, ROOT

PROJECT = os.environ.get("COMPOSE_PROJECT_NAME", "")
if not re.fullmatch(r"youscout-disposable[a-z0-9-]*", PROJECT):
    raise SystemExit("Refused: set COMPOSE_PROJECT_NAME to a disposable project (youscout-disposable...).")


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


accounts, backup, chat = load("smoke_accounts", "smoke-accounts.py"), load("backup", "backup.py"), load("chat_smoke", "chat_smoke.py")
# Sous Windows, localhost essaie IPv6 pendant 2 s avant IPv4 : ce délai du client fausserait les mesures.
resolve = socket.getaddrinfo
socket.getaddrinfo = lambda host, port, family=0, *rest, **named: resolve(host, port, socket.AF_INET, *rest, **named)


def percentile(values, share):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))]


def compose(*args, stdin=None):
    result = subprocess.run([*backup.COMPOSE, *args], cwd=ROOT, input=stdin, text=True, encoding="utf-8", capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(result.stderr[-300:])
    return result.stdout


def seed_feed(owner, count):
    lines = []
    for _ in range(count):
        video, at = str(uuid.uuid4()), datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        lines.append(video + "\t" + json.dumps({"eventId": str(uuid.uuid4()), "eventType": "VideoPublished", "eventVersion": 2, "occurredAt": at,
            "producer": "video-service", "data": {"videoId": video, "ownerSubject": owner, "title": "Clip", "publishedAt": at, "skills": [], "hashtags": []}}))
    compose("exec", "-T", "kafka", "/opt/kafka/bin/kafka-console-producer.sh", "--bootstrap-server", "kafka:9092", "--topic", "video.published.v2",
            "--property", "parse.key=true", "--property", "key.separator=\t", stdin="\n".join(lines) + "\n")


def api_load(people, users, seconds):
    results, lock, end = [], threading.Lock(), time.monotonic() + seconds

    def user(number):
        rng, mine = random.Random(number), []
        token, _ = people[number % len(people)]
        connection = http.client.HTTPConnection("localhost", 8080, timeout=15)
        while time.monotonic() < end:
            peer = rng.choice([s for t, s in people if t != token])
            name, method, path, body = rng.choices([
                ("feed", "GET", f"/v1/feed?offset={rng.choice((0, 20, 40))}", None), ("profile", "GET", f"/v1/users/{peer}", None),
                ("likes", "GET", f"/v1/social/videos/{uuid.uuid4()}/likes", None), ("comments", "GET", f"/v1/social/videos/{uuid.uuid4()}/comments", None),
                ("skills", "GET", "/v1/skills", None), ("notifications", "GET", "/v1/notifications", None),
                ("message", "POST", f"/v1/conversations/{peer}/messages", {"clientMessageId": uuid.uuid4().hex, "body": "Bonjour"})],
                weights=(35, 15, 15, 10, 5, 10, 10))[0]
            started = time.perf_counter()
            try:
                connection.request(method, path, json.dumps(body) if body else None,
                                   {"Authorization": "Bearer " + token, **({"Content-Type": "application/json"} if body else {})})
                response = connection.getresponse()
                response.read()
                status = response.status
            except (OSError, http.client.HTTPException):
                status = 0
                connection.close()
            mine.append((name, (time.perf_counter() - started) * 1000, status))
            time.sleep(rng.uniform(0.1, 0.5))
        connection.close()
        with lock:
            results.extend(mine)

    threads = [threading.Thread(target=user, args=(n,)) for n in range(users)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def chat_delivery(sender, receiver, count):
    """Délai entre l'envoi REST et la réception WebSocket par le destinataire connecté."""
    (token, _), (other, other_subject) = sender, receiver
    inbox = chat.Socket()
    try:
        kind, ready = chat.authenticate(inbox, other)
        assert kind == "text" and ready["type"] == "ready", ready
        delays = []
        for _ in range(count):
            marker = uuid.uuid4().hex
            started = time.perf_counter()
            status, _body = accounts.call("POST", f"/v1/conversations/{other_subject}/messages", token, {"clientMessageId": marker, "body": marker})
            assert status == 201, status
            while True:
                kind, frame = inbox.receive()
                assert kind == "text", f"Chat closed the WebSocket ({frame})"
                if marker in json.dumps(frame):
                    break
            delays.append((time.perf_counter() - started) * 1000)
        return delays
    finally:
        inbox.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--users", type=int, default=50)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--accounts", type=int, default=20)
    options = parser.parse_args()
    running = json.loads("[" + ",".join(compose("ps", "--format", "json").splitlines()) + "]")
    assert running and {c["Project"] for c in running} == {PROJECT}, "The running containers do not belong to the disposable project"
    keycloak, password, suffix = KeycloakAdmin(), "Aa1!" + secrets.token_urlsafe(24), secrets.token_hex(4)
    names = [f"load-{n}-{suffix}" for n in range(options.accounts)]
    ids = [accounts.create_user(keycloak, name, password) for name in names]

    def login():
        people = [(accounts.login(name, password)["access_token"], subject) for name, subject in zip(names, ids)]
        assert all(accounts.call("GET", "/v1/users/me", token)[0] == 200 for token, _ in people)
        return people

    people = login()
    seed_feed(ids[0], 200)
    accounts.wait_for(lambda: len((accounts.call("GET", "/v1/feed?offset=40", people[0][0])[1] or {"items": []})["items"]) == 20, "feed not seeded", 120)
    api_load(people, 10, 15)  # Échauffement de la JVM, non mesuré.
    people = login()
    started = time.monotonic()
    results = api_load(people, options.users, options.seconds)
    elapsed = time.monotonic() - started
    errors = [r for r in results if not 200 <= r[2] < 300]
    print(f"API: {options.users} users, {options.accounts} accounts, {options.seconds} s, think time 0.1-0.5 s")
    print(f"{len(results)} requests, {len(results) / elapsed:.0f}/s, {len(errors)} errors {sorted({(r[0], r[2]) for r in errors})}")
    for name in [*sorted({r[0] for r in results}), "ALL"]:
        times = [r[1] for r in results if name in (r[0], "ALL")]
        print(f"{name:14} n={len(times):6} p50={percentile(times, .5):6.0f} p95={percentile(times, .95):6.0f} p99={percentile(times, .99):6.0f} max={max(times):6.0f} ms")
    people = login()  # Jetons neufs : ils expirent après 5 minutes.
    delays = chat_delivery(people[0], people[1], 100)
    print(f"chat delivery  n={len(delays):6} p50={percentile(delays, .5):6.0f} p95={percentile(delays, .95):6.0f} max={max(delays):6.0f} ms")


if __name__ == "__main__":
    main()
