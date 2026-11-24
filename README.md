# Flagsmith Doctor

Check a self-hosted [Flagsmith](https://github.com/Flagsmith/flagsmith), explain problems in plain English, and fix what's safe.

Built by **Toggle Tribe** for the WeMakeDevs "Toggle Wars" hackathon (Track 3: Build on Open Source Flagsmith).

> Work in progress. Today: the live self-test. Coming next: the checks, the report card page, and approve-to-fix.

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

## License

MIT
