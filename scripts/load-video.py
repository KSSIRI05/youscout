"""Declared video load with the real S3 bucket: concurrent uploads, FFmpeg processing delay and playback download.

Same prerequisites as demo-e2e.py (docs/DEMO.md). Small on purpose: every object and row is removed by its exact id at
the end, even after a failure, and the removal is checked. Figures depend on this machine and its Internet link.
"""
import argparse
import importlib.util
import json
import secrets
import shutil
import socket
import statistics
import tempfile
import threading
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from keycloak_admin import KeycloakAdmin, ROOT

resolve = socket.getaddrinfo  # Windows : évite 2 s d'essai IPv6 sur localhost.
socket.getaddrinfo = lambda host, port, family=0, *rest, **named: resolve(host, port, socket.AF_INET if host == "localhost" else family, *rest, **named)


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo, accounts = load("demo_e2e", "demo-e2e.py"), load("smoke_accounts", "smoke-accounts.py")
http, sql = demo.http, demo.sql


def row(label, values):
    values = sorted(values)
    print(f"{label:26} n={len(values):3} median={statistics.median(values):7.2f} max={values[-1]:7.2f} s", flush=True)


def upload(token, clip, created, lock):
    key = str(uuid.uuid4())
    started = time.perf_counter()
    status, ticket = http("POST", "/v1/videos/uploads", token, {"title": "Charge", "contentType": "video/mp4", "sizeBytes": len(clip)}, {"Idempotency-Key": key})
    assert status == 201, f"Upload ticket refused ({status})"
    video = str(uuid.UUID(ticket["id"]))
    with lock:
        created.append((video, key))
    ticketed = time.perf_counter()
    try:
        put = urllib.request.Request(ticket["upload"]["url"], data=clip, headers=ticket["upload"]["headers"], method="PUT")
        with urllib.request.urlopen(put, timeout=120) as response:
            assert response.status == 200
    except Exception:
        raise RuntimeError("S3 PUT failed (signed URL omitted).") from None
    sent = time.perf_counter()
    assert http("POST", f"/v1/videos/{video}/complete", token)[0] == 200
    confirmed = time.perf_counter()
    return video, ticketed - started, sent - ticketed, confirmed - sent, confirmed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--videos", type=int, default=8, choices=range(1, 21))
    parser.add_argument("--parallel", type=int, default=4, choices=range(1, 11))
    parser.add_argument("--seconds", type=int, default=20, choices=range(1, 61), help="Clip duration")
    options = parser.parse_args()
    keycloak, password, name = KeycloakAdmin(), "Aa1!" + secrets.token_urlsafe(24), "load-video-" + secrets.token_hex(4)
    created, lock, user = [], threading.Lock(), str(uuid.UUID(accounts.create_user(keycloak, name, password)))
    try:
        token = accounts.login(name, password)["access_token"]
        assert http("GET", "/v1/users/me", token)[0] == 200
        with tempfile.TemporaryDirectory(prefix="youscout-load-") as directory:
            path = Path(directory) / "clip.mp4"
            demo.run([shutil.which("ffmpeg") or "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
                      "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(options.seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-y", str(path)], timeout=120)
            clip = path.read_bytes()
        print(f"{options.videos} videos, {options.parallel} in parallel, {options.seconds} s in 1280x720, {len(clip) / 1e6:.1f} MB each", flush=True)
        with ThreadPoolExecutor(options.parallel) as pool:
            results = list(pool.map(lambda _: upload(token, clip, created, lock), range(options.videos)))
        row("upload ticket", [r[1] for r in results])
        row("S3 transfer", [r[2] for r in results])
        row("confirmation", [r[3] for r in results])

        pending, ready, deadline = {r[0]: r[4] for r in results}, {}, time.perf_counter() + 600
        while pending and time.perf_counter() < deadline:
            token = accounts.login(name, password)["access_token"]
            for video in list(pending):
                status, details = http("GET", f"/v1/videos/{video}", token)
                assert status == 200 and details["processingStatus"] != "FAILED", (status, details)
                if details["processingStatus"] == "READY":
                    ready[video] = time.perf_counter() - pending.pop(video)
            time.sleep(1)
        assert not pending, f"{len(pending)} videos not processed in 10 minutes"
        row("confirmed to READY", ready.values())

        firsts, totals, sizes = [], [], []
        for video in ready:
            status, links = http("GET", f"/v1/videos/{video}/playback", token)
            assert status == 200
            started = time.perf_counter()
            try:
                with urllib.request.urlopen(links["videoUrl"], timeout=60) as response:
                    first = response.read(65536)
                    firsts.append(time.perf_counter() - started)
                    sizes.append(len(first) + len(response.read()))
                    totals.append(time.perf_counter() - started)
            except Exception:
                raise RuntimeError("Playback download failed (signed URL omitted).") from None
        row("first 64 KB of playback", firsts)
        row("whole playback file", totals)
        print(f"processed file: {statistics.mean(sizes) / 1e6:.1f} MB", flush=True)
    finally:
        try:
            token = accounts.login(name, password)["access_token"]
            for video, _ in created:
                http("DELETE", f"/v1/videos/{video}", token)
            ids = ",".join(f"'{video}'" for video, _ in created)
            if ids:
                demo.wait(lambda: sql("worker-db", "youscout_media_worker", f"SELECT count(*) FROM video_deletions WHERE video_id IN ({ids}) AND status = 'DONE';")
                          == str(len(created)), "S3 cleanup by the worker", timeout=180)
        except (OSError, RuntimeError, TypeError) as error:
            print(f"Deletion incomplete ({type(error).__name__}); direct cleanup follows.", flush=True)
        for video, key in created:
            demo.remove_video_data(video, key)
        aws_base, bucket = demo.aws_settings()
        left = sum(int(demo.run([*aws_base, "s3api", "list-objects-v2", "--bucket", bucket, "--prefix", f"{prefix}/{video}/", "--query",
                                 "length(Contents || `[]`)", "--output", "text"])) for video, _ in created for prefix in ("videos", "processed"))
        try:
            keycloak.request("DELETE", f"{accounts.REALM}/users/{user}")
        except RuntimeError:
            pass
        sql("user-db", "youscout_user", f"DELETE FROM user_profiles WHERE subject = '{user}';")
        print(f"{len(created)} videos removed; S3 objects left: {left}", flush=True)
        assert left == 0, "S3 objects left behind"


if __name__ == "__main__":
    main()
