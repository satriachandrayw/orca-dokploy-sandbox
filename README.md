# Sandboxes on Dokploy, for Orca

Run each [Orca](https://github.com/stablyai/orca) workspace in its own disposable sandbox on a server you manage with [Dokploy](https://github.com/Dokploy/dokploy). The sandbox is created with the workspace and deleted with it. It needs no open port.

This is an unofficial community project. Neither Dokploy nor Orca made it or endorses it.

## What it does

- **Create:** makes a Dokploy sandbox, copies the commit you start from into it over SSH, and opens it in Orca. In our tests this took one to two minutes, most of it Orca installing its own server files.
- **Work:** terminals and agents run in the sandbox, with a CPU and memory limit you set.
- **Delete:** removes the sandbox with everything in it.

The sandbox gets no Git login and no Git remote, so nothing in it can push. You [fetch finished work](#get-your-work-back) to your computer and push from there.

**Dokploy deletes every sandbox after 24 hours at most, together with any work you have not fetched.**

## What you need

- **Orca 1.4.246 or later, the desktop app.** For Orca without the desktop app, see [Let a bot start workers](#let-a-bot-start-workers).
- **Linux** on your computer. macOS is not tested. Windows is not supported.
- `python3` (3.9 or later), `ssh`, `ssh-keygen` and `git` (2.31 or later) on your computer.
- **Dokploy with the sandbox API.** Tested with v0.31.13.
- **A server added to Dokploy as a remote server,** which you can reach with an SSH key and no password prompt. The SSH user must be allowed to run `docker`. That user has full control of the server, so do not use a server where this is a problem.

## Set up

**1. Get the files.**

```sh
git clone https://github.com/satriachandrayw/orca-dokploy-sandbox
cd orca-dokploy-sandbox
```

**2. Save a Dokploy API key.** Create one in your Dokploy profile settings. The last line waits: paste the key and press Enter. Only your user can read the file:

```sh
mkdir -p ~/.config/orca-dokploy-sandbox
cd ~/.config/orca-dokploy-sandbox && touch dokploy-api-key && chmod 600 dokploy-api-key
read -rs key && printf %s "$key" > dokploy-api-key; unset key; cd - > /dev/null
```

**3. Find the ID of your server.** Put your Dokploy address in the last line:

```sh
printf 'x-api-key: %s' "$(cat ~/.config/orca-dokploy-sandbox/dokploy-api-key)" |
  curl -s -H @- https://dokploy.example.com/api/server.all |
  python3 -c 'import json,sys; [print(s["serverId"], s["name"]) for s in json.load(sys.stdin)]'
```

**4. Write the settings** to `~/.config/orca-dokploy-sandbox/config.json`:

```json
{
  "dokployUrl": "https://dokploy.example.com",
  "serverId": "the ID from step 3",
  "serverSsh": "you@server.example.com"
}
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `dokployUrl` | required | Address of your Dokploy |
| `serverId` | required | The Dokploy server that runs the sandboxes |
| `serverSsh` | required | How `ssh` reaches that same server |
| `image` | `orca-sandbox:latest` | Image name on that server |
| `cpu` | `1` | CPU cores per sandbox |
| `memoryMb` | `2560` | Memory per sandbox |
| `hours` | `24` | Life of a sandbox, 24 at most |
| `claudeLogin` | `none` | `none`, `host` or `token`: see [Claude login](#claude-login) |

**5. Build the image** on that server. It holds Node.js, Git, an SSH server and Claude Code, and takes about 1.5 GB of disk:

```sh
scripts/build-image
```

Run it again if Dokploy's clean-up has deleted the image, or to get a newer Claude Code. Claude Code is the only agent in the image. To add other agents or tools, edit `image/Dockerfile` first.

**6. Install the plugin.**

```sh
orca-ide plugin install satriachandrayw/orca-dokploy-sandbox
```

On Linux, Orca's command is `orca-ide`, because `orca` is often the GNOME screen reader. If the command is missing, turn it on in Orca under Settings → General → Orca CLI. Where Orca or this README shows a command that starts with `orca`, type `orca-ide` instead. A terminal inside Orca also accepts `orca`.

Orca shows what the plugin may do and prints the command that approves it. The recipe runs commands on your computer, so read it first: the readable source is in `src/`.

**7. Turn on per-workspace environments** in Orca: Settings → Experimental → Cloud VM.

## Use it

Create a workspace, open **Run on**, choose **Per-Workspace Environment**, then **Dokploy sandbox**.

Orca checks the new environment. It warns that there is no Git remote, which is intended.

### Get your work back

Commit in the sandbox, then run this in your clone of this repository:

```sh
ls ~/.local/state/orca-dokploy-sandbox        # the names of your sandboxes
scripts/orca-worker-sandbox fetch <sandbox-name> <path-to-your-repo> <branch>
```

The branch appears in your local repository. Nothing is pushed.

### Delete it

Right-click the workspace and choose **Remove Project from Orca**. "Delete Worktree" stays disabled, because the workspace is the main checkout in the sandbox. Your local project is not touched.

## Claude login

By default nothing is sent, and you sign in inside the sandbox with `claude auth login`.

| `claudeLogin` | What goes into the sandbox |
| --- | --- |
| `none` | Nothing |
| `host` | The access token of the Claude login on your computer. It works for some hours. A background process sends the next one when your computer renews its login or changes account. |
| `token` | A long-lived token you made with `claude setup-token`. Put it in `~/.config/orca-dokploy-sandbox/claude-token` with `chmod 600`, or set `CLAUDE_CODE_OAUTH_TOKEN` where Orca can see it. |

- `host` never sends the refresh token. If two computers use one refresh token, the login can be revoked on both.
- `host` reads `~/.claude/.credentials.json`. Where Claude Code keeps its login somewhere else, such as the macOS keychain, use `token`.
- The background process of `host` does not start again after you restart your computer. Run `scripts/orca-worker-sandbox claude <sandbox-name>` to start it.
- Deleting a sandbox deletes the token in it, but does not cancel the token.

### Who can read the token

While the sandbox exists, these can read whatever login is in it:

- **Everyone with admin or Docker access on that server,** including other containers that control Docker there, such as CI agents.
- **Everyone with a Dokploy login or API key that can use sandboxes on it.** Dokploy can read files in a sandbox.
- **Every program in the sandbox,** including packages you install and code an agent runs. The sandbox has internet access, so such a program could also send the token away.

Someone who has the token can use Claude as you until it expires. A `host` token lasts hours. A setup token is made to last a year, so cancel it if you think it leaked.

## Let a bot start workers

`scripts/orca-worker-sandbox` is a separate tool. Use it when Orca runs without the desktop app (`orca serve`), where plugins are not available, or when an agent should start workers by itself. It needs Linux x64 and uses the same settings.

```sh
scripts/orca-worker-sandbox up my-box
scripts/orca-worker-sandbox repo my-box ~/code/my-app --ref main --setup "npm ci" --unattended
scripts/orca-worker-sandbox claude my-box      # needs claudeLogin set to host or token
```

`repo` prints the `orca orchestration worker-start --on my-box ...` command to use. `--unattended` answers Claude Code's question whether you trust the repository, and its notice about working without permission prompts. Use it only for a repository you trust.

```sh
scripts/orca-worker-sandbox status my-box
scripts/orca-worker-sandbox fetch my-box ~/code/my-app <branch>
scripts/orca-worker-sandbox down my-box
```

After a restart of your computer, run `scripts/orca-worker-sandbox claude my-box` to restore the connection, also when `claudeLogin` is `none`.

## How it works

Every connection is `ssh <server> docker exec -i <container> sshd -i`. The SSH server in the sandbox runs once per connection, as a normal user. Each sandbox has its own SSH key, and its host key is read through `docker exec`, so it is never trusted blindly. While a sandbox lives, one line for it is in your `~/.ssh/known_hosts`.

The plugin stores its notes in `~/.local/state/orca-dokploy-sandbox`. It collects no data and contacts only your Dokploy and your server.

## If something goes wrong

- **"cannot use the image":** run `scripts/build-image`.
- **Create failed:** the sandbox is deleted again. The reason is in Orca's log of the environment.
- **A sandbox is left over:** delete it in Dokploy, or wait: Dokploy deletes it when its time is up.
- **"Dokploy still lists the sandbox":** try deleting it again.

## Work on the plugin

Orca gives a recipe command neither the plugin's folder nor its settings, so `recipes/dokploy-sandbox.json` carries the whole program. Do not edit that file. Change `src/`, then run:

```sh
scripts/build-recipe
python3 -m unittest discover -s test
orca plugin validate .
```

## License

[MIT](LICENSE)
