# Local CLI agents: Gemini CLI and Antigravity CLI (agy)

ChatGPT and Claude reach your files through a remote MCP connector such as [DevSpace](DEVSPACE.md). Gemini CLI and Antigravity CLI (`agy`) are different: they are terminal agents that run on your computer and read the folder you start them in. No connector is needed for local work.

| Client | Reads project instructions from | AgentSpace setup |
| --- | --- | --- |
| Gemini CLI | `GEMINI.md` by default; `AGENTS.md` when `context.fileName` lists it | `init` creates `.gemini/settings.json` that adds `AGENTS.md` |
| Antigravity CLI (`agy`) | `AGENTS.md`; legacy `GEMINI.md` is also supported | None needed |

Prompt Compiler and the CLI know both clients: choose **Gemini CLI** or **Antigravity CLI (agy)** in the AI list, or pass `--ai "Gemini CLI"` / `--ai "Antigravity CLI (agy)"` to `agentspace.py compile`.

## 1. Prepare the private workspace

```bash
python3 scripts/agentspace.py init ~/work/agentspace-private
```

`init` never overwrites existing files. For a workspace created before this support, run it again: it adds only the missing `.gemini/settings.json`. If you already have your own `.gemini/settings.json`, it is preserved; add `"context": {"fileName": ["AGENTS.md", "GEMINI.md"]}` yourself.

Keep the instructions in `AGENTS.md` only. A `GEMINI.md` copy is redundant for agy, which reads both files, and can drift out of date.

## 2. Start the agent inside the workspace

```bash
cd ~/work/agentspace-private
gemini        # Gemini CLI
agy           # Antigravity CLI
```

In Gemini CLI, run `/memory show` and confirm that the text of `AGENTS.md` is present before relying on it. If it is not, check that you started the CLI from the workspace root and that the folder's settings are trusted.

## 3. Paste the prompt

Copy a prompt from AgentSpace Desktop (**Generate & copy**) or from `prompts/START.txt`, and paste it into the session. The save-context rule is unchanged: nothing is saved, committed or pushed unless you ask.

## Optional: reach DevSpace from these clients

Only needed to use a remote DevSpace endpoint. Copy the MCP URL from the DevSpace GUI (choose the CLI in the AI list, then **Sao chép URL MCP**) and add it to the client's own MCP configuration:

| Client | Config file | Remote URL field |
| --- | --- | --- |
| Gemini CLI | `~/.gemini/settings.json` or `.gemini/settings.json`, under `mcpServers` | `httpUrl` |
| Antigravity CLI | `~/.gemini/antigravity-cli/mcp_config.json` or `.agents/mcp_config.json` | `serverUrl` |

Field names and authentication flows change between releases. Check the upstream documentation, verify the DevSpace Owner approval page domain, and never paste credentials into a prompt or a committed file.

## Status

Covered by synthetic tests: provider selection, prompt text, `init` creating and preserving `.gemini/settings.json`, and the DevSpace GUI behaviour for clients without a web page. Not yet verified: a real Gemini CLI or agy session loading the workspace, and a real DevSpace connection from either client. Treat both as pending manual acceptance (see [TESTING.md](TESTING.md)).

Upstream references: [Gemini CLI context files](https://geminicli.com/docs/cli/gemini-md/) · [Antigravity CLI](https://docs.flutter.dev/ai/antigravity-cli)
