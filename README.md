<div align="center">

<img src="panel/static/icon.svg" width="72" alt="">

# Forever Panel

**Run your WoW Forever server from a web page.**

Start and stop it, change rates while people play, add accounts, watch live graphs, and install ForeverCore updates with one button. This is intended for someone running a small WoW server at home for easy updates and maintenance.

[Quick start](#quick-start) · [What it does](#what-it-does) · [Troubleshooting](#troubleshooting) · [Security](#security)

![Dashboard](docs/screenshots/dashboard.jpg)

</div>

Forever Panel is a web panel for a [ForeverCore](https://github.com/Karrz1/ForeverCore) server on Linux. It is one Python program with no extra Python packages, and it runs as a background service next to your game server.

## Quick start

You need:

- **A ForeverCore server that is already built and has been started at least once.** The panel manages a server; it does not install one. ForeverCore's own [Linux guide](https://github.com/Karrz1/ForeverCore/blob/forever/doc/LinuxServerSetup.md) covers that part.
- **Ubuntu 24.04 or newer**, and a user that can use `sudo`.

On the server, run:

```bash
git clone https://github.com/jwestb1/forever-panel.git
cd forever-panel
sudo ./install.sh
```

The installer looks for your server and then asks a few questions. Pressing Enter accepts the suggestion.

| It asks | What to answer |
|---|---|
| **Server folder** | The folder with `bin/worldserver` in it. It is usually found for you. |
| **Install these packages?** | `y`. Only asked if something is missing. |
| **Who should be able to open the panel?** | Your Tailscale address if you have one, this machine only, or your home network. |
| **Restart the game server now?** | `y` when nobody is playing. The panel can't send commands until the world server has restarted once. |
| **Panel password** | Pick one with at least 8 characters. You sign in to the web page with it. |

At the end it checks every part and prints the address to open:

```text
Forever Panel is ready:  http://192.168.1.XX:8090/ your server ip and default port.
```

If a check fails, the line below it says how to fix it. You can run the installer again at any time; it keeps your settings and password.

## What it does

| Tab | What you can do |
|---|---|
| **Dashboard** | Start, stop and restart the world and login servers, with an in-game countdown. See players, lag, CPU and memory, live and up to 7 days back. Message everyone online. |
| **Players** | See who is online, and where. Set level, revive, send home, mute or kick. |
| **Accounts** | Create accounts, change passwords and GM levels, ban and unban. |
| **Rates & settings** | Change XP, loot, reputation, skill and gameplay settings, one by one or with 1×, 2×, 5× and 10× presets. Most apply at once; the others are marked "restart". |
| **Bots** | Choose how many world bots there are. Only shown on the `forever-bots` version of ForeverCore. |
| **Console** | Run any GM or console command. |
| **Logs** | Read and filter the server logs. |
| **Updates** | Check for ForeverCore updates weekly or by hand, install them, or go back to the previous version. |

<table>
<tr>
<td width="50%"><img src="docs/screenshots/settings.jpg" alt="Rates and settings"></td>
<td width="50%"><img src="docs/screenshots/updates.jpg" alt="Updates"></td>
</tr>
</table>

![Players](docs/screenshots/players.jpg)

<sub>All names and numbers in the screenshots are made up.</sub>

### How updates work

1. All four databases are backed up.
2. The new ForeverCore code is merged into yours. Your own patches stay. If they conflict with the update, it stops there and changes nothing.
3. It compiles while the game keeps running.
4. Players see a countdown, the servers restart on the new version, and the panel checks that it comes up.
5. If the new version doesn't start, the previous one is put back.

If the machine loses power halfway, the panel starts the servers again and offers **Resume update**.

**Roll back** puts the previous programs back, but not the databases. If you also need the old data, restore it from `/var/lib/forever-panel/backups`.

The Updates tab only appears if the installer finds the source folder your server was built from. It has to be a git checkout owned by the user the server runs as.

## What the installer changes

Your own config files are not edited. It adds:

| Where | What |
|---|---|
| `/opt/forever-panel` | The program |
| `/var/lib/forever-panel` | Settings, graph history and database backups |
| `<server>/etc/worldserver.conf.d/zz-8-panel.conf` | Turns on remote commands (SOAP) and the status page, reachable from the same machine only |
| `forever-panel.service` | Runs the panel in the background |
| `forever-world.service`, `forever-bnet.service` | Run the game in the background and start it after a reboot. Only added if you have no services for it yet. |
| `/etc/polkit-1/rules.d/50-forever-panel.rules` | Lets the server's user start and stop those two services, and nothing else |
| A game account named `PANEL` | GM account with a random password, used by the panel to send commands |

Two things change later, when you use the panel:

- Rates you save go into `zz-9-local.conf`, in the same folder as `zz-8-panel.conf`.
- An update that supports a newer game client adds its build number to `worldserver.conf` and `bnetserver.conf`.

## Everyday commands

```bash
sudo forever-panel doctor                  # check every part, with a fix for each problem
sudo forever-panel set-password            # change the web page password
sudo forever-panel logs                    # show the panel's recent log
sudo forever-panel restart                 # restart the panel (not the game)
sudo forever-panel command "server info"   # run a server command
sudo forever-panel fix-account             # repair the PANEL game account
```

**Open the game console** as the server's user with `screen -r forever-world`. Leave it with <kbd>Ctrl</kbd>+<kbd>A</kbd>, then <kbd>D</kbd>. This works for the services the installer created.

**Update the panel itself:** in the folder you cloned, run

```bash
git pull
sudo ./install.sh
```

**Change the address or port:**

```bash
sudo ./install.sh --bind 192.168.1.XX --port 8090
```

`./install.sh --help` lists the other options, including the ones for installing without questions.

<details>
<summary><b>More settings</b></summary>

These are in `/var/lib/forever-panel/panel.json`. Run `sudo forever-panel restart` after changing them.

| Setting | Default | Meaning |
|---|---|---|
| `sample_seconds` | `15` | How often the graphs take a sample |
| `keep_days` | `7` | How long graph history is kept |
| `build_jobs` | `2` | Compile jobs that run at once during an update. More is faster, but needs more memory. |
| `backup_dir` | empty | Where database backups go. Empty means `/var/lib/forever-panel/backups`. |
| `keep_backups` | `4` | How many update backups to keep |
| `upstream_remote`, `upstream_branch` | detected | Where ForeverCore updates come from |

</details>

## Troubleshooting

Start with `sudo forever-panel doctor`. It tests every part and suggests a fix for each problem.

| Problem | Try this |
|---|---|
| **The page doesn't open** | Use the exact address the installer printed. If you chose "this machine only", it can't be opened from another computer. If the firewall is on, allow the port from your own network: `sudo ufw allow from 192.168.0.0/16 to any port 8090 proto tcp` |
| **Commands fail, or the status stays "starting"** | The world server has to restart once after installing. Loading can take several minutes. |
| **"SOAP" fails in the doctor** | `sudo forever-panel fix-account` |
| **No Updates tab** | The source folder wasn't found. Run `sudo ./install.sh --source-dir /path/to/ForeverCore`. |
| **No Bots tab** | Your server runs the version of ForeverCore without bots. |
| **"polkit is too old"** | Ubuntu 22.04 has this problem. Use 24.04 or newer. |
| **You forgot the password** | `sudo forever-panel set-password` |

## Security

> [!WARNING]
> **Don't put this panel on the internet.** Whoever signs in controls your game server and its accounts, and the page uses plain HTTP, so don't forward its port on your router.

- To reach it from outside your home, use a private network such as [Tailscale](https://tailscale.com/). The installer offers your Tailscale address when it finds one.
- The panel password is stored as a salted hash. Sign-in pauses for a few minutes after 10 wrong tries.
- Remote commands and the status page only listen on `127.0.0.1`.
- The panel runs as the same user as your game server. If that is `root`, so is the panel; a normal user is safer.

## Uninstall

```bash
sudo ./uninstall.sh
```

This removes the panel. Your characters, databases, rates and the game's background services stay. Add `--purge` to also delete `/var/lib/forever-panel`, **including the database backups in it**.

## Testing

`tests/container/run.sh` needs Docker. It installs the panel in two throwaway Ubuntu 24.04 containers next to a stand-in game server, then checks installing, reinstalling, uninstalling, the web page's functions, updates, interrupted updates and rolling back.

The panel started out on one real ForeverCore server. The installer has been tested with the stand-in server, but not yet on many real ones. If it goes wrong on yours, please open an issue with the output of `sudo forever-panel doctor`.

## License

[MIT](LICENSE). Forever Panel is an unofficial fan project. It is not affiliated with or endorsed by Blizzard Entertainment or the ForeverCore project, and it contains no game files. World of Warcraft is a trademark of Blizzard Entertainment, Inc.
