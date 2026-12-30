# Development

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

## Where things live

| Path | What it does |
| --- | --- |
| [bin/boat-mcp.mjs](../bin/boat-mcp.mjs) | MCP server and tool list |
| [bin/boat_fleet.mjs](../bin/boat_fleet.mjs) | Plans and native `delegate_task` arguments |
| [bin/boat_fleet.py](../bin/boat_fleet.py) | One worker per VM, from launch to release |
| [bin/boat_agents.py](../bin/boat_agents.py) | Optional controller-side snapshot of instructions and skills |
| [bin/boat_job.py](../bin/boat_job.py) | VM lifecycle, uploads, exports and receipts |
| [bin/boat_capacity.py](../bin/boat_capacity.py) | Slot reservations and account limits |
| [bin/boat_results.py](../bin/boat_results.py) | Patch checks and the combined patch |
| [files/boat-t3.sh](../files/boat-t3.sh) | Guest setup script |
| [patches/boat.patch](../patches/boat.patch) | Optional T3 web client changes |
