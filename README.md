# Cluster Weenie
Weenie-themed Slack bot that runs nvidia-smi on all your GPU machines in parallel!

```
                                  .--------------------------.
                                  |  $ nvidia-smi            |
                                  |  0/24 GPUs idle. bork!   |
                                  '---------------.  .-------'
                                                  | /
                                         __       |/
                                     .-'`  `-.
  ,                                 /         `-.___
  \\                               /  ,-.          __)
   \\_____________________________/  (   )  ,__..-'
    (                                 `-'   |
     \                                     /
      \   ___________________________    /
       | | |                        | | |
  .====|_|_|========================|_|_|=====================.
  ||  .-----.   .-----.   .-----.                             ||
  ||  ( (@) )   ( (@) )   ( (@) )   [|||||||||||]  RTX PRO    ||
  ||  '-----'   '-----'   '-----'                             ||
  '====[_|_|_|_|_|_|_|_|_|_|_|_|_|_|_|_]======================'
```



## 1. SSH (one time, from the machine the bot runs on)

    ssh-keygen -t ed25519                     # if ~/.ssh/id_ed25519 doesn't exist
    for h in <each host but this one>; do ssh-copy-id $h; done   # accepts host keys + installs key

If home dirs are shared (NFS), `cat ~/.ssh/id_ed25519.pub >> ~/.ssh/authorized_keys` is enough,
plus one interactive `ssh <host> true` per host to accept its host key.
Check with `./cluster_weenie.py --print` (after step 2's config).

## 2. Slack app

1. https://api.slack.com/apps → Create New App → From a manifest → pick your workspace →
   paste `manifest.yml`.
2. Basic Information → App-Level Tokens → generate one with scope `connections:write` (xapp-...).
3. Install App → install to workspace → copy the Bot User OAuth Token (xoxb-...).
4. Save both:

       mkdir -p ~/.config/cluster_weenie && chmod 700 ~/.config/cluster_weenie
       echo 'xoxb-...' > ~/.config/cluster_weenie/bot_token
       echo 'xapp-...' > ~/.config/cluster_weenie/app_token
       chmod 600 ~/.config/cluster_weenie/*_token

5. Copy `config.example.toml` to `~/.config/cluster_weenie/config.toml` and fill in your hosts,
   GPU rates, and (optionally) the public URL your `avatars/` folder is served from.

## 3. Run

    tmux new -d -s weenie ~/cluster_weenie/cluster_weenie.py

## 4. Commands

- `/gpus` checks every host in parallel and replies with one table: how many GPUs are idle overall,
then a row per GPU with its index, a power-draw bar, watts used/limit, memory used/total, and who is running on it (`free` if it's at < 5% utilization and < 1 GB memory). Hosts that can't be reached show `⚠ unreachable` with the ssh error.

      gpu2  2/8 idle
        0 ██████░░░░ 390/600W   68.4/96G  jensenh
        1 █░░░░░░░░░  31/600W    0.3/96G  free

  `/gpus gpu2` (or any part of a host name) returns that host's raw `nvidia-smi` output instead.
  DMing the bot anything, or `@Cluster Weenie` in a channel, does the same as `/gpus` (and
  `@Cluster Weenie gpu2` works too).
  <p align="center">
    <img src="examples/gpus_cmd.png" alt="Checking total GPU usage & availability with /gpus">
  </p>
- `/bill` shows effective cost this month and in total. While the bot runs, it counts non-idle GPUs every 10 minutes and bills each one at 1/6 hour × the hourly rate from `[rates]` in the config (e.g., Modal rates). Nothing is recorded while the bot is down or for unreachable hosts.

- `/activity` graphs the last 48 hours of the log as GPU-hours per 2-hour block of the day.

  
- `/change <prefix>` changes the avatar the bot posts with to `avatars/<prefix>_weenie.jpg` (`/change` alone lists them). Images load from `avatar_url` in the config, so publish a new one there before switching to it.

  <p align="center">
    <img src="examples/change_cmd.png" width="220" alt="Changing the bot's avatar with /change">
  </p>
