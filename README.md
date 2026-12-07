# Carbon Projects for macOS

Use **New Chat** in a saved local Codex project and have Gemini 4 Carbon High coordinate the task through your signed-in Antigravity CLI. Carbon can inspect approved project material, write a patch, ask another Carbon session for a read-only review and report verification back in the same Codex chat. The Mac keeps its Codex account and existing chat history.

## Install

Everyday use stays in Codex. The default setup installs a per-user macOS service that starts at login and listens on a launchd-owned loopback socket. Open Codex as usual after setup. The default build needs neither a companion app nor a Swift compiler.

For setup in Finder, complete steps 1–2, then clone or download this source. Double-click **Set Up Carbon in Codex.command** in the extracted folder. It installs, enables and verifies the local provider. Then choose a saved project in Codex and select **New Chat**. The Terminal instructions below let you choose custom paths or install first and enable later.

1. Use macOS 14 or later. Install the Codex-capable desktop app, sign in, and save a project with a local folder. Install Google's official Antigravity CLI and sign in to the Google account whose subscription you want to use. In Terminal, check that `agy models` lists **Gemini 4 Carbon High** and `agy usage` shows your account quota. [Google CLI setup](https://antigravity.google/docs/getting-started/?tab=cli) · [Model availability](https://antigravity.google/docs/models/).
2. Install Git and Python 3.11 or later. Verify with `git --version` and `python3 --version`. A headless build uses Python’s standard library. The installed app uses that same Python executable, so keep it available on the Mac. A Python installed by Homebrew or python.org works when macOS grants it the chosen file access.
3. Clone this repository and build the release on your Mac.

   ```sh
   git clone https://github.com/zirri23/carbon-projects.git
   cd carbon-projects
   python3 -B build.py --output "$PWD/.build/release"
   ```

4. Install the optional provider and run the local health check.

   ```sh
   python3 -B .build/release/install.py install
   python3 -B .build/release/verify.py
   ```

5. Enable Carbon for ordinary **New Chat**. In Codex, select a saved Mac project and start a chat. Describe the change in your own words. A new chat outside a project can also use Carbon for plain-text reasoning. For issuer-authenticated tools, use Standard Codex.

   ```sh
   python3 -B .build/release/install.py enable
   ```

## Everyday controls in Codex

Type these commands yourself in the Codex message box. The Mac handles them locally. Opening a Standard chat starts an empty conversation and leaves its first model turn to you.

| Type in Codex | What happens |
| --- | --- |
| `Carbon help` | Shows the available commands. |
| `Carbon status` | Shows the pinned model, project membership and the last recorded run’s coordinator and child calls, Google token counts, elapsed time and verification outcome when available. |
| `Carbon settings` | Shows whether new saved-project chats automatically use Carbon. |
| `Continue in Carbon <title or ID>` | Finds your earlier Standard chat in the same local project or projectless scope. A unique match returns a link to its continuing Carbon copy. Type `Continue in Carbon` to list choices. |
| `Open Standard Codex` | Returns a clickable native Codex link for signed-in tools or ordinary OpenAI work. Repeating the command reuses the same destination for this chat, project and account. |
| `Find Standard chats` or `Find Standard chats camera` | Lists links to recent or matching Standard chats in the active account. |
| `Open Standard chat <UUID>` | Opens a known Standard chat from the active account. |
| `Restore Standard default` | Previews restoration of the original provider and model. Type `Confirm restore Standard default` directly in the same saved-project chat within five minutes to apply. Existing chats keep their provider. |

Carbon can ask you to use Standard Codex for a signed-in plugin. Open its native chat link, enter the request there, then bring back the result you choose to share. Opening or finding a Standard chat does not transfer the Carbon conversation or start a model call. Local command text, history search results and account information stay on the Mac.

### Optional Finder companion

The separate **Carbon Projects** app is available if you want a graphical project/scope selector or prefer buttons for restore. Existing companions are preserved by the headless installer. To add one later, install Apple's Xcode command-line tools, then build the matching revision with Swift:

