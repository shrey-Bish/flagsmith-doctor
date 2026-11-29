# Flagsmith Doctor

[![tests](https://github.com/shrey-Bish/flagsmith-doctor/actions/workflows/tests.yml/badge.svg)](https://github.com/shrey-Bish/flagsmith-doctor/actions/workflows/tests.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Flagsmith 2.295](https://img.shields.io/badge/self--hosted%20Flagsmith-2.295-3E9E5C)
[![MIT](https://img.shields.io/badge/license-MIT-lightgrey)](LICENSE)

**Your self-hosted Flagsmith can quietly break your experiments while your app carries on as if nothing happened.** Flagsmith Doctor checks the server itself, not the experiment. It explains every problem in plain English, shows the evidence, proves with a live round trip that switches and A/B results really work, and fixes what's safe once you approve. Every fix can be undone.

**Demo video (2 min):** [watch on YouTube](https://youtu.be/htj2gt7IuzI) ([download](https://github.com/shrey-Bish/flagsmith-doctor/releases/download/v0.1.0/flagsmith-doctor-demo.mp4)) · real recordings of Doctor running against a live self-hosted Flagsmith.

![The report card: "Not yet.", with the slow-database check open to show how Doctor knows](docs/images/report-card.png)

Built solo by **Shrey Bishnoi** (registered as team Toggle Tribe) for the WeMakeDevs *Toggle Wars* hackathon, Track 3: Build on Open Source Flagsmith.

## Why

Experiment checkers look at your experiment: its traffic, its wiring, its results. But on a self-hosted Flagsmith, some of the causes of missing or doubled A/B results live in the server, where an experiment checker can't see or fix them. I self-hosted Flagsmith with the official `docker-compose.yml`, logged everything that went wrong, and found that most of it failed quietly:

- **A slow database lookup makes the SDK give up.** With the official setup, Postgres' JIT setting is on, and it makes Flagsmith's environment lookup take seconds instead of milliseconds whenever Flagsmith hasn't cached the environment ([Flagsmith issue #9132](https://github.com/Flagsmith/flagsmith/issues/9132)). The Python SDK stops waiting for an A/B result send after 3 seconds, so results get sent twice or lost. On my test server, the lookup took 1.4 to 2.8 seconds, and up to 4.5 seconds soon after a restart. With JIT off it took 0.01 to 0.16 seconds.
- **A/B results vanish without a word.** If experiment storage is off in an environment, the server answers the SDK with a 404 and the SDK drops the results, logging a single warning. Your app carries on as if nothing happened. There's no setting to switch it on for every environment ([#8853](https://github.com/Flagsmith/flagsmith/issues/8853)).
- **The command-line login opens a page that doesn't exist.** The official setup file doesn't set `FLAGSMITH_FRONTEND_URL`, so Flagsmith tells the CLI to sign in at `localhost:8080`.
- **Default secrets ship in the setup file**: `DJANGO_SECRET_KEY: secret`, `WAREHOUSE_CREDENTIALS_SECRET: secret` and the database password `password`.
- **A failed database setup leaves the server stuck at "Created"**, with no error where you'd look.
- **Versions drift.** Flagsmith runs from the `latest` image and Postgres 15.5 ([#9013](https://github.com/Flagsmith/flagsmith/issues/9013)).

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
| Database speed | Environment lookups slow enough to push A/B result sends toward the SDK's 3-second limit ([#9132](https://github.com/Flagsmith/flagsmith/issues/9132)). **Red** only when lookups take 1 s or more *and* the database's JIT setting is on, the cause confirmed in #9132. Slow with JIT off, or with JIT unreadable, is amber: Doctor doesn't claim a cause it can't confirm | Times 3 requests with a made-up environment key (Flagsmith never caches one, so each runs the slow lookup and answers 403), and reads the database's `jit` setting |
| Experiment storage | Storage off where an experiment is running, so its results are thrown away | Storage connections and running experiments, per environment |
| A/B results | An experiment is running but no results ever arrived, so the app is most likely sending them to Flagsmith's cloud | Results received per environment |
| Login link | The CLI login points at a page that doesn't exist; invite links point at the wrong address | Flagsmith's own login metadata (`/.well-known/oauth-authorization-server`) and the server's settings |
| Default secrets | `secret` and `password` still in use. Amber while only this computer can reach Flagsmith; **red if it's open to the network**, because then anyone nearby could use them | The running containers' settings and published ports |
| Network | Ports open to every network, not only this computer | The running containers' published ports |
| Services | Web server, database setup, helper service (task processor) and database not all running | `/health/` and each container's state |
| Versions | Flagsmith on the `latest` image; a Postgres release with newer security fixes available ([#9013](https://github.com/Flagsmith/flagsmith/issues/9013)) | The running containers' images and `/version/` |

Every result comes with **How Doctor knows**: the raw evidence behind it, with links to the Flagsmith issue it comes from, so you never have to take a verdict on trust. Doctor reads the running containers through Docker, so it sees the values your server really uses, not what a file says.

### 2. Live self-test

A real round trip through your Flagsmith. Doctor makes a throwaway switch, flips it, and checks that a test app (the official Flagsmith Python SDK) notices. The test app then sends one pretend A/B result with a name made just for this run (`doctor_selftest_<6 random characters>`), and Doctor looks for that exact name in your server's experiment storage. Other results arriving at the same time can't make it pass. Finally the switch is deleted.

| Storage on: the round trip works | Storage off, no A/B test yet: "Almost." |
| --- | --- |
| ![Self-test passing in Development](docs/images/selftest-development.png) | ![Self-test in Production: results would be lost](docs/images/selftest-production.png) |

On my test server the switch reached the app in under a second, and the result was in storage about 2 seconds after it was sent. If storage is off where no A/B test runs yet, the self-test says **Almost.**: results would be lost once one starts. If a test is running there, it says **Not yet.**: results are being lost right now. If storage holds so many result names that Flagsmith only lists some of them, Doctor says it couldn't confirm, rather than guessing.

### 3. Approve-to-fix

![Approve a fix: the exact line that will be added, and a warning that the database restarts](docs/images/approve-fix.png)

Before you approve, Doctor shows the exact line it will add or change, what stays the same, and how long Flagsmith will be unavailable. Nothing changes until you approve, and every fix can be undone. After a fix, Doctor runs every check again by itself. In the demo recording, the slow-database check went from 2.1 seconds to 0.01 seconds:

![After the fix: "That's fixed.", database lookups are quick, 0.01 s](docs/images/after-fix.png)

| Fix | What it does |
| --- | --- |
| `database` | Adds `command: ["postgres", "-c", "jit=off"]` to the database in `docker-compose.yml`, then restarts the database and Flagsmith. The workaround from [#9132](https://github.com/Flagsmith/flagsmith/issues/9132), until [#9142](https://github.com/Flagsmith/flagsmith/pull/9142) is released. |
| `storage` | Switches on experiment storage (Flagsmith's own database) through the API, in every environment that's missing it. No restart. |
| `login` | Adds `FLAGSMITH_FRONTEND_URL` to `docker-compose.yml`, then restarts Flagsmith. |
| `network` | Binds published ports to `127.0.0.1` in `docker-compose.yml`, then restarts Flagsmith. |

What I measured, so the warnings say what really happens:

- **Restarts:** Flagsmith couldn't answer for 15 to 45 seconds, longer when the computer was busy. People who were signed in stayed signed in. After a database restart each server process fails once on its old connection, so Doctor waits for 8 good database-backed answers in a row before it calls a fix done.
- **Undo for setup-file fixes** restores the copy Doctor saved next to the file (`docker-compose.yml.doctor-backup-<time>`), then restarts. It refuses if the file has changed since the fix, so it never throws your own edits away. I checked the file comes back byte for byte.
- **Undo for storage** switches storage off again. Results already stored are kept, and come back if you switch storage on again; until then, new results are thrown away. Before you confirm, Doctor says how many results arrived since the fix.

## Commands

```sh
flagsmith-doctor report                   # the report card page, at http://127.0.0.1:8765
flagsmith-doctor check                    # the report card in your terminal
flagsmith-doctor check -v                 # ...with how Doctor knows each result
flagsmith-doctor check --json             # for scripts and CI; exit code 1 if something needs fixing
flagsmith-doctor selftest -e Production   # the live round trip in one environment
flagsmith-doctor fix database             # shows the plan, asks before changing anything
flagsmith-doctor undo database            # says what undoing will do, asks first
```

On the page, add `#selftest=Production` to the address to start the self-test, `#fix=database` to open a fix, or `#proof=database` to open a check's evidence.

## How Doctor uses Flagsmith

Flagsmith is the thing being examined, and also the tool doing the examining:

- **Admin API** (`/api/v1/`): signs in, lists projects and environments, creates, flips and deletes the self-test's switch, reads and creates experiment-storage (warehouse) connections, lists the result names in storage, and counts running experiments.
- **Flagsmith Python SDK**: plays your app in the self-test. It reads flags, notices the flip, and sends an A/B result through the SDK's event processor, with `events_api_url` pointed at your server.
- **Experimentation**: the self-test proves the full experiment data path (SDK → events API → experiment storage) on your own server, not Flagsmith's cloud.
- **SDK flags endpoint** (`/api/v1/flags/`): the database check times the environment lookup behind it.
- **OAuth metadata** (`/.well-known/oauth-authorization-server`): the login check reads the address the CLI login really uses.
- Flagsmith answers unknown `/api/v1/` addresses with its dashboard page and a success code ([#9175](https://github.com/Flagsmith/flagsmith/issues/9175)). Doctor treats that answer as "this address doesn't exist", so a check can't pass on a page that isn't there.

## Safety

- The report card page only listens on `127.0.0.1`. Anything that changes your server needs a secret token that only the page knows, and the request must be addressed to `127.0.0.1`, so another website open in your browser can't trigger a fix.
- The self-test touches nothing your users see. Its switch starts off, is used for a few seconds and is deleted. Each run that reaches storage leaves its test result there, under that run's own name. It isn't linked to any real experiment, and Flagsmith's API has no way to delete it.
- The database check only sends made-up keys, which Flagsmith refuses with a 403. They leave lines like `Environment with api_key doctor-probe-1a2b3c4d does not exist` and `Forbidden: /api/v1/flags/` in Flagsmith's logs; after a fix, the key is `doctor-restart-probe`. Those lines come from Doctor.
- Doctor never changes anything without an approval, and never prints your password.

## Contributions back to Flagsmith

Found while building Doctor, both opened on 29 Nov 2026:

- Issue [#9180](https://github.com/Flagsmith/flagsmith/issues/9180): on self-hosted Flagsmith, A/B results are dropped when an environment has no experiment storage, and `track_event()` returns normally, with only a log warning.
- Pull request [#9181](https://github.com/Flagsmith/flagsmith/pull/9181): set `FLAGSMITH_FRONTEND_URL` in the official `docker-compose.yml`, so the CLI login opens the right page.

## Tested with

Flagsmith 2.295.2 (official `docker-compose.yml`, `postgres:15.5-alpine`), Flagsmith Python SDK 6.7, Docker Compose 2.40, Python 3.12, macOS. Every fix was applied and undone on a live server. Signing in with email and password is tested. Signing in with an Organisation API key (`FLAGSMITH_API_KEY`) is built in but not tested yet.

## Development

```sh
uv venv && uv pip install -e . pytest
.venv/bin/python -m pytest      # 45 tests: every check, fix plan, setup-file edit and self-test outcome, against fake server states
```

## License

MIT, see [LICENSE](LICENSE).
