**To do when you update:** if your `sandbox.conf` sets `SANDBOX_PRIVILEGED`, remove it, and name the devices that the project needs in
`SANDBOX_DEVICES`. The sandbox doesn't start while it is `true`. Nothing else needs a change.

- **`SANDBOX_PRIVILEGED` is gone.** It undid the sandbox's protection, and no project used it.
- **Old Docker images are cleaned up at each start**: those inside the sandbox that a rebuild replaced, or that were built or pulled over 14
  days ago and that no container has. Containers and volumes are never touched.
- **`sandbox.conf` only needs what differs from the defaults.** A new project's file is a few lines. In an older one, you can delete every
  setting that has its default value, so that a better default reaches the project.
- **An optional guard for `RELEASE_NOTES.md`**, in `rules/hooks/optional`, for projects whose maintainer writes the release notes.
