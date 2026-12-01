#!/usr/bin/env bash
# Select the Docker components that must be rebuilt for a set of changed files.
#
# Usage: bash matrix.sh <docker-build-config.json> <changed-files.json>
#
#   <changed-files.json> is a JSON array of repo-relative paths.
#
# A component is selected when at least one changed file starts with one of the
# prefixes listed in its "changeset". An empty prefix ("") matches everything.
# If the config file itself changed, every component is selected.
#
# Prints a compact JSON array of components (possibly "[]").

set -euo pipefail

config_file="$1"
files_file="$2"

jq -c \
  --argjson files "$(cat "${files_file}")" \
  --arg config "${config_file}" '
  .components as $all
  | if any($files[]; . == $config) then $all
    else
      [ $all[]
        | select(
            . as $c
            | any($files[]; . as $f | any($c.changeset[]?; . as $p | $f | startswith($p)))
          )
      ]
    end
' "${config_file}"
