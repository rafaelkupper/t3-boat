<p align="center">
  <img src="docs/assets/banner.webp" width="100%" alt="t3-boat. Send T3 Code delegates out on their own Boat VMs. An illustrated harbor seen from above, with five small boats heading out, each carrying one crate.">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-F0583A?style=flat-square&labelColor=0E2233" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/controller-macOS-2F7F86?style=flat-square&labelColor=0E2233" alt="Controller tested on macOS">
  <img src="https://img.shields.io/badge/Node.js-26-2F7F86?style=flat-square&labelColor=0E2233" alt="Node.js 26">
  <img src="https://img.shields.io/badge/Python-3.13-2F7F86?style=flat-square&labelColor=0E2233" alt="Python 3.13">
  <img src="https://img.shields.io/badge/dependencies-none-F6C65B?style=flat-square&labelColor=0E2233" alt="No package dependencies">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#the-tools">Tools</a> ·
  <a href="docs/web-patch.md">Web patch</a> ·
  <a href="docs/development.md">Development</a>
</p>

**t3-boat** lets a [T3 Code](https://github.com/pingdotgg/t3code) agent split a job across disposable
[Boat](https://boat.dev) VMs. Every package gets its own machine, its own files and a native T3 child
thread that you can open, steer and message. You ask for it in plain language:

> Refresh the checkout. Split it into three independent packages and launch one Boat delegate for each.
> Keep the VMs open for follow-ups.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/fleet-dark.webp">
  <img src="docs/assets/fleet-light.webp" width="100%" alt="A T3 Code thread that launched three Boat delegates. The Subagents panel shows one finished and two still running, each on a different VM.">
</picture>
</p>

<p align="center"><sub>The real T3 interface, running a scripted demo with sample data.</sub></p>

## One job, many boats

<table>
  <tr>
    <td width="25%"><img src="docs/assets/step-split.webp" alt="Three crates on a quay, each beside its own waiting boat"></td>
    <td width="25%"><img src="docs/assets/step-launch.webp" alt="Three boats leaving a round harbor"></td>
    <td width="25%"><img src="docs/assets/step-steer.webp" alt="A boat changing course around an island in a lighthouse beam"></td>
    <td width="25%"><img src="docs/assets/step-collect.webp" alt="Three crates stacked on the quay beside empty moorings"></td>
  </tr>
  <tr>
    <td valign="top"><strong>Split</strong><br>The parent splits the work into packages, up to 15 by default.</td>
    <td valign="top"><strong>Launch</strong><br>Each package gets a fresh VM with only the files you chose.</td>
    <td valign="top"><strong>Steer</strong><br>Send messages or images, or switch models between turns.</td>
    <td valign="top"><strong>Collect</strong><br>Review one patch with all the work. The VMs are gone.</td>
  </tr>
</table>

## Why use it

- **Your laptop stays free.** Builds and tests run on the VMs.
- **Delegates stay in T3.** They appear under the parent thread, so there is no second app to watch.
- **Your checkout stays yours.** Work comes back as a patch. You decide what to apply.
- **Included compute only.** A launch stops if Boat reports that the next start would cost money.
- **Follow-ups keep their context.** A VM stays up between turns until you finish it or its 24 hours run out.

## Quick start

### 1. Check what you need

- **T3 Code** running as a local background service, with linked environments, remote delegation and MCP
  server management. Tested with nightlies `0.1.19-nightly.20261226.6820` and `0.1.19-nightly.20261226.6846`.
- **Node.js 26**, **Python 3.13** as `python3.13`, **Git**, and the `t3` and `boat` CLIs on your `PATH`.
  Tested with Boat CLI 1.0.180.
- **A personal Boat account** with included compute, paid continuation turned off and the
  [credentials proxy](https://docs.boat.dev/ai-credentials) turned on.
- **A Claude or ChatGPT subscription** connected to your personal `default` profile in Boat's
  **Agents & Proxying** settings. Connect both to switch between providers. Use one active account for each.
- **The matching Claude or Codex provider** enabled in your local T3, so the parent can find model IDs.

Custom APIs, API keys and customer-held keys are not supported.

Sign in with `boat login`, then check the account. These commands do not start a VM.

```sh
boat --org personal ai proxy
boat --org personal ai profiles
boat --org personal limits --all
```

### 2. Connect the bridge

Clone the repository to a folder you plan to keep. T3 runs the bridge from there.

```sh
git clone https://github.com/rafaelkupper/t3-boat.git
cd t3-boat
python3.13 scripts/mcp-config.py
```

The last command prints a JSON configuration with paths from your computer, so keep it local. In a T3 thread
that can manage MCP servers, paste the JSON after this request:

> Check for an existing MCP server named boat. If there is none, call t3_mcp_server_update with this JSON.
> Then call boat_options and show me the sizes and models.

You should see three VM sizes and a list of models. If the tools are missing, check the MCP settings and
refresh the tool list. If you move the checkout or a CLI, generate the configuration again.

You can also [set a launch limit or bring your own instructions and skills](docs/how-it-works.md#controller-settings).
The default limit is 15 concurrent VMs. Set `T3_BOAT_MAX_JOBS` to any integer from 1 to 50.

### 3. Send your first boat

This request uses included compute and sends no project files.

> Use boat_options to choose an available model for my connected subscription. Start one small Boat delegate
> with an empty workspace. Ask it to write hello.txt and report its contents. Keep it open for a follow-up.

Open the child thread and ask it to edit the file. Then tell the parent:

> Finish the Boat plan, confirm every VM closed and collect the results.

The slot should be `closed` and the result `ready`.

> [!IMPORTANT]
> A finished reply does not delete the VM. Ask the parent to finish the plan when you are done. Work that has
> not been exported can be lost when a VM reaches its 24-hour limit.

## How it works

![Your computer creates one Boat VM per package, talks to a child thread on each one, and exports every patch before deleting the VM.](docs/assets/how-it-works.svg)

The bridge owns the machines and T3 owns the conversations. The bridge starts a T3 server on each VM, links
it to yours through a private port forward, and hands the parent a ready-made `delegate_task` call.
When you finish the plan, it exports each patch, removes the link and deletes the VM.

Read [How t3-boat works](docs/how-it-works.md) for permissions, recovery and the full lifecycle.

### The tools

Your agent calls these for you.

| Tool | What it does |
| --- | --- |
| `boat_options` | Lists VM sizes and models. Starts nothing. |
| `boat_fleet` | Starts one VM per package and returns a plan ID. |
| `boat_fleet_status` | Shows every slot and the delegates that are ready to launch. |
| `boat_image` | Sends local images to a running child thread. |
| `boat_finish` | Exports finished work and deletes the VMs. |
| `boat_results` | Checks the exports and combines them into one patch. |

### VM sizes

| Size | vCPUs | Memory | Included hours required per VM |
| --- | ---: | ---: | ---: |
| `small` | 2 | 4 GB | 12 |
| `default` | 4 | 8 GB | 24 |
| `large` | 8 | 16 GB | 48 |

The bridge reserves enough included time for the full 24-hour lifetime before it starts a VM.

### What leaves your computer

By default, a package gets the current files in your project folder, including uncommitted and untracked
files. Name specific paths to send less, or ask for an empty workspace. Your Git history and the parent
conversation stay on your computer. If you opt in with `T3_BOAT_AGENT_CONFIG`, every new VM
also receives the selected agent files, including for empty workspaces.

> [!WARNING]
> The bridge respects Git ignore rules in folder scans and skips common credential filenames. It cannot
> recognize every secret. Check what a package includes before you launch it.

## Optional: open delegates without clicking Connect

T3's web client normally asks you to connect before you can type in a remote child thread. The included
[web patch](docs/web-patch.md) connects Boat delegates when you open them, and removes their saved
connections after their VMs are deleted.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/child-dark.webp">
  <img src="docs/assets/child-light.webp" width="100%" alt="A Boat child thread open in T3 Code. A follow-up message has been answered and the message box is ready for another.">
</picture>
</p>

On macOS, one command installs the patch and reapplies it after T3 updates.

```sh
scripts/frontend-update.py enable
```

It builds the client from T3's source, and a failed build leaves your current client in place. Run
`scripts/frontend-update.py restore` to return to the original.

## Uninstall

1. Finish any open plans and confirm that every VM is closed.
2. If you installed the web patch, [remove it](docs/web-patch.md#remove-the-patch).
3. Ask T3 to call `t3_mcp_server_update` with `{"name":"boat","server":null}`.

Your receipts and patches stay in `~/.local/state/t3-boat/`.

## Contributing

Issues and pull requests are welcome. The tests use local T3 servers and a simulated Boat, so you can run
them without an account or any compute. Start with the [development guide](docs/development.md).

T3's protocol and web client change often. If a new nightly breaks something, include both the T3 and Boat
CLI versions in your report.

## License

[MIT](LICENSE). Parts of the web patch come from T3 Code and keep [its MIT notice](patches/T3-LICENSE).

t3-boat is an independent project. It is not affiliated with T3 Code or Boat.
