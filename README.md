# Flagsmith Doctor

**Is your self-hosted Flagsmith ready to go live?** One command checks it, explains every problem in plain English, proves flags and A/B tests really work end to end, and fixes what's safe once you approve.

![The report card: "Not yet." with one check to fix and two worth a look](docs/images/report-card.png)

Built by **Toggle Tribe** for the WeMakeDevs *Toggle Wars* hackathon, Track 3: Build on Open Source Flagsmith.

## Why

We self-hosted Flagsmith with the official `docker-compose.yml` and logged everything that went wrong. Most of it failed quietly:

- **A/B results vanish without a word.** If experiment storage is off in an environment, the server answers the SDK with a 404 and the SDK drops the results, logging a single warning. Your app carries on as if nothing happened.
- **The command-line login opens a page that doesn't exist.** The official setup file doesn't set `FLAGSMITH_FRONTEND_URL`, so Flagsmith tells the CLI to sign in at `localhost:8080`.
- **Default secrets ship in the setup file**: `DJANGO_SECRET_KEY: secret`, `WAREHOUSE_CREDENTIALS_SECRET: secret` and the database password `password`.
- **A failed database setup leaves the server stuck at "Created"**, with no error where you'd look.

Flagsmith Doctor catches each of these, says what it means, and shows how it knows.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Docker, on the computer that runs Flagsmith.

```sh
uvx --from git+https://github.com/shrey-Bish/flagsmith-doctor flagsmith-doctor report
```

This opens the report card in your browser. Doctor asks for your Flagsmith email and password the first time. To skip the question, set them first:

```sh
export FLAGSMITH_URL=http://localhost:8000        # default
export FLAGSMITH_EMAIL=you@example.com FLAGSMITH_PASSWORD=...
```

No Flagsmith yet? Start one with the official setup file, then run Doctor:

```sh
curl -o docker-compose.yml https://raw.githubusercontent.com/Flagsmith/flagsmith/main/docker-compose.yml
docker compose up -d        # wait about a minute, then create your account at http://localhost:8000
```

## What it does

### 1. Checks

| Check | What it catches | How Doctor knows |
| --- | --- | --- |
| Login link | The CLI login points at a page that doesn't exist; invite links point at the wrong address | Flagsmith's own login metadata (`/.well-known/oauth-authorization-server`) and the server's settings |
| Experiment storage | Storage off where an experiment is running, so its results are thrown away | Storage connections and running experiments, per environment |
| A/B results | An experiment is running but no results ever arrived, so the app is most likely sending them to Flagsmith's cloud | Results received per environment |
| Default secrets | `secret` and `password` still in use. Amber while only this computer can reach Flagsmith; **red if it's open to the network**, because then anyone nearby could use them | The running containers' settings and published ports |
| Network | Ports open to every network, not only this computer | The running containers' published ports |
| Services | Web server, database setup, helper service (task processor) and database not all running | `/health/` and each container's state |

Every result comes with **How Doctor knows**: the raw evidence behind it, so you never have to take a verdict on trust. Doctor reads the running containers through Docker, so it sees the values your server really uses, not what a file says.

### 2. Live self-test

A real round trip through your Flagsmith. Doctor makes a throwaway switch, flips it, and checks that a test app (the official Flagsmith Python SDK) notices. The test app then sends one pretend A/B result, and Doctor confirms it reached your server's own experiment storage. Finally the switch is deleted.

| Storage on: the round trip works | Storage off, no A/B test yet: “Almost.” |
| --- | --- |
| ![Self-test passing in Development](docs/images/selftest-development.png) | ![Self-test in Production: results would be lost](docs/images/selftest-production.png) |

On our test server the switch reached the app in under a second, and the result took about 15 to 20 seconds to be filed in storage. If storage is off where no A/B test runs yet, the self-test says **Almost.**: results would be lost once one starts. If a test is running there, it says **Not yet.**: results are being lost right now.

### 3. Approve-to-fix

![Approve a fix: the exact line that will be added, and a warning that Flagsmith restarts](docs/images/approve-fix.png)

Before you approve, Doctor shows the exact line it will add or change, what stays the same, and a warning if Flagsmith will be offline while it restarts (about 30 seconds). Nothing changes until you approve, and every fix can be undone.

| Fix | What it does |
| --- | --- |
| `storage` | Switches on experiment storage (Flagsmith's own database) through the API. No restart. |
| `login` | Adds `FLAGSMITH_FRONTEND_URL` to `docker-compose.yml`, then restarts Flagsmith. |
| `network` | Binds published ports to `127.0.0.1` in `docker-compose.yml`, then restarts Flagsmith. |

Fixes that edit `docker-compose.yml` first save a copy next to it (`docker-compose.yml.doctor-backup-<time>`), then run `docker compose up -d`. Undo restores that copy. It refuses if the file has changed since the fix, so it never throws your own edits away.

## Commands

```sh
flagsmith-doctor report                   # the report card page, at http://127.0.0.1:8765
flagsmith-doctor check                    # the report card in your terminal
flagsmith-doctor check -v                 # ...with how Doctor knows each result
flagsmith-doctor check --json             # for scripts and CI; exit code 1 if something needs fixing
flagsmith-doctor selftest -e Production   # the live round trip in one environment
flagsmith-doctor fix login                # shows the plan, asks before changing anything
flagsmith-doctor undo login
```

On the page, `#selftest=Production` at the end of the address starts the self-test, and `#fix=storage` opens a fix.

## How Doctor uses Flagsmith

Flagsmith is the thing being examined, and also the tool doing the examining:

- **Admin API** (`/api/v1/`): signs in, lists projects and environments, creates, flips and deletes the self-test's switch, reads and creates experiment-storage (warehouse) connections, and counts running experiments.
- **Flagsmith Python SDK**: plays your app in the self-test. It reads flags, notices the flip, and sends an A/B result through the SDK's event processor, with `events_api_url` pointed at your server.
- **Experimentation**: the self-test proves the full experiment data path (SDK → events API → warehouse) on your own server, not Flagsmith's cloud.
- **OAuth metadata** (`/.well-known/oauth-authorization-server`): the login check reads the address the CLI login really uses.

## Safety

- The report card page only listens on `127.0.0.1`. Anything that changes your server needs a secret token that only the page knows, and the request must be addressed to `127.0.0.1`, so another website open in your browser can't trigger a fix.
- The self-test touches nothing your users see. Its switch starts off, is used for a few seconds and is deleted. It leaves one test result named `doctor_selftest` in experiment storage: it isn't linked to any real experiment, and Flagsmith's API has no way to delete it.
- Doctor never changes anything without an approval, and never prints your password.

## Tested with

Flagsmith 2.295.2 (official `docker-compose.yml`), Docker Compose 2.40, Python 3.12, macOS. Signing in with email and password is tested. Signing in with an Organisation API key (`FLAGSMITH_API_KEY`) is built in but not tested yet.

## Development

```sh
uv venv && uv pip install -e . pytest
.venv/bin/python -m pytest      # 29 tests: every check, fix plan and setup-file edit, against fake server states
```

## License

MIT, see [LICENSE](LICENSE).
