# claude-rerun

[中文](README.md)

A Claude Code skill. When a reply from Claude falls short, generate 3 new versions, compare them with the original, and continue in a new conversation from the one you choose.

## Usage

| Step | Action | Result |
|---|---|---|
| 1 | Enter `/rerun` in the conversation | A link to a results file with 3 new versions and the original, in random order |
| 2 | Reply with a letter and your comments, for example "B, good direction, make it shorter" | A new conversation with the earlier messages, the chosen version and your comments |
| 3 | Switch to the new conversation | Continue from the chosen version; the original conversation is kept |

- Reply with only a letter: the questions in that version are listed first, and the new conversation is created after you answer.
- Choose the original: continue in the original conversation.
- If a permission prompt for `rerun.py` appears when you choose a version, allow it.

Switch to the new conversation:

- VS Code: choose "Original name (B)" in the conversation list.
- Terminal: run the `claude --resume <conversation ID>` command shown in the message.

## Installation

### Requirements

| Item | Details |
|---|---|
| Claude Code | Signed in, with `claude` available in the terminal; tested with 2.1.332 |
| Python 3 | Tested with 3.11 |

### Install from the command line

```
git clone https://github.com/borrisphc/claude-rerun.git "$HOME/.claude/skills/rerun"
```

Restart Claude Code after installing.

### Install with Claude Code

Paste the following:

```
Install the Claude Code skill "rerun" for me:
1. Use git clone to download https://github.com/borrisphc/claude-rerun into ~/.claude/skills/rerun
2. Check that the claude and python (or python3) commands both run
3. Do not modify the downloaded files. If any step fails, stop and show me the exact error
4. When finished, remind me to restart Claude Code and to test it by entering /rerun in a conversation that already has a reply
```

### Update and remove

- Update: `git -C "$HOME/.claude/skills/rerun" pull`
- Remove: delete the `~/.claude/skills/rerun` folder.

## Data used

| Data | Scope |
|---|---|
| Latest message | In full, including text added by hooks |
| Earlier conversation | The most recent 30,000 characters or so |
| Files named in the message | In full, up to 100,000 characters each |
| Files used repeatedly in the conversation | Up to 3, chosen automatically, about 20,000 characters in total |

- The original reply and images are not included.
- Reruns use the same model as the original conversation. They can read files but not change them.

## Limitations

- A reply that changed files cannot be rerun.
- Each rerun uses the equivalent of 3 replies. Creating the new conversation uses 1 more and loads the full earlier conversation.

## Where data is stored

Results are saved on your computer in `~/.claude/reruns/`. They contain conversation and file content.

## Files

```
├─ SKILL.md                  Steps for /rerun
└─ scripts/
   ├─ rerun.py               Reruns the reply, collects the versions, creates the new conversation
   └─ run-settings.json      Claude Code settings used for reruns
```

## License

[MIT](LICENSE)
