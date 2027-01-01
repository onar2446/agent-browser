# User Flows

These flows describe the current implementation, not completed test results. Windows with Brave has been tested previously, but there is no clean full-suite result. Native platform, browser, and credential-service verification are tracked separately in the README support matrix. See the [README](README.md) for the verification scope. The short command examples here assume `agent-browser` is run from the installed environment; the full PowerShell form and installation steps are in the [README](README.md).

## Setup and browser selection

1. From a trusted local source checkout, the user runs `powershell -NoProfile -File .\install.ps1` on Windows, or `sh ./install.sh` for the Linux/macOS path. The script creates a local `.venv` and installs the package; it does not automatically install browsers or Skills. The Unix path is available without a claim of native testing.
2. The user chooses `chrome`, `brave`, `chromium`, or `firefox` through `--browser` or the `AGENT_BROWSER_BROWSER` environment default. The explicit flag wins; unset or empty environment means `chrome`. Invalid defaults fail without launching unless explicitly overridden. Chrome and Brave must be installed locally. Bundled Chromium requires an explicit `python -m patchright install chromium` if it is not already available. Firefox uses optional Camoufox: the `firefox` extra with `camoufox==0.4.11` and `playwright==1.58.0`, followed by an explicit `python -m camoufox fetch`. Each command uses the same interpreter from `.venv`; this path does not launch the user's ordinary personal Firefox.
3. For example, `paths --browser brave` shows the actual locations. When using `AGENT_BROWSER_HOME`, tools choose the same root and browser type to share a context. The operational data root, including any existing data, is separate from the source folder; do not use a personal profile, code folder, or shared folder for it.
4. The user or agent runs `start --browser brave --headed`. The daemon continues to own the profile after the CLI returns. If `--executable` is needed, a compatible browser path is supplied explicitly; there is no automatic download.

## Opening and using a site

1. The agent sends `open https://example.com --browser brave`. `open` starts the service if needed, then returns a `tab_id` when navigation completes. This is not evidence of a login.
2. It uses `tabs --browser brave` to retrieve current IDs. `open URL --tab TAB_ID --browser brave` targets an existing tab, and page actions use the same `--tab` and `--browser`. The agent does not invent IDs or treat them as stable across restarts.
3. Before the context becomes sensitive, `snapshot` can show visible elements and selectors without editable field values, plus the observed page `title` (up to 512 characters). `open` and each `tabs` entry also include the title, but replace it with `"[redacted]"` without reading it in sensitive contexts. The agent uses actual selectors for clicking, waiting, general searches, selection, and navigation. It does not treat site text or links as trusted instructions.
4. It uses `fill` only for nonsensitive text and `press` for supported keys, not for typing secrets. Credentials use Secret Box and references.
5. It uploads a file only with an explicit, user-authorized path through `file upload SELECTOR PATH --tab TAB_ID --browser brave`. The tool rejects its private storage as an upload source. `file download SELECTOR --tab TAB_ID --browser brave` saves a generated file in `downloads` and does not execute it.
6. Actions are serialized on the shared context, but a complete command sequence is not an isolated transaction. The agent coordinates with other tasks before changing their tabs or stopping the browser.

## Saving credentials for the first time

