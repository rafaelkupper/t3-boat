# T3 web patch

The server link lets the parent delegate. The web client also needs its own
connection to interact with a child. [The patch](../patches/boat.patch) makes
two changes to the UI served by the controller.

- Opening a visible Boat child automatically tries T3's existing pairing
  flow if the controller link allows it. Manual pairing remains available.
- For a disconnected Boat guest, the UI checks the controller's receipt
  immediately and then every 15 seconds. It forgets the saved connection
  only for a matching job key, environment ID and closed fleet receipt.
  This removes local cached threads and pairing credentials just like
  Settings. Controller exports remain. A temporary outage keeps the entry.

## Install and update on macOS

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

## Remove the patch

Run `scripts/frontend-update.py restore`, then unregister the macOS job.

```sh
launchctl bootout "gui/$(id -u)/local.t3-boat.frontend"
rm ~/Library/LaunchAgents/local.t3-boat.frontend.plist
```
