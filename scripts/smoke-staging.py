"""Check the Helm release on the local kind cluster: main flows, pod loss, rolling restart, failed upgrade, rollback, isolation.

Runs only against the context "kind-youscout-staging" (see docs/STAGING.md). It deletes pods, never volumes. Needs kubectl,
helm (or HELM=path), KUBECONFIG and the .env whose values are in the cluster secret. Temporary accounts stay in staging.
"""
import http.client
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
from keycloak_admin import KeycloakAdmin, ROOT

resolve = socket.getaddrinfo  # Windows : évite 2 s d'essai IPv6 sur localhost.
socket.getaddrinfo = lambda host, port, family=0, *rest, **named: resolve(host, port, socket.AF_INET, *rest, **named)


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


accounts, chat = load("smoke_accounts", "smoke-accounts.py"), load("chat_smoke", "chat_smoke.py")
NAMESPACE, RELEASE, CONTEXT = "youscout-staging", "youscout", "kind-youscout-staging"
HELM, CHART = os.environ.get("HELM", "helm"), str(ROOT / "infra/helm/youscout")


def run(*args, check=True, timeout=600):
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(args[:6])}: {result.stderr[-400:]}")
    return result


def kubectl(*args, **options):
    return run("kubectl", "--context", CONTEXT, "-n", NAMESPACE, *args, **options)


def helm(*args, **options):
    return run(HELM, "--kube-context", CONTEXT, "-n", NAMESPACE, *args, **options)


def upgrade(*settings, **options):
    return helm("upgrade", RELEASE, CHART, "--reuse-values", "--wait", "--timeout", "300s",
                *[part for value in settings for part in ("--set", value)], **options)


def call(method, path, token, body=None):
    try:
        return accounts.call(method, path, token, body)
    except (OSError, urllib.error.URLError, http.client.HTTPException):
        return 0, None


def until(predicate, message, timeout=180):
    accounts.wait_for(predicate, message, timeout)


def ok(text):
    print(f"PASS: {text}", flush=True)


def revision():
    return int(json.loads(helm("list", "-o", "json").stdout)[0]["revision"])


def ready(name):
    kubectl("rollout", "status", name, "--timeout=300s")


class Traffic:
    """Lectures continues ; note chaque réponse qui n'est pas un 200."""

    def __init__(self, token, *paths):
        self.token, self.paths, self.failures, self.count, self.stop = token, paths, [], 0, threading.Event()
        self.thread = threading.Thread(target=self.loop)

    def loop(self):
        while not self.stop.is_set():
            for path in self.paths:
                status = call("GET", path, self.token)[0]
                self.count += 1
                if status != 200:
                    self.failures.append((path, status))
            time.sleep(0.05)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()


def flows(tokens, ids):
    alice, bob, admin = tokens["alice"], tokens["bob"], tokens["admin"]
    assert call("GET", "/v1/users/me", "invalid")[0] == 401 and call("GET", "/v1/users/admin/accounts/stats", bob)[0] == 403
    until(lambda: call("GET", "/v1/feed?offset=0", bob)[0] == 200, "feed ready")
    assert len(call("GET", "/v1/skills", bob)[1]["items"]) >= 5
    assert call("PUT", f"/v1/users/{ids['alice']}/follow", bob)[0] == 200
    inbox = chat.Socket()
    try:
        assert chat.authenticate(inbox, alice)[1]["type"] == "ready"
        assert call("POST", f"/v1/conversations/{ids['alice']}/messages", bob, {"clientMessageId": "staging", "body": "Salut"})[0] == 201
        assert "Salut" in json.dumps(inbox.receive()[1])
    finally:
        inbox.close()
    until(lambda: sorted(n["type"] for n in call("GET", "/v1/notifications", alice)[1]) == ["FOLLOWED", "MESSAGE"], "notifications")
    until(lambda: call("GET", "/v1/analytics/activity?days=1", admin)[1]["days"][-1]["messages"] >= 1, "analytics")
    for path in ("/v1/users/admin/accounts/stats", "/v1/videos/admin/stats", "/v1/social/admin/stats", "/v1/ratings/admin/stats"):
        assert call("GET", path, admin)[0] == 200, path
    ok("login, roles, catalogue, follow, WebSocket message, notifications, analytics and admin totals work through the cluster.")