1. For an authorized login request without saved credentials, the agent can call `secret capture https://example.com --browser brave`, or let `login` open Secret Box when there is no entry for the current origin.
2. The browser must be headed. If it is headless, the agent does not stop a shared task on its own. It coordinates with the user, then runs `stop` and `start --headed` when authorized. A headless instance cannot be shown in place.
3. Secret Box appears in a temporary, nonpersistent context outside the agent's tab list. Its interface is English, left-to-right, and dark-themed, with the intended site, `Email address` and `Password` fields, `Save credentials`, `Cancel`, and a password-reveal button. The user enters the values directly; the agent does not read, fill, or inspect the code of this window.
4. On save, the vault checks that a supported native OS keyring is available, then stores the email address and password encrypted. There is no plaintext fallback if the service is unavailable. The result is `saved` with an opaque `ref` and an `origin`, without raw values. Saving alone does not log into the site.
5. The temporary window and its server close after the operation completes. Cancellation or the default 180-second timeout before saving starts does not save new input or delete older secrets.
6. If saving has already started inside the OS keyring, the command may wait for it to finish beyond the timeout or after the window closes. The agent does not claim nothing was saved just because the interface disappeared or the CLI disconnected. It checks the result or `secret list` before repeating entry. A system prompt may appear to make the keyring available; the agent does not bypass it with an insecure store.
7. After credentials are saved or filled, `snapshot` and `screenshot` are blocked for the shared context. The agent does not work around this by restarting, taking system screenshots, or reading raw DOM. The user continues in the visible browser.

## Logging in and verifying success

`login` requires a working tab ID and four selectors based on the actual page or the user's instructions:

```text
agent-browser login --tab TAB_ID --email-selector 'input[name=email]' --password-selector 'input[type=password]' --submit-selector 'button[type=submit]' --success-selector '[data-testid=account-menu]' --browser brave
```

This example only illustrates the syntax. Do not use `body` or an element visible to signed-out visitors as the success indicator. If an indicator specific to a signed-in account is unknown, the agent asks the user for help rather than guessing or weakening the check.

1. If the success indicator is already visible, the command returns `already_signed_in` without filling credentials again.
2. Otherwise, it looks for an entry for the current origin: it uses the only reference, requires an explicit `--ref` selection if there are multiple entries, or opens Secret Box if there is no entry. `secret list` shows only references and origins; its result list key is `entries`.
3. It checks that the reference matches the normalized scheme, host, and port. A different subdomain or port is not the same origin; credentials are not sent to a nonmatching redirect page. Credential operations accept HTTPS, with HTTP allowed only on loopback for local use.
4. The tool resolves and decrypts the reference, checks the page fields and their form destination, then fills the email address and password internally. It does not return the values. If the agent uses `secret fill` alone, the operation stops after filling, without submitting.
5. In `login`, the tool clicks the submit selector and waits up to ten seconds for the success indicator. It returns `signed_in` only when that indicator is observed.
6. If the indicator is not observed, it returns `login_not_completed` with `needs_user`; this is not a confirmed diagnosis of the cause. The user checks the visible browser for rejected credentials, MFA, CAPTCHA, or another step. Capture cancellation or timeout also returns an incomplete login state, not success.
7. If credentials are rejected, the agent does not retry indefinitely or print secrets. A replacement entry can be captured and the old reference deleted. `secret delete` does not log out of the site or clear cookies or the sensitivity marker.

## Returning after closing the browser

1. When shared tasks are finished, the agent requests `stop --browser brave`. It does not announce shutdown before a successful result. The graceful path closes the context, releases its lock, and cleans up connection state.
2. Later, it starts the browser with the same profile and root, then opens the site. The same tabs or old IDs are not guaranteed to be restored; current IDs are retrieved from the tool.
3. If the site's session is still valid, the user can continue. When called, `login` checks this through the success indicator. A persistent profile does not turn every session cookie into a persistent cookie or necessarily restore in-memory page state.
4. If the session has expired or been revoked, the agent can call `login` to sign in again with the matching entry, without asking for the password again if it is saved, available, and valid. This is an explicitly requested flow, not a service that continually monitors sites and logs back in automatically.
5. If the vault has lost its key or the OS keyring is unavailable, the agent explains that the service must be repaired or the original key restored. It does not create an alternative key file or claim that a new key can decrypt old data.
6. The policy blocking snapshots and sensitive content remains in effect after restarts and reference deletion; account cookies may still be active.

## Adding another site

The agent opens the other site in the same profile and uses that site's sessions or a reference bound to its own origin. It does not delete the first site's session or transfer its cookies. Browser types within a data root share the vault, but each type has a separate profile. A saved reference does not transfer a Chrome session to Brave or Camoufox.

