#!/usr/bin/env bash
# Removes the images of the nested Docker that nothing has needed for a while, as nothing else does: Docker's own garbage collection
# (daemon.json) only covers the build cache, and the images were 49 of the 54 GB of a two-month-old sandbox. The entrypoint runs this in
# the background at each start, and `sandbox.sh prune` as well.
#
#   - An image without a name goes at once: a rebuild has replaced it.
#   - A named one goes KEEP_DAYS after it was built or pulled HERE, unless a container has it, running or not. Docker doesn't record when an
#     image was last used, so one that is in use is pulled or built again every KEEP_DAYS at worst. Not `docker image prune --filter
#     until=`: that goes by the date the image was MADE, so a database image that is a month old would be pulled again at every launch.
#
# Containers and volumes are never touched: they can hold data.
set -uo pipefail

KEEP_DAYS=14
oldest="$(date -d "-${KEEP_DAYS} days" +%s)"
docker image prune --force
images="$(docker image ls --format '{{.Repository}}:{{.Tag}}')"
while IFS= read -r image; do
  [[ -n "${image}" && "${image}" != *"<none>"* ]] || continue
  tagged="$(docker image inspect --format '{{.Metadata.LastTagTime.Unix}}' "${image}" 2>/dev/null)" || continue
  # Docker has no date for it (year 1): leave it alone
  [[ "${tagged}" =~ ^[1-9][0-9]*$ ]] || continue
  (( tagged < oldest )) || continue
  # Refused if a container has it, which is what we want
  docker image rm "${image}" >/dev/null 2>&1 && echo "Removed ${image}, which is over ${KEEP_DAYS} days old"
done <<< "${images}"
exit 0
