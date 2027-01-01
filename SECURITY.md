# Security Policy

## Reporting a vulnerability

Report suspected vulnerabilities privately through [GitHub private vulnerability reporting](https://github.com/onar2446/agent-browser/security/advisories/new).

Do not disclose exploit details, working exploits, or sensitive data in public issues, pull requests, discussions, or logs. If the private reporting form is unavailable, do not use a public issue to disclose the vulnerability.

Use public issues for ordinary, nonsensitive bugs and feature requests. If a bug could expose credentials, grant unintended access, or cross a security boundary, report it privately instead.

### What to include

Provide a concise description of the security impact and a minimal reproduction using synthetic accounts, credentials, and data. Include only sanitized information needed to investigate, such as:

- Agent Browser version or commit.
- Operating system and version.
- Browser and version.
- Relevant configuration with secrets and identifying information removed.

Never include real credentials or authentication codes in a report. Never post any of the following in public issues or other public channels:

- Passwords, recovery codes, MFA codes, capability tokens, or Bearer tokens.
- OS keyring entries or their contents.
- Full browser profiles, cookies, or localStorage data.
- Vault ciphertext, runtime data, or generated artifacts that may contain sensitive information.

Do not attach an entire profile, vault, or runtime directory as a reproduction. Prefer a minimal synthetic example over a redacted copy of real account data. Review logs, screenshots, and attachments for secrets before sharing them, including in private reports.

## Supported versions and response

Security reports concerning the current published release or the current `main` branch are handled on a best-effort basis. Older releases have no guaranteed security maintenance; reproduce an issue on the current release or `main` when it is safe to do so, using synthetic data.

There is no guaranteed response or remediation timeline, and this policy does not promise security support or backports for any release.

## Security boundaries and limitations

- **Local access:** Agent Browser does not provide a security boundary against an attacker with access as the same operating-system user or with administrator privileges. Such an attacker may be able to access credentials, control the browser, or inspect runtime data.
- **Browser profiles:** The credential vault does not encrypt the browser profile. Browser-managed cookies, localStorage, session state, and other profile data require their own protection.
- **Credential use:** When credentials are used to sign in, the intended website receives them. Vault storage does not protect credentials from that website or make an untrusted website safe.
- **Interactive authentication:** MFA, CAPTCHA, and passkey challenges require manual user interaction. Agent Browser does not bypass these protections.

Use only accounts and websites you are authorized to access. Use temporary profiles and synthetic credentials when reproducing or investigating security issues.