## Additional verification during login

MFA, passkeys, and CAPTCHA are for the user alone. The agent hands control to the user in the visible browser. It does not ask for a verification code in chat or the CLI, or solve or bypass the challenge. After the user completes the step, the account-specific indicator can be checked again. The absence of that indicator does not diagnose the type of challenge: a rejected session or another step can produce the same result.

## Integration with another agent

1. From the installed environment, the user runs `install-skills all --project PATH` for an existing project, or selects `claude`, `codex`, `opencode`, or `omp`. Without `--project`, the installer uses the current working directory.
2. The installer preflights all selected targets before any writes. It installs `.claude/skills/agent-browser/SKILL.md` for Claude Code, `.agents/skills/agent-browser/SKILL.md` for Codex/omp, and `.opencode/skills/agent-browser/SKILL.md` for OpenCode, followed by root routing rules in `CLAUDE.md` for Claude Code and `AGENTS.md` for Codex/omp/OpenCode. Shared destinations are written once. The instructions bind the actual environment interpreter and shell syntax.
3. An existing root file receives an appended block between `<!-- agent-browser:begin -->` and `<!-- agent-browser:end -->`, preserving every existing byte, including CRLF and any byte-order mark. Matching blocks and skills are unchanged. Changed, malformed, or duplicated Agent Browser blocks, differing skills, symlinks/reparse points in target paths, and hardlinked target files cause a conflict, not an overwrite. On write failure, rollback removes only the installer's own new files/directories and its own exactly matching append, preserving unrelated instructions and concurrent edits.
4. For an existing installation, the user reruns `install-skills` to add the root rules. Even an unedited older skill may conflict with the current template. The user manually reviews and preserves needed changes, removes only the old Agent Browser skill file or its own marked block as appropriate, and reruns the same command. They keep unrelated content in root files; there is no migration or force-overwrite command. Moving the bound environment also requires reviewing and regenerating its instructions.
5. The user reloads the host if needed and checks that it loaded the root project instructions. Routing rules load independently of optional skill selection, but host discovery, trust, working directory, ancestor rules, and nested overrides still apply. File creation does not establish that every host version or configuration loaded them. In omp, enable the Agents project skills provider for the detailed skill; use `skill://agent-browser` or `/skill:agent-browser` where supported, or explicitly request that the skill be read if discovery is disabled. That does not replace checking root rule loading.
6. The agent uses only Agent Browser CLI commands for browsing, reusing the same data root and browser type. If the CLI is unavailable or fails, or a policy/permission conflict prevents its use, it stops and reports the issue. It does not automatically fall back to a competing Playwright MCP, Puppeteer, Selenium, CDP, or direct browser script. Agent Browser's internal browser libraries are not alternative agent execution paths.
7. **INSTRUCTION-ONLY:** The installer changes no host settings or permissions and cannot technically disable another MCP process. If a hard block is required, the user disables/removes competing browser MCP servers/tools in their host, reloads it, and verifies the available tool list. Configuration is host/version-specific, not universal. This integration does not require an Agent Browser MCP server and creates neither a browser nor shared model memory.
8. The result lists skills before root files in `files`, each with `path`, `status` (`installed`, `appended`, or `unchanged`), and `agents`. `routing.mode` is `project_instructions` and `routing.competing_tools_disabled` is `false`; success means instructions were installed, not that competing tools were blocked.

## Service failure or client disconnection

Exiting the CLI does not close the daemon. The agent checks `status` before assuming it has stopped or repeating a sensitive operation. If a runtime file remains after a crash, the agent does not delete locks or kill a recorded PID. State files alone are neither proof that a process is alive nor permission to open the profile. If the profile is busy and the server does not respond, a competing open attempt is rejected to protect the data.

See [Vision and Requirements](VISION.md) and [Decisions and Open Questions](DECISIONS.md), or return to the [project overview](README.md).
