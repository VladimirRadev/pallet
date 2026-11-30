#!/usr/bin/env bash
# Append a command and its unedited output to a transcript, as it runs.
#   docs/evidence/record.sh <transcript> '<shell command>'
# The command line is written after "$ ", then everything it prints
# (stdout and stderr, in order), then its exit status.
set -u
out=$1; shift
printf '$ %s\n' "$*" | tee -a "$out"
bash -c "$*" 2>&1 | tee -a "$out"
status=${PIPESTATUS[0]}
printf '[exit status %s]\n\n' "$status" | tee -a "$out"
exit "$status"