```sh
python3 -B build.py --companion --output "$PWD/.build/companion"
python3 -B .build/companion/install.py companion
```

For a fresh installation with the app included, use `python3 -B .build/companion/install.py install --companion`. Press **⌘ Space** and type **Carbon Projects**, or use Finder’s **Go → Go to Folder…** and enter `~/Applications/Carbon Projects.app`. Terminal users can run `open "$HOME/Applications/Carbon Projects.app"`.

If macOS asks for Files and Folders or removable-volume access, choose whether to grant the requested location. You can revisit the choice under **System Settings → Privacy & Security → Files and Folders**, then use **Refresh** in the optional app.

### Optional storage and installation paths

By default the private state and working copies live in `~/Library/Application Support/Carbon Projects/Storage`. To use an encrypted external drive, mount it and create owner-controlled storage and scratch directories there before running the installer. For example:

```sh
mkdir -p "/Volumes/WorkSSD/Carbon storage" "/Volumes/WorkSSD/Carbon scratch"
python3 -B .build/release/install.py install \
  --storage "/Volumes/WorkSSD/Carbon storage" \
  --scratch "/Volumes/WorkSSD/Carbon scratch"
```

The installer records the selected volumes. The Mac keeps a loopback socket reserved across service restarts. While external project storage is unavailable, the provider reports a local error. Mount the volume to resume. To inspect path overrides for custom Codex locations, a different installed `agy` executable, or an existing private scratch allocator, run `python3 -B .build/release/install.py install --help`.

## What reaches Carbon

In a saved Git project, ask for a change without naming files. Carbon can search candidate names and contents, read matching source ranges, and choose the files it needs. In a folder containing several repositories, a unique component name can select the relevant one. Ambiguous requests ask for the component. The Mac excludes other saved roots, symlinks, ignored or protected paths, cloud placeholders and dirty source from automatic release. Read-only questions can search source without authorizing edits. Python or Node test dependencies may be selected for isolated verification. Git is required for automatic source edits.

The local adapter verifies the saved project and current chat before invoking Google. It projects the current user request and releases selected in-scope source. It strips native host messages and rejects credential-bearing files. A read-only reviewer receives a separate task and the selected context. New saved Mac projects enter the same admission path. Removing a project revokes membership for subsequent requests.

Use an optional project scope when you want to pin a smaller file menu, restrict a particular chat to its prompt, or nominate an independent test. Source edits are reviewed against their original bytes. Supported named Python and Node checks can verify and integrate an edit into its original checkout. When no supported test is available, an authorized write can be applied with an explicit **applied, unverified** receipt. Run the project's usual build or tests to verify it. Read-only chats and large patches export a local patch for review. The chat and optional status panel distinguish a saved patch, a verified integration and a host action.

Google sees the prompt and released source and charges any applicable subscription quota. Antigravity runs with Google credit overages disabled. A quota or authentication failure ends the affected operation. A new read-only child can retry once only after a confirmed pre-input keyring timeout, zero tokens, and a successful zero-inference subscription check. Local status reports show the observed roles and native result.

## Standard chats, plugins and Remote

