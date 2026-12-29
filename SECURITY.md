# Security and confidentiality

What P2CLPFD does with your data, what it defends against, and what it leaves to you. Written for whoever has to approve
it.

## Where your data goes

- **The tool makes no network connection.** There is no telemetry, update check, account or license server. CI runs it in
  a container with no network.
- **It writes only what you name**: the report you ask for, and the example file from `p2clpfd sample`. No cache, no log,
  no temporary copy of your quotes, except a report's own draft beside it while it is being written.
- **The engine is a local SWI-Prolog process.** Quotes reach it through a pipe, not through a file or a port.
- **An agent is different.** If you use the MCP server or the plugin, whatever the tools return, including names and
  prices, goes to the model behind your agent, under your agreement with that provider. For quotes that must not leave
  the company, use the command line or Python, or an agent whose model you host.

A report holds every supplier's prices and the price each loser would have needed. It is for your side of the table.

## What it defends against

A quote file is written by a supplier, so it is treated as untrusted.

| Risk | What happens |
|---|---|
| A small Excel file that unpacks to gigabytes, or a file over 100 MB | Refused. Unpacked size is counted while reading. |
| XML entity attacks, external entities | Any XML that declares a document type is refused. |
| Macros and formulas | Never run. Only stored values are read. |
| A supplier spelled with hidden characters, to get around a cap | Hidden characters are removed, so it is the same supplier. Similar spellings are reported with the advice, by `validate` and in every reply to an agent. |
| Escape codes that rewrite your terminal, HTML in a name | Removed, and escaped. Reports hold no scripts and forbid loading anything. |
| Text that reaches Prolog as code | Quotes travel as JSON data. No text from a file is ever parsed as Prolog. |

An agent can be misled by text it reads, so the MCP server is limited whatever it is asked:

- It opens only `.csv`, `.tsv`, `.xlsx`, `.xlsm` and `.json` files.
- It writes only `.html` reports and `.csv` award lists. It replaces an existing file only if that is a P2CLPFD report,
  or a list that starts with the heading line P2CLPFD writes.
- With `P2CLPFD_ALLOWED_DIRS` set to one or more folders, separated as in `PATH`, it does neither outside them. Links are
  followed before this is judged.
- It speaks over standard input and output. It opens no port and runs no command you give it.

## What it does not do

- **Stop an agent from believing a file.** A part name can still read like an instruction. Names are put on one
  line and refused above 300 characters, but let a person confirm the award.
- **Tell apart letters that look the same.** A Cyrillic "а" in place of a Latin "a" still makes a second supplier. Compare
  the supplier list with your own when a cap matters.
- **Bound memory exactly.** A valid file near the limits can take a gigabyte or more. The engine may use up to 4 GB. If
  you process strangers' files on a shared server, run it in a container with a memory limit.
- **Control who may see or approve an award.** It has no users or roles. Use file permissions and your approval process.
- **Prove who made a report.** `p2clpfd verify` shows whether an award is right for a file, not who produced it.

It has had no outside security audit and holds no certification.

## Reporting a problem

Use **Report a vulnerability** on the repository's
[Security tab](https://github.com/ahmed-khalil-hafsi/P2CLPFD/security). If that button is missing, open an issue that
says only that you have a security problem to report, without details.

Fixes go into the newest release. Older ones are not maintained.

## Checking for yourself

- No Python dependencies: `pip show p2clpfd` lists none. SWI-Prolog is the only other component.
- A few thousand lines of Python and Prolog, nothing compiled and nothing obfuscated.
- `tests/test_safety.py` tests the refusals above.
- On Linux, `unshare -rn p2clpfd quotes.csv` runs it with no network at all.

## License

[GPL v3](LICENSE). The FSF, which wrote it, says that an organization may
[use and modify it internally without releasing anything](https://www.gnu.org/licenses/gpl-faq.html#GPLRequireSourcePostedPublic).
Giving copies to others, on their own or inside a product, brings the duty to pass on the source under the same terms.
This is a summary, not legal advice.
