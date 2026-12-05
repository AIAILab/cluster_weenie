#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["slack_bolt>=1.18"]
# ///
"""
Cluster Weenie checks every GPU machine at once!

Ask it by DM on Slack ("gpus", or anything), by @mention in a channel, or with the /gpus slash command. 

It runs nvidia-smi on all hosts in parallel (over ssh; the host it runs on is queried directly) and 
replies with one compact table. `gpus gpu2` (or any host substring) returns the raw nvidia-smi output 
of the matching hosts instead.

While running, it also counts non-idle GPUs every 10 minutes.
    - /bill prices those samples at the per-GPU-hour rates in the config, and
    - /activity graphs the last 48 hours of them as GPU-hours per 2-hour block of the day.

`/change <prefix>` switches the avatar replies are posted with to avatars/<prefix>_weenie.jpg.

Everything site-specific lives in ~/.config/cluster_weenie/
    - tokens in {bot_token,app_token} (chmod 600)
    - hosts, GPU rates and the avatar URL in config.toml (see config.example.toml).

    ./cluster_weenie.py           # run the bot (Socket Mode, no public URL needed)
    ./cluster_weenie.py --print   # print the report to stdout once, no Slack
"""

from __future__ import annotations
import socket
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
import tomllib

CONF = Path.home() / ".config" / "cluster_weenie"
CONFIG_FILE = CONF / "config.toml"
SSH_TIMEOUT = 20
USAGE_LOG = CONF / "usage.log"  # one "<iso timestamp> <non-free gpus> <gpus seen>" per sample
SAMPLE_SECONDS = 600
AVATAR_DIR = Path(__file__).resolve().parent / "avatars"  
AVATAR_CHOICE = CONF / "avatar"  # file name of the avatar /change picked last
ACTIVITY_HOURS = 48  # window /activity covers
ACTIVITY_BUCKET = 2  # hours of the day per /activity bar

# per-GPU stats, then "<gpu uuid> <user>" for each compute process.
QUERY = r"""
nvidia-smi --query-gpu=index,uuid,utilization.gpu,memory.used,memory.total,power.draw,power.limit --format=csv,noheader,nounits || exit 1
echo ---
nvidia-smi --query-compute-apps=gpu_uuid,pid --format=csv,noheader 2>/dev/null |
while IFS=', ' read -r u p; do echo "$u $(ps -o user= -p "$p" 2>/dev/null || echo '?')"; done
"""


@cache
def config() -> dict:
    """config.toml, read once: [hosts] short name = hostname, [rates] from-date = USD/GPU-hour,
    and optionally avatar_url (with {} for the file name)."""
    if not CONFIG_FILE.exists():
        sys.exit(f"Missing {CONFIG_FILE}; copy config.example.toml there and fill it in.")
    with CONFIG_FILE.open("rb") as f:
        return tomllib.load(f)


def hosts() -> list[str]:
    return list(config()["hosts"].values())


def short(host: str) -> str:
    """Short name the config gives a host, e.g. "gpu3" for gpu-3.example.edu."""
    return next((name for name, h in config()["hosts"].items() if h == host), host.split(".")[0])


def gpu_rate(day: str) -> float:
    """USD per GPU-hour on a local date (YYYY-MM-DD): the latest rate taking effect by then."""
    rates = sorted((str(d), float(r)) for d, r in config()["rates"].items())
    return next((r for d, r in reversed(rates) if d <= day), rates[0][1])


def is_local(host: str) -> bool:
    me = socket.gethostname().split(".")[0]
    return host.split(".")[0] == me or host in ("localhost", "127.0.0.1")


def run_on(host: str, script: str) -> tuple[bool, str]:
    cmd = (["bash", "-c", script] if is_local(host) else
           ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT // 2}", host, script])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=SSH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, "timed out"
    if p.returncode != 0:
        err = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1]
        return False, err
    return True, p.stdout


def bar(frac: float, width: int = 10) -> str:
    n = max(0, min(width, round(frac * width)))
    return "█" * n + "░" * (width - n)


def watts(s: str) -> float:
    """nvidia-smi prints '[N/A]' when power readings aren't supported."""
    try:
        return float(s)
    except ValueError:
        return 0.0


