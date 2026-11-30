"""Real S3 check of the stories that need a published video: U04, U07, U08, U11-U18, A03 and A04.

An owner, a viewer and an admin are temporary Keycloak accounts. The owner publishes a clip with a skill and a
hashtag; the viewer reads the owner's profile, comments, is answered, rates the skill and reports the video and a
comment; the owner deletes an inappropriate comment on their video; the admin sees both reports, removes the
comment and takes the video down, then restores it.

Prerequisites are those of demo-e2e.py: a valid project AWS session and the stack started with the S3 processing
extensions (docs/DEMO.md). No token, password, signed URL or AWS identifier is printed; the video, its S3 objects,
its rows and the temporary accounts are removed at the end, even after a failure, and the removal is checked.
Published outbox rows and Kafka records stay, as for the other scripts.
"""
import importlib.util
import json
import secrets
import time
import urllib.error
import urllib.request
import uuid
from keycloak_admin import KeycloakAdmin, ROOT


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = load("demo_e2e", "demo-e2e.py")
accounts = load("smoke_accounts", "smoke-accounts.py")
http, wait, in_feed, sql, step, ok = demo.http, demo.wait, demo.in_feed, demo.sql, demo.step, demo.ok


def comments(token, video_id):
    status, rows = http("GET", f"/v1/social/videos/{video_id}/comments", token)
    assert status == 200, f"Comments unavailable (HTTP {status})"
    return {row["id"]: row for row in rows}


def open_reports(token, kind):
    status, page = http("GET", f"/v1/social/admin/reports?type={kind}&status=OPEN", token)
    assert status == 200, f"Moderation queue unavailable (HTTP {status})"
    return {item["targetId"]: item for item in page["items"]}


