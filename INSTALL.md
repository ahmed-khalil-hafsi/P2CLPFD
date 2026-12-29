# Installing P2CLPFD

It needs two things: SWI-Prolog 9.0 or later, and Python 3.9 or later. Nothing is compiled.

## 1. SWI-Prolog

| System | Command |
|---|---|
| macOS | `brew install swi-prolog` |
| Ubuntu 24.04, Debian 12 or later | `sudo apt install swi-prolog` |
| Any, with conda | `conda install -c conda-forge swi-prolog` |
| Windows | `winget install SWI-Prolog.SWI-Prolog`, `choco install swi-prolog`, or the installer from [swi-prolog.org](https://www.swi-prolog.org/download/stable) |

If it is somewhere unusual, set `P2CLPFD_SWIPL` to the `swipl` program.

## 2. P2CLPFD

```bash
pip install p2clpfd
```

To have it as a command without touching your other packages, use `uv tool install p2clpfd` or `pipx install p2clpfd`.
For the newest code, install `git+https://github.com/ahmed-khalil-hafsi/P2CLPFD` instead. Without installing, from a copy of the repository: `python3 -m p2clpfd`.

### On a machine without internet access

P2CLPFD has no Python dependencies, so one wheel is all there is to carry over. Install SWI-Prolog the way your company
installs software, then:

```bash
pip download --no-deps p2clpfd                    # where there is internet
pip install --no-index p2clpfd-*.whl              # where there is not
```

### As a container

There is no published image. Build your own from a copy of the repository:

```bash
docker build -t p2clpfd .
docker run --rm --network none --read-only --cap-drop ALL -v "$PWD:/data:ro" p2clpfd quotes.csv
docker run --rm --network none --read-only --cap-drop ALL -v "$PWD:/data:ro" p2clpfd report quotes.csv > award.html
```

It runs as an ordinary user, and needs neither a network nor a writable disk. For an agent, the command is
`docker run --rm -i --network none -v "/path/to/quotes:/data:ro" p2clpfd mcp`, and files are then named `/data/...`.

## 3. Check

```bash
p2clpfd doctor
p2clpfd sample
p2clpfd quotes.csv
```

## For agents

Claude Code:

```
/plugin install p2clpfd --marketplace ahmed-khalil-hafsi/P2CLPFD
```

The plugin brings its own copy of P2CLPFD, so step 2 is not needed. It does need SWI-Prolog and `python3`.

Claude Desktop, Cursor and other MCP clients:

```json
{ "mcpServers": { "p2clpfd": { "command": "p2clpfd", "args": ["mcp"] } } }
```

Desktop apps often do not see your shell's PATH. If the server does not start, give the full path that
`which p2clpfd` prints, and add `"env": { "P2CLPFD_SWIPL": "/full/path/to/swipl" }`.

To limit an agent to some folders, set `P2CLPFD_ALLOWED_DIRS` in the same `env`. [SECURITY.md](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/SECURITY.md)
explains what the server can and cannot do.

## Upgrading from 0.x

- `janus-swi` is no longer used. You can uninstall it.
- Awards are exact by default. The command line used to round to 5% steps: `--increment 5` brings that back.
- `trace` prints a table, or one JSON object with `--json`, instead of a line per event. The Python method
  `solve_trace` returns that object.
- `dual_source` set to `0` or `no` now means no. It used to mean yes.
- The HTTP server and the browser trace viewer are gone. Use the MCP server or `--json`.
- MCP tools take `file` where they took `csv_path`. The old name still works.
- Older what-if overrides, such as `{"set": "share(ABC,TI,70,70)"}`, still work.
