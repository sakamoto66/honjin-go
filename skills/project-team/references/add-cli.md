# Adding another CLI

Follow this when `pt` says agmsg has no definition that can start a type. agmsg takes such definitions as plugins, so neither agmsg nor this skill is edited. The help of a CLI tells how to start it, not whether it works as a team member.

1. Do this only for a CLI the user named. Run its `--help` (and the help of its subcommands), nothing else.
2. Write a draft in `.project-team/pmo/add-cli/<type>/type.conf`, `key=value` per line. `<type>` is lowercase letters, digits and `-`.

   | Key | Content |
   |---|---|
   | `name` | `<type>` |
   | `cli` | The command |
   | `spawnable` | `yes` |
   | `model_arg` | Flag that selects the model |
   | `prompt_arg` | Flag for the first prompt of an interactive session. Leave out if it is a positional argument |
   | `name_arg` | Flag that names the session, if there is one |
   | `cmd_prefix` | What invokes a skill (`/` when left out, `$` in some CLIs) |
   | `detect_proc` | Process name |
   | `template`, `hooks_file`, `delivery_modes` | How the CLI loads agmsg and receives messages. The help usually does not say |

   - Take values only from the help or the CLI's official documentation. Mark each guess with a `# not verified` comment line above it, and list what you could not find out. See the manifests in `~/.agents/skills/agmsg/scripts/drivers/types/` for examples.
   - Never add a flag that skips or auto-approves permission prompts.
3. Show the user the whole draft and what is not verified. Installing it changes agmsg's folder outside the project, and trusting it lets it run with the user's privileges, so **ask for permission** (leader → pm → user).
4. After approval, copy the folder to `~/.agents/skills/agmsg/plugins/types/<type>/` and run `~/.agents/skills/agmsg/scripts/agmsg plugin trust types/<type>`.
5. Test with one agent, asking it for a one-line report back (starting it can cost money, so include that in the question of step 3). It works only when the report arrives. If it does not, say which part failed and run `agmsg plugin untrust types/<type>`.

Limits:

- `pt` does not detect an added CLI as the caller. In a session of that CLI, set `PT_AGENT_TYPE=<type>` or pass `--type`.
- A file agmsg writes into the project for it (`hooks_file`) counts as uncommitted work when a group is closed.
