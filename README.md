# t3-boat

Run [T3 Code](https://github.com/pingdotgg/t3code) delegates on disposable
[Boat](https://boat.dev) VMs. Ask the parent agent to split the work. Each
package gets its own VM, working directory, T3 server and native child thread.

> Split this task into three independent packages. Launch one Boat delegate
> per package on default VMs. Use the current project and keep the VMs open
> for follow-ups.

Open a child from the parent, send messages or images, steer a running turn,
or change the model between turns. When you're done, ask the parent to
**finish the Boat plan, confirm every VM closed and collect the results**.
A completed reply leaves the VM running.

## What you need

The controller is the computer running your T3 server. Install the bridge
there. The tested setup uses macOS and a local T3 background service.

- A T3 build with linked environments, native remote delegation and MCP
  server management. The bridge uses T3's v2 WebSocket protocol. The web
  patch was checked against nightlies `0.1.19-nightly.20261226.6820` and
  `0.1.19-nightly.20261226.6846`. Upstream changes can require adjustments.
- Node.js 26, Python 3.13 available as `python3.13`, Git and the `t3` and
  `boat` CLIs on your PATH. The bridge uses standard libraries. The tests
  used Boat CLI 1.0.180.
- A personal Boat account with the [credentials proxy](https://docs.boat.dev/ai-credentials)
  enabled, included compute and paid continuation disabled. Sign in with
  `boat login`. In Boat's Agents & Proxying settings, connect a Claude or
  ChatGPT subscription to your personal `default` profile. Connect both to
  switch between providers. Use one active account per selected subscription.
  Custom APIs, API keys and customer-held keys are unsupported.
- Enable the corresponding Claude or Codex provider in local T3 so the
  parent can discover model IDs. The linked guest determines availability.

Check your Boat settings locally. These commands do not start a VM.

```sh
boat --org personal ai proxy
boat --org personal ai profiles
boat --org personal limits --all
```

## Connect the bridge

1. Clone this repository to a permanent folder on the controller. From the
   repository root, run the following command.

   ```sh
   python3.13 scripts/mcp-config.py
   ```

2. In a T3 thread with permission to manage MCP servers, ask the agent to call
   `t3_mcp_server_update` with the printed JSON as its arguments. This registers
   a local stdio server named `boat`. Check for an existing entry of that name
   first, since the tool replaces it. The JSON contains paths from your
   computer. Keep it local.
3. Ask the agent to call `boat_options`. Expect three sizes and a list of
   models. This reads T3's local catalog without starting a VM. If the tools
   are missing, check the environment's MCP settings and refresh the tool list.

The MCP command runs [bin/boat-mcp.mjs](bin/boat-mcp.mjs) in place. Keep
the checkout at the registered path. Regenerate the configuration if the
checkout or CLI locations change. There is no Boat model provider to add.

### First hosted check

This request consumes included compute and sends no project files.

> Use boat_options to choose an available model for my connected subscription.
> Start one small Boat delegate with an empty workspace. Ask it to write
> hello.txt and report its contents. Keep it open for a follow-up.

Open the child, ask it to edit the file, then ask the parent to finish the
plan and show the combined patch. Check that the slot is `closed` and the
result is `ready`.

## How it works

```text
Controller                                        Boat VM per package
T3 parent ── MCP ──► t3-boat ── Boat CLI ───────► provision and upload
    │                    │                              │
    │                    └── local port forward ──────► guest T3 server
    └── native delegate_task through the T3 link ────► child thread
                                                        │
Local receipts and patches ◄──── verified export ───────┘
```

1. **Plan.** The parent obtains its thread ID from `orchestrator_capabilities`
   and calls `boat_fleet` with a model, packages and optional size, effort
   and source selection. Provisioning starts immediately. Keep the plan ID.
2. **Prepare.** The controller reserves capacity, creates a temporary Boat
   environment and starts one VM per package. It uploads the guest bootstrap
   and selected files. The guest initializes a fresh Git repository and
   serves T3 on loopback. The bootstrap installs the T3 nightly if missing.
3. **Link.** The controller forwards a local port through Boat, confirms the
   guest identity and pairs the two T3 servers. The link's access ceiling
   comes from the parent thread at creation. A child uses
   `runtimeMode: "inherit"`, including full access when the parent has it. Changing the
   parent later does not rewrite an existing link.
4. **Delegate.** The parent calls `boat_fleet_status` and submits each returned
   `delegate_task` once from the original thread. Each slot has a stable
   request ID. Check the same plan while other guests start. Creating a
   second plan starts another batch.
5. **Collaborate.** Use the guest environment and thread IDs with
   `t3_thread_read`, `t3_thread_send` and `t3_thread_configure`. The parent
   can send local PNG, JPEG, GIF or WebP files with `boat_image`. The guest
   composer also accepts attachments. The controller exports completed
   turns and keeps the connection available across replies and interrupts.
6. **Finish.** Call `boat_finish` for selected slots or the whole plan.
   If work is active, wait for it to settle and finish again. Confirm
   `closed` with `boat_fleet_status`. The controller removes the T3 link,
   deletes the VM and removes the temporary Boat environment.
   `cancel: true` abandons unexported work.
7. **Collect.** `boat_results` checks the saved patches and combines them in
   a temporary Git index. It reports conflicts by slot and returns a patch
   path when there are changes. Review and apply the result yourself. The
   bridge leaves the original checkout and its remotes alone.

### Files and permissions

The default `project` workspace uses the parent worktree or project folder.
Set `sourceRoot` to an absolute folder, or use `workspace: "empty"` for
standalone tasks. No commit, Git checkout or special chat syntax is required.

Each package has a `task` and optional literal relative `paths`. Omitting
paths selects the folder. A batch shares one snapshot of the selected working
files, including edits and untracked files. Directory scans respect Git ignore
rules. Explicit paths can include ignored files. The bridge skips common
credential filenames, but it cannot identify every secret. Review the inputs
before sharing them with remote workers. The parent transcript and Git
history stay on the controller.

### Capacity and recovery

A plan supports 1 to 30 packages. The controller checks active VMs, start
limits, local reservations and included time for the full 24-hour lifetime.
Follow-ups do not extend the deadline. The account must report a zero-cost
next start and `keepGoing.mode` set to `fail`.

| Size | vCPUs | Memory | Included hours required per VM |
| --- | ---: | ---: | ---: |
| small | 2 | 4 GB | 12 |
| default | 4 | 8 GB | 24 |
| large | 8 | 16 GB | 48 |

The controller stores plans, source snapshots, job receipts and results in
`~/.local/state/t3-boat/`. Treat this directory as private. Each job can
contain a transcript, model and usage records, and a binary Git patch.
Download any files outside the guest project before releasing the VM.

Keep the controller available. The worker retries dropped forwards.
`boat_fleet_status` can resume a stopped worker for a linked VM. Inspect
`error` and `notice` if a slot stalls. For `cleanup-pending`, check status
again and verify the VM in Boat before removing any local state. Expiry
can lose unexported work.

## Optional T3 web patch

The server link lets the parent delegate. The web client also needs its own
connection to interact with a child. [The patch](patches/boat.patch) makes
two changes to the UI served by the controller.

- Opening a visible Boat child automatically tries T3's existing pairing
  flow if the controller link allows it. Manual pairing remains available.
- For a disconnected Boat guest, the UI checks the controller's receipt
  immediately and then every 15 seconds. It forgets the saved connection
  only for a matching job key, environment ID and closed fleet receipt.
  This removes local cached threads and pairing credentials just like
  Settings. Controller exports remain. A temporary outage keeps the entry.

### Install and update on macOS

Use a standard T3 service installation under `~/.t3`, Xcode command line
tools and the Node and pnpm versions required by the T3 release. Start T3
first. The installer builds a complete client from upstream plus the Boat
patch. If you maintain other local UI changes, integrate the patch into
your own build instead of running a second updater.

```sh
scripts/frontend-update.py enable
```

The helper fetches the Git tag matching the running server, applies the
patch, installs locked dependencies, checks the changed files, runs the
patch tests and builds the frontend. It keeps the original in
`client.bundled` and swaps directories atomically. Reload the web tab when
ready. No service restart is needed.

A user LaunchAgent watches T3's service state and checks every five minutes.
It follows T3 upgrades without initiating them. Until a rebuild succeeds,
the currently served client stays in place. Failed builds retry after an
hour. If upstream changes conflict, update the patch and run `sync`.

```sh
# After pulling changes to this repository, refresh the installed patch.
scripts/frontend-update.py sync

# Inspect the last automatic run.
launchctl print "gui/$(id -u)/local.t3-boat.frontend"
tail ~/Library/Logs/T3Code/t3-boat.log

# Pause automatic installs and restore the original web client.
scripts/frontend-update.py restore
```

For a source checkout, run these commands from the root of this repository,
with `T3_SOURCE` pointing at the T3 checkout. Then build T3 normally.

```sh
git -C "$T3_SOURCE" apply --check "$PWD/patches/boat.patch"
git -C "$T3_SOURCE" apply "$PWD/patches/boat.patch"
```

## Verify without Boat compute

Run from the repository root. The native tests start isolated T3 servers
with synthetic providers. The VM lifecycle tests simulate Boat.

```sh
python3.13 -B -m unittest discover -s tests -v
node --test tests/*.mjs
# macOS updater tests
/usr/bin/python3 -IB scripts/test-frontend-update.py
```

To test the patch without changing a live UI, export `T3_RUNTIME_DIR` as the path to
a disposable **copy** of a T3 version directory containing `t3` and `client`.
The optional browser check uses headless Chromium. Set `T3_TEST_CHROMIUM`
to use an existing Chromium executable instead of installing one.

```sh
scripts/frontend-update.py rehearse
npm install --no-save --no-package-lock playwright
npx playwright install chromium
python3.13 -B scripts/test-boat-frontend.py "$T3_RUNTIME_DIR"
```

## Remove

Finish outstanding plans and confirm closure first. If you enabled the
macOS installer, run `restore` above, then unregister its job.

```sh
launchctl bootout "gui/$(id -u)/local.t3-boat.frontend"
rm ~/Library/LaunchAgents/local.t3-boat.frontend.plist
```

Ask T3 to call `t3_mcp_server_update` with `{"name":"boat","server":null}`
to remove the MCP registration. Keep any receipts and exports you need.

## License

[MIT](LICENSE). Portions of the patch are derived from T3 Code and retain
[the upstream MIT notice](patches/T3-LICENSE).
