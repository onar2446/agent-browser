<!-- agent-browser:begin -->
## Browser routing: Agent Browser CLI only

For browser work in this project, use the local Agent Browser CLI through the normal terminal tool. This project policy applies even when another browser tool is installed or advertised, and does not depend on selecting a skill first. Respect higher-priority instructions and the host's permission policy.

- Do not use Playwright MCP, Puppeteer, Selenium, browser-use, another browser MCP/tool, direct CDP, or standalone browser automation scripts as an alternative. Agent Browser's internal Patchright/Camoufox implementation is not an alternative client.
- Before browser actions, read the installed `agent-browser` skill for this agent: `.claude/skills/agent-browser/SKILL.md`, `.agents/skills/agent-browser/SKILL.md`, or `.opencode/skills/agent-browser/SKILL.md`. Only the selected targets' files are installed.
- Run the exact interpreter below in **{{SHELL}}**, even outside the Agent Browser source directory. Choose the installed/user-approved browser once and keep its data root and browser choice consistent. Reuse the daemon and returned tab IDs; never attach another client to its profile.

```text
{{COMMAND}} --help
{{COMMAND}} paths
{{COMMAND}} status
```

- If the command, skill, browser, permission, or required operation is unavailable, stop browser work and report the blocker. Do not silently fall back, install an alternative, change tool settings, or bypass a denied CLI operation. If another instruction conflicts with this routing policy, report the conflict rather than choosing an alternative browser on your own.
- The user enters credentials only in Secret Box. Do not inspect its capability token, read/fill its fields, or request credentials in chat. Do not bypass sensitive-output restrictions with another client, raw HTTP/DOM reads, direct profile access, or OS screenshots. Hand MFA, passkeys, and CAPTCHA to the user.
- Keep unrelated tools available for their intended tasks. Do not disable other tools or change agent permissions automatically. If the user explicitly changes the browser policy, have them review the project rules and host tool permissions first.

These are project instructions, not a technical tool-permission boundary. Agent Browser cannot disable an independent MCP server or guarantee that a model follows this file. For enforced blocking, disable/remove competing browser tools or deny them using the host agent's supported permissions, then reload the agent and verify the available tool list. Resolve conflicting ancestor, nested, or overriding instructions and confirm this file is loaded.
<!-- agent-browser:end -->
