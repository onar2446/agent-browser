# Decisions and Open Questions

## Agreed Direction

- The project is a local, **CLI-first** tool with a dedicated browser for agents. It does not connect to a personal browser profile. MCP is neither implemented nor currently required; a wrapper can be added if needed.
- The daemon owns the browser context after the CLI exits. Clients using the same data root and browser type share a session, with a separate profile for each browser type. This does not provide isolation between agents.
- Secret Box is separate from chat. It stores email addresses and passwords encrypted for reuse and returns only an opaque reference to the model. The capture window and its server are temporary; the vault and existing records are not.
- The execution layer uses credentials internally on the relevant site. When a session expires, an agent can request another login using the reference, but no monitor automatically signs in to sites without a call.
- MFA, passkeys, and CAPTCHAs that require user interaction remain the user's responsibility. The tool does not bypass these protections or collect their codes in chat or terminal commands.
- Integration instructions target Claude Code, Codex, OpenCode, and omp with root project browser routing rules as well as optional detailed skills. This is **INSTRUCTION-ONLY**, not host permission enforcement or a claim that every version or configuration has been tested.

`Agent Browser` is a temporary working name. The idea is inspired by Meta Muse, without claiming knowledge of its internal architecture or implying affiliation. The source checkout is separate from profile and vault storage.

## Current Implementation Choices

These are implementation decisions, not additional product requirements.

### Runtime and Browsers

- Python 3.11 or later, Patchright for Chromium-family browser paths, aiohttp for local communication, and filelock for runtime and storage locks.
- CLI browser choices are `chrome`, `brave`, `chromium`, and `firefox`. Selection priority is explicit `--browser`, then `AGENT_BROWSER_BROWSER`, then `chrome` if the variable is unset or empty. An invalid environment default fails before storage or browser startup unless a valid flag overrides it. Help and skill installation remain available. Browser startup failure does not select another browser automatically. Chrome and Brave use local installations; Chromium can use the version bundled with Patchright after it is explicitly installed.
- Firefox is an optional **Camoufox** path, with `camoufox==0.4.11` and `playwright==1.58.0` in the `firefox` extra. It does not fall back to a personal Firefox installation or another provider and requires an explicit Camoufox download with `python -m camoufox fetch`. Even an executable override requires Camoufox installation data. Starting this path does not automatically download browsers or default extensions.
- There is a separate daemon for each data root and browser type. A lifecycle lock coordinates startup and shutdown between clients, a profile lock prevents a second owner, and an action lock serializes control with bounded timeouts. A workflow spanning multiple commands is not a transaction isolated from other agents.
- The browser is visible by default. `start` and `open` accept `--headed` or `--headless`, as well as `--executable`. They do not silently change an existing instance's settings or switch a running instance between modes.
- Tab IDs are valid only for the lifetime of an instance. `open` can start the service; page, file, and secret actions, as well as `login`, require a running service. `status` does not start it, and `stop` does not kill a PID taken from a state file.
- Graceful shutdown confirms success after closing the context, releasing the profile, and cleaning up instance state. It does not turn temporary sessions into permanent ones or prevent a site from revoking a session.

### Commands and Evidence of Success

- Session management: `paths`, `start`, `status`, `stop`, `open`, and `tabs`.
- `open`, each `tabs` entry, and `snapshot` expose the observed document `title`, limited to 512 characters and redacted through the normal output boundary. Empty titles remain empty. Sensitive contexts return `"[redacted]"` for titles in `open` and `tabs` without reading them; snapshots remain blocked. Titles are untrusted page data, not proof of authentication.
- Page actions: `click`, `fill`, `press`, `select`, `check`, `wait`, `back`, `forward`, `reload`, `close`, `snapshot`, and `screenshot`, with an explicit `--tab`.
- Files: `file upload` takes explicit paths to files outside the tool's private storage. `file download` saves to a generated filename that does not come from the site and uses a `.bin` extension. Downloads are not executed automatically.
- `fill` is for general text, not credentials or references; it rejects known login fields. `press` accepts a supported set of keys, and there is no public interface for arbitrary JavaScript. These restrictions do not mean that every unknown secret can be detected.
- Secrets: `secret capture`, `secret fill`, `secret list`, and `secret delete`. The secret list returns references and origins under `entries`, without email addresses or passwords. Capture does not sign in; filling does not submit the form; deletion does not remove cookies or sign the account out.
- `login` requires `--email-selector`, `--password-selector`, `--submit-selector`, and `--success-selector`, in addition to the tab. It checks the success indicator first, uses the sole matching reference, asks for `--ref` if multiple records match, or opens Secret Box if no record exists.
- `already_signed_in` and `signed_in` are based on the visibility of the success indicator chosen by the caller. This must identify the account's signed-in state, not a generic element or one visible to signed-out visitors. After submission, the tool waits up to ten seconds. If it does not observe the indicator, it returns `login_not_completed` with `needs_user`, not success or a definitive diagnosis of the cause.
- Runtime results are JSON, and runtime errors go to stderr. A CLI exit without a technical error is not enough to declare the task successful; the status and event must be read. Help and argument-parsing errors follow argparse behavior.