def host_report(host: str) -> tuple[str, int, int]:
    """(text block, #GPUs, #idle GPUs) for one host."""
    ok, out = run_on(host, QUERY)
    name = short(host)
    if not ok:
        return f"{name}  ⚠ unreachable: {out}", 0, 0
    stats, _, procs = out.partition("---")
    users: dict[str, set[str]] = {}
    for line in procs.split("\n"):
        if line.strip():
            uuid, _, user = line.strip().partition(" ")
            users.setdefault(uuid, set()).add(user.strip() or "?")
    rows, idle = [], 0
    for line in stats.strip().splitlines():
        idx, uuid, util, used, total, draw, limit = (x.strip() for x in line.split(","))
        util_i, used_g, total_g = int(util), int(used) / 1024, int(total) / 1024
        draw_w, limit_w = watts(draw), watts(limit)
        free = util_i < 5 and used_g < 1
        idle += free
        who = ",".join(sorted(users.get(uuid, ()))) or ("free" if free else "")
        rows.append(f"  {idx} {bar(draw_w / limit_w if limit_w else 0)} {draw_w:3.0f}/{limit_w:.0f}W  {used_g:5.1f}/{total_g:.0f}G  {who}")
    head = f"{name}  {idle}/{len(rows)} idle"
    return "\n".join([head, *rows]), len(rows), idle


def all_host_reports() -> list[tuple[str, int, int]]:
    hs = hosts()
    with ThreadPoolExecutor(len(hs)) as ex:
        return list(ex.map(host_report, hs))


def report() -> str:
    results = all_host_reports()
    total = sum(r[1] for r in results)
    idle = sum(r[2] for r in results)
    body = "\n\n".join(r[0] for r in results)
    return f"*{idle}/{total} GPUs idle*\n```\n{body}\n```"


def raw_report(pattern: str) -> str:
    hs = [h for h in hosts() if pattern in h or pattern in short(h)]
    if not hs:
        return f"No host matches `{pattern}`. Hosts: {', '.join(short(h) for h in hosts())}"
    with ThreadPoolExecutor(len(hs)) as ex:
        outs = list(ex.map(lambda h: run_on(h, "nvidia-smi"), hs))
    return "\n".join(f"*{short(h)}*\n```\n{out.strip()}\n```" for h, (_, out) in zip(hs, outs))


def record_sample() -> None:
    results = all_host_reports()
    total = sum(r[1] for r in results)
    busy = total - sum(r[2] for r in results)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    with USAGE_LOG.open("a") as f:
        f.write(f"{stamp} {busy} {total}\n")


def sample_forever() -> None:
    """Sample on wall-clock 10-minute marks, so restarting the bot can't double-count a slot."""
    while True:
        time.sleep(SAMPLE_SECONDS - time.time() % SAMPLE_SECONDS)
        try:
            record_sample()
        except Exception:
            traceback.print_exc()


def usage_samples() -> list[tuple[str, int]]:
    """(iso timestamp, non-free GPUs) for every well-formed line of the usage log."""
    lines = USAGE_LOG.read_text().splitlines() if USAGE_LOG.exists() else []
    samples = []
    for line in lines:
        try:
            stamp, busy, _ = line.split()
            samples.append((stamp, int(busy)))
        except ValueError:  # e.g. a line cut short by a crash mid-write
            continue
    return samples


def ampm(hour: int) -> str:
    """0 -> 12am, 9 -> 9am, 12 -> 12pm, 15 -> 3pm, 24 -> 12am"""
    return f"{(hour % 12) or 12}{'am' if hour % 24 < 12 else 'pm'}"


def activity_report() -> str:
    """GPU-hours by 2-hour block of the day (bot's local time) over the last ACTIVITY_HOURS hours."""
    since = (datetime.now().astimezone() - timedelta(hours=ACTIVITY_HOURS)).isoformat(timespec="seconds")
    samples = [s for s in usage_samples() if s[0] >= since]
    if not samples:
        return f"No usage recorded in the last {ACTIVITY_HOURS} hours. The bot samples every 10 minutes."
    n = 24 // ACTIVITY_BUCKET
    hours = [0.0] * n
    slots = [0] * n  # samples per bucket, to turn totals into an average
    for stamp, busy in samples:
        b = int(stamp[11:13]) // ACTIVITY_BUCKET
        hours[b] += busy * SAMPLE_SECONDS / 3600
        slots[b] += 1
    top = max(hours) or 1
    body = "\n".join(
        f"{ampm(b * ACTIVITY_BUCKET) + '-' + ampm((b + 1) * ACTIVITY_BUCKET):<9} {bar(hours[b] / top, 24)} "
        f"{hours[b]:7,.1f}  {busy_avg:4.1f}"
        for b in range(n)
        for busy_avg in [hours[b] * 3600 / SAMPLE_SECONDS / slots[b] if slots[b] else 0])
    return (f"*GPU-hours by time of day* (last {ACTIVITY_HOURS} hours, {sum(hours):,.0f} total)\n"
            f"```\n{'Hours':<9} {'':24} GPU-Hrs  Avg Busy\n{body}\n```")