def isolation():
    # Depuis le pod Social : sa propre base répond, celle de User est refusée par la NetworkPolicy.
    script = "nc -z -w 4 {} 5432 && echo open || echo closed"
    reachable = {db: kubectl("exec", "deploy/social", "-c", "social", "--", "sh", "-c", script.format(db)).stdout.strip() for db in ("social-db", "user-db")}
    assert reachable == {"social-db": "open", "user-db": "closed"}, reachable
    pod = json.loads(kubectl("get", "pods", "-l", "app.kubernetes.io/name=user", "-o", "json").stdout)["items"][0]["spec"]
    container = pod["containers"][0]["securityContext"]
    assert pod["securityContext"]["runAsNonRoot"] and container["readOnlyRootFilesystem"] and container["capabilities"]["drop"] == ["ALL"]
    ok("a service reaches only its own database; pods run non-root, read-only, without capabilities.")


def pod_loss(tokens, ids):
    with Traffic(tokens["bob"], "/v1/skills") as traffic:
        pod = kubectl("get", "pods", "-l", "app.kubernetes.io/name=gateway", "-o", "name").stdout.split()[0]
        kubectl("delete", pod)
        ready("deploy/gateway")
    print(f"INFO: one Gateway pod deleted: {len(traffic.failures)} failures of {traffic.count} reads {sorted(set(traffic.failures))}", flush=True)
    for name in ("chat-mongo-0", "user-db-0", "kafka-0"):
        kubectl("delete", "pod", name)
        ready("sts/" + name[:-2])
    until(lambda: call("GET", "/v1/users/me/following", tokens["bob"])[1] == [ids["alice"]], "profile data after losing its database pod")
    until(lambda: [m["body"] for m in (call("GET", f"/v1/conversations/{ids['alice']}/messages", tokens["bob"])[1] or {"messages": []})["messages"]] == ["Salut"],
          "messages after losing MongoDB's pod")
    until(lambda: call("POST", f"/v1/conversations/{ids['alice']}/messages", tokens["bob"], {"clientMessageId": "after", "body": "Re"})[0] == 201, "message accepted")
    until(lambda: max(n["occurrences"] for n in call("GET", "/v1/notifications", tokens["alice"])[1]) == 2, "event after losing Kafka's pod", 240)
    ok("PostgreSQL, MongoDB and Kafka pods are recreated with their data, and events flow again.")
    return traffic.failures


def rolling(tokens):
    with Traffic(tokens["bob"], "/v1/skills", "/v1/users/me") as traffic:
        for name in ("gateway", "skill", "rating"):
            kubectl("rollout", "restart", "deploy/" + name)
            ready("deploy/" + name)
    assert traffic.count > 20
    print(f"INFO: rolling restart of Gateway, Skill, Rating: {len(traffic.failures)} failures of {traffic.count} reads {sorted(set(traffic.failures))}", flush=True)
    return traffic.failures


def failed_upgrade(tokens):
    before = revision()
    with Traffic(tokens["bob"], "/v1/skills") as traffic:
        result = helm("upgrade", RELEASE, CHART, "--reuse-values", "--rollback-on-failure", "--wait", "--timeout", "60s",
                      "--set", "services.gateway.tag=missing", check=False)
        assert result.returncode != 0, "An upgrade to a missing image succeeded"
        ready("deploy/gateway")
    image = json.loads(kubectl("get", "deploy/gateway", "-o", "json").stdout)["spec"]["template"]["spec"]["containers"][0]["image"]
    assert not image.endswith(":missing") and revision() > before, (image, before)
    assert not traffic.failures, f"Failed upgrade reached users: {traffic.failures[:5]}"
    ok(f"an upgrade to a missing image is rolled back automatically, without a failed read ({traffic.count} reads).")