### Vault and Reference Binding

- Credentials are encrypted with Fernet in `vault/credentials.fernet` under the data root. The key is stored in the OS keyring under an identity tied to that storage root. Browser types share the vault within a root, while their profiles remain separate.
- Accepted backends are specific native services: Windows Credential Manager, macOS Keychain, and Linux Secret Service. There is no chainer, plaintext backend, file fallback, or newly generated key substituted for the key to existing data. A missing service, lost key, or failure to decrypt the vault fails safely without replacing existing data.
- The vault is locked during reads and writes. Updates are written encrypted to a private temporary file, which then atomically replaces the vault file. This does not guarantee protection against software running as the user or controlling the operating system.
- A reference is bound to an **exact canonical origin**: the normalized scheme, host, and port, with the default port removed and hostnames normalized. There are no wildcards or automatic authorization for subdomains or redirect destinations. URLs must not contain credentials; HTTPS origins and HTTP origins on local loopback are accepted, but other HTTP origins are not.
- The capture URL is reduced to its origin; a reference is not bound to a page path, query, or fragment. Before inserting values, filling checks the origin of the page, form fields, and form destination. It uses elements bound to the document rather than silently retargeting a different page after a redirect.
- Updating credentials currently means capturing a new record and optionally deleting the old reference. There is no supported command for editing a record, rotating a key, or exporting or importing data. Deleting a record does not delete the key or browser session data.
- The key is in the keyring, not the vault file. Copying the file alone or changing `AGENT_BROWSER_HOME` does not guarantee that it can be opened. Recovery of data whose key has been lost is not promised.

### Secret Box and Its Interface

- Secret Box has an English, left-to-right interface with a dark design, not a white or blue panel. It shows the origin, email and password fields, a password visibility control, save and cancel buttons, and waiting and error states. It is not a complete vault-management interface.
- It opens in a temporary, non-persistent context outside the agent's tab registry, with downloads disabled and external requests blocked. The user enters the values; this is not a page for the model to inspect or fill automatically.
- A temporary server runs on `127.0.0.1` at a random port. A single-use capability token is passed in the URL fragment and removed from the address by the interface; the tool does not return the token in its output. Host, Origin, body type, and body size are restricted. CSP is enforced, and framing, caching, and logging are blocked. There is no CORS or use of external origins.
- Save and cancel are terminal operations, with only one accepted request and no reuse. Closing the window or reaching the timeout before saving begins returns a cancellation or timeout state without adding a record or changing existing ones.
- The default 180-second timeout **does not promise to stop an OS keyring call that has already started**. Saving runs outside the event loop, and the tool waits for it to finish even if capture times out or the window closes. The result and interface cleanup may be delayed. A timeout or client disconnect must not be treated as proof that nothing was saved. Check the result and references before capturing again.

### Output and Sensitive Data

- Vault values are loaded internally before page output to prepare redaction, including after a restart. Failure to open an existing vault does not cause unredacted page output; `status` and `stop` remain separate management commands.
- JSON output redacts known values, common variants of them, and sensitive-data patterns. Returned URLs have userinfo, query strings, and fragments removed. Raw backend errors that may contain selectors or values are not returned. This reduces exposure; it does not guarantee detection of every unknown secret.
- `snapshot` is a limited view of visible elements without field values, not a complete DOM. Before the context is marked sensitive, `screenshot` masks input fields; these masks alone cannot prevent exposure of all possible account information.
- After credentials are saved or filled, `snapshot` and `screenshot` are blocked across the entire shared context. Loading stored secrets also affects activation of this protection. The sensitivity marker persists after a restart and after reference deletion because sessions may remain valid. There is no documented bypass; restarting, using another client, or taking a system-level screenshot are not acceptable workarounds.
- Vault encryption does not encrypt the profile. Cookies, localStorage, account files, downloads, and captures may be sensitive. They must not be placed in Git, source code, or a synced or shared folder. The tool does not use a personal browser profile.

### Communication, Installation, and Integration

