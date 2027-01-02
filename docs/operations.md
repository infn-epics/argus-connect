# Running ARGUS Connect

## What can go wrong, and what happens then

| | |
|---|---|
| A replica or its node stops | Its clients connect to the other within seconds and catch up. Nothing is lost |
| The database restarts | A few seconds of "cannot reach its database"; what people write waits in their page and is sent once |
| **The database's node is lost** | **Connect stops until that node is back, or until a restore, which goes back to last night** |
| Keycloak stops | Who is signed in goes on until their token ends, 5 minutes; nobody else can sign in |
| The attachments' storage stops | Messages go on, files do not |
| The language model or a beamline's tools stop | ARGUS says so in its answer. The rest goes on |

The database is one, on one node's disk. That is enough for a pilot. Before the whole facility relies on Connect, give it a
replicated PostgreSQL: set `postgres.enabled: false` and point `database-url` to it. It must be the primary itself or a pooler in
session mode, because Connect uses `LISTEN`.

## Backup

The platform's nightly job (`clusterBackup` in epik8s-platform) keeps, in its `backup-storage` volume:

- `<day>_<time>/central-services/argus-connect_*.dump`: the database, read back to the end before it counts as made. Seven days,
  and one a month for a year.
- `argus-connect-attachments/`: every attachment, once. Each night adds the new ones.

If any part fails, the job fails and says "ARGUS Connect backup FAILED". The Secret `argus-connect-secrets` is **not** in it.

What somebody deletes in Connect disappears from Connect at once, and from the backups when the last one that has it expires:
after up to a year. Tell people, if they ask.

## Restore

```sh
deploy/restore.sh                       # which backups there are
deploy/restore.sh 20270115_000103       # go back to that one
```

It asks before changing anything, stops Connect (and Argo CD's automatic sync of it), restores into a new database, puts that in
place of the old one only when it is complete, copies back missing attachments and starts everything again. **What was written
after the backup is lost.** The old database stays beside it as `before_restore` until you drop it; the script prints how. Pages
left open reload their conversations by themselves.

If everything is gone, install again (docs/installation.md, steps 3 to 5; with the old `token-pepper` if you have it), then restore.

Rehearse it once before you need it, and note how long it takes with your data.

## Upgrades

Set the new `image.tag` in `values-k8sda.yaml` and commit; Argo CD does the rest, one replica at a time, while people go on
working. Read the release's notes first if it changes the database: a change of its structure is made by the new version as it
starts, and is not undone by going back. To go back past one, restore the backup made before it.

A new major version of PostgreSQL needs a dump and a restore. Within 16, a new image is enough; keep the same Debian release
(`trixie`), or text indexes have to be rebuilt.

## Alerts

With `metrics.enabled` the cluster's Prometheus gets these:

| Alert | What to do |
|---|---|
| `ConnectDown` | `kubectl -n argus-connect get pods,events`. Alarms do not depend on Connect |
| `ConnectErrors` | The log says which: 503 is the database or Keycloak, 500 is a fault of the program |
| `ConnectSlow` | The database first: its CPU, its disk |
| `ConnectReplicaDeaf` | That replica takes no traffic meanwhile. If it lasts, look at the database's connections |
| `ConnectMaintenanceFailed` | `kubectl -n argus-connect logs job/<name>`. It runs again tomorrow |
| `ConnectVolumeFilling` | Enlarge the claim, or shorten `retentionDays`. `local-path` volumes do not report themselves: watch that node's disk |

Logs are one JSON object a line, without the words of messages, tokens or addresses. In Loki:
`{namespace="argus-connect"} | json | level=~"error|warning"`. An error shown to a person has a number in the answer's
`X-Request-Id`, which is `request_id` in the log.

## ARGUS in the conversations

`@argus` in a message makes ARGUS answer in its thread. The `argus` entry of `values-k8sda.yaml` says with what: the model's gateway,
each beamline's argus-mcp server, the documentation search.

- **Who:** accounts with the role `argus.use`. Six questions a minute each, to each replica.
- **What it is given:** the message, and its thread up to 20 messages, without the writers' names. Never the rest of the channel, nor
  files. This goes to the gateway of the language model.
- **What it can do:** read. The beamlines' servers also have tools that write to the machine; Connect calls only those listed in
  `backend/app/argus/tools.py`. Logs and configuration files are left out, because they can hold passwords and a whole channel
  reads the answer.
- **Whose data:** the channel's beamline. In a private conversation, the only beamline that all its people have; otherwise, and
  in the facility's channels, only the documents.
- **It can be wrong.** Under an answer is what it looked at; the live value is in the dashboard.
- **When the gateway changes its models,** another one is used and named in the answer's `payload.model`. Write the new name in
  `argus.model` when you can.
- **How it goes:** `connect_argus_answers_total` by `state` and `connect_argus_seconds`; in the log, `logger="connect.argus"`. Each
  question is in the audit log (`argus.ask`), without its words.
- **Turning it off:** `argus: {}`. `@argus` is then only a word.

## Administration

An administrator (`platform.admin`) uses their own token, for example from the browser's developer tools; it lasts five minutes.

```sh
API=https://argus-connect.k8sda.lnf.infn.it; AUTH="Authorization: Bearer <token>"

# A service that writes: only in these beamlines, only these types of message. The token is shown once.
curl -s -X POST $API/v1/admin/services -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"name": "BTF alarms", "scopes": ["btf"], "message_types": ["alarm.raised", "alarm.cleared"]}'
curl -s $API/v1/admin/services -H "$AUTH"
curl -s -X DELETE $API/v1/admin/services/<id> -H "$AUTH"      # its token stops working at once

# Who did what: channels, members, announcements, services, administrators who opened a restricted channel.
curl -s "$API/v1/admin/audit" -H "$AUTH"
```

- **Private conversations** are not shown to administrators by Connect. Whoever can read the database or its backups can read
  them: they are not encrypted from one person to the other.
- **How long messages stay:** a year (`retentionDays`), then the daily clean-up removes them with their files. An administrator can
  set another time for one channel.
- **Somebody who leaves:** close their Keycloak account. Their token ends within five minutes, and their messages stay.
- **A new beamline:** add it to `scopes` here and to `auth.keycloak.beamlines` in epik8s-platform. Its channels are made by themselves.
- **Limits:** 120 messages and the like a minute for each person (`writesPerMinute`), counted by each replica, so with two replicas
  up to twice that; files up to 25 MB.
