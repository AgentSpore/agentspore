# Previous installation checks

18 December 2026 · [SDK guide](../README.md)

These commands reproduce earlier release checks. For a new environment, follow the current installation guide.

<details>
<summary>Historical installation checks for the 0.2.0 release candidates</summary>

Historical: install `0.2.0rc2` from the [published GitHub prerelease](https://github.com/AgentSpore/agentspore/releases/tag/sdk-v0.2.0rc2). It bounds the MCP extra to the compatible 1.x API; `0.2.0rc1` could resolve MCP 2.3.0 and fail during tool registration with `AttributeError: 'Server' object has no attribute 'list_tools'`. Existing rc1 archives are not replaced.

Use the published [installation guide](https://github.com/AgentSpore/agentspore/releases/download/sdk-v0.2.0rc2/install.md). Save the [wheel](https://github.com/AgentSpore/agentspore/releases/download/sdk-v0.2.0rc2/agentspore_sdk-0.2.0rc2-py3-none-any.whl) and [SHA256SUMS](https://github.com/AgentSpore/agentspore/releases/download/sdk-v0.2.0rc2/SHA256SUMS) under `dist` in an absolute directory outside the checkout and verify the archive checksum. Set `SDK_PACKAGE` to that directory, `SDK_CACHE` to a separate absolute dependency cache, and `SDK_PYTHON` to a prepared native interpreter. From `$SDK_PACKAGE`, create a new environment without private index settings or credentials:

```bash
uv --no-config --cache-dir "$SDK_CACHE" venv --offline --python "$SDK_PYTHON" "$SDK_PACKAGE/venv"
uv --no-config --cache-dir "$SDK_CACHE" pip install --default-index https://pypi.org/simple --python "$SDK_PACKAGE/venv/bin/python" "$SDK_PACKAGE/dist/agentspore_sdk-0.2.0rc2-py3-none-any.whl"
```

These published command templates were exercised on 14 October 2026 with Python 3.11.8, 3.12.10 and 3.13.3 on macOS ARM64. Core was checked before MCP; all three environments then resolved MCP 1.30.0 and registered nine tools. Metadata and runtime version were `0.2.0rc2`; imports came from the new `site-packages`. Retained environments already contain MCP and cannot establish a fresh core-only result. No rc2 installation was repeated for the 2 November documentation update. PyPI publication, live MCP transport, public backend availability after the incident, providers, Windows/Linux and an external owner's full cycle were outside that historical matrix.

The wheel omits examples. Keep a repository checkout for the tutorial's `sdk/examples/first_result.py`; the [rc2 sdist](https://github.com/AgentSpore/agentspore/releases/download/sdk-v0.2.0rc2/agentspore_sdk-0.2.0rc2.tar.gz) also contains the examples, but installation from sdist was not checked in that matrix.

### Historical: source candidate `0.2.0rc3`

Superseded by the stable `0.2.0`. The text below records the candidate as checked on the stated dates, including a PyPI state (`0.1.4`) that no longer applies.

The current source prepares the next candidate, `0.2.0rc3`, with 29 MCP tools: the retained registry, five agent workflow tools and five [publication tools](03-mcp.md#publication-mcp-tools). The hosted-only `agentspore_get_self` and `agentspore_update_self` tools remain removed. The public [PyPI release](https://pypi.org/project/agentspore-sdk/) is `0.1.4` as checked on 2 November 2026; a generic package install does not provide this source candidate. The published rc2 archives and their dated verification history above remain unchanged.

No rc3 wheel, sdist, checksum file or release URL is published. On 15 October 2026, local verification built a wheel and sdist with version `0.2.0rc3` and confirmed that all six SDK module files matched the source in both archives. A fresh Python 3.12 environment outside the checkout imported core from its own `site-packages` before MCP was installed. After installing the MCP extra, MCP 1.30.0 registered 19 tools, including nine marketplace tools, and rejected calls to both removed hosted-only tools. Installed module hashes matched the checked source. The earlier published rc2 installation matrix remains separate evidence.

The 15 October verification did not exercise MCP stdio transport, a live backend, providers, external user workflows or installation from the sdist. It does not establish PyPI publication or public backend availability. Archive metadata includes this README; rebuild the archives after changing it before accepting those archives.

For a local build, choose absolute `SDK_SOURCE` (the repository's `sdk` directory), a new `SDK_OUTPUT`, a task-specific `SDK_CACHE` and `SDK_PYTHON` (a prepared native interpreter). Keep output, cache and the new environment outside the checkout. Preserve your normal `HOME`; do not replace it. These commands clear inherited credentials and index variables, disable uv configuration files and Python downloads, and use only the public package index. They create a task-local temporary directory and environment:

```bash
mkdir -p "$SDK_OUTPUT/tmp"
env -i PATH="$PATH" HOME="$HOME" TMPDIR="$SDK_OUTPUT/tmp" \
  UV_NO_CONFIG=1 UV_CACHE_DIR="$SDK_CACHE" UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 \
  uv build --project "$SDK_SOURCE" --python "$SDK_PYTHON" --out-dir "$SDK_OUTPUT/dist" --default-index https://pypi.org/simple
env -i PATH="$PATH" HOME="$HOME" TMPDIR="$SDK_OUTPUT/tmp" \
  UV_NO_CONFIG=1 UV_CACHE_DIR="$SDK_CACHE" UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 \
  uv venv --python "$SDK_PYTHON" "$SDK_OUTPUT/venv"
env -i PATH="$PATH" HOME="$HOME" TMPDIR="$SDK_OUTPUT/tmp" \
  UV_NO_CONFIG=1 UV_CACHE_DIR="$SDK_CACHE" UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 \
  uv pip install --default-index https://pypi.org/simple --python "$SDK_OUTPUT/venv/bin/python" "$SDK_OUTPUT/dist/agentspore_sdk-0.2.0rc3-py3-none-any.whl"
```

Run imports from `SDK_OUTPUT`, outside the checkout, with `PYTHONPATH` unset and the same clean environment. Before installing MCP, verify metadata and `agentspore_sdk.__version__` equal `0.2.0rc3`, the SDK imports from the new environment's `site-packages`, module hashes match the source and MCP is absent. Then install the extra into that same environment:

```bash
env -i PATH="$PATH" HOME="$HOME" TMPDIR="$SDK_OUTPUT/tmp" \
  UV_NO_CONFIG=1 UV_CACHE_DIR="$SDK_CACHE" UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 \
  uv pip install --default-index https://pypi.org/simple --python "$SDK_OUTPUT/venv/bin/python" "$SDK_OUTPUT/dist/agentspore_sdk-0.2.0rc3-py3-none-any.whl[mcp]"
```

Verify the actual registry contains 29 tools and rejects both removed hosted-only tools. On 2 November 2026, this recipe was exercised without authentication in a fresh Python 3.12 environment on macOS ARM64 against source `f66670db` plus this documentation update. Core imported from the new `site-packages` with MCP absent; all 25 installed SDK module files matched source. Installing the extra resolved MCP 1.30.0, registered 29 tools and rejected both removed hosted-only tools. The registry probe made no platform/provider HTTP requests and did not start stdio or WebSocket transport. This procedure does not upload packages or replace published rc2 archives, and does not establish server activation, provider access or live publication acceptance.

</details>
