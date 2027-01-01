# Vision and Requirements

## Implementation status

The project is now a local tool implemented in Python 3.11 or later, not just a folder containing an idea. It includes a CLI and background daemon, persistent profiles, page and file actions, an encrypted vault with origin-bound references, Secret Box, a `login` command with a caller-defined success indicator, a Skills installer, and two local installation scripts.

The available browser choices are `chrome`, `brave`, `chromium`, and `firefox`. The first three use Patchright; Firefox uses the optional Camoufox integration with `camoufox==0.4.11` and `playwright==1.58.0`. These are implemented paths, not a claim of comprehensive validation. Windows with Brave has been tested previously, but there is no clean full-suite result. Native platform, browser, and credential-service verification are tracked separately in the README support matrix. See the [README](README.md) for the verification scope. MCP is not implemented; it may be added later as a wrapper if needed, but is not required to use the tool.

## Problem and goal

In a manually connected browser workflow, a user may have to enable remote debugging on their personal browser, connect a tool such as `chrome-devtools-mcp`, and explain that setup again in a new agent conversation. A fresh temporary automation profile adds another problem: it does not contain the user's previous website sessions. These are workflow problems, not claims that every MCP connection must be recreated or that Playwright and Puppeteer cannot use persistent profiles.

Agent Browser provides a different default: the agent has a dedicated browser profile managed through a consistent local CLI, with project instructions directing new conversations to that CLI. The user signs in to the desired website accounts inside that separate browser. An agent that loads the project instructions and has permission to execute commands can reuse the same data root and browser choice, return to valid site sessions, and focus on the requested task without manually reconnecting to the personal browser.

The dedicated profile does not automatically import or synchronize accounts, cookies, or sessions from the personal browser. The user can sign in to the same accounts separately, but website expiry, revocation, and reauthentication policies still apply. When another login is needed, the authorized workflow can use a saved reference instead of asking the user to send a password in chat. There is no background monitor that automatically logs back into every site; the agent calls `login` with actual selectors and an appropriate success indicator. MFA, passkeys, and CAPTCHA remain user steps. Persisted browser state is not model memory or automatic skill discovery.

The idea was inspired by the browser and credentials experience in Meta Muse as described by the user, without claiming knowledge of its internal implementation or equivalence to it. `Agent Browser` is a temporary working name.

## A profile is not model memory

The profile keeps browser data that the browser allows it to save, including cookies and localStorage. It does not turn session cookies into persistent cookies, guarantee that tabs or in-memory page state will be restored, or prevent a site from expiring or revoking a session or requiring authentication again. A graceful shutdown is the best way to save state, but it does not change site or browser policies.

Model memory and conversation history are separate. Saving a profile does not transfer conversations or make every agent remember the tool. Root project instructions direct the agent to the correct CLI independently of optional skill selection; the skill supplies detailed usage. The host must load those instructions and permit command execution. Neither file grants permissions or creates shared memory.

## Requirements covered by the implementation

- **Local and CLI-first:** A standalone tool operated through terminal commands. The daemon is an internal interface, not MCP or a public server.
- **Dedicated browser:** The profile lives under the tool's operational data root, separate from the source folder, not in the user's personal browser profile. Existing data roots are distinct from the source checkout. Browser selection uses explicit `--browser`, then `AGENT_BROWSER_BROWSER`, then `chrome` when the variable is unset or empty. An invalid environment default fails without launching unless explicitly overridden; there is no automatic browser fallback. Browsers are not installed automatically at runtime.
- **Shared session:** One daemon per browser type and data root owns the context even after the CLI exits. A profile lock prevents competing processes, and an action lock coordinates control. There is no account, permission, or tab isolation between agents sharing the context.
- **Headed or headless mode:** Headed mode is the default and is required for Secret Box and user intervention. Changing the mode of a running instance requires stopping and restarting it; a headless window cannot be shown in place.
- **Page and file control:** Navigation, tabs, clicks, general text entry, keys, selection and checking controls, waits, back, forward, reload, and close, plus snapshots and screenshots subject to sensitivity restrictions. Uploads are explicit, and downloads are saved to generated files without execution.
- **Secret Box separate from chat:** A temporary local form in a nonpersistent context outside the agent's tabs. Its interface is English, left-to-right, and dark-themed, with the site, email and password fields, and save, cancel, and reveal controls. It is not a full vault management interface.
- **Encrypted storage for reuse:** The vault stores email addresses and passwords for reuse, not just one-time use. The key is held in a supported native OS keyring, with no insecure fallback. The tool lists references and origins without their values and supports deletion.
- **Exact-origin references:** A reference matches the normalized scheme, host, and port; it does not automatically match subdomains. HTTPS is required outside local loopback. Filling checks both the page origin and the form destination.
- **Verifiable login:** `login` requires selectors for the email, password, submit control, and success indicator. It checks the signed-in state first, then uses a matching entry or opens Secret Box if none exists. Clicking or navigating alone does not count as success.
- **Installable integration instructions:** `install-skills` installs a detailed skill and auto-loaded root browser routing rules in an existing project: `CLAUDE.md` for Claude Code and `AGENTS.md` for Codex, omp, and OpenCode. Skill destinations remain `.claude/skills/agent-browser/SKILL.md`, shared `.agents/skills/agent-browser/SKILL.md` for Codex/omp, and `.opencode/skills/agent-browser/SKILL.md`. The interpreter and shell syntax are bound to the installed environment. All targets are preflighted before writing skills and then root rules; shared files are deduplicated.
- **Preserved project instructions:** The root block uses `<!-- agent-browser:begin -->` and `<!-- agent-browser:end -->`. Appending preserves all existing bytes, including CRLF and any byte-order mark, and exact matches are unchanged. Differing skills or changed, malformed, or duplicated own blocks conflict rather than being overwritten. Symlinks/reparse points in target paths and hardlinked target files are rejected. Failure rollback affects only the installer's own new files/directories and exactly matching own append, not unrelated instructions or concurrent edits.
- **CLI-only browser routing, INSTRUCTION-ONLY:** The root rules require Agent Browser CLI browsing, not automatic fallback to competing Playwright MCP, Puppeteer, Selenium, CDP, or direct browser scripts. An unavailable/failing CLI or policy/permission conflict must be reported and browsing stopped. Agent Browser's internal libraries are unaffected. No host settings or permissions change, and another MCP process is not technically disabled. Hard blocking requires disabling/removing competing browser MCP servers/tools in the host, then reloading and verifying its tool list; host configuration is not universal.
- **Local source installation:** `install.ps1` and `install.sh` create a local environment and install the package from the current checkout, without implicitly downloading browsers or installing Skills. Downloading pip dependencies is separate from obtaining the project source.