def bill_report() -> str:
    samples = usage_samples()
    if not samples:
        return "No usage recorded yet. The bot samples every 10 minutes."
    gpu_hours = lambda rows: sum(busy for _, busy in rows) * SAMPLE_SECONDS / 3600
    cost = lambda rows: sum(busy * gpu_rate(stamp[:10]) for stamp, busy in rows) * SAMPLE_SECONDS / 3600
    now = datetime.now()
    month = [s for s in samples if s[0].startswith(now.strftime("%Y-%m"))]
    rows = [(f"{now:%B %Y}", month), (f"Total since {samples[0][0][:10]}", samples)]
    width = max(len(label) for label, _ in rows)
    body = "\n".join(
        f"{label:<{width}}  {f'${cost(rs):,.2f}':>11}  ({gpu_hours(rs):,.1f} GPU-hours)"
        for label, rs in rows)
    return f"*Effective GPU cost*\n```\n{body}\n```"


def avatars() -> dict[str, str]:
    """{lowercase prefix: file name}, e.g. {"santa": "santa_weenie.jpg"}."""
    return {f.name.removesuffix("_weenie.jpg").lower(): f.name for f in sorted(AVATAR_DIR.glob("*_weenie.jpg"))}


def weenie_name(prefix: str) -> str:
    """Display name for a prefix: "og_cluster" -> "OG cluster", "polish" -> "Polish"."""
    name = " ".join(w.upper() if len(w) <= 2 else w for w in prefix.split("_"))
    return name[:1].upper() + name[1:]


def avatar_url() -> str | None:
    """Public URL of the chosen avatar, or None to use the app's own icon."""
    url = config().get("avatar_url")
    name = AVATAR_CHOICE.read_text().strip() if AVATAR_CHOICE.exists() else ""
    return url.format(name) if url and name and (AVATAR_DIR / name).exists() else None


def change_avatar(text: str) -> tuple[bool, str]:
    """(changed?, reply) for /change <prefix>."""
    choices = avatars()
    prefix = "_".join(text.lower().replace("_", " ").split())  # "OG cluster" == "og_cluster"
    if prefix not in choices:
        listing = ", ".join(f"`{weenie_name(p)}`" for p in choices)
        return False, (f"No weenie called `{text.strip()}`. " if prefix else "Usage: `/change <weenie>`. ") + f"Pick one of: {listing}"
    AVATAR_CHOICE.write_text(choices[prefix] + "\n")
    return True, f"Now I'm {weenie_name(prefix)} weenie!"


def answer(text: str) -> str:
    """Pick a reply from the request text, minus any @mention and the word 'gpus'."""
    words = [w for w in text.split() if not w.startswith("<@") and w.lower() not in ("gpus", "gpu")]
    return raw_report(words[0].lower()) if words else report()


def main() -> None:
    if "--activity" in sys.argv:
        print(activity_report())
        return
    if "--print" in sys.argv:
        print(report())
        return
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    from slack_sdk.errors import SlackApiError

    app = App(token=(CONF / "bot_token").read_text().strip())

    def post(client, channel: str, text: str, thread_ts: str | None = None, respond=None) -> None:
        """Post as a normal message so the chosen avatar shows. Slash-command responses can't
        set an icon, so they are only the fallback, for channels the bot can't post in."""
        try:
            client.chat_postMessage(channel=channel, text=text, thread_ts=thread_ts, icon_url=avatar_url())
        except SlackApiError:
            if respond is None:
                raise
            respond(response_type="in_channel", text=text)

    def slash(make_text):
        def handler(ack, command, client, respond):
            ack()
            post(client, command["channel_id"], make_text(command.get("text", "")), respond=respond)
        return handler

    app.command("/gpus")(slash(answer))
    app.command("/bill")(slash(lambda _: bill_report()))
    app.command("/activity")(slash(lambda _: activity_report()))

    @app.command("/change")
    def on_change(ack, command, client, respond):
        ack()
        changed, text = change_avatar(command.get("text", ""))
        if changed:
            post(client, command["channel_id"], text, respond=respond)
        else:
            respond(text=text)  # only the person who typed it sees mistakes

    @app.event("app_mention")
    def on_mention(event, client):
        post(client, event["channel"], answer(event.get("text", "")), thread_ts=event.get("thread_ts"))

    @app.event("message")
    def on_dm(event, client):
        if event.get("channel_type") == "im" and not event.get("bot_id") and not event.get("subtype"):
            post(client, event["channel"], answer(event.get("text", "")))

    threading.Thread(target=sample_forever, daemon=True).start()
    SocketModeHandler(app, (CONF / "app_token").read_text().strip()).start()


if __name__ == "__main__":
    main()
