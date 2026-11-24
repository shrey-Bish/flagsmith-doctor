# Flagsmith Doctor

Check a self-hosted [Flagsmith](https://github.com/Flagsmith/flagsmith), explain problems in plain English, and fix what's safe.

Built by **Toggle Tribe** for the WeMakeDevs "Toggle Wars" hackathon (Track 3: Build on Open Source Flagsmith).

> Work in progress. Done: the checks, the live self-test, the report card page and approve-to-fix.

## Report card page

```sh
flagsmith-doctor report        # opens http://127.0.0.1:8765 in your browser
```

The page runs every check, shows how Doctor knows each result, and runs the live self-test with each step appearing as it happens. It only listens on this computer. `#selftest=Production` in the address opens the self-test and starts it in that environment.

## Checks

```sh
flagsmith-doctor check          # the report card in your terminal
flagsmith-doctor check --json   # the same, for scripts and CI
flagsmith-doctor check -v       # also show how Doctor knows each result
```

Doctor reads the live Flagsmith containers through Docker, so it sees the values your server really uses.

| Check | What it catches |
| --- | --- |
| Login link setting | `FLAGSMITH_FRONTEND_URL` unset, so the CLI login opens localhost:8080; invite links pointing to the wrong address |
| Experiment storage | Environments with no storage, where A/B results are dropped silently |
| A/B results | Storage on but no results ever arrived, so the app is most likely sending them to Flagsmith's cloud |
| Default secrets | `DJANGO_SECRET_KEY: secret`, `WAREHOUSE_CREDENTIALS_SECRET: secret`, database password `password` |
| Network | Ports published to every network instead of only this computer |
| Services | Web server, database setup, helper service (task processor) and database all running |

Exit code is 1 when something needs fixing, 0 otherwise.

## Live self-test

A real round trip through your Flagsmith:

1. Makes a throwaway switch (off).
2. Flips it on.
3. A small test app, using the official Flagsmith Python SDK, notices the change.
4. The test app sends one pretend A/B result.
5. Checks the result arrived in your own server's experiment storage, not the cloud.
6. Deletes the test switch.

```sh
export FLAGSMITH_URL=http://localhost:8000
export FLAGSMITH_API_KEY=...        # an Organisation API key
# or: export FLAGSMITH_EMAIL=... FLAGSMITH_PASSWORD=...
uvx --from . flagsmith-doctor selftest --environment Development
```

Exit code is 0 when the round trip works, 1 when it breaks, 2 when Doctor can't connect.

## Approve-to-fix

Doctor shows exactly what a fix will change, what stays the same and how long it takes, and changes nothing until you approve. Every fix can be undone.

```sh
flagsmith-doctor fix storage    # switch on experiment storage (API call, no restart)
flagsmith-doctor fix login      # set FLAGSMITH_FRONTEND_URL in docker-compose.yml, restart
flagsmith-doctor fix network    # bind published ports to 127.0.0.1, restart
flagsmith-doctor undo login     # put it back
```

Fixes that edit `docker-compose.yml` save a copy next to it first (`docker-compose.yml.doctor-backup-<time>`), then run `docker compose up -d`. Undo restores that copy, and refuses if the file changed since the fix, so it never throws your own edits away. The report card page has the same **Fix this** and **Undo** buttons; changes from the page need a secret token only that page knows, so another website can't trigger them.

## Development

```sh
uv venv && uv pip install -e . pytest
.venv/bin/python -m pytest
```

## License

MIT