def fetch(url):
    """Code HTTP de S3 pour un lien signé, sans jamais afficher le lien."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=0-99"}), timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def feed_entry(token, video_id):
    status, page = http("GET", "/v1/feed?offset=0", token)
    assert status == 200
    return next((item for item in page["items"] if item["videoId"] == video_id), None)


def leftovers(keycloak, video_id, ids):
    """Données de ce parcours encore présentes après le nettoyage, par emplacement."""
    found = {}
    if video_id:
        by_video = f"WHERE video_id = '{video_id}'"
        for service, database, tables in (
                ("social-db", "youscout_social", ("video_likes", "video_comments", "video_reports")),
                ("rating-db", "youscout_rating", ("skill_ratings",)),
                ("feed-db", "youscout_feed", ("feed_entries", "feed_moderation", "feed_deleted_videos", "feed_event_inbox")),
                ("notification-db", "youscout_notification", ("notifications",)),
                ("worker-db", "youscout_media_worker", ("processing_jobs", "processing_attempts", "video_deletions"))):
            for table in tables:
                found[table] = int(sql(service, database, f"SELECT count(*) FROM {table} {by_video};"))
        found["moderation_decisions"] = int(sql("social-db", "youscout_social",
                                                f"SELECT count(*) FROM moderation_decisions WHERE target_id = '{video_id}';"))
        found["mongo"] = int(demo.mongo(f'print(db.videos.countDocuments({{_id: "{video_id}"}}));'))
        aws_base, bucket = demo.aws_settings()
        for prefix in (f"videos/{video_id}/", f"processed/{video_id}/"):
            found["s3 " + prefix.split("/")[0]] = int(demo.run([*aws_base, "s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix,
                                                               "--query", "length(Contents || `[]`)", "--output", "text"]))
    for name, user_id in ids.items():
        found["profile " + name] = int(sql("user-db", "youscout_user", f"SELECT count(*) FROM user_profiles WHERE subject = '{user_id}';"))
        found["keycloak " + name] = len(keycloak.request("GET", f"{accounts.REALM}/users?search=social-{name}-&max=50")
                                        if name != "moderator" else keycloak.request("GET", f"{accounts.REALM}/users?search=social-admin-&max=50"))
    return {place: count for place, count in found.items() if count}


def main():
    keycloak = KeycloakAdmin()
    password = "Aa1!" + secrets.token_urlsafe(24)
    suffix = secrets.token_hex(4)
    names = {"owner": "social-owner-" + suffix, "viewer": "social-viewer-" + suffix, "moderator": "social-admin-" + suffix}
    ids, tokens, video_id, idempotency = {}, {}, None, str(uuid.uuid4())
    try:
        for key, name in names.items():
            ids[key] = accounts.create_user(keycloak, name, password, "admin" if key == "moderator" else None)
        tokens = {key: accounts.login(name, password)["access_token"] for key, name in names.items()}
        owner, viewer, moderator = tokens["owner"], tokens["viewer"], tokens["moderator"]
        for token in tokens.values():
            assert http("GET", "/v1/users/me", token)[0] == 200
        owner_name = "Social Owner " + suffix
        assert http("PATCH", "/v1/users/me", owner, {"displayName": owner_name, "biography": "Milieu relayeur"})[0] == 200

        status, skills = http("GET", "/v1/skills?limit=1", owner)
        assert status == 200 and skills["items"], "No active skill in the catalogue"
        status, hashtags = http("GET", "/v1/hashtags?limit=1", owner)
        assert status == 200 and hashtags["items"], "No active hashtag in the catalogue"
        skill_id, hashtag_id = skills["items"][0]["id"], hashtags["items"][0]["id"]

        step("U07/U08. Publication avec description, hashtag et compétence")
        details = "Pied droit\npuis gauche"
        title = "Contrôle orienté puis passe en profondeur " + suffix
        video_id = demo.upload_clip(owner, idempotency, {"title": title, "description": "  Pied droit\r\npuis gauche  ",
                                                       "skillIds": [skill_id], "hashtagIds": [hashtag_id]})
        demo.wait_ready(owner, video_id)
        status, publication = http("POST", f"/v1/videos/{video_id}/publish", owner)
        assert status == 200 and publication["publicationStatus"] == "PUBLISHED"
        wait(lambda: in_feed(viewer, video_id) == 1, "video in the viewer's feed", timeout=60)
        entry = feed_entry(viewer, video_id)
        assert entry["title"] == title and entry["ownerSubject"] == ids["owner"]
        assert entry["description"] == details, "Description missing from the feed"
        assert http("GET", f"/v1/videos/{video_id}", owner)[1]["description"] == details
        assert http("GET", f"/v1/videos/admin/{video_id}", moderator)[1]["description"] == details
        assert skill_id in json.dumps(entry["skills"]) and hashtag_id in json.dumps(entry["hashtags"]), "Skill or hashtag missing from the feed"
        ok("the viewer's feed shows the published video with its description, skill and hashtag.")

        step("U04. Profil d'un autre utilisateur")
        status, profile = http("GET", f"/v1/users/{ids['owner']}", viewer)
        assert status == 200 and profile["displayName"] == owner_name and profile["biography"] == "Milieu relayeur"
        assert profile["following"] is False and profile["followerCount"] == 0
        assert http("GET", f"/v1/users/{uuid.uuid4()}", viewer)[0] == 404
        ok("the viewer reads the owner's public profile; an unknown subject gives 404.")

        step("U11/U12. Commentaire et réponse")
        status, question = http("POST", f"/v1/social/videos/{video_id}/comments", viewer, {"body": "Belle orientation, quel pied ?"})
        assert status == 200 and question["parentId"] is None
        status, answer = http("POST", f"/v1/social/videos/{video_id}/comments", owner, {"body": "Le droit !", "parentId": question["id"]})
        assert status == 200 and answer["parentId"] == question["id"]
        assert http("POST", f"/v1/social/videos/{video_id}/comments", viewer, {"body": "Merci", "parentId": answer["id"]})[0] == 400
        assert set(comments(viewer, video_id)) == {question["id"], answer["id"]}
        ok("the viewer comments and the owner replies; a reply to a reply is refused (400).")

        step("U13. Le propriétaire supprime un commentaire inapproprié sur sa vidéo")
        status, rude = http("POST", f"/v1/social/videos/{video_id}/comments", viewer, {"body": "Commentaire déplacé"})
        assert status == 200
        assert http("DELETE", f"/v1/social/comments/{rude['id']}", owner)[0] == 204
        assert rude["id"] not in comments(viewer, video_id)
        assert http("DELETE", f"/v1/social/comments/{answer['id']}", viewer)[0] == 404
        ok("the owner deletes another account's comment on their video; the viewer cannot delete the owner's reply.")

        step("U14. Aimer puis annuler")
        likes = f"/v1/social/videos/{video_id}/likes"
        assert http("PUT", likes, viewer) == (200, {"count": 1, "liked": True})
        for _ in range(2):
            assert http("DELETE", likes, viewer) == (200, {"count": 0, "liked": False})
        assert http("GET", likes, owner) == (200, {"count": 0, "liked": False})
        ok("the viewer likes the video and cancels the like; repeating the cancellation changes nothing.")

        step("U15. Noter une compétence puis modifier la note")
        assert http("PUT", f"/v1/ratings/videos/{video_id}/skills/{skill_id}", viewer, {"score": 4})[0] == 200
        status, ratings = http("PUT", f"/v1/ratings/videos/{video_id}/skills/{skill_id}", viewer, {"score": 5})
        assert status == 200 and ratings["skills"] == [{"skillId": skill_id, "count": 1, "average": 5.0, "myScore": 5}], ratings
        assert http("PUT", f"/v1/ratings/videos/{video_id}/skills/{skill_id}", owner, {"score": 5})[0] == 403
        status, seen = http("GET", f"/v1/ratings/videos/{video_id}", owner)
        assert status == 200 and seen["skills"][0]["count"] == 1 and seen["skills"][0]["myScore"] is None
        ok("the viewer rates the skill, changes the rating (one rating, average 5); the owner cannot rate their own video.")

        step("U18. Le blocage refuse les interactions et masque la vidéo")
        assert http("PUT", f"/v1/users/{ids['viewer']}/block", owner)[0] == 200
        assert http("PUT", likes, viewer)[0] == 403
        assert http("POST", f"/v1/social/videos/{video_id}/comments", viewer, {"body": "Encore"})[0] == 403
        assert http("PUT", f"/v1/ratings/videos/{video_id}/skills/{skill_id}", viewer, {"score": 1})[0] == 403
        wait(lambda: in_feed(viewer, video_id) == 0, "blocked owner's video hidden", timeout=60)
        assert http("DELETE", f"/v1/users/{ids['viewer']}/block", owner)[0] == 200
        wait(lambda: in_feed(viewer, video_id) == 1, "video visible again after unblocking", timeout=60)
        ok("a blocked viewer cannot like, comment or rate and no longer sees the video; unblocking restores the feed.")

        step("A04. Les commentaires d'un compte désactivé sont masqués")
        status, seen = http("POST", f"/v1/users/admin/accounts/{ids['viewer']}/deactivate", moderator, {"note": "smoke"})
        assert status == 200 and seen["status"] == "DEACTIVATED"
        wait(lambda: question["id"] not in comments(owner, video_id), "comments of the deactivated account hidden", timeout=60)
        assert answer["id"] in comments(owner, video_id), "Another author's reply disappeared"
        assert http("POST", f"/v1/social/videos/{video_id}/comments", owner, {"body": "?", "parentId": question["id"]})[0] == 404
        assert http("POST", f"/v1/users/admin/accounts/{ids['viewer']}/reactivate", moderator)[0] == 200
        wait(lambda: question["id"] in comments(owner, video_id), "comments visible again after reactivation", timeout=60)
        viewer = tokens["viewer"] = accounts.login(names["viewer"], password)["access_token"]
        wait(lambda: in_feed(viewer, video_id) == 1, "reactivated viewer reads the feed", timeout=60)
        ok("a deactivated account's comments disappear and cannot be answered; reactivation restores them.")

        step("U16/U17. Signaler la vidéo et un commentaire")
        for _ in range(2):
            assert http("POST", f"/v1/social/videos/{video_id}/reports", viewer, {"reason": "Contenu trompeur"})[0] == 202
        assert http("POST", f"/v1/social/comments/{question['id']}/reports", owner, {"reason": "Hors sujet"})[0] == 202
        ok("the video and a comment are reported; a repeated report is accepted without a duplicate.")

        step("A03. File de modération")
        videos = open_reports(moderator, "VIDEO")
        assert video_id in videos and videos[video_id]["reportCount"] == 1, "Video report missing or duplicated"
        assert [r["reason"] for r in videos[video_id]["reports"]] == ["Contenu trompeur"]
        reported = open_reports(moderator, "COMMENT")
        assert question["id"] in reported and reported[question["id"]]["commentBody"] == question["body"]
        assert http("GET", "/v1/social/admin/reports?type=VIDEO", viewer)[0] == 403
        ok("the admin sees the reported video and comment with their reasons; a player is refused.")

        step("A04. Retrait du commentaire et de la vidéo, puis rétablissement")
        assert http("POST", f"/v1/social/admin/comments/{question['id']}/remove", moderator, {"note": "smoke"})[0] == 200
        assert question["id"] not in comments(viewer, video_id)
        status, links = http("GET", f"/v1/videos/{video_id}/public-playback", viewer)
        assert status == 200 and fetch(links["videoUrl"]) == 206, "Published video not playable before the takedown"
        signed = time.monotonic()
        assert http("POST", f"/v1/videos/admin/{video_id}/takedown", moderator, {"note": "smoke"})[0] == 200
        wait(lambda: in_feed(viewer, video_id) == 0, "video removed from the feed after takedown", timeout=60)
        # Social ferme les signalements d'après VideoModerated, sans second appel ; la décision de la console reste journalisée.
        wait(lambda: video_id not in open_reports(moderator, "VIDEO"), "reports closed by the takedown", timeout=60)
        status, decision = http("POST", f"/v1/social/admin/reports/VIDEO/{video_id}/decision", moderator, {"decision": "ACTION_TAKEN", "note": "smoke"})
        assert status == 200 and decision["reportsClosed"] in (0, 1), decision
        assert video_id not in open_reports(moderator, "VIDEO")
        # Retirée : plus aucun nouveau lien, même pour son propriétaire ; un lien déjà signé expire seul (120 s par défaut).
        assert http("GET", f"/v1/videos/{video_id}/public-playback", viewer)[0] == 404
        assert http("GET", f"/v1/videos/{video_id}/playback", owner)[0] == 409
        still = fetch(links["videoUrl"])
        wait(lambda: fetch(links["videoUrl"]) == 403, "signed link still valid after its lifetime", timeout=180)
        elapsed = time.monotonic() - signed
        assert elapsed <= 130, f"Signed link valid for {elapsed:.0f} s"
        ok(f"after a takedown no new link is issued (owner included); a link signed before (HTTP {still}) stops working after {elapsed:.0f} s.")
        moderator = tokens["moderator"] = accounts.login(names["moderator"], password)["access_token"]
        viewer = tokens["viewer"] = accounts.login(names["viewer"], password)["access_token"]
        assert http("POST", f"/v1/videos/admin/{video_id}/restore", moderator, {"note": "smoke"})[0] == 200
        wait(lambda: in_feed(viewer, video_id) == 1, "video back in the feed after restore", timeout=60)
        ok("the admin removes the comment and takes the video down (feed and reports follow), then restores it.")
        print("\nSOCIAL STORIES COMPLETE: every step passed on the integrated stack with real S3.", flush=True)
    finally:
        if video_id and "owner" in tokens:
            try:
                http("DELETE", f"/v1/users/{ids['viewer']}/block", tokens["owner"])
                http("DELETE", f"/v1/videos/{video_id}", tokens["owner"])
                # VideoDeleted doit être consommé avant de retirer l'outbox : il efface aussi S3 et les notifications.
                wait(lambda: sql("worker-db", "youscout_media_worker",
                                 f"SELECT status FROM video_deletions WHERE video_id = '{video_id}';") == "DONE", "S3 cleanup", timeout=120)
            except (OSError, RuntimeError) as error:
                print(f"Deletion incomplete ({error}); direct cleanup follows.", flush=True)
        if video_id:
            # Les signalements de commentaires référencent video_comments : ils partent avant les commentaires.
            sql("social-db", "youscout_social", f"DELETE FROM moderation_decisions WHERE target_id = '{video_id}' OR target_id IN "
                f"(SELECT id FROM video_comments WHERE video_id = '{video_id}'); DELETE FROM comment_reports WHERE comment_id IN "
                f"(SELECT id FROM video_comments WHERE video_id = '{video_id}'); DELETE FROM video_reports WHERE video_id = '{video_id}';")
            sql("rating-db", "youscout_rating", f"DELETE FROM skill_ratings WHERE video_id = '{video_id}';")
            demo.remove_video_data(video_id, idempotency)
            sql("feed-db", "youscout_feed", f"DELETE FROM feed_moderation WHERE video_id = '{video_id}';")
        for user_id in ids.values():
            uuid.UUID(user_id)
            try:
                keycloak.request("DELETE", f"{accounts.REALM}/users/{user_id}")
            except RuntimeError:
                pass
            sql("user-db", "youscout_user", f"DELETE FROM user_blocks WHERE '{user_id}' IN (blocker_subject, blocked_subject); "
                f"DELETE FROM account_audit WHERE subject = '{user_id}'; "
                f"DELETE FROM user_profiles WHERE subject = '{user_id}';")
            sql("notification-db", "youscout_notification", f"DELETE FROM notifications WHERE '{user_id}' IN (recipient_subject, actor_subject); "
                f"DELETE FROM relation_blocks WHERE '{user_id}' IN (blocker_subject, blocked_subject);")
        left = leftovers(keycloak, video_id, ids)
        assert not left, f"Cleanup left data behind: {left}"
        print("Temporary accounts, video, S3 objects and rows removed and checked.", flush=True)


if __name__ == "__main__":
    main()
