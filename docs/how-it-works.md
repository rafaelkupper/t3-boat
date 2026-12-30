# How t3-boat works

The controller is the computer that runs your T3 server and the bridge. A guest is a Boat VM
that runs its own T3 server. Each guest works on one package.

![Your computer creates one Boat VM per package, talks to a child thread on each one, and exports every patch before deleting the VM.](assets/how-it-works.svg)

## Life of a plan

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

## Files and permissions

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

## Controller settings

Both settings are optional. Set them on the **controller**, in the Boat MCP server's
`env` alongside its existing `PATH`. To generate the JSON with both settings, run
the following from the bridge checkout after preparing the directory.

```sh
T3_BOAT_AGENT_CONFIG="$HOME/.config/t3-boat/agents" \
T3_BOAT_MAX_JOBS=10 python3.13 scripts/mcp-config.py
```

Review the generated JSON and apply it using T3's `t3_mcp_server_update` for the
`boat` server. Omit either variable to use its default. The script only prints
configuration. Keep the JSON and your agent files outside the repository.

### Instructions and skills

By default the bridge sends no user-level instructions or skills. To opt in,
point `T3_BOAT_AGENT_CONFIG` at a dedicated directory with any of these entries.

```text
agents/
├── AGENTS.md
├── CLAUDE.md
└── skills/
    └── example/
        ├── SKILL.md
        ├── agents/openai.yaml
        └── scripts/check
```

The guest links the instructions at `~/.codex/AGENTS.md` and `~/.claude/CLAUDE.md`.
Skills are available under `~/.agents/skills` and `~/.claude/skills`. Include the
scripts and references each skill needs. Executable files stay executable.
Check that dependencies work on Linux. The bridge does not install skill dependencies.

Use an absolute path to a dedicated folder outside project trees. Include regular
files only. Each skill needs a `SKILL.md`. The bridge rejects links, special files,
unexpected top-level entries, hidden files (except ignored `.DS_Store`), common
credential filenames and packages over 4,096 files or 32 MiB before compression.
Review all contents, including scripts. Filename checks cannot detect embedded secrets.

The controller snapshots this directory once for the plan. Every guest verifies
the same SHA-256 before starting T3, including with `workspace: "empty"`. Conflicting
guest files stop startup. The installed files live outside the project and its
exported patch. Editing the directory affects future plans. Remove the variable
from the MCP configuration to disable the feature.

## Capacity and recovery

The default limit is 15 packages and concurrent VMs. Set `T3_BOAT_MAX_JOBS`
to an integer from 1 to 50 to change it. Lowering the limit leaves existing
VMs running and their slots available for follow-ups, collection and cleanup.
The controller checks active VMs, start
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
