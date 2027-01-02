# ARGUS Connect

Conversations between the people of an EPIK8s facility, its announcements, and the feed of what its systems say. A service
of its own, used from the beamlines' dashboards (`epik8s-dashboard`) and, later, from ARGUS Field.

| Works now | Comes later |
|---|---|
| Channels for each beamline and the whole facility, private and direct conversations, threads, reactions, files, search, unread counts, presence | The live feed of the alarm server, for BTF first |
| Announcements with priority, expiry and confirmation of who has read them | ARGUS Field |
| Cards for alarms, machine states and the other types of message, sent by a service with its own token | Sharing a screen |
| `@argus` in a message: an answer in its thread, from the beamline's live data and the documents | |

**Connect acknowledges no alarm.** The alarm server stays the authority; that somebody read a message or confirmed an
announcement says nothing about an alarm. Do not make a safety procedure depend on Connect.

## How it is made

```
dashboard ──https/wss──► nginx ──► API, 2 replicas ──► PostgreSQL     messages, who read what, audit log
    │                                 │      ▲              │
    └──sign-in──► Keycloak ◄──keys────┘      └──NOTIFY──────┘         each replica hears what the others did
                                      ├──► a shared volume            attachments
                                      └──► ARGUS: a language model, the beamline's argus-mcp, the documentation search
```

- **Who may do what** comes from the token at every request: the roles and beamlines of the `epik8s` realm. There is one rule
  for REST, the live connection, search and files (`backend/app/access.py`). Without a rule the answer is no.
- **Nothing is lost on the way.** Every message has a number in its channel. A client that was away asks for what came after
  the last number it has.
- **ARGUS** (`backend/app/argus/`) gets the message that names it and its thread, never the rest of a channel, and only tools that
  read, from a fixed list. It answers with one beamline's data: the channel's, or the only one all of a conversation's people have.
- **Writing** is only by REST and may be repeated: the same `client_id` gives the same message.

| | |
|---|---|
| `backend/` | The API: FastAPI, SQLAlchemy, Alembic |
| `contracts/` | OpenAPI, AsyncAPI, the schema of each type of message, and how clients show them |
| `charts/argus-connect/` | The Helm chart; `values-k8sda.yaml` is LNF's cluster |
| `deploy/restore.sh` | Going back to a backup |
| [docs/installation.md](docs/installation.md) | Installing it, step by step, and turning it on in a dashboard |
| [docs/operations.md](docs/operations.md) | Backup and restore, upgrades, alerts, administration |

## Development

```sh
docker run -d --name argus-connect-db -p 127.0.0.1:55460:5432 -e POSTGRES_USER=connect -e POSTGRES_PASSWORD=connect -e POSTGRES_DB=connect postgres:16
cd backend && python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest                # two replicas on a real database
.venv/bin/python -m devtools.run          # two replicas, a sign-in where one chooses who to be, some messages
```

After a change of the API or of a type of message: `.venv/bin/python -m app.contract` writes the contracts again (a test
checks that they agree).