The public integration installs a local Responses provider and two scoped native tools, `review_changes` and `apply_and_test`. Existing OpenAI chats retain their provider. To use an issuer-authenticated plugin, switch to a Standard Codex chat and use the plugin through its ordinary approval flow. Return to Carbon with the result you want to share. The integration forwards neither signed-in connector responses nor OpenAI bearer credentials to Google. [Codex configuration reference](https://developers.openai.com/codex/config-reference/)

Restarting Codex keeps each existing chat’s saved provider. To pick up earlier work on Carbon, open a Carbon chat in the same project and type `Continue in Carbon camera` or use the older chat’s ID. A projectless Carbon chat can continue an eligible projectless source. If several titles match, type `Continue in Carbon 2` for the second result in that same chat. You can also use its ID. Click the native link and send your next ordinary message. Codex creates a separate fork through the source’s last verified completed turn. A later unfinished turn stays in the original, which can keep running. Repeating the command opens the existing copy. On your first message, Carbon receives a bounded handoff from eligible visible user and assistant messages in the verified history. The command itself starts no model and copies no connector records, attachments or hidden instructions to Google. The stock `/fork` command branches the native transcript without importing it into Google. Use `Continue in Carbon` when you want the automatic handoff. Excerpts omit sensitive material, tool output and assistant summaries that may depend on private tools. A thin branch that contains only inherited turns may lack its own verifiable completion. Select the earlier original in that case. Old chats without a verifiable signed-in creator or local assignment stay accessible in Standard Codex. [OpenAI’s chat resume and fork reference](https://developers.openai.com/codex/app-server/#start-and-resume-threads).

Codex applies its provider default at the app level. A fresh, signed-in projectless chat on this Mac uses Carbon for directly typed plain text, including follow-ups in the same conversation. It can ask a pinned Carbon child to reason over the text. This route has no project files, attachments, native plugin data, browser or device access. Reassignment, archival or an account change revokes its text scope. A cloud-only, unrecognized or older unbound custom-provider chat receives local guidance. Mobile Remote did not surface the custom-provider chat during qualification. SSH and other machines have separate native registries. This implementation targets the Mac that holds the saved projects.

## Restore or disable

Restore the previous stock model/provider while keeping previously bound Carbon conversations and any installed companion:

```sh
python3 -B .build/release/install.py restore
```

Remove the provider, scoped tools, local launch service and any companion installed by this integration after ongoing turns finish:

```sh
python3 -B .build/release/install.py disable
```

The installer conditionally restores entries it owns. If you have edited those entries independently, it stops and identifies the conflict. Disable archives the private local state next to its original location. An existing chat's saved transcript remains in Codex. A fresh install creates a new service state; use **restore** when you want to keep using previous Carbon bindings.

## Models and tradeoffs

This adapter pins its coordinator, coding worker and requested reviewer to **Gemini 4 Carbon High**. Google's own Antigravity Orchestrator offers a separate model-selection workflow. Other Gemini models can differ in response time, quota consumption and reasoning quality. In a small independent comparison, Carbon, Neon and Hydrogen all passed the same four public tests and 165 held-out checks for a single synthetic code repair. Hydrogen finished fastest on that case. A single fixture cannot rank the models across projects. [Google model guide](https://antigravity.google/docs/models/) · [Terminal-Bench 4 methodology and leaderboard](https://www.vals.ai/benchmarks/terminal-bench-4).

## Verify a source checkout

Run the offline boundary tests with `python3 -B -m unittest discover -s tests -p 'test_*.py'`. On macOS, the full smoke uses a disposable Codex home, temporary projects and a unique launchd label. It checks a real app-server's model selection, restores the prior fixture configuration, and confirms the user's existing settings stayed unchanged. No prompt is submitted to a model. The service/companion install and rollback passed on macOS after normal removable-volume consent. The headless release passed native registration, selection and restoration in a foreground service. A second uniquely named launchd fixture on a removable volume waited for fresh macOS permission; that fixture did not complete the headless launchd lifecycle. Supply an owner-controlled scratch folder.

```sh
python3 -B tests/smoke_install_macos.py --package "$PWD/.build/release" --scratch-parent "/path/to/private/scratch"
```

## Compatibility

The Mac source build targets macOS 14.0 or newer. The qualified installation used Apple silicon, macOS 27.2.1, desktop app 26.1201.41126 (build 33981), bundled Codex CLI 0.174.0-alpha.17, Antigravity CLI 1.5.25, Python 3.13.5 and Apple Swift 6.3.1. Intel support uses the local architecture target and has not been physically tested.

The integration uses the installed Codex app-server protocol and the current Mac desktop project registry. It validates its expected schema and stops when identity or configuration changes. Check the native verifier after a desktop or AGY update. The two vendor applications are installed separately and remain governed by their vendors' terms. Carbon Projects source is available under the [MIT license](LICENSE).
