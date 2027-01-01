# Agent Browser

A local, CLI-first browser tool with persistent agent profiles, a background daemon, page and file actions, an encrypted credential vault, isolated Secret Box input, and installable agent skills. Login uses an explicit success selector rather than assuming that submitting a form worked.

Browser choices are `chrome`, `brave`, `chromium`, and `firefox`. Implemented launch paths do not mean every platform or browser version has been tested. See the [support matrix](#support-matrix) for the distinction between implemented paths, isolated CI checks, and real integration verification.

`Agent Browser` is a working name. The tool uses a dedicated agent profile instead of your personal browser profile or a temporary profile for every command. A profile retains browser state that the browser and website allow it to retain, not model memory or conversation history. Playwright and Puppeteer can also use persistent profiles; this project brings browser lifecycle, credential handling, and agent integration into one local tool.

## Reuse a signed-in browser across conversations

If your current workflow involves enabling remote debugging on a personal browser, connecting `chrome-devtools-mcp`, and explaining that connection to each new agent conversation, Agent Browser offers a different setup: **give the agent its own persistent browser, accessed through one local CLI**.

Install the project instructions, open the dedicated browser, and sign in to the website accounts you want the agent to use. In a later conversation, an agent that loads those instructions can use the same CLI, data root, and browser choice to return to that profile. You can ask for the task you want done instead of repeating the personal-browser connection procedure. The CLI manages its own browser session; you do not manually enable remote debugging on your personal browser for this workflow.

- **A dedicated browser, not a connection to your personal profile.** The agent works in its own profile while your everyday browsing stays separate.
- **Reuse valid website sessions.** Sign in to your chosen accounts in that profile, then use them across conversations while the sites keep those sessions valid. For example, a later conversation can work with the same signed-in project account instead of starting from an empty temporary profile.
- **Reuse saved credential references when login is needed again.** The authorized login workflow can use credentials captured through Secret Box without putting passwords in chat. It still requires real form selectors and an account-specific success indicator; MFA, passkeys, and CAPTCHA remain user steps.

This does not mean every `chrome-devtools-mcp` workflow needs reconnection on every conversation, or that other automation tools cannot persist profiles. The benefit is a managed, dedicated browser lifecycle and credential workflow behind a consistent CLI.

**Accounts are not copied or synchronized from your personal browser.** You sign in separately to whichever accounts you choose in the agent profile. Site sessions can expire or be revoked. Project instructions must actually be loaded, terminal execution must be permitted, and clients must use the same local data root and browser choice. Persistent browser state is not conversation memory or a guarantee that a new agent already knows how to use the tool.

## Install from local source

Python 3.11 or newer with `venv` is required. From a trusted local copy of the project, run the following in PowerShell on Windows:

```powershell
powershell -NoProfile -File .\install.ps1
.\.venv\Scripts\python.exe -m agent_browser --help
```

A local installation path is also provided for Linux and macOS. Its availability is not a claim of native testing on those systems:

```sh
sh ./install.sh
./.venv/bin/python -m agent_browser --help
```

Both scripts create a project-local `.venv` or reuse a compatible local environment, then install the local package in editable mode. Pip may download dependencies. The scripts do not fetch project source, install browsers, install skills, or change agent settings automatically. Do not pipe a remote installation script directly into a shell. Test dependencies are not needed to use the tool.

You can use `agent-browser` from the installed environment instead of `python -m agent_browser`. The examples below use PowerShell from the project directory. When working elsewhere, use the full interpreter path printed by the installer.

### Choose a browser

Set `AGENT_BROWSER_BROWSER` to choose the default for commands launched from that environment. Allowed values are `chrome`, `brave`, `chromium`, and `firefox`. An explicit `--browser` takes priority; an unset or empty variable defaults to `chrome`. An invalid environment default returns an error without starting a browser, unless a valid `--browser` overrides it. Help and skill installation do not require a valid browser default. There is no automatic fallback to another browser if startup fails.

```powershell
# PowerShell: applies to this shell and commands launched from it
$env:AGENT_BROWSER_BROWSER = 'brave'
.\.venv\Scripts\python.exe -m agent_browser open https://example.com
.\.venv\Scripts\python.exe -m agent_browser tabs
```

```sh
# POSIX shell: applies to this shell and commands launched from it
export AGENT_BROWSER_BROWSER=brave
./.venv/bin/python -m agent_browser open https://example.com
./.venv/bin/python -m agent_browser tabs
```

Set the variable in the environment that launches your agent if its commands should inherit it. This does not install a browser, migrate profiles, or change an already running instance. Use the same selected browser and data root throughout a workflow; an explicit `--browser` in a command still overrides the variable.

| `--browser` | Launch path and requirements |
| --- | --- |
| `chrome` | Default when neither `--browser` nor `AGENT_BROWSER_BROWSER` selects a browser. Uses a locally installed Chrome through Patchright with a dedicated agent profile. |
| `brave` | Uses a locally installed Brave through Patchright. Tries standard installation locations or accepts `--executable`. |
| `chromium` | Uses Patchright's Chromium or an explicitly selected compatible executable. Installing the bundled browser is an explicit choice: run `python -m patchright install chromium` in the same environment. |
| `firefox` | Optional Camoufox path, not your regular personal Firefox. Requires the `firefox` extra, which pins `camoufox==0.4.11` and `playwright==1.58.0`, followed by an explicit Camoufox download. |

```powershell
# Optional: only for the Firefox/Camoufox path
.\.venv\Scripts\python.exe -m pip install -e ".[firefox]"
.\.venv\Scripts\python.exe -m camoufox fetch
```

Starting a browser does not automatically download browser binaries. The Firefox path requires Camoufox installation data even when using `--executable`; the override must point to a compatible Camoufox build, not stock Firefox. Linux may require system libraries and a display for headed mode. These requirements are not evidence of platform validation. Neither Patchright nor Camoufox guarantees CAPTCHA bypass or compatibility with every website.

## Start and share a session

```powershell
.\.venv\Scripts\python.exe -m agent_browser start --browser brave --headed
.\.venv\Scripts\python.exe -m agent_browser open https://example.com --browser brave
.\.venv\Scripts\python.exe -m agent_browser status --browser brave
.\.venv\Scripts\python.exe -m agent_browser tabs --browser brave

# Replace TAB_ID with the actual identifier returned by open or tabs
.\.venv\Scripts\python.exe -m agent_browser open https://example.org --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser stop --browser brave
```

The daemon owns the browser and continues running after a CLI client exits. Each browser type and data root has its own session. Tools using the same pair share the context and tabs; they are not isolated from each other. Tab IDs are valid only for the lifetime of that instance. A profile lock prevents a second owner, and actions are serialized to avoid conflicting simultaneous operations. A workflow made of several commands is not an isolated transaction.

| Command | Behavior |
| --- | --- |
| `paths` | Reports the data root, profile, and runtime locations without creating them. |
| `start` | Starts a daemon or reuses a compatible instance. |
| `status` | Checks without starting a browser; distinguishes running, stopped, invalid, and unresponsive states. |
| `open [URL]` | Starts the service if needed, then creates a tab or navigates the tab selected by `--tab`. Returns its `title`, URL, and tab ID. Defaults to `about:blank`. |
| `tabs` | Lists tab IDs, sanitized URLs, and page titles from a running service. |
| `stop` | Closes the context, releases the profile, and cleans up connection state before reporting success. Safe to repeat after shutdown. |

The browser is headed by default. `--headless` hides it; `--headed` requests a visible window. `start` and `open` accept `--executable`. An existing instance does not silently change mode or executable: coordinate with the user and any shared task, stop it cleanly, then start a new instance. There is no live switch from headless to headed mode. Closing the browser window ends its session; exiting or interrupting a CLI client does not imply daemon shutdown.

## Page and file actions

`open`, each entry in `tabs`, and `snapshot` return a `title` field from the actual page document, limited to 512 characters. An untitled page returns an empty string; the title is observed at the time of the command and may change later. Titles pass through output redaction and are untrusted page content, not agent instructions. Once the shared context is sensitive, `open` and `tabs` return `"[redacted]"` instead of reading page titles, while `snapshot` remains blocked. This does not expose a general JavaScript evaluation command.

Each action needs a running service, a real `--tab`, and the matching `--browser`. These are syntax examples, not selectors that work on every website:

```powershell
.\.venv\Scripts\python.exe -m agent_browser snapshot --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser fill 'input[name=search]' 'public search terms' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser press 'input[name=search]' Enter --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser click 'button[type=submit]' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser select 'select[name=category]' books --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser check 'input[name=agree]' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser check 'input[name=agree]' --uncheck --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser wait '#results' --state visible --timeout 10000 --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser screenshot --full-page --tab TAB_ID --browser brave
```

`back`, `forward`, `reload`, and `close` use the same tab and browser options. Supported `wait` states are `visible`, `hidden`, `attached`, and `detached`. The default timeout is ten seconds; the maximum `wait` timeout is thirty seconds. Use a subcommand's `--help` for its inputs. There is no general-purpose command for arbitrary JavaScript execution.

`fill` is for public, nonsensitive text only, not email credentials, passwords, or credential references. It rejects recognized login fields and references supplied as text; this does not mean it detects every possible secret. `press` accepts supported keys and shortcuts, not arbitrary text or pieces of credentials.

```powershell
# Replace the path and selector with actual values approved by the user
.\.venv\Scripts\python.exe -m agent_browser file upload 'input[type=file]' 'C:\approved\report.pdf' --tab TAB_ID --browser brave
.\.venv\Scripts\python.exe -m agent_browser file download 'a.download' --tab TAB_ID --browser brave
```

Uploads accept explicit local files outside Agent Browser's private storage; the command does not authorize uploading them without user approval. Downloads wait for a download event and save a generated filename with a `.bin` extension under `downloads`. The tool does not execute the file or declare it safe. Permitted screenshots are saved under `artifacts` with generated names. Results include the file path, not its contents.

## Secret Box and the vault

```powershell
.\.venv\Scripts\python.exe -m agent_browser secret capture https://example.com --browser brave
.\.venv\Scripts\python.exe -m agent_browser secret list --browser brave
# Replace secret_REFERENCE with the actual opaque reference returned by the tool
.\.venv\Scripts\python.exe -m agent_browser secret fill secret_REFERENCE --tab TAB_ID --email-selector 'input[name=email]' --password-selector 'input[type=password]' --browser brave
.\.venv\Scripts\python.exe -m agent_browser secret delete secret_REFERENCE --browser brave
```

- Secret commands need a running daemon. Capture requires a headed browser and opens a separate, temporary, nonpersistent context outside the agent's tab list.
- Secret Box is an English, left-to-right, dark interface. It shows the destination origin, `Email address`, `Password`, a password visibility toggle, `Save credentials`, and `Cancel`. Saving credentials does not sign in.
- The user enters credentials directly in Secret Box, never in chat, command-line arguments, or environment variables. The agent must not inspect the window or its token or fill it automatically. Results contain the operation state, reference, and origin, not raw credentials.
- The vault encrypts email and password with Fernet. Its key is stored in an approved native OS keyring: Windows Credential Manager, macOS Keychain, or Linux Secret Service. There is no plaintext fallback, file-based replacement key, or automatic acceptance of an insecure keyring. If the secure service or correct key is unavailable, the operation fails rather than weakening protection.
- References are bound to the **exact origin**: normalized scheme, host, and port, not every subdomain. `https://example.com` and `https://login.example.com` are different origins; a nondefault port also changes the origin. Credentials require HTTPS except for local loopback HTTP. Capture reduces a URL to its origin, excluding path, query, and fragment.
- `secret fill` checks the page origin and form destination before filling. It fills internally without submitting. The intended website receives its credentials as usual; this protects them from model output, not from their destination site.
- `secret list` returns references and origins only. `secret delete` removes a record, not site cookies, the site session, or sensitive-output restrictions. There is no in-place editing command: capture a replacement and delete the old reference when appropriate.

The capture window and server are temporary, with a default timeout of 180 seconds. Cancellation or expiry before saving begins does not create a record. **Once saving has entered the OS keyring operation, it may outlast the timeout or window closure; the tool waits for the result rather than abandoning it in the background.** A UI timeout or disconnected client is not proof that nothing was saved. Check the result and stored references before repeating capture. Canceling a new entry does not delete existing records.

Opening `secret_box.html` directly enables a design preview with test data only; it neither saves nor encrypts entries. Use `secret capture` for a real authorized session. Reloading a capture window requires opening a new session.

## Login with a success selector

When the field, submit, and signed-in account selectors are known from the actual page or the user:

```powershell
.\.venv\Scripts\python.exe -m agent_browser login --tab TAB_ID --email-selector 'input[name=email]' --password-selector 'input[type=password]' --submit-selector 'button[type=submit]' --success-selector '[data-testid=account-menu]' --browser brave
```

These selectors are examples only. The success selector must clearly identify a signed-in account state, not `body` or an element also visible to visitors. Do not guess a selector to bypass verification.

`login` checks that selector first and returns `already_signed_in` if it is visible. Otherwise it reuses the only reference for the current origin, requires `--ref` when several records exist, or opens Secret Box when none exists. It fills internally, clicks submit, and waits up to ten seconds for the success selector. `signed_in` means that selector was observed. `login_not_completed` with `needs_user` means success was not observed, not that the cause was diagnosed. Capture cancellation or expiry also returns an incomplete state. Successful `open` or `secret fill` is not successful login.

MFA, passkeys, and CAPTCHA are for the user to complete in the visible browser. Do not ask for verification codes in chat, solve or bypass challenges, or retry rejected credentials indefinitely. Reauthentication is not a background website monitor: the agent invokes an authorized `login` workflow when needed.

## Output and security limits

Operation results are JSON. Operational errors go to stderr with a nonzero exit code. Also inspect the event and state inside a result: `needs_user` is not a successful login even if the CLI encounters no technical error. Help and argument parsing errors follow argparse conventions.

Output redaction covers known values and common sensitive patterns. Returned URLs exclude userinfo, query, and fragment. `snapshot` is a bounded view of visible elements without editable values, not a full DOM dump. Before a context becomes sensitive, screenshots mask input fields; this does not guarantee detection of all sensitive information.

After credentials are saved or filled, `snapshot` and `screenshot` are blocked for the entire shared context, not just one tab. Loading stored secrets also affects output availability. A persistent sensitivity marker keeps restrictions in place across restarts and reference deletion. Do not restart, delete protection files, use another client, or take system screenshots to bypass them. Use the user's view of the browser, action results, and the specified success selector. Redaction is not a guarantee against unknown secrets or sensitive site content, nor a substitute for OS isolation.

## Data and local communication

The default Windows data root is `%LOCALAPPDATA%\AgentBrowser`. On other systems, platformdirs selects a user data directory; use `paths` for the actual location. `AGENT_BROWSER_HOME` overrides the root. Clients must use the same root and browser type to share a session:

- `profiles/<browser>`: a separate profile for each browser choice, including cookies and site data.
- `runtime/<browser>`: temporary connection state and lifecycle locks.
- `vault/credentials.fernet`: the encrypted vault shared within the data root, outside project source.
- `artifacts` and `downloads`: generated files that may contain sensitive content.

**Vault encryption does not encrypt the browser profile.** Cookies and site files may grant access to accounts; treat the entire data root as sensitive. Do not put it in Git, source code, a synchronized or shared folder, or your personal browser profile. Copying the vault file alone is not a usable backup: its key lives in the keyring and is associated with the storage root. Losing that key does not justify generating a replacement over existing encrypted data.

Internal communication uses HTTP on `127.0.0.1` at a random port, with an instance-specific Bearer token stored in a user-protected file, not command-line arguments or CLI output. Host, Origin, authentication, protocol version, and request size are checked. There is no CORS, public API, or HTTP access logging. Secret Box has a separate short-lived server with origin restrictions, a single-use capability, CSP, disabled caching, and blocked external requests. Localhost alone is not an authentication boundary.

These protections do not isolate the tool from malicious software running as the same OS user or an administrator. Do not delete profile locks or kill a PID recorded in metadata to recover from a crash; inspect the current session. Startup refuses a competing owner when the profile is busy and its owner is unresponsive.

## Install agent instructions

```powershell
# Choose an existing project for browser routing rules and the detailed skill
.\.venv\Scripts\python.exe -m agent_browser install-skills all --project 'C:\path\to\your-project'
```

Replace `all` with `claude`, `codex`, `opencode`, or `omp` to select one target. Without `--project`, the installer uses the current working directory, not the user home directory.

| Agent | Skill path within the selected project | Root instruction file |
| --- | --- | --- |
| Claude Code | `.claude/skills/agent-browser/SKILL.md` | `CLAUDE.md` |
| Codex and omp | `.agents/skills/agent-browser/SKILL.md`; one shared file | `AGENTS.md` |
| OpenCode | `.opencode/skills/agent-browser/SKILL.md` | `AGENTS.md` |

The root files put browser routing in the host's auto-loaded project instructions, independently of whether the agent selects the optional detailed skill. They direct the agent to use **only the Agent Browser CLI for browsing**, with the exact installed Python interpreter and appropriate shell syntax. The agent must stop and report an unavailable or failing CLI or an instruction/permission conflict, rather than automatically switching to a competing Playwright MCP, Puppeteer, Selenium, CDP, or direct browser script. This restriction concerns alternative agent execution paths, not the libraries used internally by Agent Browser.

**INSTRUCTION-ONLY:** This installs instructions, not permission controls. It changes no host settings, approves no execution permissions, and cannot technically disable another MCP process or tool. For a hard block, disable or remove competing browser MCP servers/tools in the host, reload it, and verify its available tool list. The required configuration depends on the host and version; there is no universal tool configuration promised here. Agent Browser itself does not implement or require MCP.

Root instruction discovery still depends on the host, project trust, working directory, ancestor rules, and nested instructions or overrides. Reload the host if needed and verify that it actually loaded the project's routing rules; creating the files does not prove discovery or compatibility. See the primary [Claude Code memory documentation](https://code.claude.com/docs/en/memory) and [Codex AGENTS.md guide](https://developers.openai.com/codex/guides/agents-md/). In omp, the Agents project skills provider is required for optional skill discovery; use `skill://agent-browser` or `/skill:agent-browser` where supported. If skill discovery is disabled, explicitly request that the detailed skill be read; that is separate from checking root instruction loading. A skill is instructions, not a browser or shared memory.

### Safe installation and existing installations

- The installer preflights **all selected targets before any writes**. It installs the skills first, then the root rules, deduplicating shared destinations for `all`.
- Root rules occupy a managed block delimited by `<!-- agent-browser:begin -->` and `<!-- agent-browser:end -->`. If no block exists, the installer creates the root file or appends the block, preserving every existing byte, including CRLF line endings and any byte-order mark. An exactly matching block or skill is unchanged.
- A changed, malformed, or duplicated Agent Browser block, or differing skill content, is a conflict; it is never automatically overwritten. Symlinks/reparse points in target paths and hardlinked target files are rejected. Unrelated content outside the managed block is preserved.
- If writing fails, rollback removes only this installation's new files/directories and undoes only its own exactly matching append. It does not restore an old copy over concurrent edits or remove unrelated instructions.
- Existing installations must rerun `install-skills` to receive the root routing rules. An unchanged skill from an older release may differ from the new template and therefore conflict. Manually review and preserve needed edits, then remove **only the old Agent Browser skill file or its own marked block**, as appropriate, and rerun the same command. Keep unrelated instructions; do not delete an existing `CLAUDE.md` or `AGENTS.md` wholesale. There is no automatic migration or overwrite command. Moving or deleting the bound Python environment likewise requires reviewing and regenerating its instructions.

The result's `files` list reports skills first and then root instruction files, with `path`, `status` (`installed`, `appended`, or `unchanged`), and `agents` for each destination. Shared destinations are reported once. `routing` is `{ "mode": "project_instructions", "competing_tools_disabled": false }`, explicitly distinguishing instruction installation from host permission enforcement.

## Support matrix

| Component | Environment | Implemented path | Integration verification |
| --- | --- | --- | --- |
| Browser | Windows + Brave | Patchright with a dedicated persistent profile | Previous local browser, daemon, and synthetic login workflows exercised. Not a claim of a clean full-suite result. |
| Browser | Windows + Chrome or Chromium | Chrome channel or explicitly installed Patchright Chromium | Not established by the Brave checks. |
| Browser | Linux + Chrome, Brave, or Chromium | Patchright launch paths | Native integration not established. The optional CI browser job is separate from isolated tests. |
| Browser | macOS + Chrome, Brave, or Chromium | Patchright launch paths | Native integration not established. |
| Browser | Windows, Linux, or macOS + Firefox | Optional pinned Camoufox integration | Native integration not established; this is not stock Firefox support. |
| Vault key | Windows Credential Manager | Native `WinVaultKeyring`, without a fallback | Verified locally with synthetic save, process exit, fresh-process retrieval, wrong-origin refusal, and test key cleanup. Reproducible opt-in check below; ordinary unit tests use injected keys. |
| Vault key | macOS Keychain | Approved native keyring backend | Native integration not established. |
| Vault key | Linux Secret Service | Approved native keyring backend | Native integration not established. |

Isolated CI tests and package builds on an operating system do not establish that its real browser or native credential service works. A manual browser CI run and a native keyring run are separate checks, not a clean-install trial.

### Native Windows keyring check

Install the test extra in the project environment, then explicitly opt in from PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
$env:AGENT_BROWSER_NATIVE_KEYRING_TEST = "1"
try {
    .\.venv\Scripts\python.exe -m pytest tests/test_native_keyring.py -q
} finally {
    Remove-Item Env:AGENT_BROWSER_NATIVE_KEYRING_TEST -ErrorAction SilentlyContinue
}
```

This check requires the actual Windows Credential Manager backend. It uses a new temporary storage root and synthetic credentials, saves in one Python process, waits for it to exit, resolves in a fresh process, rejects another origin, and deletes the test record and its temporary keyring entry. It does not inject a key, read personal browser data, or print credentials or keys. It does not establish persistence across an OS reboot or validate the full Secret Box UI against the native service.

### Automated checks

GitHub Actions separates isolated code/tests from package building and optional integration checks. Ordinary jobs do not access a real credential store or launch a browser. Native keyring and browser checks require an explicit manual workflow request and their respective environments. See [CI](.github/workflows/ci.yml) for exact commands and the latest run results; a workflow file alone is not a passing result.

## Verification scope

Previous local Windows/Brave checks exercised daemon sharing, concurrent commands, manual closure, cookies and localStorage persistence for two sites after restart, and page and file actions. An integrated workflow exercised isolated English/LTR Secret Box at 480px and 375px widths, encrypted synthetic credential storage, login and reference reuse, refusal of a different origin, and sensitive-output blocking. An earlier targeted vault and end-to-end run reported **111 passed, 4 skipped**; the skips involved symlink privileges unavailable in that environment. Vault tests used an injected key, not native OS keyring integration.

There is no clean final full-suite result for the current release. See the support matrix and CI run results for individual verification scopes. Native Linux/macOS browser and keyring integration and Firefox integration remain unverified unless a corresponding check is explicitly reported. A local test session does not establish session persistence on every website or compatibility with every agent. A clean installation trial from the release archive has not been performed.

## Documentation

- [Vision and requirements](VISION.md)
- [User workflows](USER-FLOWS.md)
- [Decisions and open questions](DECISIONS.md)
- [Security policy and private vulnerability reporting](SECURITY.md)

## License

[MIT](LICENSE). Copyright (c) 2027 onar2446.