def manual_rollback(tokens, tag):
    before = revision()
    upgrade("services.skill.tag=" + tag)
    assert json.loads(kubectl("get", "deploy/skill", "-o", "json").stdout)["spec"]["template"]["spec"]["containers"][0]["image"].endswith(":" + tag)
    helm("rollback", RELEASE, str(before), "--wait", "--timeout", "300s")
    image = json.loads(kubectl("get", "deploy/skill", "-o", "json").stdout)["spec"]["template"]["spec"]["containers"][0]["image"]
    assert not image.endswith(":" + tag), image
    until(lambda: len((call("GET", "/v1/skills", tokens["bob"])[1] or {"items": []})["items"]) >= 5, "catalogue after the rollback")
    ok("a versioned upgrade and helm rollback both complete and the data stays readable.")


def skill_sql(statement):
    return kubectl("exec", "skill-db-0", "--", "psql", "-U", "youscout_skill", "-d", "youscout_skill", "-At", "-c", statement).stdout.strip()


def skill_image():
    return json.loads(kubectl("get", "deploy/skill", "-o", "json").stdout)["spec"]["template"]["spec"]["containers"][0]["image"].rsplit(":", 1)[1]


def migrations(tokens, compatible, broken):
    """Images de Skill dont la migration ajoute une colonne (compatible) ou échoue (broken)."""
    names = lambda: sorted(s["name"] for s in (call("GET", "/v1/skills?limit=100", tokens["bob"])[1] or {"items": []})["items"])  # noqa: E731
    tag, history, skills = skill_image(), skill_sql("SELECT max(installed_rank) FROM flyway_schema_history"), names()
    with Traffic(tokens["bob"], "/v1/skills") as traffic:
        result = helm("upgrade", RELEASE, CHART, "--reuse-values", "--rollback-on-failure", "--wait", "--timeout", "120s",
                      "--set", "services.skill.tag=" + broken, check=False)
        assert result.returncode != 0, "An upgrade with a failing migration succeeded"
        ready("deploy/skill")
    assert skill_image() == tag and skill_sql("SELECT max(installed_rank) FROM flyway_schema_history") == history
    assert not traffic.failures and names() == skills, traffic.failures[:3]
    ok(f"a failing migration leaves the schema unchanged and is rolled back without a failed read ({traffic.count} reads).")

    tokens.update(tokens["again"]())
    before = revision()
    with Traffic(tokens["bob"], "/v1/skills") as traffic:
        upgrade("services.skill.tag=" + compatible)
        migrated = skill_sql("SELECT max(installed_rank) FROM flyway_schema_history")
        assert skill_image() == compatible and int(migrated) == int(history) + 1
        helm("rollback", RELEASE, str(before), "--wait", "--timeout", "300s")
        ready("deploy/skill")
    assert skill_image() == tag and skill_sql("SELECT max(installed_rank) FROM flyway_schema_history") == migrated
    assert not traffic.failures and names() == skills, traffic.failures[:3]
    ok(f"the previous version runs on the newer compatible schema after a rollback, without a failed read ({traffic.count} reads).")


def main():
    assert kubectl("get", "namespace", NAMESPACE, "-o", "name").stdout.strip() == f"namespace/{NAMESPACE}"
    tag = os.environ["STAGING_TAG"]  # Autre tag déjà chargé dans kind, pour la mise à jour puis le retour arrière.
    keycloak, password, suffix = KeycloakAdmin(), "Aa1!" + secrets.token_urlsafe(24), secrets.token_hex(4)
    names = {key: f"staging-{key}-{suffix}" for key in ("alice", "bob", "admin")}
    ids = {key: accounts.create_user(keycloak, name, password, "admin" if key == "admin" else None) for key, name in names.items()}

    def login():
        tokens = {key: accounts.login(name, password)["access_token"] for key, name in names.items()}
        until(lambda: all(call("GET", "/v1/users/me", token)[0] == 200 for token in tokens.values()), "profiles readable")
        return tokens

    flows(login(), ids)
    isolation()
    lost = pod_loss(login(), ids)
    rolled = rolling(login())
    failed_upgrade(login())
    manual_rollback(login(), tag)
    if os.environ.get("STAGING_MIGRATION_TAG"):
        migrations({**login(), "again": login}, os.environ["STAGING_MIGRATION_TAG"], os.environ["STAGING_BROKEN_TAG"])
    assert not rolled, "The rolling restart failed requests"
    assert not lost, "Losing one Gateway pod failed requests"
    print("STAGING COMPLETE", flush=True)


if __name__ == "__main__":
    main()
