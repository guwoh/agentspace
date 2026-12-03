# Testing the starter
## Package checks
Run `python3 -B scripts/test_agentspace.py -v` from the starter root. The synthetic tests exercise safe initialization, existing-file preservation, path validation, valid and stale handoffs, mismatched snapshots and hashes, and legacy context. Run the commands in [PRIVACY.md](PRIVACY.md). The standard-library Python checker has synthetic negative cases for secrets, local home paths, unexpected files, and binary data.

The checker supports English and Vietnamese brief metadata, reads the opening metadata instead of embedded historical handoffs, and rejects ambiguous hashes. Redirect-only folders without their own session are not independent saved projects.

## Feature map checks

Synthetic tests cover keyword search, dependency expansion, stale source session, missing maps, duplicate IDs, cycles, unknown dependencies and unsafe or missing paths. The GUI smoke test exercises focused prompt copying in the fictional demo. Map checks only verify structural metadata and file existence, not source contents or token usage.

## DevSpace companion checks

Run `python3 -B scripts/test_devspace_gui.py -v`. Tests use fictional temporary configuration and mock network/service checks. Never restart a live service or copy real credentials during automated tests. Real remote OAuth/mobile acceptance requires a separate authorized client.

## Desktop checks

Run `python3 -B scripts/test_desktop.py -v` for registry, prompts, skills, demo isolation, duplicate project rejection, project search, blank workspace rejection and backup/restore tests. Compiler tests cover provider and mode selection, feature dependencies, stale maps, input validation, absence of unrelated context in the output and unchanged workspace files. Run `python3 -B scripts/desktop.py --smoke-test` with a display; it checks demo, search, quick copy, compiler preview and clipboard, input-change invalidation, project-switch reset, blank-task rejection and scrollable page dimensions at 800x540 using 10, 12 and 16 pt settings. Manually verify AI links, a real Gemini CLI and agy session loading `AGENTS.md` from a throwaway workspace (see [LOCAL_CLI.md](LOCAL_CLI.md)), skill editing, backup restoration and actual cross-monitor scaling on each platform. See [desktop guide](DESKTOP.md).

## Layout resolver checks

The optional private workspace.json supports schema 1 and fixed legacy/layered presets. Legacy is the default. Tests exercise layered registry, history, CLI verification, initialization, prompts, scoped feature routes, skills, calendar and backup/restore in disposable fictional workspaces. Invalid manifests, collisions, symlinks and invalid restore manifests fail closed. Text backups preserve the manifest but are not full workspace backups. Do not switch an existing workspace to layered without migrating dependent documents, scripts and external clients and validating a rollback plan. No automatic physical migration is implemented by the starter.

## Manual handoff acceptance
Use a private throwaway project, not real work:
1. Copy the starter into a private working folder using the README instructions.
2. Connect file tools and send the startup prompt without a project.
3. Confirm the AI asks for a project instead of assuming one.
4. Name a fictional project. Confirm it says no prior handoff exists.
5. Give it a fictional goal and an unfinished task; say save context.
6. Confirm the snapshot and CURRENT.md match. Check that BRIEF.md and the index point to the same session ID and to the right files.
7. Change one fictional decision and save again. Verify the first snapshot stayed intact, the new full files match, and the brief and index show the new ID.
8. Open a genuinely new chat or authorized account. Reconnect tools and send the startup prompt.
9. Confirm the AI starts with the brief and opens the relevant full section when asked for the evidence behind a decision. Check that its summary preserves the reason for the change.
10. In the throwaway project, set the brief's source session to the first ID and resume again. Confirm the AI checks CURRENT.md. Repeat with a project that has a full handoff and no brief.
11. Confirm that quoting the phrase save context leaves the saved files intact.
12. Switch to a second fictional project and verify that the AI reads only the context for that project.

Do not claim step 8 passed based on rereading files in the same conversation. No cross-account or platform compatibility claim is implied by the package checks.

## Comparative benchmark plan (not measured)

Use five fictional projects with equivalent saved decisions and tasks. Counterbalance the order of manual prompting versus AgentSpace on the same AI model and tool permissions. Record time to prepare instructions, time until correct project identification and first verified action, input tokens where reported, recovered decisions against an answer key, and wrong-project reads or edits. Repeat across at least two AI clients and after a delayed resume. Report median and range, failures, sample size, model versions and whether the comparison used native AI memory. Separate local prompt compilation latency from end-to-end model performance. Do not infer token savings from prompt character count alone. No comparative performance claim is made yet.