Existing installations need to rerun `install-skills` for the root rules. An unedited older skill can still conflict with the current template. After reviewing and preserving needed edits, remove only the old Agent Browser skill file or its own marked block as appropriate, keep unrelated root instructions, and rerun the same command. There is no automatic migration/overwrite command. Moving the bound Python environment also requires reviewing and regenerating its instructions.

Auto-loading is subject to the host's discovery and trust rules, working directory, ancestor instructions, and nested overrides, independently of optional skill discovery. Reloading and confirming the active root rules remains necessary; the files do not establish compatibility with every host version or configuration. Installer output reports skills followed by root files with `path`, `status` (`installed`, `appended`, or `unchanged`), and `agents`; `routing.mode` is `project_instructions` and `routing.competing_tools_disabled` is `false`.

## Intended security boundaries

Raw values pass from the user to the vault and then to their site's fields inside the execution layer, not into model results. As with a normal login, the intended site receives the password. Encryption, origin restrictions, and output redaction are complementary layers, not a claim that leaks are impossible or that the tool provides operating-system isolation.

Loading vault secrets prepares redaction before page output. Failure to open an existing vault does not justify continuing with unprotected page output. `status` and `stop` remain management paths separate from reading page content. Snapshots and screenshots are blocked for the shared context after credentials are used, with a sensitivity marker that survives restarts and reference deletion. There is no documented way to disable this policy to capture a sensitive account.

The vault is encrypted, but the browser profile is not encrypted by the vault. Cookies, site files, downloads, and screenshots are sensitive data too. File permissions and loopback do not protect against software running as the same user or a system administrator. Redaction also cannot necessarily detect every unknown secret or every piece of sensitive content shown by a site.

The Secret Box server is short-lived, with a default input timeout of 180 seconds. If a save request has entered the OS keyring, the tool may wait for its result beyond the timeout or after the interface closes. Users cannot be promised that the input window's timeout cancels a system operation that has already started.

## Limits the implementation does not change

- Each site can end its sessions or reject credentials. Cookies are not transferred between sites, and not every session cookie is guaranteed to survive a full shutdown.
- MFA, passkeys, and CAPTCHA are for the user alone. The tool does not bypass them or accept their codes in chat or the CLI.
- `signed_in` depends on the correctness of the caller's success indicator. A generic indicator, or one visible to signed-out visitors, does not prove a login. Choose an account-specific indicator from the actual page.
- `needs_user` means success was not confirmed, not an automatic diagnosis that MFA is the cause. There are no unlimited login retries.
- Camoufox support does not mean support for ordinary Firefox or all its versions. Chromium-family support requires a compatible installed browser; success with Brave does not establish success with Chrome, or vice versa.
- A sequence of commands is not a transaction isolated from another agent. Use of the shared context requires coordination.
- A lost OS keyring key or unavailable keyring service is not handled by an alternative key file or plaintext store. Moving the vault between devices or storage roots is not a supported import path.

For installation and usage commands, see the [project overview](README.md). For the actual workflows, see [User Flows](USER-FLOWS.md). For choices and remaining limits, see [Decisions and Open Questions](DECISIONS.md).
