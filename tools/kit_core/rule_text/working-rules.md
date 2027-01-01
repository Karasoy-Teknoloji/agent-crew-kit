# {team} working rules (for AI agents) <!-- title -->

Common to everyone, imported from each person's `~/.claude/CLAUDE.md` (README). Each line is a decision a person made; `{record}` is its record: {record_url}. <!-- records -->
`→ name` is a skill of the {plugin} plugin with the full text, the exceptions and the commands. Load it before you do what the line is about; without a Skill tool read `{skill_path}` in the {clone} clone. <!-- pointers -->

## Design <!-- design -->
- **Single code path.** One function decides one thing. Extend the existing mechanism and remove the old duplicate; never add a second one next to it{ref}.{more} <!-- single-code-path -->
- **Reuse before adding.** Before you propose or build anything new, look for an existing one in code, config, database, panels and the product's other repos, also when the request says "add X". Name what you extend (file:line) or what you searched{ref}.{more} <!-- reuse-before-adding -->
- **Write it once, use it everywhere.** The more people and projects run the same code, the better tested it is. First a ready-made library many people use, then our shared package, new code last; new logic is written once and each case passes only its own values{ref}.{more} <!-- write-once -->
- **Store UTC, show {time_zone} time**{ref}.{more} <!-- store-utc -->

## Code and releases <!-- code-and-releases -->
- Commits are atomic and Conventional and name their issue. Never force push, never `--no-verify`. Delete or move only by a literal absolute path: {path_guard}{ref}.{more} <!-- commits -->
- **Builds and tests run on the CI runners**, never on a workstation; UI tests run on {ui_test_machines}. {run_scope}. Never cancel someone else's run. No {package_feed} token on a runner, no credentials in a repo's NuGet config{ref}.{more} <!-- ci-runners -->
- **End-to-end tests as the end user.** Every bug first gets a test that is red on the old code and green on the fix. A flaky test is fixed, never skipped or retried until green. A stable release needs {stable_release_tests}{ref}.{more} <!-- end-to-end-tests -->
- High-risk changes (prod, customer-facing, version tooling) need an APPROVE of `reviewer-oh` for the exact commit before the merge: {review_scope}, recorded on the issue{ref}.{more} <!-- high-risk-changes -->
- **Every release can be rolled back.** Migrations come only from `dotnet ef`, have a working `Down()` and leave the schema usable by the previous version. Live customer data never goes to test, code, documents or records{ref}.{more} <!-- roll-back -->
- Versions come only from {version_source}; never type one, never move or delete a tag, never bypass a release gate. A downgrade needs {downgrade_condition}{ref}.{more} <!-- versions -->

## Operations <!-- operations -->
- Secrets live in Vault and are used through `{secret_tool}`; a value is never printed. The Vault root token is never used by a session{ref}.{more} <!-- secrets -->
- **Evidence before claims. No probabilities in reports.** Read the logs of that machine and time before any diagnosis or advice. Every claim carries its source, or is marked "{unverified}" with the check that would settle it; never {hedges}. "In use", "unused" or "safe to delete" needs runtime evidence, "exposed to the internet" an outside check, ownership an RDAP/whois record. Check the real state read-only before an irreversible step{ref}.{more} <!-- evidence -->
- Scripts on a production host start in strict mode, shadow no command, and use a read-only credential when they only read{ref}.{more} <!-- production-scripts -->
- {status_channel} gets one line when a task starts and one in its thread when it ends: `<person> · <repo> · <area> · <issue url> · {states}`. {read_mark} marks a message as read. {between_sessions}{ref}.{more} <!-- status-line -->
- Personal agent configuration (`.claude/`, a personal `CLAUDE.md`) never goes into a product repo; its `CLAUDE.md` holds product rules only{ref}.{more} <!-- agent-configuration -->

## No lost work <!-- no-lost-work -->
- Commit and push every working step, and after each one bring the item's state line up to date: one comment, edited in place, with done / remaining / next / branch{ref}.{more} <!-- push-every-step -->
- A branch name carries its issue number and lives at most 3 working days: merged, or handed back. After the merge remove the branch and the worktree, once `git merge-base --is-ancestor` proves it. Never delete unique work silently{ref}.{more} <!-- branch-life -->

## Work tracking <!-- work-tracking -->
- **No self-started issues.** Fix a small gap in the item in hand; put a large one on the related open issue or the product's "{collection_issue}". A new issue only for what a team member asked, a customer bug or a security hole, with a `{requester_line}` line. Do the smallest thing that was asked; when the team says a thing is not there or not done, open no work on it{ref}.{more} <!-- no-self-started-issues -->
- Report state and blockers, not dates{ref}.{more} <!-- no-dates -->

## Agents <!-- agents -->
- **Main session runs no agents.** The session the person talks with stays free for them: every job larger than two small tool calls goes to a worker session, one tab per topic, which may run sub-agents. State the model and effort of every worker from the job-class table{ref}.{more} <!-- main-session -->
- A brief holds goal, known facts, related decision ids, exact paths, proof of done and report format, plus the browser, search and "open no new issue" lines of the skill{ref}.{more} <!-- briefs -->
- GitHub API: REST, no `--watch`, no retry loops of your own; wait for a run with `{run_waiter}`{ref}.{more} <!-- github-api -->

## Language <!-- language -->
- Agents read English (rules, skills, briefs); people read {people_language} (docs, UI, commit messages, release notes, issue comments). {clone} is English throughout. Product, panel and code names stay verbatim{ref}.{more} <!-- who-reads-what -->
- Customer-facing errors: {customer_language} with a short support code; the technical detail goes to the log{ref}.{more} <!-- customer-errors -->
