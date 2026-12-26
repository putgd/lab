#!/bin/bash
# Rehearse the installed publisher's startup with a new key and empty repositories, offline.
set -euo pipefail
lab=(kubectl --context lab)
job=signer-start-$(date -u +%Y%m%d%H%M%S)
setup=$(cat <<'SCRIPT'
umask 077
install -d -m 0700 /tmp/source /tmp/keys /state/{published,receipts} /state/workspaces/live/{nightly,stable}/current
touch /state/.cutover-approved
for channel in nightly stable; do
  printf '{}\n' > "/state/workspaces/live/$channel/current/published.json"
done
minisign -G -W -s /input/nightly.key -p /tmp/keys/putgd-nightly.minisign.pub >/dev/null 2>&1
export GNUPGHOME=/tmp/source
gpg --batch --pinentry-mode loopback --passphrase '' --quick-generate-key 'Offline rehearsal' rsa3072 sign 1d >/dev/null 2>&1
gpg --batch --export-secret-keys > /input/nightly.gpg
gpg --batch --armor --export > /tmp/keys/putgd-nightly.asc
gpg --batch --with-colons --list-secret-keys 2>/dev/null |
    awk -F: '$1=="fpr" {printf "{\"nightly_fingerprint\":\"%s\",\"stable_fingerprint\":\"%s\"}",$10,$10}' >/input/signer.json
export GNUPGHOME=/home/signer/gnupg
SCRIPT
)
"${lab[@]}" -n package-signer create job "$job" --from=cronjob/publish-packages --dry-run=client -o json |
  jq -e --arg setup "$setup" '
    .metadata = {name:.metadata.name,namespace:"signer-rehearsal"} |
    .spec.ttlSecondsAfterFinished=3600 | .spec.activeDeadlineSeconds=180 |
    .spec.template.spec |= (
      del(.initContainers) |
      .volumes |= map({name,emptyDir:{medium:"Memory",sizeLimit:"128Mi"}}) |
      .containers |= map(select(.name=="publisher")) |
      .containers[0] |= (
        .volumeMounts |= map(del(.readOnly)) |
        .args[0] |= ($setup + "\n" + (gsub("packaging/linux/repo/keys/putgd-nightly";"/tmp/keys/putgd-nightly") |
                       sub("signer.json run\n$";"signer.json status\n")))
      )
    ) | select(.spec.template.spec.containers[0].args[0] | endswith("signer.json status\n"))' |
  "${lab[@]}" create -f -
"${lab[@]}" -n signer-rehearsal wait "job/$job" --for=condition=complete --timeout=180s
