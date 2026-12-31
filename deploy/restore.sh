#!/usr/bin/env bash
# Puts ARGUS Connect back as it was in a backup of the platform's nightly job (epik8s-platform, clusterBackup).
#
#   deploy/restore.sh                     what backups there are
#   deploy/restore.sh 20270115_000103     go back to that one; `monthly/202701` for a monthly one
#
# WHAT WAS WRITTEN AFTER THE BACKUP IS LOST. It asks before it touches anything. Connect does not answer meanwhile, for a
# minute or so. It uses kubectl as it is set up (KUBECTL='kubectl --kubeconfig …' for another way).
set -euo pipefail

K=${KUBECTL:-kubectl}
NS=${NAMESPACE:-argus-connect}
BACKUP_NS=${BACKUP_NAMESPACE:-backup}
CLAIM=${BACKUP_CLAIM:-backup-storage}
IMAGE=${IMAGE:-bitnami/kubectl:latest}
APP=${ARGOCD_APPLICATION:-argus-connect}
HELPER=argus-connect-restore
PG=argus-connect-postgres-0

say() { printf '\n== %s\n' "$*"; }
# Without -i: it would swallow the answer typed below.
helper() { $K -n "$BACKUP_NS" exec "$HELPER" -- bash -c "$1" < /dev/null; }

echo "Cluster: $($K config view --minify -o jsonpath='{.clusters[0].cluster.server}')"
HALFWAY=
finish() {
  $K -n "$BACKUP_NS" delete pod "$HELPER" --ignore-not-found --wait=false >/dev/null
  [ -z "$HALFWAY" ] || printf '\nIT STOPPED HALFWAY. Run it again: it begins from the start.\n%s\n' \
    "Then turn Argo CD's automatic sync on again, if it was on: kubectl apply -f argocd/argus-connect.yaml in epik8s-platform."
}
trap finish EXIT
# A pod that sees the backups, and may run commands in Connect's pods as the backup job does.
$K -n "$BACKUP_NS" delete pod "$HELPER" --ignore-not-found >/dev/null
$K apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $HELPER, namespace: $BACKUP_NS}
spec:
  serviceAccountName: backup-sa
  restartPolicy: Never
  activeDeadlineSeconds: 14400
  containers:
    - name: restore
      image: $IMAGE
      command: [sleep, "14400"]
      volumeMounts: [{name: backup, mountPath: /backup, readOnly: true}]
  volumes: [{name: backup, persistentVolumeClaim: {claimName: $CLAIM, readOnly: true}}]
EOF
$K -n "$BACKUP_NS" wait --for=condition=Ready "pod/$HELPER" --timeout=180s >/dev/null

if [ $# -eq 0 ]; then
  say "Backups with ARGUS Connect in them"
  helper 'cd /backup && ls -l */central-services/argus-connect_*.dump monthly/*/central-services/argus-connect_*.dump 2>/dev/null | awk "\$5 > 0 {print \$5, \$NF}" | sed "s#/central-services/.*##"'
  exit 0
fi

DUMP=$(helper "ls /backup/$1/central-services/argus-connect_*.dump 2>/dev/null | head -1")
[ -n "$DUMP" ] || { echo "There is no backup of ARGUS Connect in $1"; exit 1; }
helper "kubectl exec -i -n $NS $PG -c postgres -- pg_restore -f /dev/null < $DUMP" || { echo "$DUMP cannot be read"; exit 1; }
echo "Backup:  $DUMP (it can be read to the end)"
echo "Everything written in ARGUS Connect after it will be lost."
read -r -p "Type the name of the namespace ($NS) to go on: " answer || true
[ "${answer:-}" = "$NS" ] || { echo "Nothing was changed."; exit 1; }

HALFWAY=yes
say "Stopping ARGUS Connect"
# Argo CD would start it again.
POLICY=$($K -n argocd get application "$APP" -o jsonpath='{.spec.syncPolicy.automated}' 2>/dev/null || true)
[ -z "$POLICY" ] || $K -n argocd patch application "$APP" --type merge -p '{"spec":{"syncPolicy":{"automated":null}}}'
REPLICAS=$($K -n "$NS" get deploy argus-connect-api -o jsonpath='{.spec.replicas}')
[ "$REPLICAS" -gt 0 ] || REPLICAS=2
$K -n "$NS" patch cronjob argus-connect-maintenance -p '{"spec":{"suspend":true}}'
$K -n "$NS" scale deploy/argus-connect-api --replicas=0
$K -n "$NS" wait --for=delete pod -l app=argus-connect-api --timeout=120s

say "The database"
# Into a new database, which takes the place of the old one only when it is complete.
$K -n "$NS" exec -i $PG -c postgres -- sh -c 'dropdb -U "$POSTGRES_USER" --if-exists --force restoring && createdb -U "$POSTGRES_USER" restoring'
helper "kubectl exec -i -n $NS $PG -c postgres -- sh -c 'pg_restore -U \"\$POSTGRES_USER\" -d restoring --no-owner --exit-on-error' < $DUMP"
$K -n "$NS" exec -i $PG -c postgres -- sh -s <<'EOF'
set -e
dropdb -U "$POSTGRES_USER" --if-exists --force before_restore
psql -q -v ON_ERROR_STOP=1 -v db="$POSTGRES_DB" -U "$POSTGRES_USER" -d postgres <<'SQL'
select count(pg_terminate_backend(pid)) as "connections closed" from pg_stat_activity where datname = :'db';
alter database :"db" rename to before_restore;
alter database restoring rename to :"db";
SQL
EOF

say "Starting ARGUS Connect"
$K -n "$NS" scale deploy/argus-connect-api --replicas="$REPLICAS"
$K -n "$NS" rollout status deploy/argus-connect-api --timeout=300s

say "The attachments that are missing"
# Files only: the volume's own directories are not this user's to change.
helper "set -o pipefail; cd /backup/argus-connect-attachments 2>/dev/null || exit 0
A=\$(kubectl get pods -n $NS -l app=argus-connect-api --field-selector=status.phase=Running -o name | head -1)
find . -type f -printf '%P\n' | tar cf - -T - | timeout 7200 kubectl exec -i -n $NS \$A -c api -- tar xf - -C /data/attachments --skip-old-files -m"
$K -n "$NS" patch cronjob argus-connect-maintenance -p '{"spec":{"suspend":false}}'
[ -z "$POLICY" ] || $K -n argocd patch application "$APP" --type merge -p "{\"spec\":{\"syncPolicy\":{\"automated\":$POLICY}}}"

HALFWAY=
say "Done"
echo "The database as it was before is still there, as before_restore. When all is well:"
echo "  $K -n $NS exec $PG -c postgres -- sh -c 'dropdb -U \"\$POSTGRES_USER\" before_restore'"
