# Gotchas learned

- On this host `diff` is aliased to `git diff --word-diff`: use `command diff` for real file diffs. `env` is
  aliased to `env | sort` too: use `command env` to run something with extra variables.
- `COPY --chmod=0644 f /new/dir/f` applies the mode to the directory it creates too, making it
  untraversable - copy into an existing directory.
- `cmd || warn "... $(basename x) ... $?"` reports 0: the command substitution resets `$?`. Capture
  `status=$?` first.
- A submodule is a gitlink: `git status` shows it as `new file: ai-sandbox`, which is expected.
- Until 1.7.1, the publish workflow tagged the "Prepare next version" bump commit, so `VERSION` in those tags is the next one.
- Cache volume names changed with the path-hashed naming, so a migrated project's first Gradle/Maven run
  re-downloads unless the old volumes are copied across.
- npm in the base's Node skips Claude Code's postinstall script ("not yet covered by allowScripts"); Claude
  works regardless (same as the pre-migration images) - watch it if a Claude release starts needing it.
- **A commit message needs a blank line after its subject.** `255a2c5` (the 1.2.0 feature commit) was
  written as `git commit -F -` with the body straight under the subject, so git folded the whole message
  into one subject line - and the release, being on `master` already, could not be fixed without
  rewriting a pushed commit and tag. Check `git log -1 --format=%s` before pushing.
- **`sandbox.sh update` only exists from 1.1.0.** In a project still on 1.0.x, `ai-sandbox/sandbox.sh
  update` is not a command but a LAUNCH (running `update` in the sandbox): it rebuilds the image and
  REPLACES the project's running sandbox, killing any session in it, before failing with
  `exec: update: not found`. Check the submodule's tag first; from 1.0.x, move it by hand (`git -C
  ai-sandbox checkout refs/tags/X.Y.Z`) and run the new `init`.
- **Sourcing a project's update script to test one function: cut it at its entry point**, found by name
  (`# ── Entry point`), never at a guessed call further down. Diurnal's update calls begin right after
  that marker, so a cut at a later call ran its Java/Maven/Node updates against the real working tree.
- **A scratch project inside a project breaks its run configs.** Claude's scratchpad is in the project tree
  (`.claude-history/.sandbox-state/tmp`), and IntelliJ loads a `*.run.xml` from anywhere in it: a scratch
  `init` test's `.run/` shadowed this repo's configs after an IDE restart ("Shell script not found",
  2026-11-22). `sandbox.sh` now deletes `*.run.xml` there at shutdown (`remove_scratch_run_configs`, from the
  teardown trap and `stop`). Still, delete a scratch project when its test is done. Diurnal and Homelab
  had the other kind: a hand-made `Claude Sandbox` config in `.idea/workspace.xml` still pointing at the
  deleted `sandbox/sandbox.sh`. From 1.3.0, `init`/`update` remove both (`remove_shadowing_run_configs`): any
  `Claude Sandbox*.run.xml` outside the root `.run/`, `.idea/runConfigurations/Claude_Sandbox*.xml`, and the
  `Claude Sandbox*` Shell Script configurations in `workspace.xml` (backup: `workspace.xml.before-ai-sandbox`).
- **Never test `--network host` (`SANDBOX_RUN_ARGS`).** With the host's network namespace and NET_ADMIN, the
  nested dockerd re-addressed the HOST's docker0 (172.16.0.1/20 from `/etc/docker/daemon.json`'s pools →
  172.17.0.1/16) and added a NAT rule to match, cutting every default-bridge container - Tracker
  Profiles' live sandbox included - off the network (2026-11-22; repaired by hand from a host-network
  container: address back, stray masquerade rule deleted). `sandbox.sh` now refuses `--network host`.
- An identical project Dockerfile reuses the host's build cache wholesale (DiceFive's port built in ~5s
  after the example was built), so test builds of real projects are cheap once one variant is cached.
