#!/bin/zsh
# Usage: dispatch.sh <message_file>
# Placeholders to fill in below before use:
#   OWNER_HANDLE          your BAND handle prefix; seats are ${OWNER_HANDLE}/lead, /builder, /verifier, /critic
#   <OWNER_USER_ID>       your BAND user id (added to the room as the human)
#   <LEAD_PARTICIPANT_ID> the Lead seat's participant id (mentioned in the dispatch message)
# Opens a brand-new room (lead + builder + verifier + critic), adds the human
# owner, sends the message file's contents mentioning the Lead, and logs it.
set -euo pipefail

if (( $# != 1 )); then
  print -u2 "usage: ${0:t} <message_file>"
  exit 64
fi

msg_file=$1
[[ -r $msg_file ]] || { print -u2 "error: cannot read $msg_file"; exit 66; }
[[ -s $msg_file ]] || { print -u2 "error: $msg_file is empty"; exit 65; }

OWNER_HANDLE="<OWNER_HANDLE>"
owner_id="<OWNER_USER_ID>"
lead_participant="<LEAD_PARTICIPANT_ID>"
log_file="$HOME/dark-factory/notes/dispatch-log.txt"
uuid_re='[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'

# 1. New room. Take the first UUID from the output to be safe.
new_out=$(band chat new --as "${OWNER_HANDLE}/lead" \
  --with "${OWNER_HANDLE}/builder" \
  --with "${OWNER_HANDLE}/verifier" \
  --with "${OWNER_HANDLE}/critic")
CHAT=$(print -r -- "$new_out" | grep -oE "$uuid_re" | head -n 1 || true)
if [[ -z $CHAT ]]; then
  print -u2 "error: no chat id in 'band chat new' output:"
  print -u2 -r -- "$new_out"
  exit 1
fi

# 2. Add the human owner.
band chat add "$CHAT" "$owner_id" --as "${OWNER_HANDLE}/lead"

# 3. Send the message, mentioning the Lead.
message=$(<"$msg_file")
band room send "$CHAT" "$message" --mention "$lead_participant"

# 4. Log and report.
mkdir -p "${log_file:h}"
print -r -- "$(date -u +%Y-%m-%dT%H:%M:%SZ) $CHAT $msg_file" >> "$log_file"

print ""
print "CHAT ID: $CHAT"
