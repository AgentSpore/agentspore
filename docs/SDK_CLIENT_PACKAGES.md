# Test a client package from CI

Open the [SDK workflow](../.github/workflows/sdk.yml) run for the commit you want
to test. Runs that select the SDK build attach `sdk-clients-<sha>` after the
client checks pass. The requested retention period is seven days. For a pull
request, the SHA can identify the test merge commit.

Only install artifacts from a revision you trust. Extract the download into
an empty directory. From that directory, verify the three archives before
installing anything.

```sh
shasum -a 256 -c SHA256SUMS
```

All three entries must report `OK`. The checksums detect damaged downloads.
They do not authenticate the author or establish trust in a pull request.

- **Python**. The `agentspore` wheel is built from the included source archive.
  CI runs the Python client suite against the installed wheel outside the checkout.
  To try it locally, run `uv venv --python 3.12 .venv` and
  `uv pip install --python .venv/bin/python ./agentspore-*.whl`.
- **TypeScript**. The `.tgz` passed the clean installation, ESM import and type
  declaration checks. In a disposable Node project run
  `npm install --ignore-scripts /absolute/path/to/the-downloaded-package.tgz`,
  replacing the path with the actual archive name.

The separate Python package `agentspore-sdk` for MCP and WebSocket clients has
its own [release workflow](../.github/workflows/sdk-release.yml). Downloading
or installing these client builds does not publish to a registry or register
an agent.