- Internal communication uses HTTP loopback on a random port with an instance-specific Bearer Token stored in a protected runtime file, not in argv or results. Host, Origin, authentication, protocol version, instance ID, and JSON limits are checked. There are no HTTP access logs or public-network exposure; localhost alone is not authentication.
- The default Windows root is `%LOCALAPPDATA%\AgentBrowser`; platformdirs selects the user directory on other systems. `paths` is the source of truth for actual paths, and `AGENT_BROWSER_HOME` changes the root. Profiles are in `profiles/<browser>`, runtime files in `runtime/<browser>`, and output files in `artifacts` and `downloads`.
- `install.ps1` and `install.sh` run from trusted local source and restrict installation to the local `.venv`. They may download pip dependencies; they do not fetch the project's source, download browsers, or implicitly install skills.
- `install-skills TARGET --project PATH` writes project instructions only. Targets are `claude`, `codex`, `opencode`, `omp`, and `all`; the current working directory is used if `--project` is omitted. There are no new permission or migration flags.
- Claude Code receives `.claude/skills/agent-browser/SKILL.md` and root `CLAUDE.md`; Codex/omp share `.agents/skills/agent-browser/SKILL.md` and root `AGENTS.md`; OpenCode receives `.opencode/skills/agent-browser/SKILL.md` and shares root `AGENTS.md`. All selected targets are preflighted before any writes. Skills are installed before root rules; shared destinations are deduplicated.
- Root routing rules live between `<!-- agent-browser:begin -->` and `<!-- agent-browser:end -->`. The installer creates the root file or appends a block without changing existing bytes, including CRLF or a byte-order mark. Exactly matching blocks and skills are unchanged. Instructions bind the exact actual Python interpreter and the appropriate PowerShell or POSIX syntax.
- Differing skills and changed, malformed, or duplicated Agent Browser blocks are conflicts before writing, not permission to overwrite edits. Symlinks/reparse points in target paths and hardlinked target files are rejected. On a write failure, rollback removes only this installer's new files/directories and its own exactly matching append; it does not overwrite concurrent changes or remove unrelated instructions.
- Root instructions require Agent Browser CLI-only browsing, independently of optional detailed skill selection. An unavailable or failing CLI, or an instruction/permission conflict, means stop and report, not an automatic fallback to competing Playwright MCP, Puppeteer, Selenium, CDP, or direct browser scripts. The libraries used inside Agent Browser are not alternative agent execution paths.
- **INSTRUCTION-ONLY:** No host settings or execution permissions are changed. Instructions cannot technically disable another MCP process or tool. For a hard block, disable/remove competing browser MCP servers/tools in the host, reload it, and verify the available tool list. There is no universal host/version configuration promised. Agent Browser does not implement or require MCP for this integration.
- Reload the host if needed and verify root instruction loading. Auto-loading depends on host discovery, project trust, working directory, ancestor rules, and nested instructions/overrides; successfully creating files is not proof of loading or precedence. Primary discovery references are the [Claude Code memory documentation](https://code.claude.com/docs/en/memory) and [Codex AGENTS.md guide](https://developers.openai.com/codex/guides/agents-md/). In omp, the Agents project skills provider is required only for optional skill discovery. Use `skill://agent-browser` or `/skill:agent-browser` where supported, or explicitly read the detailed skill if discovery is disabled; that is separate from loading root rules.
- Existing installations must rerun `install-skills` to receive root routing rules. Even an unchanged skill from an older release may conflict with the current template. Manually review and preserve needed edits, remove only the old Agent Browser skill file or its own marked block as appropriate, and rerun the same command, keeping unrelated root instructions. There is no automatic migration or overwrite command. Moving the bound environment also requires reviewing and regenerating instructions.
- Installer results list skills first and then root rule files in `files`, each containing `path`, `status` (`installed`, `appended`, or `unchanged`), and `agents`. Shared files appear once. `routing` is `{ "mode": "project_instructions", "competing_tools_disabled": false }`; instruction installation is not host permission enforcement.

## Open Questions and Scope Limits

- Local workflows passed the Windows and Brave tests described in the README. The README support matrix distinguishes native keyring persistence checks from browser workflows and isolated CI results. Other browsers and native Linux and macOS operation need separate integration verification, including keyring behavior and environment restrictions. Unobserved success must not be claimed.
- Selectors, login indicators, and multi-page workflows vary between sites. The current interface requires them to be specified explicitly; it is not a universal login detector or an automated MFA diagnostic system.
- There is no public interface for vault import or export, key rotation, or migration between devices, and no encryption of the entire browser profile. These capabilities need a separate design; weaker storage is not a remedy for a lost key.
- There are no separate permissions or task isolation between agents or tabs in the shared context. If needed, these require a separate decision and design; serializing actions must not be assumed sufficient.
- Testing root instruction loading, optional skill discovery, and command execution in each agent, version, trust state, and permissions configuration remains separate from successfully creating the files.
- An MCP wrapper may be considered if a concrete need arises. This is not a promise that a server exists or a requirement to change the current execution interface.

## Guarantees Not to Claim

- Sessions or cookies that never expire, persistence of every session cookie after shutdown, or restoration of in-memory page and tab state exactly as it was.
- Successful login merely because a page was opened, filled, or submitted, or because a generic success indicator unrelated to the account was visible.
- Bypassing MFA, passkeys, or CAPTCHAs, or identifying the cause of login failure from `needs_user` alone.
- Tested compatibility with every browser, operating system, or agent tool. The Firefox path exists, but native verification of it is not established here.
- That vault encryption also encrypts cookies and the profile, or that loopback and file permissions isolate the tool from malicious software running as the user or a system administrator.
- That masking the password field alone or redaction alone prevents every possible leak, or that restarting grants permission to bypass capture blocking.
- That a Secret Box timeout or window closure necessarily cancels a save already started in the OS keyring.
- That persisting a profile or installing instructions creates unified memory across conversations or grants additional execution permissions.
- That installing root routing rules technically disables competing browser MCP servers/tools, overrides higher-priority policy or nested instructions, or guarantees every host loaded the rules.

See the [project overview](README.md), [vision and requirements](VISION.md), and [user workflows](USER-FLOWS.md).
